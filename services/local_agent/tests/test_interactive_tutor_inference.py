"""Exercise the same Tutor gateway and private-profile routing used by Windows."""
import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway, TUTOR_INDEPENDENT_REPLY, TUTOR_TURN_QUALITY
from normal_provider_owner import normal_provider_owner
from test_model_gateway import request_for


def sample_responses(tmp_path, purpose, manifest, policy=None):
    sent = []
    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]},
                              request=request)
    settings = Settings(data_dir=tmp_path, database_path=tmp_path / 'isolated.db', unified_deepseek=True,
                        model_provider='deepseek', model_base_url='https://tutor.example.test/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-teaching-test-key')
    gateway = ModelGateway(settings, transport=httpx.MockTransport(handler))
    request = request_for([{'role':'user','content':'Synthetic JSON question'}], request_type=purpose)
    request = replace(request, context_manifest=manifest, policy_version=policy or request.policy_version)
    async def run():
        try:
            await gateway.complete(request)
        finally:
            await gateway.close()
    asyncio.run(run())
    assert len(sent) == 1
    return sent[0]


@pytest.mark.parametrize(('purpose', 'marker', 'fast', 'limit'), [
    ('tutor_hint_level_6', True, True, 2048),
    ('tutor_hint_level_3', True, True, 2048),
    (TUTOR_TURN_QUALITY, None, True, 850),
    (TUTOR_INDEPENDENT_REPLY, None, True, 192),
    ('tutor_hint_level_6', None, False, 12288),
    ('tutor_hint_level_6', 'true', False, 12288),
    ('tutor_whole_explanation', True, False, 12288),
    ('mistake_learning_topic', True, False, 12288),
])
def test_household_interactive_turn_uses_visible_response_budget(tmp_path, normal_provider_owner,
                                                                 purpose, marker, fast, limit):
    payload = sample_responses(tmp_path, purpose, {'interactive_teaching': marker} if marker is not None else {})
    assert payload['thinking']['type'] == ('disabled' if fast else 'enabled')
    assert payload['max_tokens'] == limit
    assert ('reasoning_effort' in payload) is (not fast)
    assert payload['response_format'] == {'type': 'json_object'}
    assert 'interactive_teaching' not in str(payload)
    if purpose == TUTOR_TURN_QUALITY:
        assert payload['temperature'] == 0


@pytest.mark.parametrize(('purpose','manifest','policy','budget'), [
    ('tutor_hint_level_6',{'course_lesson_opening':True},None,2048),
    ('tutor_hint_level_6',{'course_lesson_opening':'true'},None,12288),
    ('mistake_learning_practice',{'scope':'proactive_course_practice_v2'},'proactive_course_practice_v2',4096),
    ('mistake_learning_verify',{'scope':'proactive_course_practice_v2'},'proactive_course_practice_v2',4096),
    ('mistake_learning_practice',{'scope':'proactive_course_practice_v2'},'unrelated',12288),
    ('mistake_learning_answer',{'scope':'proactive_course_practice_v2'},'proactive_course_practice_v2',12288),
])
def test_only_authored_course_opening_and_preparation_use_a_short_response(tmp_path, normal_provider_owner,
                                                                          purpose, manifest, policy, budget):
    payload = sample_responses(tmp_path, purpose, manifest, policy)
    assert payload['max_tokens'] == budget
    assert payload['thinking']['type'] == ('enabled' if budget == 12288 else 'disabled')
    assert 'course_lesson_opening' not in str(payload) and 'proactive_course_practice_v2' not in str(payload)
    if purpose == 'mistake_learning_verify':
        assert payload['temperature'] == 0
