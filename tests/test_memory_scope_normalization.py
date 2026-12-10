"""Scope formatting must not merge unrelated entities or drop durable user rules."""
import pytest

from ethan.memory.extractors import SourceMessage, StructuredMemoryExtractor, normalize_scope_id


@pytest.mark.parametrize('value', [' HTML_ARTIFACT_MONITOR ', 'html artifact monitor', 'html--artifact-monitor'])
def test_project_slug_formatting(value):
    assert normalize_scope_id('project', value) == 'html-artifact-monitor'
    assert normalize_scope_id('project', normalize_scope_id('project', value)) == 'html-artifact-monitor'


@pytest.mark.parametrize('scope', ['user_skill', 'user_domain', 'mode'])
def test_external_scope_identifiers_are_unchanged(scope):
    assert normalize_scope_id(scope, 'Feishu_Custom_Task') == 'Feishu_Custom_Task'


@pytest.mark.parametrize('value', ['feishu-orders-monitor', 'orders-task', 'orders-job',
                                     'work/orders', 'skills/orders', 'Org/Repo',
                                     'https://example.com/a', '123'])
def test_preserves_meaningful_entities(value):
    assert normalize_scope_id('project', value) == value


@pytest.mark.parametrize('value', ['', ' ', '---', 'null', 'none', 'self', 'n/a'])
def test_invalid_scope_is_rejected_not_merged_into_misc(value):
    with pytest.raises(ValueError):
        normalize_scope_id('project', value)


def test_candidate_normalization_preserves_evidence_and_rule():
    text = '以后项目上线必须先运行测试再合码'
    source = SourceMessage(session_id='s', message_id=1, role='user', content=text)
    item = {'memory_type':'preference', 'dimension':'preference.workflow',
            'memory_key':'workflow.release', 'content':text, 'quote':text,
            'evidence_level':'explicit', 'scope_type':'project',
            'scope_id':' Release_Task ', 'message_id':1, 'structured':{}}
    extractor = StructuredMemoryExtractor()
    # Use a registered preference dimension rather than invented schema.
    item['dimension'] = 'preference.negative'
    result = extractor._build_one(item, by_id={'1':source}, session_id='s', user_id='',
                                  job_key='j', is_companion=False)
    assert result.scope_id == 'release-task'
    assert result.content == text
    prompt = extractor._system_prompt(is_companion=False)
    assert '长期规则' in prompt
    assert '短期决定' in prompt
    assert '不要仅因其中包含命令或步骤就跳过' in prompt
