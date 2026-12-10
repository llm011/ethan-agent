"""Deterministic Agenda notification channel validation and delivery (no agent)."""
from __future__ import annotations

import importlib.util
import logging

logger = logging.getLogger('ethan.agenda')


def get_notification_channels() -> dict:
    from ethan.core.config import get_config

    cfg = get_config().lark
    reason = ''
    if not cfg.app_id or not cfg.app_secret:
        reason = '飞书应用凭证未配置'
    elif not cfg.owner_open_id or not cfg.main_chat_id:
        reason = '飞书尚未认主或未配置主人通知会话'
    elif importlib.util.find_spec('lark_oapi') is None:
        reason = '飞书 SDK 未安装'
    # Desktop being offline is not an invalid configuration: it may reconnect
    # before the event fires. Availability here means configured, not delivery.
    return {
        'desktop': {'available': True, 'reason': '需打开 Desktop 接收通知'},
        'lark': {'available': not reason, 'reason': reason},
    }


def normalize_tags(tags: list[str] | None) -> list[str]:
    if tags is None:
        return []
    if not isinstance(tags, list) or any(not isinstance(t, str) or not t.strip() for t in tags):
        raise ValueError('tags 必须是非空字符串数组；无标签使用 []')
    return list(dict.fromkeys(t.strip() for t in tags))


def normalize_channels(channels: list[str] | None, *, check_available: bool = True) -> list[str]:
    if channels is None:
        channels = ['desktop']
    if (not isinstance(channels, list) or not channels
            or any(not isinstance(c, str) or c not in ('desktop', 'lark') for c in channels)):
        raise ValueError("notification_channels 必须是非空数组，仅支持 desktop/lark")
    result = list(dict.fromkeys(channels))
    if check_available and 'lark' in result:
        status = get_notification_channels()['lark']
        if not status['available']:
            raise ValueError(f"飞书通知不可用：{status['reason']}")
    return result


def notification_body(event: dict) -> str:
    parts = [event['title']]
    if event.get('note'):
        parts.append(event['note'])
    if event.get('tags'):
        parts.append('标签：' + ' / '.join(event['tags']))
    return '\n'.join(parts)


async def send_notification(event: dict) -> None:
    from ethan.desktop.hub import get_desktop_hub

    channels = event.get('notification_channels', ['desktop'])
    body = notification_body(event)
    # Each channel is isolated: an offline/failing desktop cannot block Lark.
    if 'desktop' in channels:
        try:
            hub = get_desktop_hub()
            sent = await hub.notify('notification', {'title': '日程提醒', 'body': body})
            if sent:
                label = event.get('short_title') or event['title'][:10]
                await hub.notify('countdown', {'action': 'start', 'minutes': 25, 'label': label})
            else:
                logger.warning('[Agenda] no desktop online for %s', event['id'])
        except Exception:
            logger.exception('[Agenda] desktop notification failed for %s', event['id'])
    if 'lark' in channels:
        try:
            status = get_notification_channels()['lark']
            if not status['available']:
                raise ValueError(status['reason'])
            from ethan.core.config import get_config
            from ethan.interface.channels.lark.send import send_lark_notification

            if not await send_lark_notification(get_config().lark.main_chat_id, body):
                raise RuntimeError('飞书发送 API 返回失败')
        except Exception:
            logger.exception('[Agenda] lark notification failed for %s', event['id'])
    try:
        await get_desktop_hub().notify('agenda_changed', {'event_id': event['id']})
    except Exception:
        logger.exception('[Agenda] agenda_changed failed for %s', event['id'])
