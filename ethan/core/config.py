import contextlib
import logging
import os
import shutil
import threading
from pathlib import Path
from typing import Optional

# 配置模型与增量 diff 纯函数已拆到 config_parts/；这里集中 re-export，
# 保持 ethan.core.config.Config / _apply_delta 等历史导入与 patch 路径不变。
# noqa: F401 表示这些名字是有意对外再导出，本模块内不必直接使用。
from ethan.core.config_parts.delta import (  # noqa: F401
    _ANY_KEY,
    _apply_delta,
    _config_to_raw_partial,
    _diff_against_base,
    _equals_default,
    _is_managed,
    _is_wildcard_entry,
    _managed_paths,
    _removal_tree,
    _Removed,
)
from ethan.core.config_parts.models import (  # noqa: F401
    AgendaConfig,
    AsrConfig,
    Config,
    DefaultsConfig,
    DidaConfig,
    FastRule,
    HeartbeatConfig,
    KernelSelectionConfig,
    KnowledgeConfig,
    LarkConfig,
    MCPConfig,
    MCPServerConfig,
    ModelEntry,
    NetworkConfig,
    ProviderConfig,
    RoutingConfig,
    ServerConfig,
    TaskReviewKey,
    ToolsConfig,
    TtsConfig,
    UserConfig,
    WebFetchToolConfig,
    WebSearchToolConfig,
    WeChatConfig,
)

CONFIG_DIR = Path(os.environ.get("ETHAN_DATA_DIR", "")) if os.environ.get("ETHAN_DATA_DIR") else Path.home() / ".ethan"
CONFIG_FILE = CONFIG_DIR / "config.yaml"


logger = logging.getLogger(__name__)

# 文件锁的重入计数（每线程独立）
_lock_state = threading.local()

# 上一次成功落盘的内容快照。save_config 用它做 diff 基线——
# 用「当前内存对象」当基线会导致变更集恒为空（见 save_config 注释）。
_last_saved_raw: dict | None = None

# ── 持久化 ───────────────────────────────────────────────────────

def _default_config() -> dict:
    return {
        "providers": {
            "anthropic": {
                "api_key": os.environ.get("ANTHROPIC_API_KEY", "") or os.environ.get("ANTHROPIC_AUTH_TOKEN", ""),
                "base_url": os.environ.get("ANTHROPIC_BASE_URL", None),
                "type": "anthropic",
            },
            "openai_compat": {
                "api_key": os.environ.get("OPENAI_API_KEY", ""),
                "base_url": os.environ.get("OPENAI_BASE_URL", None),
                "type": "openai_compat",
            },
        },
        "models": [
            {"id": "claude-opus-4.8",   "provider": "anthropic", "description": "Claude Opus 4.8"},
            {"id": "claude-opus-4.7",   "provider": "anthropic", "description": "Claude Opus 4.7"},
            {"id": "claude-opus-4.6",   "provider": "anthropic", "description": "Claude Opus 4.6"},
            {"id": "claude-sonnet-4.6", "provider": "anthropic", "description": "Claude Sonnet 4.6"},
            {"id": "claude-haiku-4.5",  "provider": "anthropic", "description": "Claude Haiku 4.5（cheap model）"},
        ],
        "network": {
            "proxy": None,
        },
        "server": {
            "host": "0.0.0.0",
            "port": 8900,
        },
        "defaults": {
            "model": os.environ.get("AGENT_DEFAULT_MODEL", "claude-sonnet-4.6"),
            "lite_model": os.environ.get("AGENT_LITE_MODEL", ""),  # 轻量模型（记忆压缩/标题生成等后台任务用）；空则按主模型推断或与主模型相同
            "fallback_model": os.environ.get("AGENT_FALLBACK_MODEL", ""),  # 主模型不可用时的兜底模型（模型 id，支持 provider/model）；空=不兜底
            "schedule_model": os.environ.get("AGENT_SCHEDULE_MODEL", ""),  # 定时任务模型；空则跟随主模型
            "max_tokens": 8192,
            "max_tool_iterations": 100,
        },
        "tools": {
            "web_search": {
                # 图片搜索默认开启；Wallhaven 为主力来源，无需 SearXNG 也能用。
                # 配置了 base_url 时会并行查询 SearXNG 作补充。
                "image_search_enabled": True,
            },
        },
    }


def _init_system_files(agent_name: str) -> None:
    """首次安装时将默认系统文件释放到 ~/.ethan/system/。只在目标文件不存在时创建，不覆盖用户已有配置。"""

    defaults_dir = Path(__file__).parent.parent / "defaults" / "system"
    if not defaults_dir.exists():
        return

    system_dir = CONFIG_DIR / "system"
    system_dir.mkdir(parents=True, exist_ok=True)

    for src in defaults_dir.glob("*.md"):
        dst = system_dir / src.name
        if not dst.exists():
            content = src.read_text(encoding="utf-8")
            content = content.replace("{agent_name}", agent_name)
            dst.write_text(content, encoding="utf-8")


def _init_experience_dir() -> None:
    """创建 ~/.ethan/experience/，供 agent 写入工具踩坑记录。

    只建目录，不放默认文件：经验条目由 agent 在真实踩坑后自写（见 agent.md
    「学到东西往哪写」），空目录就是正确的初始状态。
    """
    from ethan.core.paths import experience_dir

    experience_dir().mkdir(parents=True, exist_ok=True)


def _init_default_skills() -> None:
    """释放内置默认技能到 ~/.ethan/skills/。

    目标目录不存在时首次 copytree；已存在时做**整树增量同步**——遍历源目录下所有文件，
    源文件比目标新（或目标缺失）就覆盖，覆盖范围含 SKILL.md / references / scripts /
    themes / assets 等全部子路径。只增不删：不动用户在技能目录里新增的文件。

    历史 bug：旧实现升级时只同步 SKILL.md + references/，scripts/ 从不更新，导致镜像
    升级后 render_pptx.py 等脚本仍停在首次播种的旧版（技能行为主要在 scripts/ 里，
    公式渲染等修复因此在部署环境静默失效）。改为整树同步从根上消除这类分叉。

    注意：dst 可能是用户主动建的符号链接（如指向 .agents/skills/<name> 开发挂载），
    此时跳过——既不 copytree 也不 sync，完全保留用户自定义的链接。

    用户主动删除的内置 skill（`.disabled/<name>` tombstone）也跳过：否则用户在
    管理页删掉的内置 skill 会在下次启动被重新播种，表现为「删除失败」。
    """
    defaults_dir = Path(__file__).parent.parent / "defaults" / "skills"
    if not defaults_dir.exists():
        return

    skills_dir = CONFIG_DIR / "skills"
    skills_dir.mkdir(parents=True, exist_ok=True)
    tombstones = _load_skill_tombstones(skills_dir)

    for src in defaults_dir.iterdir():
        if not src.is_dir():
            continue
        if src.name in tombstones:
            # 用户明确删除了这个内置 skill：不播种、不同步
            continue
        dst = skills_dir / src.name
        # 用户主动符号链接的 skill：完全跳过（即使是断链也不动它）
        if dst.is_symlink():
            continue
        if not dst.exists():
            try:
                shutil.copytree(src, dst)
            except PermissionError:
                # macOS extended attributes may block copytree; fallback to manual copy
                dst.mkdir(parents=True, exist_ok=True)
                for f in src.rglob("*"):
                    rel = f.relative_to(src)
                    target = dst / rel
                    if f.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                    else:
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, target)
        else:
            # 目标已存在：整树增量同步。
            _sync_skill_tree(src, dst)


def _load_skill_tombstones(skills_dir: Path) -> set[str]:
    """读取用户删除内置 skill 的 tombstone 集合（`.disabled/<name>`）。"""
    try:
        from ethan.core.skill_state import tombstoned_names
    except Exception:
        return set()
    return tombstoned_names(skills_dir)


def _sync_skill_tree(src: Path, dst: Path) -> None:
    """把源技能目录 src 整树增量同步到已存在的目标 dst（只增不删）。

    遍历 src 下所有文件，源比目标新（或目标缺失）就覆盖，覆盖 SKILL.md / references /
    scripts / themes / assets 等全部子路径。不删除用户在 dst 里新增的文件；用户改过的
    文件若源更新会被覆盖——内置默认技能本就随镜像走，用户要定制应走符号链接或私有 profile。
    软链保留：dst 下软链的单个文件、以及软链的中间目录（如把整个 scripts/ 指向开发挂载）
    都跳过——不穿透软链覆盖用户的开发副本。
    空目录也同步创建（源技能可能 ship 了脚本依赖的空目录，如 output/、cache/）。
    """
    for src_path in src.rglob("*"):
        rel = src_path.relative_to(src)
        dst_path = dst / rel
        # 目标自身是软链、或某个中间父目录是软链 → 跳过，保留用户挂载的开发副本
        if dst_path.is_symlink() or _ancestor_is_symlink(dst, dst_path):
            continue
        if src_path.is_dir():
            dst_path.mkdir(parents=True, exist_ok=True)  # 含空目录
            continue
        if not src_path.is_file():
            continue  # 跳过 socket/fifo 等特殊文件
        if not dst_path.exists() or src_path.stat().st_mtime > dst_path.stat().st_mtime:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src_path), str(dst_path))


def _ancestor_is_symlink(root: Path, target: Path) -> bool:
    """target 与 root 之间的任一中间父目录是否为软链（不含 root 自身）。"""
    parent = target.parent
    while parent != root:
        if parent.is_symlink():
            return True
        parent = parent.parent
    return False


# 预初始化的 scene 目录；work=团队管理，life=创业/个人项目（与 work 隔离）。
# 其他 scene（health/study/finance/social）按需惰性创建，首次写入时自动建。
PRESET_SCENES = ("work", "life")


def scene_dir(scene: str) -> Path:
    """返回某 scene 的根目录（~/.ethan/{scene}/）。不保证已存在。"""
    return CONFIG_DIR / scene


def _init_scene_dirs() -> None:
    """初始化 work + life 两套 scene 目录。

    work: 释放 team.yaml（team-manager 技能）+ timelines.yaml（task-and-schedule-manager 技能）模板。
    life: 建目录 + 空 timelines.yaml（创业/个人项目，与 work 隔离）。
    已存在的文件不覆盖（保护用户已修改的配置）。
    """
    import shutil

    team_templates_dir = Path(__file__).parent.parent / "defaults" / "skills" / "team-manager" / "templates"
    schedule_templates_dir = Path(__file__).parent.parent / "defaults" / "skills" / "task-and-schedule-manager" / "templates"

    # work 目录（向后兼容：原 _init_work_dir 逻辑）
    work_dir = scene_dir("work")
    work_dir.mkdir(parents=True, exist_ok=True)
    # team.yaml 来自 team-manager
    if team_templates_dir.exists():
        src = team_templates_dir / "team.yaml.example"
        dst = work_dir / "team.yaml"
        if src.exists() and not dst.exists():
            shutil.copy2(str(src), str(dst))
    # timelines.yaml 来自 task-and-schedule-manager
    if schedule_templates_dir.exists():
        src = schedule_templates_dir / "timelines.yaml.example"
        dst = work_dir / "timelines.yaml"
        if src.exists() and not dst.exists():
            shutil.copy2(str(src), str(dst))

    # life 目录：创业项目/个人事项，与工作隔离
    life_dir = scene_dir("life")
    life_dir.mkdir(parents=True, exist_ok=True)
    life_timelines = life_dir / "timelines.yaml"
    if not life_timelines.exists():
        life_timelines.write_text("timelines: []\n", encoding="utf-8")


def load_config() -> Config:
    import yaml
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    if not CONFIG_FILE.exists():
        raw = _default_config()
        _write_raw(raw)
    else:
        with open(CONFIG_FILE) as f:
            raw = yaml.safe_load(f) or {}

    _apply_env_overrides(raw)
    config = Config.model_validate(raw)
    # 初始化 diff 基线：让第一次 save_config 能正确算出变更集。
    # 不在这里设的话，首次保存的 base 是 None → 全部内容都算变更 → 退化成整体覆盖
    # （功能上能写进去，但失去了并发保护）。
    #
    # 基线必须是「盘上实际读到的内容」，不能用 `_config_to_raw(config)`：
    # 后者会省略等于默认值的字段，也不含模型之外的自定义段。用它做基线时，
    # 盘上的空值（proxy: null、trusted_dirs: []）和自定义段（如 seedance）
    # 会表现为「基线里没有、现在也没有」，被误判成需要删除。
    global _last_saved_raw
    if _last_saved_raw is None:
        _last_saved_raw = raw

    need_save = False
    if not config.network.auth_token:
        import secrets
        # 128 位随机 token（32 字符十六进制），抗暴力破解
        config.network.auth_token = secrets.token_hex(16)
        need_save = True

    # default profile 隐式存在，users 为空时不再生成 admin 条目
    if need_save:
        save_config(config)

    # 同步 UserStore 单例（首次构建或 reload 后重建），注入 default profile tokens
    from ethan.core.users import UserStore, set_user_store
    store = UserStore(config.users)
    store.set_default_tokens(
        web_token=config.network.auth_token,
        api_keys=config.network.api_keys,
    )
    set_user_store(store)

    _init_system_files(config.defaults.agent_name)
    _init_experience_dir()
    _init_default_skills()
    _init_scene_dirs()

    # 旧 users/<admin>/ 架构 → 新 profile 架构（default = 顶层）。幂等，放最后。
    try:
        from ethan.core.paths import migrate_to_profiles
        migrated = migrate_to_profiles(config)
        if migrated:
            save_config(config)
            # 重建 UserStore（config.users 变了）
            from ethan.core.users import UserStore, set_user_store
            store = UserStore(config.users)
            store.set_default_tokens(
                web_token=config.network.auth_token,
                api_keys=config.network.api_keys,
            )
            set_user_store(store)
    except Exception as e:  # 迁移失败不应阻断启动
        import sys
        print(f"[multiuser] migration skipped: {e}", file=sys.stderr)

    return config


# 进程内串行化：同一进程里多个请求同时保存时排队。
# 用 RLock 而非 Lock：`load_config()` 在某些路径下会回调 `save_config()`
# （补写 auth_token），二者都在锁内 → 非可重入锁会自死锁。
_SAVE_LOCK = threading.RLock()


@contextlib.contextmanager
def _config_file_lock():
    """跨进程排他锁（fcntl.flock）。

    为什么需要：`ethan serve` 持有内存里的配置对象，UI 每次改设置都会把**整份**
    对象写回文件。如果同时还有别的进程（另一个 worktree 的服务、CLI 命令、
    用户手动编辑）也在改，后写的会把先写的整体覆盖——实测踩到 `tts.backend`
    刚设好就被回滚成默认值。

    flock 在 macOS/Linux 上可靠。Windows 没有 fcntl，降级为不加锁（仍然有
    进程内锁 + 原子写兜底，比原来好）。
    """
    lock_path = CONFIG_DIR / ".config.lock"
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows
        yield
        return

    # 用线程局部计数实现同线程重入：同一线程嵌套获取时不再重复 flock
    # （有些平台对同一进程重复 flock 会阻塞），也避免提前释放外层持有的锁。
    depth = getattr(_lock_state, "depth", 0)
    if depth > 0:
        _lock_state.depth = depth + 1
        try:
            yield
        finally:
            _lock_state.depth -= 1
        return

    fh = open(lock_path, "w")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        _lock_state.depth = 1
        try:
            yield
        finally:
            _lock_state.depth = 0
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


# 这些嵌套模型的字段需要「逐字段」判默认值，不能整体被 exclude_defaults 省略。
#
# pydantic 的坑：`model_dump(exclude_defaults=True)` 对**嵌套 BaseModel** 只看
# 「这个子模型对象是否等于它自己的默认构造」，而不是逐字段比较。于是
# `KernelSelectionConfig()`（全默认）会被整体省掉——即使我们刚把
# `kernel.default` 从 "" 改成 "dsh"，因为改动后的对象仍被判定为"与默认不同"…
# 实测反而相反：整个 kernel 段连同改动一起消失，导致「切换内核成功但没写盘」。
#
# 所以对这些段：明确把它们 dump 出来（不过滤默认值），让下游按字段判断。
# 点分路径。注意 kernel 在 defaults 下面，不是顶层。
_FORCE_INCLUDE_SECTIONS = ("defaults.kernel",)


def _config_to_raw(config: Config) -> dict:
    """Config 对象 → 可写入 YAML 的 dict。

    处理三件事：
      1. exclude_defaults 去掉等默认值的字段（减小文件体积）
      2. providers 的 type 必须显式持久化
      3. 少数嵌套段（kernel）强制逐字段输出——否则整段被误省略
    """
    data = config.model_dump(exclude_defaults=True, exclude_none=True)

    # 强制包含的段：逐字段与默认值比较，只留下真的改过的叶子。
    #
    # 不能用 `sub.model_dump(exclude_defaults=True)`：pydantic 对嵌套模型的
    # exclude_defaults 行为不可靠（实测 `kernel.default="dsh"` 也被省掉）。
    # 所以自己拿一个默认实例做基准，逐字段比。
    for section in _FORCE_INCLUDE_SECTIONS:
        # 按点分路径取，与 EDITABLE_FIELDS 的写法保持一致
        sub = config
        for part in section.split("."):
            sub = getattr(sub, part, None)
            if sub is None:
                break
        if sub is None:
            continue
        try:
            base = type(sub)()
        except Exception:
            base = None
        changed: dict = {}
        for field_name in type(sub).model_fields:
            val = getattr(sub, field_name, None)
            if base is not None and val == getattr(base, field_name, None):
                continue
            if val is None or val == "" or val == {} or val == []:
                continue
            changed[field_name] = val
        if changed:
            # 按点分路径写回（只支持两级，够用且不引入通用 setter）
            parts = section.split(".")
            if len(parts) == 1:
                data[parts[0]] = changed
            else:
                node = data.setdefault(parts[0], {})
                if isinstance(node, dict):
                    node[parts[1]] = changed

    # exclude_defaults 会去掉等于默认值的字段（比如 type="openai_compat"），
    # 但 providers 的 type 必须显式持久化，所以强制写回。
    if "providers" in data:
        for k, p in config.providers.items():
            if k in data["providers"]:
                data["providers"][k]["type"] = p.type
    return data


def save_config(config: Config) -> None:
    """保存配置。

    语义是「让文件反映传入的 config」，但**不会盲目覆盖别人的并发改动**：
    在锁内先重新读盘，算出「盘上比传入对象更新的字段」，把它们保留下来。

    为什么不能直接覆盖：`ethan serve` 持有内存单例，UI 每次改设置都把整份对象
    写回文件。若另一进程（另一个 worktree 的服务、CLI、或用户手改）在此期间
    改了别的字段，整体覆盖会把它抹掉——实测踩到 `tts.backend` 刚设好就被回滚。
    """
    global _config, _last_saved_raw

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data = _config_to_raw(config)
    # 基线必须是「上一次成功落盘的内容」，**不能是 `_config` 单例**。
    #
    # 为什么：绝大多数调用方的写法是
    #     cfg = get_config(); cfg.models = [...]; save_config(cfg)
    # 此时 `_config` 和 `cfg` 是同一个对象，基线已含本次改动 → 变更集恒为空
    # → 什么都写不进去。实测踩到：模型删不掉、加不上、切内核也不生效。
    #
    # 改用「上次落盘快照」：只有真正与上次不同的字段才算本次变更，
    # 既能正确写入，又能保住并发方的其它改动。
    base = _last_saved_raw
    with _SAVE_LOCK, _config_file_lock():
        try:
            # 注意：这里**不能**用 load_config()——它会补写 auth_token 并反向
            # 调用 save_config，形成无限递归。用无副作用的裸读。
            on_disk = _read_raw_file()
            delta = _diff_against_base(base, data)
            data = _apply_delta(on_disk, delta) if on_disk else data
        except Exception:
            # 读盘失败就用传入的（宁可覆盖也不要写不进去）
            logger.debug("save_config 合并读盘失败，直接写入", exc_info=True)
        _write_raw(data)
        # 记住本次落盘内容，作为下一次 save 的基线
        _last_saved_raw = data
        # 内存单例同步成刚写的内容，避免后续读到过期状态。
        # 同样用裸读 + 重新校验，不调 load_config 以免触发上面的递归。
        if _config is not None:
            try:
                _config = Config.model_validate(_read_raw_file())
            except Exception:
                pass





def update_config(mutator) -> Config:
    """**推荐的配置修改入口**：加锁 → 重新读盘 → 应用变更 → 写回 → 刷新单例。

    与 `save_config` 的区别：save_config 用的是调用方手里那份**可能过期**的对象，
    会把别人的并发改动覆盖掉。这里在锁内重新 `load_config()`，只把你的变更叠上去。

    用法：
        update_config(lambda c: setattr(c.tools.web_fetch, "backend", "deepseek"))

    mutator 返回 None 表示原地修改；返回 Config 则用返回值。
    """
    global _config
    with _SAVE_LOCK, _config_file_lock():
        # 用无副作用裸读 + 校验拿到盘上最新内容，**不调 load_config**：
        # 后者会补写 auth_token 并回调 save_config，在持锁状态下会引起递归写盘。
        raw = _read_raw_file()
        if raw:
            fresh = Config.model_validate(raw)
        else:
            fresh = _config or Config()

        result = mutator(fresh)
        cfg = result if isinstance(result, Config) else fresh
        _write_raw(_config_to_raw(cfg))
        _config = cfg
        return cfg


BACKUP_DIR = CONFIG_DIR / "backup"
BACKUP_KEEP = 30  # backup 目录最多保留的备份份数（超出删最旧的）


def _backup_config() -> None:
    """写 config 前按时间戳备份现有 config.yaml 到 CONFIG_DIR/backup/。

    - 文件名：config.yaml.YYYYMMDD-HHMMSS.bak（同秒内多次写入会覆盖同名备份，可接受）
    - 备份失败只打 warning，绝不阻断正常写入
    - 超过 BACKUP_KEEP 份时删最旧的
    """
    import shutil
    import time

    if not CONFIG_FILE.exists():
        return
    try:
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        dst = BACKUP_DIR / f"{CONFIG_FILE.name}.{ts}.bak"
        shutil.copy2(str(CONFIG_FILE), str(dst))
        # 清理超量的旧备份（按文件名时间戳排序，删最旧）
        backups = sorted(BACKUP_DIR.glob(f"{CONFIG_FILE.name}.*.bak"))
        for old in backups[:-BACKUP_KEEP]:
            old.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 备份失败不阻断写入
        import sys
        print(f"[config] backup failed (ignored): {e}", file=sys.stderr)



def _read_raw_file() -> dict:
    """只读磁盘上的 config.yaml，**不做任何 bootstrap**（不补 auth_token、不写盘）。

    这个函数存在的唯一理由：`save_config` 需要知道「盘上现在是什么」，但
    绝对不能调用 `load_config()`——后者在缺少 auth_token 时会反向调用
    `save_config` 补写，于是形成 `save_config → load_config → save_config`
    的无限递归（实测：全新配置下保存一次就卡死）。

    所以读盘这件事必须有一个无副作用的入口。
    """
    import yaml

    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE) as f:
            return yaml.safe_load(f) or {}
    except Exception:
        logger.debug("读取 config.yaml 失败", exc_info=True)
        return {}

def _write_raw(data: dict) -> None:
    """原子写：先写临时文件再 rename。

    为什么不能直接 `open(CONFIG_FILE, "w")`：那样在写入过程中配置文件是**半截**的，
    另一个进程（或用户在编辑器里）恰好读到就会拿到不完整 YAML。实测踩到过
    「配置莫名丢字段」，排查下来就是写入过程中被读到。

    rename 在同一文件系统内是原子的：读者要么看到旧版本、要么看到新版本，
    不会看到中间态。
    """
    import os
    import tempfile

    import yaml

    _backup_config()
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(CONFIG_DIR), prefix=".config.yaml.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            yaml.dump(data, f, allow_unicode=True, default_flow_style=False, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_FILE)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _apply_env_overrides(raw: dict) -> None:
    """环境变量作为 config.yaml 的兜底，不覆盖显式配置。

    设计原则：用户在 config.yaml 里显式写的 provider 字段优先；环境变量仅在
    config.yaml 没配该字段时填充。这样用户在 config.yaml 配了 api_key/base_url 后，
    即使 shell 里残留了 ANTHROPIC_BASE_URL 等环境变量（常见于同时用 Claude Code 的机器）
    也不会被篡改。
    """
    from dotenv import load_dotenv
    load_dotenv()

    providers = raw.setdefault("providers", {})

    mapping = {
        "anthropic":    ("ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "anthropic"),
        "openai_compat": ("OPENAI_API_KEY", None, "OPENAI_BASE_URL", "openai_compat"),
        "glm":           ("GLM_API_KEY", "ZHIPU_API_KEY", None, "anthropic"),
    }
    for key, (env_key1, env_key2, env_base, default_type) in mapping.items():
        has_env = (env_key1 and os.environ.get(env_key1)) or \
                 (env_key2 and os.environ.get(env_key2)) or \
                 (env_base and os.environ.get(env_base))

        if key not in providers and not has_env:
            continue

        p = providers.setdefault(key, {})
        if "type" not in p:
            p["type"] = default_type
        token = os.environ.get(env_key1, "") if env_key1 else ""
        fallback = os.environ.get(env_key2, "") if env_key2 else ""
        if (token or fallback) and not p.get("api_key"):
            p["api_key"] = token or fallback
        base = os.environ.get(env_base, "") if env_base else ""
        if base and not p.get("base_url"):
            p["base_url"] = base
    # glm 兼容层需关闭 cache_control（BigModel 不支持）
    if "glm" in providers and not providers["glm"].get("base_url"):
        providers["glm"]["base_url"] = "https://open.bigmodel.cn/api/anthropic"
        providers["glm"]["disable_prompt_cache"] = True

    # SearXNG web_search 后端（可选）：docker-compose 常用环境变量配置，免得手改 config.yaml。
    # 只在 config.yaml 未显式配置时填充；SEARXNG_BASE_URL 存在即视为想用 searxng，自动切 provider。
    tools = raw.setdefault("tools", {})
    ws = tools.setdefault("web_search", {})
    searxng_url = os.environ.get("SEARXNG_BASE_URL", "")
    if searxng_url and not ws.get("base_url"):
        ws["base_url"] = searxng_url
        if not ws.get("provider"):
            ws["provider"] = "searxng"

    # 代理：环境变量 ETHAN_PROXY 覆盖
    proxy_env = os.environ.get("ETHAN_PROXY", "")
    if proxy_env:
        raw.setdefault("network", {})["proxy"] = proxy_env

    # DIDA（滴答清单）插件开关：DIDA_ENABLED=true 时启用 dida_* 工具。
    # docker 场景通过环境变量控制，无需手动进容器执行 install。
    dida_env = os.environ.get("DIDA_ENABLED", "")
    if dida_env and dida_env.lower() in ("1", "true", "yes", "on"):
        dcfg = tools.setdefault("dida", {})
        dcfg["enabled"] = True

    # Web UI 登录 token：环境变量 ETHAN_AUTH_TOKEN 覆盖
    # （否则 load_config 会用 secrets.token_hex(6) 随机生成一个写进 config.yaml）
    auth_env = os.environ.get("ETHAN_AUTH_TOKEN", "")
    if auth_env:
        raw.setdefault("network", {})["auth_token"] = auth_env

    # ethan serve 监听地址：ETHAN_SERVER_HOST / ETHAN_SERVER_PORT 覆盖（与上面的
    # ETHAN_PROXY / ETHAN_AUTH_TOKEN 同语义，env 赢过 config.yaml）。
    # 不能做成"config 优先"：config.yaml 首次生成时就会写入默认的 0.0.0.0:8900，
    # 那样 docker/脚本设了环境变量也永远不生效。
    server_raw = raw.setdefault("server", {})
    host_env = os.environ.get("ETHAN_SERVER_HOST", "")
    if host_env:
        server_raw["host"] = host_env
    port_env = os.environ.get("ETHAN_SERVER_PORT", "")
    if port_env:
        try:
            server_raw["port"] = int(port_env)
        except ValueError:
            pass  # 非法端口忽略，交给 pydantic 默认值


# ── 单例 ────────────────────────────────────────────────────────

_config: Optional[Config] = None


def get_config() -> Config:
    global _config
    if _config is None:
        _config = load_config()
    return _config


def reload_config() -> Config:
    global _config
    _config = load_config()
    return _config
