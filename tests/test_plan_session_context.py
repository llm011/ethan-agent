"""Plan 无显式 ID 时沿用渠道绑定的当前会话，不串 default。"""
import asyncio

from ethan.core.context import ETHAN_SESSION_ID
from ethan.tools.builtin import plan


def test_plan_uses_request_session(tmp_path, monkeypatch):
    monkeypatch.setattr(plan, "_PLANS_DIR", tmp_path)
    token = ETHAN_SESSION_ID.set("lark-session")
    try:
        asyncio.run(plan.PlanWriteTool().run(["first", "second"]))
        asyncio.run(plan.PlanUpdateTool().run(1, "done"))
        assert plan._load_plan(tmp_path / "lark-session.json")["steps"][0]["status"] == "done"
        assert not (tmp_path / "default.json").exists()
        assert plan._session_plan_path("explicit") == tmp_path / "explicit.json"
    finally:
        ETHAN_SESSION_ID.reset(token)


def test_plan_without_request_retains_default(tmp_path, monkeypatch):
    monkeypatch.setattr(plan, "_PLANS_DIR", tmp_path)
    token = ETHAN_SESSION_ID.set("")
    try:
        assert plan._session_plan_path("") == tmp_path / "default.json"
    finally:
        ETHAN_SESSION_ID.reset(token)
