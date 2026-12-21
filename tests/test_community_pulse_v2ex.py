"""community-pulse 的 V2EX 数据源单元测试（全部离线 mock）。"""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "ethan/defaults/skills/community-pulse/scripts/pulse.py"
)
SPEC = importlib.util.spec_from_file_location("community_pulse_pulse", SCRIPT)
pulse = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pulse)


def _topic(tid, title, content="", created=1_800_000_000, replies=0, node="python",
           deleted="0", author="alice"):
    return {
        "id": tid,
        "title": title,
        "content": content,
        "created": created,
        "replies": replies,
        "deleted": deleted,
        "node": {"name": node},
        "member": {"username": author},
    }


def _patch(monkeypatch, payload):
    def fake_get_json(url, timeout=20):
        assert "v2ex.com/api/" in url
        if callable(payload):
            return payload(url)
        return payload

    monkeypatch.setattr(pulse, "_get_json", fake_get_json)


NOW = datetime(2026, 12, 21, tzinfo=timezone.utc)


def test_v2ex_lists_hot_and_latest_deduped_and_filtered(monkeypatch):
    now_ts = int(NOW.timestamp())
    hot = [_topic(1, "AI agents 讨论", created=now_ts - 3600, replies=10)]
    latest = [
        _topic(1, "AI agents 讨论", created=now_ts - 3600, replies=10),
        _topic(2, "AI coding", content="另一个话题", created=now_ts - 7200, replies=2),
        _topic(3, "无关主题", content="没有关键词", created=now_ts - 3600, replies=9),
    ]
    _patch(monkeypatch, lambda url: hot if "hot.json" in url else latest)

    items = pulse.fetch_v2ex("ai agents", 30, 10, NOW)

    assert [it["topic_id"] for it in items] == [1]
    item = items[0]
    assert item["source"] == "V2EX"
    assert item["url"] == "https://www.v2ex.com/t/1"
    assert item["metrics"] == {"replies": 10}
    assert item["node"] == "python"
    assert item["author"] == "alice"
    assert item["engagement"] == 10


def test_v2ex_multi_token_requires_all_tokens(monkeypatch):
    now_ts = int(NOW.timestamp())
    topics = [
        _topic(1, "AI for Rust", created=now_ts, replies=1),
        _topic(2, "Rust only", created=now_ts, replies=1),
        _topic(3, "AI only", created=now_ts, replies=1),
    ]
    _patch(monkeypatch, topics)

    items = pulse.fetch_v2ex("ai rust", 30, 10, NOW)

    assert [it["topic_id"] for it in items] == [1]


def test_v2ex_days_filter_and_deleted_skip(monkeypatch):
    now_ts = int(NOW.timestamp())
    topics = [
        _topic(1, "recent", created=now_ts - 3600),
        _topic(2, "old", created=now_ts - 40 * 86400),
        _topic(3, "deleted", created=now_ts, deleted="1"),
    ]
    _patch(monkeypatch, topics)

    items = pulse.fetch_v2ex("", 30, 10, NOW)

    assert [it["topic_id"] for it in items] == [1]


def test_v2ex_node_mode_uses_show_endpoint(monkeypatch):
    now_ts = int(NOW.timestamp())
    urls = []

    def payload(url):
        urls.append(url)
        return [_topic(9, "node topic", created=now_ts, node="claude")]

    _patch(monkeypatch, payload)

    items = pulse.fetch_v2ex("node", 30, 10, NOW, sub="claude")

    assert len(items) == 1
    assert any("node_name=claude" in u for u in urls)
    assert items[0]["node"] == "claude"


def test_v2ex_failure_raises_source_error(monkeypatch):
    def boom(url, timeout=20):
        raise OSError("network down")

    monkeypatch.setattr(pulse, "_get_json", boom)

    with pytest.raises(pulse.SourceError):
        pulse.fetch_v2ex("ai", 30, 10, NOW)


def test_collect_degrades_v2ex_failure_without_failing_others(monkeypatch):
    monkeypatch.setattr(pulse, "FETCHERS", {
        "v2ex": lambda *a, **k: (_ for _ in ()).throw(pulse.SourceError("V2EX down")),
    })
    items, status = pulse.collect("ai", 30, 10, ["v2ex"])
    assert items == []
    assert status["v2ex"] == ("skip", "V2EX down")
