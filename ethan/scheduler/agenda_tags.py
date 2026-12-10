"""Ordered tag operations and persisted default notification preferences."""
from __future__ import annotations

import copy


def _mutate(transform) -> list[dict]:
    from ethan.scheduler.agenda import AgendaError, _now, get_agenda_store

    store = get_agenda_store()
    with store._lock:
        before = copy.deepcopy(store._data)
        changed = []
        try:
            for event in store._data['events']:
                tags = transform(event)
                if tags != event.get('tags', []):
                    event['tags'] = tags
                    event['updated_at'] = _now().isoformat()
                    changed.append(store._event_copy(event))
            if changed:
                store._write()
        except Exception as exc:
            store._data = before
            raise AgendaError(str(exc)) from exc
        return changed


def add_tags(event_ids: list[str], tags: list[str]) -> list[dict]:
    from ethan.scheduler.agenda import AgendaError, get_agenda_store
    from ethan.scheduler.agenda_notifications import normalize_tags

    # 分类已有日程不受批量新建的 100 条上限影响，支持全选当前筛选。
    if (not isinstance(event_ids, list) or not event_ids
            or any(not isinstance(i, str) or not i for i in event_ids)):
        raise AgendaError('event_ids 必须是非空日程 ID 数组')
    try:
        tags = normalize_tags(tags)
    except ValueError as exc:
        raise AgendaError(str(exc)) from exc
    store = get_agenda_store()
    with store._lock:
        ids = set(event_ids)
        missing = ids - {e['id'] for e in store.list_events()}
        if missing:
            raise AgendaError('日程不存在：' + ', '.join(sorted(missing)))
        _mutate(lambda e: list(dict.fromkeys(e.get('tags', []) + tags))
                if e['id'] in ids else e.get('tags', []))
        return [store.get(i) for i in dict.fromkeys(event_ids)]


def rename_tag(old_tag: str, new_tag: str) -> list[dict]:
    from ethan.scheduler.agenda import AgendaError
    from ethan.scheduler.agenda_notifications import normalize_tags

    try:
        old_tag, new_tag = normalize_tags([old_tag])[0], normalize_tags([new_tag])[0]
    except ValueError as exc:
        raise AgendaError(str(exc)) from exc
    return _mutate(lambda e: list(dict.fromkeys(new_tag if t == old_tag else t
                                               for t in e.get('tags', []))))


def delete_tag(tag: str) -> list[dict]:
    from ethan.scheduler.agenda import AgendaError
    from ethan.scheduler.agenda_notifications import normalize_tags

    try:
        tag = normalize_tags([tag])[0]
    except ValueError as exc:
        raise AgendaError(str(exc)) from exc
    return _mutate(lambda e: [t for t in e.get('tags', []) if t != tag])


def list_tags() -> list[str]:
    from ethan.scheduler.agenda import get_agenda_store

    return list(dict.fromkeys(t for e in get_agenda_store().list_events() for t in e.get('tags', [])))


def get_default_notification_channels() -> list[str]:
    from ethan.scheduler.agenda import get_agenda_store

    store = get_agenda_store()
    with store._lock:
        return list(store._data.get('default_notification_channels', ['desktop']))


def set_default_notification_channels(channels: list[str]) -> list[str]:
    from ethan.scheduler.agenda import AgendaError, get_agenda_store
    from ethan.scheduler.agenda_notifications import normalize_channels

    try:
        channels = normalize_channels(channels)
    except ValueError as exc:
        raise AgendaError(str(exc)) from exc
    store = get_agenda_store()
    with store._lock:
        before = copy.deepcopy(store._data)
        try:
            store._data['default_notification_channels'] = channels
            store._write()
        except Exception as exc:
            store._data = before
            raise AgendaError(str(exc)) from exc
    return list(channels)
