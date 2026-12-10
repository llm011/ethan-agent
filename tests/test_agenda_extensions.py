"""Agenda batch atomicity, ordered tags and isolated notification delivery."""
# ruff: noqa: F811 -- imported pytest fixture is injected into test parameters.
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_agenda import _when_future, isolated  # noqa: F401

import ethan.scheduler.agenda as agenda
import ethan.scheduler.agenda_notifications as notifications


def payload(**kwargs):
    return {'title': '项目会议', 'when': _when_future(), **kwargs}


def test_ordered_tags_legacy_and_defensive_copy(isolated):
    event = agenda.create_event(**payload(tags=[' 项目 ', '工作', '项目']))
    assert event['tags'] == ['项目', '工作']
    assert event['notification_channels'] == ['desktop']
    event['tags'].append('外部篡改')
    store = agenda.get_agenda_store()
    assert store.get(event['id'])['tags'] == ['项目', '工作']
    raw = store.get(event['id'])
    raw.pop('tags')
    raw.pop('notification_channels')
    agenda.DB_PATH.write_text(json.dumps({'events': [raw]}))
    fresh = agenda.AgendaStore(agenda.DB_PATH)
    fresh.load()
    assert fresh.get(event['id'])['tags'] == []
    assert fresh.get(event['id'])['notification_channels'] == ['desktop']


@pytest.mark.parametrize('bad', [[], [payload()] * 101, [payload(), payload(title='')],
                                      [payload(), payload(tags=[''])],
                                      [payload(), payload(notification_channels=[])]])
def test_batch_validates_everything_before_writing(isolated, monkeypatch, bad):
    register = []
    monkeypatch.setattr(agenda, '_register_job', lambda ev: register.append(ev))
    with pytest.raises(agenda.AgendaError):
        agenda.create_events(bad)
    assert agenda.get_agenda_store().list_events() == []
    assert register == []


def test_batch_schedule_failure_rolls_back_existing_data(isolated, monkeypatch):
    existing = agenda.create_event(**payload(title='已有'))
    before = agenda.DB_PATH.read_bytes()
    original = agenda._register_job
    attempted = []

    def fail_second(ev):
        attempted.append(ev['id'])
        original(ev)  # failure may happen after add_job has already succeeded
        if len(attempted) == 2:
            raise RuntimeError('scheduler failure')

    monkeypatch.setattr(agenda, '_register_job', fail_second)
    with pytest.raises(agenda.AgendaError, match='回滚'):
        agenda.create_events([payload(), payload(), payload()])
    assert agenda.get_agenda_store().list_events() == [existing]
    assert agenda.DB_PATH.read_bytes() == before
    jobs = agenda.get_scheduler()._scheduler.get_jobs()
    assert [job.id for job in jobs] == [existing['id']]


def test_batch_write_failure_removes_jobs(isolated, monkeypatch):
    store = agenda.get_agenda_store()
    monkeypatch.setattr(store, '_write', lambda: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(agenda.AgendaError):
        agenda.create_events([payload(), payload()])
    assert store.list_events() == []
    assert agenda.get_scheduler()._scheduler.get_jobs() == []


def test_batch_success_and_tag_operations_keep_status_completion(isolated):
    events = agenda.create_events([payload(tags=['项目', '工作']), payload(tags=['工作'])])
    agenda.update_event(events[0]['id'], completion='partial')
    agenda.get_agenda_store().set_status(events[0]['id'], 'fired')
    ids = [e['id'] for e in events]
    updated = agenda.add_tags(ids, ['工作', '评审'])
    assert updated[0]['tags'] == ['项目', '工作', '评审']
    assert updated[0]['completion'] == 'partial' and updated[0]['status'] == 'fired'
    agenda.rename_tag('项目', '工作')
    assert agenda.get_agenda_store().get(ids[0])['tags'] == ['工作', '评审']
    agenda.delete_tag('工作')
    assert agenda.list_tags() == ['评审']
    agenda.delete_tag('评审')
    assert agenda.list_tags() == []
    before = agenda.get_agenda_store().list_events()
    with pytest.raises(agenda.AgendaError):
        agenda.add_tags([ids[0], 'missing'], ['不应写入'])
    assert agenda.get_agenda_store().list_events() == before


def test_add_tags_more_than_100_existing_events(isolated):
    store = agenda.get_agenda_store()
    # Seed existing reminders without scheduling jobs; classification only writes metadata.
    for index in range(101):
        store.upsert({'id': f'agenda:existing{index}', 'tags': ['项目'],
                      'status': 'pending', 'completion': 'not_started'})
    ids = [event['id'] for event in store.list_events()]
    updated = agenda.add_tags(ids, ['工作'])
    assert len(updated) == 101
    assert all(event['tags'] == ['项目', '工作'] for event in updated)
    before = store.list_events()
    with pytest.raises(agenda.AgendaError):
        agenda.add_tags(ids + ['missing'], ['不应写入'])
    assert store.list_events() == before


def test_patch_tags_channels_do_not_rearm(isolated):
    event = agenda.create_event(**payload())
    agenda.get_agenda_store().set_status(event['id'], 'fired')
    updated = agenda.update_event(event['id'], tags=['a', 'b'], notification_channels=['desktop'])
    assert updated['status'] == 'fired'
    assert updated['tags'] == ['a', 'b']
    assert agenda.update_event(event['id'], tags=[])['tags'] == []


def fake_lark(monkeypatch, **kwargs):
    cfg = SimpleNamespace(app_id='app', app_secret='secret', owner_open_id='owner', main_chat_id='chat', **kwargs)
    import ethan.core.config as config
    monkeypatch.setattr(config, 'get_config', lambda: SimpleNamespace(lark=cfg))
    monkeypatch.setattr(notifications.importlib.util, 'find_spec', lambda _: object())
    return cfg


def test_lark_unavailable_rejected_and_defaults_persist(isolated, monkeypatch):
    cfg = fake_lark(monkeypatch)
    cfg.owner_open_id = ''
    assert not agenda.get_notification_channels()['lark']['available']
    with pytest.raises(agenda.AgendaError, match='飞书通知不可用'):
        agenda.create_event(**payload(notification_channels=['lark']))
    event = agenda.create_event(**payload())
    with pytest.raises(agenda.AgendaError):
        agenda.update_event(event['id'], notification_channels=['lark'])
    cfg.owner_open_id = 'owner'
    agenda.set_default_notification_channels(['lark', 'desktop', 'lark'])
    fresh = agenda.AgendaStore(agenda.DB_PATH)
    fresh.load()
    monkeypatch.setattr(agenda, '_store', fresh)
    assert agenda.get_default_notification_channels() == ['lark', 'desktop']
    # Missing event channels remains legacy desktop, not global preferences.
    assert agenda.create_event(**payload())['notification_channels'] == ['desktop']


def test_edit_preserves_existing_lark_when_configuration_is_unavailable(isolated, monkeypatch):
    cfg = fake_lark(monkeypatch)
    event = agenda.create_event(**payload(notification_channels=['lark']))
    cfg.owner_open_id = ''
    updated = agenda.update_event(event['id'], note='更新描述', tags=['项目'],
                                  notification_channels=['lark', 'desktop'])
    assert updated['note'] == '更新描述'
    assert updated['notification_channels'] == ['lark', 'desktop']
    agenda.update_event(event['id'], notification_channels=['desktop'])
    with pytest.raises(agenda.AgendaError, match='飞书通知不可用'):
        agenda.update_event(event['id'], notification_channels=['desktop', 'lark'])


@pytest.mark.parametrize('channels,desktop_fails', [(['lark'], False),
                                                    (['desktop', 'lark'], True),
                                                    (['desktop'], False)])
def test_deterministic_notification_channels(monkeypatch, channels, desktop_fails):
    fake_lark(monkeypatch)
    import ethan.desktop.hub as hub_mod
    import ethan.interface.channels.lark.send as lark_send
    notify = AsyncMock(return_value=1)
    if desktop_fails:
        async def fail_notification(kind, data):
            if kind == 'notification':
                raise RuntimeError('desktop offline')
            return 0
        notify.side_effect = fail_notification
    monkeypatch.setattr(hub_mod, 'get_desktop_hub', lambda: SimpleNamespace(notify=notify))
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(lark_send, 'send_lark_notification', send)
    ev = {'id': 'agenda:test', 'title': '会议', 'note': '带材料', 'tags': ['项目', '工作'],
          'notification_channels': channels}
    asyncio.run(notifications.send_notification(ev))
    assert send.await_count == int('lark' in channels)
    if 'lark' in channels:
        assert send.call_args.args == ('chat', '会议\n带材料\n标签：项目 / 工作')
    kinds = [call.args[0] for call in notify.call_args_list]
    assert ('notification' in kinds) == ('desktop' in channels)
    assert 'agenda_changed' in kinds
    assert ('countdown' in kinds) == ('desktop' in channels and not desktop_fails)


def test_failed_lark_does_not_break_desktop(monkeypatch):
    fake_lark(monkeypatch)
    import ethan.desktop.hub as hub_mod
    import ethan.interface.channels.lark.send as lark_send
    hub = SimpleNamespace(notify=AsyncMock(return_value=1))
    monkeypatch.setattr(hub_mod, 'get_desktop_hub', lambda: hub)
    monkeypatch.setattr(lark_send, 'send_lark_notification', AsyncMock(return_value=False))
    asyncio.run(notifications.send_notification({'id': 'test', 'title': '提醒',
                                                 'notification_channels': ['desktop', 'lark']}))
    assert hub.notify.await_count == 3


def test_reconcile_completed_missed_does_not_notify(isolated, monkeypatch):
    event = agenda.create_event(**payload())
    store = agenda.get_agenda_store()
    store.upsert({**event, 'when': '2020-01-01 09:00', 'completion': 'done'})
    called = []
    monkeypatch.setattr(agenda, '_dispatch_notification', called.append)
    agenda.reconcile()
    got = store.get(event['id'])
    assert got['status'] == 'missed' and got['completion'] == 'done'
    assert not called
