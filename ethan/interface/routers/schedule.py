"""schedule 路由：定时任务 CRUD + 时间线管理。"""
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from ethan.core.config import CONFIG_DIR
from ethan.scheduler.tags import normalize_tags

from .deps import verify_token

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/schedule")


def get_scheduler():
    """共享调度器单例（转发到 cron.get_scheduler，agenda 模块也复用同一实例）。"""
    from ethan.scheduler.cron import get_scheduler as _get_shared
    return _get_shared()


def _validate_path_in_config(path_str: str) -> Path:
    """校验路径在 CONFIG_DIR 内（防止任意路径读取/写入）。

    允许：CONFIG_DIR 及其子目录下的文件。
    拒绝：绝对路径穿越、CONFIG_DIR 之外的路径。
    """
    if not path_str:
        raise HTTPException(400, "Missing path")
    target = Path(path_str).expanduser().resolve()
    config_root = CONFIG_DIR.resolve()
    try:
        target.relative_to(config_root)
    except ValueError:
        raise HTTPException(403, f"Path must be inside {config_root}, got {target}")
    if not target.exists():
        raise HTTPException(404, f"File not found: {target}")
    return target


_SCENE_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")
_SCENE_MAX_LEN = 32


def _validate_scene(scene: str) -> str:
    """校验 scene 名称，防止路径穿越。

    只允许字母数字下划线和短横线（`/`、`.` 等均过不了白名单），并限制长度。
    scene 是开放集合（work/life 预置，health/study 等按需惰性创建），故不限定固定枚举。
    """
    if not scene or len(scene) > _SCENE_MAX_LEN or not _SCENE_RE.match(scene):
        raise HTTPException(400, f"Invalid scene name: {scene!r}")
    return scene


def _infer_category(job) -> str:
    """从 job kwargs 或 trigger 类型推断分类。

    优先取 kwargs.category；否则 DateTrigger→one_off，其他→recurring。
    """
    kwargs = job.kwargs or {}
    cat = kwargs.get("category")
    if cat:
        return cat
    # 兜底：按 trigger 类型推断（旧任务无 category 字段）
    try:
        from apscheduler.triggers.date import DateTrigger
        if isinstance(job.trigger, DateTrigger):
            return "one_off"
    except Exception:
        pass
    return "recurring"


@router.get("")
async def get_schedules(user_id: str = Depends(verify_token)):
    scheduler = get_scheduler()
    from ethan.scheduler.cron import AGENDA_JOB_PREFIX
    jobs = [j for j in scheduler._scheduler.get_jobs()
            if not j.id.startswith(AGENDA_JOB_PREFIX)
            and (j.kwargs or {}).get("user_id", "") == user_id]
    from ethan.scheduler.cost import get_costs
    try:
        costs = await get_costs([j.id for j in jobs], user_id)
    except Exception:
        logger.warning("Schedule costs unavailable", exc_info=False)
        costs = {}
    result = []
    for job in jobs:
        kwargs = job.kwargs or {}
        result.append({
            "id": job.id,
            "title": kwargs.get("title", "") or job.name or job.id,
            "trigger": str(job.trigger),
            "next_run_time": str(job.next_run_time) if job.next_run_time else None,
            "status": "paused" if job.next_run_time is None else "active",
            "prompt": kwargs.get("prompt", ""),
            "session_id": kwargs.get("session_id", ""),
            "channel": kwargs.get("channel", "web"),
            "channel_context": kwargs.get("channel_context", "{}"),
            "category": _infer_category(job),
            "source_timeline": kwargs.get("source_timeline", ""),
            "source_phase": kwargs.get("source_phase", ""),
            "scene": kwargs.get("scene", "work"),
            "tags": normalize_tags(kwargs.get("tags")),
            "cron": kwargs.get("cron", ""),
            "crons": _job_crons(kwargs),
            "cost": costs.get(job.id),
        })
    return {"jobs": result}


def _job_crons(kwargs: dict) -> list[str]:
    """列表接口返回的多段 cron：优先新字段 crons；旧任务从 cron 字符串兼容拆出。"""
    crons = kwargs.get("crons")
    if isinstance(crons, list):
        return [str(item) for item in crons if str(item).strip()]
    from ethan.scheduler.cron import split_cron_exprs
    return split_cron_exprs(kwargs.get("cron", ""))


class ScheduleCreateRequest(BaseModel):
    job_id: str
    title: str = ""
    prompt: str
    cron: str = ""
    crons: list[str] | None = None  # 多段 cron（并集触发）；同时给 cron 时 crons 优先
    interval_minutes: int = 0
    end_date: str = ""  # YYYY-MM-DD or YYYY-MM-DD HH:MM; job auto-removed after this date
    session_id: str
    channel: str = "web"
    channel_context: str = "{}"
    user_id: str = ""
    category: str = ""  # one_off / recurring / timeline；空则按 trigger 推断
    scene: str = "work"  # work / life / ...；用于 UI 分组与隔离
    tags: list[str] = Field(default_factory=list)

    _normalize_tags = field_validator("tags")(normalize_tags)


@router.post("")
async def create_schedule(req: ScheduleCreateRequest, user_id: str = Depends(verify_token)):
    from ethan.core.context import ETHAN_USER_ID
    # 内部工具以默认 token 鉴权，但会话必须在实际任务用户的库中创建。
    token = ETHAN_USER_ID.set(req.user_id or user_id)
    try:
        return await _create_schedule_for_user(req, req.user_id or user_id)
    finally:
        ETHAN_USER_ID.reset(token)


async def _create_schedule_for_user(req: ScheduleCreateRequest, job_user_id: str):
    scheduler = get_scheduler()
    from ethan.scheduler.cron import split_cron_exprs
    from ethan.tools.builtin.schedule import fire_schedule_job
    # crons 优先，兼容旧的单个 cron 字符串（多行/分号分隔也算多段）
    cron_exprs = split_cron_exprs(req.crons) or split_cron_exprs(req.cron)
    # category 兜底
    category = req.category or ("recurring" if cron_exprs or req.interval_minutes > 0 else "one_off")
    # scene 兜底
    scene = req.scene or "work"
    if not cron_exprs and req.interval_minutes <= 0:
        raise HTTPException(400, "Need cron or interval_minutes")
    from ethan.core.config import get_config
    from ethan.memory.session import get_session_store
    from ethan.tools.builtin.schedule_sessions import ensure_schedule_session
    store = await get_session_store()
    requested = await store.load(req.session_id) if req.session_id else None
    execution = await ensure_schedule_session(store, req.session_id, get_config().defaults.model, req.title)
    allocated = not requested or execution.id != requested.id
    kwargs = dict(
        session_id=execution.id,
        prompt=req.prompt,
        title=req.title,
        channel=req.channel,
        channel_context=req.channel_context,
        user_id=job_user_id,
        category=category,
        scene=scene,
        tags=req.tags,
    )
    try:
        if cron_exprs:
            scheduler.add_cron(req.job_id, fire_schedule_job, cron_exprs, end_date=req.end_date or None, name=req.title or req.job_id, **kwargs)
        elif req.interval_minutes > 0:
            scheduler.add_interval(req.job_id, fire_schedule_job, minutes=req.interval_minutes, end_date=req.end_date or None, name=req.title or req.job_id, **kwargs)
        else:
            raise HTTPException(400, "Need cron or interval_minutes")
    except ValueError as e:
        if allocated:
            await store.delete(execution.id)
        # 无效 cron 表达式等参数错误
        raise HTTPException(400, f"Invalid schedule parameters: {e}")
    except Exception as e:
        if allocated:
            await store.delete(execution.id)
        # DB 写入失败（如 readonly / locked）等运行时错误
        logger.exception("Failed to create schedule job '%s'", req.job_id)
        raise HTTPException(503, f"Scheduler temporarily unavailable: {e}")
    return {"ok": True, "session_id": execution.id}


@router.delete("/{job_id}", dependencies=[Depends(verify_token)])
async def delete_schedule(job_id: str):
    scheduler = get_scheduler()
    if not scheduler.remove(job_id):
        raise HTTPException(404, "Job not found or could not be removed")
    return {"ok": True}


@router.post("/{job_id}/trigger", dependencies=[Depends(verify_token)])
async def trigger_schedule(job_id: str):
    """手动触发一次定时任务（不影响下次调度时间）。"""
    scheduler = get_scheduler()
    if not scheduler.run_job_now(job_id):
        raise HTTPException(404, "Job not found or could not be triggered")
    return {"ok": True}


class SchedulePatchRequest(BaseModel):
    state: str | None = None
    title: str | None = None
    prompt: str | None = None
    cron: str | None = None
    crons: list[str] | None = None
    scene: str | None = None  # work / life / ...；修改任务分类
    tags: list[str] | None = None

    _normalize_tags = field_validator("tags")(normalize_tags)


@router.patch("/{job_id}", dependencies=[Depends(verify_token)])
async def patch_schedule(job_id: str, req: SchedulePatchRequest):
    scheduler = get_scheduler()
    if req.state is not None:
        if req.state == "paused":
            success = scheduler.pause(job_id)
        elif req.state == "active":
            success = scheduler.resume(job_id)
        else:
            raise HTTPException(400, "Invalid state. Use 'paused' or 'active'")
        if not success:
            raise HTTPException(404, "Job not found or could not be updated")
    if req.title is not None:
        new_title = req.title.strip()
        if not new_title:
            raise HTTPException(400, "Title must not be empty")
        if not scheduler.modify_name(job_id, new_title):
            raise HTTPException(404, "Job not found or could not be renamed")
        # 同步更新 kwargs 中的 title，确保 fire 时拿到最新标题
        scheduler.modify_kwargs(job_id, title=new_title)
    if req.prompt is not None:
        new_prompt = req.prompt.strip()
        if not new_prompt:
            raise HTTPException(400, "Prompt must not be empty")
        if not scheduler.modify_kwargs(job_id, prompt=new_prompt):
            raise HTTPException(404, "Job not found or could not update prompt")
    if req.cron is not None or req.crons is not None:
        from ethan.scheduler.cron import split_cron_exprs
        new_crons = split_cron_exprs(req.crons) or split_cron_exprs(req.cron)
        if not new_crons:
            raise HTTPException(400, "Cron expression must not be empty")
        try:
            if not scheduler.modify_cron(job_id, new_crons):
                raise HTTPException(404, "Job not found")
        except ValueError as e:
            raise HTTPException(400, f"Invalid cron expression: {e}")
    if req.scene is not None:
        _validate_scene(req.scene)
        if not scheduler.modify_kwargs(job_id, scene=req.scene):
            raise HTTPException(404, "Job not found or could not update scene")
    if req.tags is not None:
        if not scheduler.modify_kwargs(job_id, tags=req.tags):
            raise HTTPException(404, "Job not found or could not update tags")
    return {"ok": True}


# ── Timeline 端点 ──────────────────────────────────────────────────────────

@router.get("/timeline-status", dependencies=[Depends(verify_token)])
async def get_timeline_status():
    """返回所有时间线当前状态，用于 UI 展示。"""
    from dataclasses import asdict

    from ethan.scheduler.timeline import get_timeline_status as _get_status
    statuses = _get_status()
    return {"timelines": [asdict(s) for s in statuses]}


@router.post("/sync-timelines", dependencies=[Depends(verify_token)])
async def sync_timelines():
    """手动触发 timelines.yaml → scheduler 的同步。"""
    from ethan.scheduler.timeline import sync_scheduler as _sync
    scheduler = get_scheduler()
    result = _sync(scheduler)
    return {"ok": True, **result}


@router.post("/timeline/{timeline_id}/{action}", dependencies=[Depends(verify_token)])
async def timeline_lifecycle(timeline_id: str, action: str):
    """时间线生命周期操作：skip_phase / advance_phase / pause / resume / cleanup。"""
    from ethan.scheduler.timeline import lifecycle_manage
    scheduler = get_scheduler()
    result = lifecycle_manage(timeline_id, action, scheduler)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Unknown error"))
    return result


class TimelineExportRequest(BaseModel):
    format: str = "yaml"  # yaml / json
    scene: str = "work"   # 导出哪个 scene


@router.post("/timeline-export", dependencies=[Depends(verify_token)])
async def export_timelines(req: TimelineExportRequest):
    """导出某 scene 的 timelines.yaml + state 为单一文件。"""
    _validate_scene(req.scene)
    from ethan.scheduler.timeline import export_timelines as _export
    path = _export(format=req.format, scene=req.scene)
    return {"ok": True, "path": str(path), "scene": req.scene}


class TimelineImportRequest(BaseModel):
    path: str                       # 导出文件的绝对路径（服务端可访问）
    restore_state: bool = False     # 是否同时恢复 .timeline_state.json
    dry_run: bool = False           # True 时只返回校验结果和预览，不写入
    mode: str = "overwrite"         # overwrite / merge
    sync_after: bool = False        # 写入后是否自动同步 scheduler
    scene: str | None = None        # 目标 scene；None 时取导出文件内的 scene 字段，缺省 work


@router.post("/timeline-import", dependencies=[Depends(verify_token)])
async def import_timelines(req: TimelineImportRequest):
    """导入时间线配置文件，支持校验、dry-run 和 merge 模式。"""
    from ethan.scheduler.timeline import import_timelines as _import
    safe_path = _validate_path_in_config(req.path)
    result = _import(
        safe_path,
        restore_state=req.restore_state,
        dry_run=req.dry_run,
        mode=req.mode,
        sync_after=req.sync_after,
        scene=req.scene,
    )
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Import failed"), detail=result)
    return result


@router.post("/timeline-validate", dependencies=[Depends(verify_token)])
async def validate_timelines(payload: dict):
    """校验一个 timelines.yaml 文件是否符合规范（不修改任何文件）。

    body: {"path": "/abs/path/to/file.yaml"}
    路径必须在 CONFIG_DIR 内。
    """
    from ethan.scheduler.timeline import validate_timelines_file
    path_str = payload.get("path", "")
    safe_path = _validate_path_in_config(path_str)
    result = validate_timelines_file(safe_path)
    if not result["ok"]:
        raise HTTPException(400, "Validation failed", detail=result)
    return result


@router.post("/timeline/{timeline_id}/sync-lark", dependencies=[Depends(verify_token)])
async def sync_timeline_to_lark(timeline_id: str):
    """将指定时间线同步到飞书日历（每个 phase 创建一个全天事件）。

    要求 timeline 配置中 `sync_to_lark: true`。
    """
    from ethan.scheduler.timeline import sync_to_lark
    result = sync_to_lark(timeline_id)
    if not result.get("ok"):
        raise HTTPException(400, result.get("error", "Sync failed"), detail=result)
    return result


@router.post("/timeline/{timeline_id}/cleanup-lark", dependencies=[Depends(verify_token)])
async def cleanup_timeline_lark(timeline_id: str):
    """清理某条时间线在飞书日历上已同步的所有事件。"""
    from ethan.scheduler.timeline import cleanup_lark_resources
    result = cleanup_lark_resources(timeline_id)
    if not result.get("ok"):
        raise HTTPException(400, "Cleanup failed", detail=result)
    return result
