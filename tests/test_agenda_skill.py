"""Verify the packaged Agenda skill loads, matches requests and teaches valid batch calls."""
import asyncio
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from ethan.skills.loader import load_skill_from_dir
from ethan.tools.builtin.agenda import AgendaAddTool

SKILL_DIR = Path(__file__).resolve().parents[1] / 'ethan/defaults/skills/agenda'


@pytest.mark.parametrize('query', ['把截图批量添加提醒', '项目跟进加入日程', 'Agenda 批量导入'])
def test_agenda_skill_loads_and_matches(query):
    skill = load_skill_from_dir(SKILL_DIR)
    assert skill is not None
    assert skill.name == 'agenda'
    assert not skill.channels and not skill.modes
    assert any(trigger.lower() in query.lower() for trigger in skill.trigger)
    assert 'agenda_add(events=[...])' in skill.content
    assert 'agenda_list' in skill.content
    assert '不猜具体时间' in skill.content
    assert '默认渠道' in skill.content


def test_skill_batch_example_calls_create_events_once():
    skill = load_skill_from_dir(SKILL_DIR)
    payload = json.loads(re.search(r'```json\n(.*?)\n```', skill.content, re.S).group(1))
    assert set(payload) == {'events'}
    assert len(payload['events']) == 2
    required = set(AgendaAddTool.parameters['properties']['events']['items']['required'])
    for event in payload['events']:
        assert required <= set(event)
        assert event['tags'][0] == 'HTML 截图下载'
        assert event['note']
        assert event['notification_channels']
    returned = [{**event, 'id': f'agenda:test{i}', 'repeat': 'none', 'status': 'pending'}
                for i, event in enumerate(payload['events'])]
    with patch('ethan.scheduler.agenda.create_events', return_value=returned) as batch:
        result = asyncio.run(AgendaAddTool().run(**payload))
    batch.assert_called_once_with(payload['events'])
    assert '日程已批量添加' in result
    assert 'agenda:test0' in result and 'agenda:test1' in result
