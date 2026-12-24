"""全局 pytest 配置。

autouse fixture 禁用 BGE ONNX encoder，强制走 hash embedding：
- 测试不依赖语义质量，hash embedding 足够验证接线
- 避免 ONNX Runtime 在 Linux CI 上创建非 daemon 线程池导致 pytest 进程无法退出
  （known issue: InferenceSession 的 intra-op/inter-op 线程池阻止 Python 退出）
- 与各测试文件内 hash_embed / force_hash_embed fixture 同手法，此处做全局兜底

运行前提：测试进程必须与真实数据目录隔离（见下面的 ``_require_isolated_data_dir``）。
"""
import os
import warnings
from pathlib import Path

import pytest


def _check_data_dir_isolation() -> None:
    """检查测试进程是否与真实数据目录隔离；未隔离时警告，选择加入后直接终止。

    为什么需要：``ethan.core.config.CONFIG_DIR`` 在 **import 时**读取
    ``ETHAN_DATA_DIR``，没设就落到真实的 ``~/.ethan``。此后任何不带路径的
    ``MemoryStore()`` / ``VectorStore()`` / ``reindex_all()`` 都会打开真实库——
    曾经有一次全量测试把真实 memory.db 的两千多条 BGE 向量批量重写成了 hash 口径。
    事后的 ``monkeypatch`` 救不了：那时模块早已 import 完、路径早已绑定。

    所以隔离必须在 Python 进程**启动前**由环境变量完成，这里只负责确认它生效：

    - ``ETHAN_DATA_DIR`` 已设置，且不位于真实 home 下的 ``.ethan``；或
    - 这台机器上根本没有真实的 ``~/.ethan``（CI / 全新环境）——没什么可保护的。

    两种模式：

    - **默认（警告）**：未隔离时打印醒目警告，但照常运行。不改变现有的
      ``uv run pytest`` 工作流——把它变成硬性拒绝是仓库级策略，需要单独决定。
    - **``ETHAN_TEST_REQUIRE_ISOLATION=1``（强制）**：未隔离就 ``pytest.exit``。
      涉及记忆库的改动请用这个模式验证，宁可测试不跑，也不要悄悄读写用户数据。
      （pytest 把这类退出统一映射为进程退出码 4，下面传的 returncode 只是内部标记。）
    """
    real_data = Path.home() / ".ethan"
    if not real_data.exists():
        return  # 没有真实数据目录（CI），无需隔离
    data_dir = os.environ.get("ETHAN_DATA_DIR", "").strip()
    problem: str | None = None
    if not data_dir:
        problem = "ETHAN_DATA_DIR 未设置"
    else:
        resolved = Path(data_dir).expanduser().resolve()
        try:
            resolved.relative_to(real_data.resolve())
        except ValueError:
            return  # 在真实数据目录之外，OK
        problem = f"ETHAN_DATA_DIR={data_dir} 位于真实数据目录 {real_data} 之内"

    advice = (
        "测试进程未与真实数据目录隔离（" + problem + "）。\n"
        "ethan 在 import 时绑定 CONFIG_DIR，未隔离时测试可能读写真实的 "
        "memory.db / sessions.db / config.yaml。\n"
        "建议用隔离的环境启动：\n"
        "  ETHAN_DATA_DIR=$(mktemp -d) HOME=$(mktemp -d) uv run pytest ...\n"
        "设置 ETHAN_TEST_REQUIRE_ISOLATION=1 可把本警告升级为直接终止。"
    )
    if os.environ.get("ETHAN_TEST_REQUIRE_ISOLATION", "").strip() == "1":
        pytest.exit("拒绝运行：" + advice, returncode=97)
    # 不能用 print：pytest 在收集阶段捕获 stdout，顶层 print 会被吞掉、谁也看不见。
    # 走 warnings 机制，它会出现在 pytest 的 warnings summary 里。
    warnings.warn("ethan 测试未隔离数据目录：" + advice, RuntimeWarning, stacklevel=2)


_check_data_dir_isolation()


@pytest.fixture(autouse=True)
def _force_hash_embed():
    """禁用 sentence-transformers / ONNX，强制走 _hash_embed（离线、确定性）。"""
    import ethan.memory.embeddings as emb
    old_checked, old_encoder = emb._encoder_checked, emb._encoder
    emb._encoder = None
    emb._encoder_checked = True
    yield
    emb._encoder_checked, emb._encoder = old_checked, old_encoder


@pytest.fixture(autouse=True)
def _isolate_config_file(tmp_path_factory, monkeypatch):
    """把配置文件的读写指向临时目录，避免测试污染真实的 ~/.ethan/config.yaml。

    为什么需要：`save_config` 会真的写盘（并发安全改造后更明显——它还会在锁内
    重新读盘做 diff 合并）。测试里若有 `monkeypatch.setattr(cfg.providers, ...)`
    这类"改内存配置"的操作，一旦某条路径触发保存，就会把测试造出来的畸形配置
    **固化到真实文件**——实测表现为其他测试读到 `Provider 'anthropic' not found`。

    只隔离文件路径，不动配置内容：这样需要真实配置的测试（如 prompt 体积）
    仍读到用户自己的配置。
    """
    import ethan.core.config as cfg_mod

    tmp = tmp_path_factory.mktemp("config")
    cfg_file = tmp / "config.yaml"

    # 拷一份真实配置做基线（有就拷，没有就让测试自己初始化）
    real = cfg_mod.CONFIG_FILE
    if real.exists():
        try:
            cfg_file.write_text(real.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass

    monkeypatch.setattr(cfg_mod, "CONFIG_DIR", tmp)
    monkeypatch.setattr(cfg_mod, "CONFIG_FILE", cfg_file)
    # 清掉单例，强制重新加载临时文件
    monkeypatch.setattr(cfg_mod, "_config", None)
    yield


def pytest_sessionfinish(session, exitstatus):
    """关闭所有泄漏的 aiosqlite 连接，防止非 daemon worker 线程挂起进程。

    覆盖范围：
    - ethan.memory.session._session_stores（单例）
    - ethan.memory.api_keys._store（模块级单例）
    - ethan.interface.routers.annotations._store（模块级单例）
    - 测试里直接 SessionStore(db_path=...) 构造的非单例 store
    - 任何未来新增的 aiosqlite.connect 调用

    通过 gc 遍历所有 aiosqlite.Connection 实例，无差别 stop()。
    不用 await db.close()：连接绑定到创建时的 event loop，测试结束后
    该 loop 已关闭。stop() 是同步方法，投递 close+stop 哨兵到 worker
    线程队列，线程关闭底层 sqlite3 连接后正常退出。

    不用 atexit + os._exit：atexit LIFO 顺序会抢先于 coverage 等更早
    注册的 atexit handler，导致 coverage 数据丢失。
    """
    import gc
    try:
        import aiosqlite
    except Exception:
        return

    stopped = 0
    for obj in gc.get_objects():
        if not isinstance(obj, aiosqlite.Connection):
            continue
        # 跳过已经关闭的连接（_connection 为 None 表示底层 sqlite3 已关）
        if getattr(obj, "_connection", None) is None:
            continue
        try:
            obj.stop()
            stopped += 1
        except Exception:
            pass

    # 清空模块级单例缓存，避免后续（理论上不会有的）操作拿到已 stop 的连接
    for mod_path, attr in [
        ("ethan.memory.session", "_session_stores"),
        ("ethan.memory.api_keys", "_store"),
        ("ethan.interface.routers.annotations", "_store"),
    ]:
        try:
            mod = __import__(mod_path, fromlist=[attr])
            obj = getattr(mod, attr, None)
            if isinstance(obj, dict):
                obj.clear()
            elif obj is not None:
                # 单例对象：清掉对 _db 的引用，让 GC 回收
                setattr(mod, attr, None)
        except Exception:
            pass
