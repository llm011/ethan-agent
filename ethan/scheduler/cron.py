"""调度器 — 基于 APScheduler 的定时任务系统。

支持 cron 表达式 and interval 两种模式，Job 持久化到 SQLite，重启后自动恢复。
"""
from typing import Callable
from uuid import uuid4

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.triggers.combining import OrTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ethan.core.config import CONFIG_DIR
from ethan.scheduler.cron_overlap import validate_cron_overlap
from ethan.scheduler.wakeup import WakefulBackgroundScheduler

_DB_DIR = CONFIG_DIR / "db"
_DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = _DB_DIR / "scheduler.db"

# 一次性迁移：旧位置 → 新位置。try/except 兜底并发首次启动的竞态。
_OLD_DB = CONFIG_DIR / "scheduler.db"
if _OLD_DB.exists() and not DB_PATH.exists():
    import shutil
    try:
        shutil.move(str(_OLD_DB), str(DB_PATH))
    except (FileNotFoundError, OSError):
        pass  # 另一进程已迁移/正在迁移，忽略


AGENDA_JOB_PREFIX = "agenda:"
"""日程（agenda）job 的 id 前缀。共用同一个 APScheduler 实例做调度内核，
但通过该前缀与定时任务做命名空间隔离（列表 API 各自过滤，互不混淆）。"""


def split_cron_exprs(cron_expr: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """把单个/多个 cron 表达式统一成去空白的列表。

    支持传列表，或用换行/分号分隔的字符串（旧接口只有 cron 字符串）。
    不在这里校验语法；调用方用 CronTrigger.from_crontab 校验并转 ValueError。
    """
    import re

    if cron_expr is None:
        return []
    if isinstance(cron_expr, (list, tuple)):
        parts = [str(item).strip() for item in cron_expr]
    else:
        parts = [item.strip() for item in re.split(r"[\n;]+", str(cron_expr))]
    return [item for item in parts if item]


def _first_end_date(trigger):
    """取旧 trigger 的 end_date：单 cron 直接返回，组合 trigger 取第一个非空。"""
    if isinstance(trigger, CronTrigger):
        return getattr(trigger, "end_date", None)
    if isinstance(trigger, OrTrigger):
        for child in trigger.triggers:
            end_date = _first_end_date(child)
            if end_date:
                return end_date
    return None


class Scheduler:
    def __init__(self):
        _DB_DIR.mkdir(parents=True, exist_ok=True)
        from ethan.core.timezone import ensure_timezone_in_config, get_local_timezone
        # 确保时区已持久化到 config，避免探测漂移
        ensure_timezone_in_config()
        jobstores = {
            "default": SQLAlchemyJobStore(url=f"sqlite:///{DB_PATH}"),
        }
        self._scheduler = WakefulBackgroundScheduler(
            jobstores=jobstores,
            timezone=get_local_timezone(),
            job_defaults={"misfire_grace_time": 300, "coalesce": True},
        )
        self._tz = get_local_timezone()

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()
            self._migrate_job_timezones()

    def _migrate_job_timezones(self) -> None:
        """启动时检查所有 cron job 的 trigger 时区，与当前配置时区不一致的自动修复。

        旧 job 可能在未配置时区（默认 UTC）时创建，trigger 内部绑定了 UTC，
        导致即使 scheduler 现在用本地时区，旧 job 仍按 UTC 计算下次执行时间。
        修复方式：用相同的 cron 字段 + 正确时区重建 trigger。
        """
        import logging
        logger = logging.getLogger(__name__)
        tz_name = getattr(self._tz, "key", None) or str(self._tz)

        def migrate_trigger(trigger):
            """递归迁移 CronTrigger / OrTrigger 的子 trigger，返回新 trigger（无需迁移返回 None）。"""
            if isinstance(trigger, OrTrigger):
                migrated = [migrate_trigger(child) for child in trigger.triggers]
                if any(item is not None for item in migrated):
                    return OrTrigger([
                        item if item is not None else child
                        for item, child in zip(migrated, trigger.triggers)
                    ])
                return None
            if not isinstance(trigger, CronTrigger):
                return None
            trigger_tz = getattr(trigger, "timezone", None)
            trigger_tz_name = getattr(trigger_tz, "key", None) or str(trigger_tz) if trigger_tz else "UTC"
            if trigger_tz_name == tz_name:
                return None
            fields = {}
            for field in trigger.fields:
                expr = str(field)
                if expr != "*":
                    fields[field.name] = expr
            new_trigger = CronTrigger(timezone=self._tz, **fields)
            if getattr(trigger, "end_date", None):
                new_trigger.end_date = trigger.end_date
            return new_trigger

        for job in self._scheduler.get_jobs():
            trigger = job.trigger
            if not isinstance(trigger, (CronTrigger, OrTrigger)):
                continue
            try:
                new_trigger = migrate_trigger(trigger)
                if new_trigger is None:
                    continue
                self._scheduler.reschedule_job(job.id, trigger=new_trigger)
                logger.info("Migrated job %s timezone: → %s", job.id, tz_name)
            except Exception:
                logger.warning("Failed to migrate timezone for job %s", job.id, exc_info=True)

    def shutdown(self) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=False)

    def _parse_end_date(self, end_date: str | None):
        """将 'YYYY-MM-DD' 或 'YYYY-MM-DD HH:MM' 解析为 tz-aware datetime，解析失败返回 None。"""
        if not end_date:
            return None
        from datetime import datetime
        for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(end_date, fmt)
                # APScheduler 要求 tz-aware datetime；用 scheduler 自身的 timezone 本地化
                return self._tz.localize(dt) if hasattr(self._tz, "localize") else dt.replace(tzinfo=self._tz)
            except ValueError:
                continue
        return None

    def add_cron(
        self,
        job_id: str,
        func: Callable,
        cron_expr: str | list[str],
        end_date: str | None = None,
        name: str | None = None,
        **kwargs,
    ) -> None:
        """添加 cron 定时任务。cron_expr 格式：'分 时 日 月 周' 或标准 cron。

        支持传入多个表达式（列表，或换行/分号分隔的字符串）：每段各自是一个
        CronTrigger，用 OrTrigger 取并集触发，适合「白天每 5 分钟、晚上每小时」。

        统一走 from_crontab 解析：其星期数字遵循 APScheduler 约定（0=周一 … 6=周日，
        7 不接受），并非标准 crontab 的 0/7=周日；数字 1-5 实际是周二~周六，建议使用
        mon-fri 等名称。多段之间取并集，存在共同触发时刻的组合会被拒绝（ValueError）。
        end_date：到期后 APScheduler 自动不再触发并删除 job。
        """
        exprs = split_cron_exprs(cron_expr)
        if not exprs:
            raise ValueError("cron expression must not be empty")
        children = []
        parsed_end_date = self._parse_end_date(end_date) if end_date else None
        for expr in exprs:
            child = CronTrigger.from_crontab(expr, timezone=self._tz)
            if parsed_end_date:
                child.end_date = parsed_end_date
            children.append(child)
        validate_cron_overlap(exprs, children)
        trigger = children[0] if len(children) == 1 else OrTrigger(children)

        # 把 cron 字符串同步进 kwargs，供 GET /schedule 回显编辑框
        kwargs["cron"] = "\n".join(exprs)
        kwargs["crons"] = exprs
        # job_id 注入 kwargs：fire_schedule_job 据此在 session 轮转时
        # 回写新 session_id 到 job（modify_kwargs），否则轮转无法生效
        kwargs["job_id"] = job_id

        # Registration/replacement gets a new identity; metadata edits and rotation keep it.
        kwargs["schedule_generation"] = uuid4().hex
        self._scheduler.add_job(
            func,
            trigger=trigger,
            id=job_id,
            name=name or job_id,
            replace_existing=True,
            misfire_grace_time=300,
            kwargs=kwargs,
        )

    def add_interval(
        self,
        job_id: str,
        func: Callable,
        seconds: int = 0,
        minutes: int = 0,
        hours: int = 0,
        end_date: str | None = None,
        name: str | None = None,
        **kwargs,
    ) -> None:
        """添加 interval 定时任务。end_date 到期后自动删除 job。"""
        kwargs["job_id"] = job_id  # 供 fire 时 session 轮转回写新 session_id
        # Registration/replacement gets a new identity; metadata edits and rotation keep it.
        kwargs["schedule_generation"] = uuid4().hex
        self._scheduler.add_job(
            func,
            trigger=IntervalTrigger(seconds=seconds, minutes=minutes, hours=hours, end_date=self._parse_end_date(end_date)),
            id=job_id,
            name=name or job_id,
            replace_existing=True,
            kwargs=kwargs,
        )

    def add_date(
        self,
        job_id: str,
        func: Callable,
        run_date: str,
        name: str | None = None,
        **kwargs,
    ) -> None:
        """添加一次性定时任务，在指定时间触发一次后自动删除。

        run_date: 'YYYY-MM-DD HH:MM' 或 'YYYY-MM-DD'（默认 10:00）
        """
        from datetime import datetime
        if " " not in run_date:
            run_date = f"{run_date} 10:00"
        dt = datetime.strptime(run_date, "%Y-%m-%d %H:%M")
        aware = self._tz.localize(dt) if hasattr(self._tz, "localize") else dt.replace(tzinfo=self._tz)
        kwargs["job_id"] = job_id  # 供 fire 时 session 轮转回写新 session_id
        # Registration/replacement gets a new identity; metadata edits and rotation keep it.
        kwargs["schedule_generation"] = uuid4().hex
        self._scheduler.add_job(
            func,
            trigger=DateTrigger(run_date=aware, timezone=self._tz),
            id=job_id,
            name=name or job_id,
            replace_existing=True,
            kwargs=kwargs,
        )

    def remove(self, job_id: str) -> bool:
        try:
            self._scheduler.remove_job(job_id)
            return True
        except Exception:
            return False

    def list_jobs(self) -> list[dict]:
        jobs = self._scheduler.get_jobs()
        result = []
        for job in jobs:
            result.append({
                "id": job.id,
                "name": job.name or job.id,
                "trigger": str(job.trigger),
                "next_run": str(job.next_run_time) if job.next_run_time else "paused",
            })
        return result

    def pause(self, job_id: str) -> bool:
        try:
            self._scheduler.pause_job(job_id)
            return True
        except Exception:
            return False

    def resume(self, job_id: str) -> bool:
        try:
            self._scheduler.resume_job(job_id)
            return True
        except Exception:
            return False

    def modify_name(self, job_id: str, new_name: str) -> bool:
        """修改定时任务的显示名称（持久化到 SQLite）。"""
        try:
            self._scheduler.modify_job(job_id, name=new_name)
            return True
        except Exception:
            return False

    def run_job_now(self, job_id: str) -> bool:
        """手动触发一次任务执行（不影响下次调度时间）。

        直接调用 job.func(**job.kwargs)，绕过 APScheduler 的 reschedule 逻辑，
        避免 modify_job(next_run_time=now) 把周期任务的整体时间表往前挪。
        fire_schedule_job 内部起线程异步跑，这里立即返回。
        """
        try:
            job = self._scheduler.get_job(job_id)
            if not job:
                return False
            # job.func 是 APScheduler 包装后的；直接调会走 fire_schedule_job
            # kwargs 里可能有 source_timeline 等元数据，fire_schedule_job 用 **_extra 接收
            job.func(**job.kwargs)
            return True
        except Exception:
            return False

    def modify_kwargs(self, job_id: str, **new_kwargs) -> bool:
        """修改定时任务的执行参数（如 prompt）。合并到现有 kwargs 中。"""
        try:
            job = self._scheduler.get_job(job_id)
            if not job:
                return False
            merged = dict(job.kwargs or {})
            merged.update(new_kwargs)
            self._scheduler.modify_job(job_id, kwargs=merged)
            return True
        except Exception:
            return False

    def modify_cron(self, job_id: str, cron_expr: str | list[str]) -> bool:
        """修改 cron 定时任务的触发时间（保留原 end_date）。

        用与 add_cron 相同的 from_crontab 约定（星期数字 0=周一…6=周日，7 不接受）重建 trigger，
        并把最新的 cron 字符串同步进 kwargs，供 GET /schedule 回显编辑框。
        cron_expr 非法或多段之间存在重叠触发时刻时抛 ValueError，交由上层转 400。
        """
        job = self._scheduler.get_job(job_id)
        if not job:
            return False
        exprs = split_cron_exprs(cron_expr)
        if not exprs:
            raise ValueError("cron expression must not be empty")
        # 先全部解析成功，再修改 job，避免多段里某段非法导致部分生效。
        children = [CronTrigger.from_crontab(expr, timezone=self._tz) for expr in exprs]
        validate_cron_overlap(exprs, children)
        end_date = _first_end_date(job.trigger)
        if end_date:
            for child in children:
                child.end_date = end_date
        new_trigger = children[0] if len(children) == 1 else OrTrigger(children)
        self._scheduler.reschedule_job(job_id, trigger=new_trigger)
        # 同步 kwargs.cron，供列表接口回显（modify_job 单独调，reschedule 不动 kwargs）
        merged = dict(job.kwargs or {})
        merged["cron"] = "\n".join(exprs)
        merged["crons"] = exprs
        self._scheduler.modify_job(job_id, kwargs=merged)
        return True


_shared_scheduler: "Scheduler | None" = None


def get_scheduler() -> "Scheduler":
    """进程级共享单例。定时任务（schedule）和日程（agenda）必须复用同一实例：
    各自 new Scheduler() 会产生两个 BackgroundScheduler 争抢同一个 scheduler.db，
    导致同一 job 被双重触发或 SQLite 锁竞争。"""
    global _shared_scheduler
    if _shared_scheduler is None:
        _shared_scheduler = Scheduler()
        _shared_scheduler.start()
    return _shared_scheduler
