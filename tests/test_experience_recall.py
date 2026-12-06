"""经验沉淀目录按需检索（ethan.core.experience）的行为验证。"""
from __future__ import annotations

import pytest

from ethan.core import experience
from ethan.core.paths import experience_dir

SAMPLE = """\
# 工具经验沉淀

## lark-cli docs +create 传 XML 的正确姿势（2026-09-16 踩坑）

正文 A：必须用 heredoc 传 XML。

## gws 凭证自愈机制（2026-08-28）

正文 B：三层自愈链。

## 汽水音乐控制 —— nowplaying-cli 闭环

正文 C。
"""


@pytest.fixture
def exp_dir(tmp_path, monkeypatch):
    d = tmp_path / "experience"
    d.mkdir()
    (d / "tool-gotchas.md").write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setattr(experience, "experience_dir", lambda: d)
    experience.clear_cache()
    yield d
    experience.clear_cache()


def test_hit_by_tool_name(exp_dir):
    out = experience.recall_experience("帮我用 lark-cli 建一个文档")
    assert "lark-cli" in out
    assert "正文 A" in out
    assert "正文 B" not in out


def test_miss_on_plain_chat(exp_dir):
    assert experience.recall_experience("今天天气怎么样") == ""
    assert experience.recall_experience("帮我写一首诗") == ""


def test_empty_query(exp_dir):
    assert experience.recall_experience("") == ""
    assert experience.recall_experience("   ") == ""


def test_bounded_output(exp_dir, monkeypatch):
    # 多条命中时不超过 max_entries 与 _MAX_CHARS
    big = exp_dir / "more.md"
    big.write_text(
        "".join(f"## lark-cli 坑{i}\n\n{'x' * 900}\n\n" for i in range(5)),
        encoding="utf-8",
    )
    experience.clear_cache()
    out = experience.recall_experience("lark-cli 又出问题了")
    assert out.count("## lark-cli") <= experience._MAX_ENTRIES
    assert len(out) <= experience._MAX_CHARS + 100  # 单条允许略超，总量受控


def test_mtime_cache_invalidates(exp_dir):
    assert experience.recall_experience("lark-cli") != ""
    (exp_dir / "new.md").write_text("## web_search 结果压缩\n\n正文 D\n", encoding="utf-8")
    experience.clear_cache()
    out = experience.recall_experience("帮我 web_search 一下")
    assert "正文 D" in out


def test_cache_invalidates_on_file_deletion(exp_dir):
    """删掉非最新文件时 max(mtime) 不变，缓存也必须失效，否则已删经验仍被召回。"""
    experience.clear_cache()
    (exp_dir / "old.md").write_text("## lark-cli 旧坑\n\n旧内容\n", encoding="utf-8")
    import time
    time.sleep(0.01)
    (exp_dir / "newer.md").write_text("## gws 凭证\n\n新内容\n", encoding="utf-8")
    experience.clear_cache()

    assert "旧内容" in experience.recall_experience("lark-cli 又出问题")
    # 删除较早的文件（max mtime 不变）
    (exp_dir / "old.md").unlink()
    # 不调用 clear_cache，依赖自动失效
    assert "旧内容" not in experience.recall_experience("lark-cli 又出问题")


def _make_agent(monkeypatch, d):
    from ethan.core.agent_factory import create_agent

    monkeypatch.setattr("ethan.core.experience.experience_dir", lambda: d)
    experience.clear_cache()
    return create_agent(channel="repl")


def test_system_prompt_injects_on_hit(monkeypatch, tmp_path):
    d = tmp_path / "experience"
    d.mkdir()
    (d / "t.md").write_text("## lark-cli wiki nodes 返回字段是 items\n\n用 items 不用 nodes。\n", encoding="utf-8")
    agent = _make_agent(monkeypatch, d)
    prompt = agent._build_system([type("M", (), {"role": "user", "content": "用 lark-cli 查一下 wiki 节点"})()])
    assert "<experience_recall>" in prompt
    assert "items" in prompt


def test_system_prompt_no_inject_on_miss(monkeypatch, tmp_path):
    d = tmp_path / "experience"
    d.mkdir()
    (d / "t.md").write_text("## gws 凭证自愈机制\n\n正文。\n", encoding="utf-8")
    agent = _make_agent(monkeypatch, d)
    prompt = agent._build_system([type("M", (), {"role": "user", "content": "今天吃什么好"})()])
    assert "<experience_recall>" not in prompt
