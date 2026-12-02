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
    sent = []
    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]},
                              request=request)
    settings = Settings(data_dir=tmp_path, database_path=tmp_path / 'isolated.db', unified_deepseek=True,
                        model_provider='deepseek', model_base_url='https://tutor.example.test/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-teaching-test-key')
    gateway = ModelGateway(settings, transport=httpx.MockTransport(handler))
    request = replace(request_for([{'role': 'user', 'content': 'Synthetic JSON question'}], request_type=purpose),
                      context_manifest={'interactive_teaching': marker} if marker is not None else {})
    async def run():
        try:
            await gateway.complete(request)
        finally:
            await gateway.close()
    asyncio.run(run())
    assert len(sent) == 1
    payload = sent[0]
    assert payload['thinking']['type'] == ('disabled' if fast else 'enabled')
    assert payload['max_tokens'] == limit
    assert ('reasoning_effort' in payload) is (not fast)
    assert payload['response_format'] == {'type': 'json_object'}
    assert 'interactive_teaching' not in str(payload)
    if purpose == TUTOR_TURN_QUALITY:
        assert payload['temperature'] == 0
