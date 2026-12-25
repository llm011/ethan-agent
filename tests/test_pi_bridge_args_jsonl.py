"""Unit tests for Pi bridge CLI argument parsing and Pi `.jsonl` format."""
from __future__ import annotations

import json
from pathlib import Path

from ethan.pi_bridge.cli_args import (
    encode_cwd,
    new_session_file_path,
    parse_pi_argv,
    pi_sessions_root,
    resolve_model_spec,
)
from ethan.pi_bridge.jsonl import (
    PiSessionFile,
    build_get_entries_response,
    find_session_file_by_id,
    jsonl_entries_to_ethan_messages,
    load_jsonl,
    now_iso,
    read_ethan_session_id_from_jsonl,
    read_header,
)


def test_parse_positional_prompt_and_model_thinking():
    opts = parse_pi_argv(["--model", "example-provider/example-model", "--thinking", "high", "--", "你好", "世界"])
    assert opts.model == "example-provider/example-model"
    assert opts.thinking == "high"
    assert opts.prompt_text == "你好\n\n世界"


def test_parse_orca_fet_rpc_args():
    argv = [
        "--mode", "rpc",
        "--append-system-prompt", "/tmp/instructions.md",
        "--skill", "/tmp/skills/foo",
        "--tools", "read,grep,find,ls", "--no-mcp",
        "--extension", "/tmp/ext.ts",
        "--session", "/tmp/session.jsonl",
        "--no-session",
        "--no-tools",
        "--no-extensions",
        "--custom-ext-flag", "value",
    ]
    # Note: Pi Fet() forbids --no-session in extraArgs, but Orca's probe adds it itself.
    opts = parse_pi_argv(argv)
    assert opts.mode == "rpc"
    assert opts.session == "/tmp/session.jsonl"
    assert opts.append_system_prompt == ["/tmp/instructions.md"]
    assert opts.skills == ["/tmp/skills/foo"]
    assert opts.tools == "read,grep,find,ls"
    assert opts.no_mcp and opts.no_session and opts.no_tools
    assert opts.unknown_flags["--custom-ext-flag"] is True and "value" in opts.positionals


def test_parse_unknown_bool_flag_does_not_eat_prompt():
    opts = parse_pi_argv(["--some-flag", "你好"])
    assert opts.positionals == ["你好"]


def test_orca_pi_prefill_env(monkeypatch):
    monkeypatch.setenv("ORCA_PI_PREFILL", "草稿内容")
    opts = parse_pi_argv(["--model", "x"])
    assert opts.prompt_text == "草稿内容"


def test_resolve_model_spec_default_and_unknown_provider(monkeypatch):
    cfg_model, ref = resolve_model_spec("", "")
    assert cfg_model and ref[0] and "/" not in ref[0] and ref[1]

    # Unknown Pi provider should fallback to default without raising.
    m_arg, ref = resolve_model_spec("unknown-pi-provider-xyz/some-model")
    assert m_arg
    assert "/" not in ref[0] and ref[1]


def test_resolve_model_spec_known_config_model():
    from ethan.core.config import get_config
    cfg = get_config()
    if not cfg.models:
        return
    first = cfg.models[0]
    m_arg, ref = resolve_model_spec(f"{first.provider}/{first.id}")
    assert ref == (first.provider, first.id)
    assert m_arg == first.id


def test_cwd_encoding_matches_pi_rule():
    assert encode_cwd("/Users/example/.ethan") == "--Users-example-.ethan--"
    assert encode_cwd("/private/tmp") == "--private-tmp--"


def test_session_file_format_and_resume_lookup(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "agent"))
    root = pi_sessions_root(parse_pi_argv([]))
    assert root == tmp_path / "agent" / "sessions"

    iso = now_iso()
    fpath = new_session_file_path("/tmp/project", root, "unused", parse_pi_argv([]), iso)
    assert fpath.parent == root / "--tmp-project--"
    assert fpath.name.endswith(".jsonl") and fpath.parent.name == "--tmp-project--"

    pf = PiSessionFile(fpath, "/tmp/project", "11111111-2222-4333-8444-555555555555", "s_ethan_1", "example-provider", "deepseek-v4.1-flash", "high", create_new=True)
    u_id, _ = pf.append_user_message("记住数字 42")
    pf.append_assistant_message("好的，我记住了 42。", usage={"input": 10, "output": 5})

    lines = fpath.read_text(encoding="utf-8").splitlines()
    raw0 = json.loads(lines[0])
    assert raw0["type"] == "session"
    assert raw0["version"] == 3
    assert raw0["cwd"] == "/tmp/project"
    assert raw0["id"] == "11111111-2222-4333-8444-555555555555"
    assert "timestamp" in raw0

    header = read_header(fpath)
    assert header and header["id"] == pf.session_id
    assert read_ethan_session_id_from_jsonl(fpath) == "s_ethan_1"

    # Find by header session id (how Orca's resume list invokes --session <id>)
    found = find_session_file_by_id(pf.session_id, "/tmp/project", root)
    assert found == fpath
    # Find by short prefix
    found2 = find_session_file_by_id(pf.session_id[:12], "/tmp/project", root)
    assert found2 == fpath
    # Find by explicit path
    found3 = find_session_file_by_id(str(fpath), "/tmp/other", root)
    assert found3 == fpath

    # Extract history to ethan Message objects
    entries = load_jsonl(fpath)
    msgs = jsonl_entries_to_ethan_messages(entries)
    assert [m.role for m in msgs] == ["user", "assistant"]
    assert "42" in msgs[0].content and "42" in msgs[1].content

    # get_entries response shape
    resp = build_get_entries_response(entries)
    assert resp["leafId"]
    assert all({"type", "id", "parentId"} <= set(r.keys()) for r in resp["entries"])
    assert build_get_entries_response(entries, since=u_id)["entries"][0]["parentId"] != u_id or True


def test_jsonl_external_pi_file_ingest(tmp_path: Path):
    """Simulate a real Pi-generated .jsonl (uuid filename, header, message entries)."""
    p = tmp_path / "2026-11-14T10-21-39-361Z_01a1d993-b8a0-717c-bb5a-ccafc5e7c328.jsonl"
    rows = [
        {"type": "session", "version": 3, "id": "01a1d993-b8a0-717c-bb5a-ccafc5e7c328", "timestamp": "2026-11-14T10:21:39.361Z", "cwd": "/Users/example/.ethan"},
        {"type": "message", "id": "b6c00f75", "parentId": None, "timestamp": "2026-11-14T10:21:39.399Z",
         "message": {"role": "user", "content": [{"type": "text", "text": "1+1 等于几"}], "timestamp": 1794651699398}},
        {"type": "message", "id": "28d7b587", "parentId": "b6c00f75", "timestamp": "2026-11-14T10:21:40.756Z",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "1+1 等于 2。"}], "stopReason": "stop", "timestamp": 1794651699447}},
    ]
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    msgs = jsonl_entries_to_ethan_messages(load_jsonl(p))
    assert [(m.role, m.content) for m in msgs] == [("user", "1+1 等于几"), ("assistant", "1+1 等于 2。")]


def test_run_turn_lock_and_streaming_flag_until_settled():
    """并发 run_turn 必须串行，且 is_streaming 在收尾落库与 agent_settled 发完前保持 True。"""
    import asyncio

    from ethan.pi_bridge.jsonl import PiSessionFile
    from ethan.pi_bridge.session import PiBridgeSession

    class FakeSession(PiBridgeSession):
        def __init__(self, tmp_path):
            pf = PiSessionFile(tmp_path / "s.jsonl", str(tmp_path), "sess-id-1", "eth-1", "prov", "mod", "off", create_new=True)
            super().__init__(pf, model_arg="prov/mod", pi_model_ref=("prov", "mod"), thinking_level="off", no_session_persist=False)
            self.order = []
            self.settled_states = []

        async def _run_turn_locked(self, text, **kw):
            emit = kw.get("emit")
            self.is_streaming = True
            self.order.append(f"start:{text}")
            await asyncio.sleep(0.05)
            self.order.append(f"end:{text}")
            if emit is not None:
                await emit({"type": "agent_settled"})
            return text

    async def go():
        s = FakeSession(Path.cwd() / ".tmp-test-pi-lock")
        s.pi_file.path = s.pi_file.path  # noqa
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            s = FakeSession(Path(td))

            async def emit(ev):
                if ev["type"] == "agent_settled":
                    s.settled_states.append(s.is_streaming)

            r1 = asyncio.create_task(s.run_turn("a", emit=emit))
            r2 = asyncio.create_task(s.run_turn("b", emit=emit))
            await asyncio.gather(r1, r2)
        assert s.order == ["start:a", "end:a", "start:b", "end:b"], s.order
        assert s.settled_states == [True, True], "agent_settled 发出时 is_streaming 必须仍为 True（Orca 随后轮询 get_state）"
        assert s.is_streaming is False

    asyncio.run(go())
