"""Finite configured reasoning route; all traffic is synthetic MockTransport."""
import asyncio
import json
import os
import socket
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

import home_study_agent
import httpx
import pytest
from normal_provider_owner import normal_provider_owner

from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway, ModelRequest, ModelResponseError

KINDS=('analyze','practice','coach','answer','verify')
FIXED='MODEL_MISTAKE_REASONING_CONFIG_REQUIRED'
OFFICIAL='https://dashscope.aliyuncs.com/compatible-mode/v1'
TUTOR='https://tutor.example.test/v1'

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    attempts=[]
    def deny(*a,**kw):attempts.append(True);raise AssertionError('EXTERNAL_NETWORK_FORBIDDEN')
    monkeypatch.setattr(socket.socket,'connect',deny);monkeypatch.setattr(socket.socket,'connect_ex',deny)
    yield
    assert attempts==[]


def request(kind='analyze'):
    return ModelRequest(request_id='public-'+kind,child_id='synthetic-child',session_id='synthetic-session',
        request_type='mistake_learning_'+kind,risk_level='medium',context_manifest={},provider_preference='primary',
        policy_version='public-finite-route',prompt_version='public-finite-v1',knowledge_version=None,
        output_type='diagnosis',evidence_refs=(),messages=({'role':'user','content':'Public JSON learning check.'},))


def settings(tmp_path,**kw):
    return replace(Settings(data_dir=tmp_path,database_path=tmp_path/'public.db',model_provider='deepseek',
        model_api_key='synthetic-ffccfae04da11132e49b',model_base_url='https://api.deepseek.com',model_name='deepseek-v4-pro',
        fallback_model_provider='qwen',fallback_model_api_key='synthetic-230f97721731ed8330a4',fallback_model_base_url=OFFICIAL,
        fallback_model_name='qwen3.7-plus', tutor_explanation_api_key='synthetic-teaching-key',
        tutor_explanation_base_url=TUTOR),**kw)


def run(config,req,handler,entry='complete',provider='qwen'):
    gateway=ModelGateway(config,transport=httpx.MockTransport(handler))
    async def execute():
        try:
            method=getattr(gateway,entry)
            return await (method(provider,req) if entry=='complete_on_provider' else method(req))
        finally:await gateway.close()
    return asyncio.run(execute())


def response(req,finish='stop',content='{"ok":true}',reasoning='PRIVATE_REASONING_MUST_NOT_LEAK'):
    return httpx.Response(200,request=req,json={'choices':[{'finish_reason':finish,'message':{'content':content,'reasoning_content':reasoning}}],
        'usage':{'prompt_tokens':20,'completion_tokens':30}})


@pytest.mark.parametrize('kind',KINDS)
def test_learning_routes_use_dedicated_deepseek_except_qwen_grading(tmp_path,normal_provider_owner,kind):
    posts=[]
    def transport(req):posts.append(req);return response(req)
    result=run(settings(tmp_path),request(kind),transport)
    assert len(posts)==1
    payload=json.loads(posts[0].content)
    if kind == 'answer':
        assert str(posts[0].url)==OFFICIAL+'/chat/completions'
        assert payload['model']=='qwen3.7-plus'
        assert payload['enable_thinking'] is True and payload['thinking_budget']==256
        assert payload['max_tokens']==6144 and result.provider=='qwen' and result.fallback_used is True
        assert 'thinking' not in payload and 'reasoning_effort' not in payload
    else:
        assert str(posts[0].url)==TUTOR+'/chat/completions'
        assert payload['model']=='deepseek-v4.1-flash'
        assert payload['thinking']=={'type':'enabled'} and payload['reasoning_effort']=='high'
        assert payload['max_tokens']==12288 and result.provider=='deepseek' and result.fallback_used is False
        assert 'thinking_budget' not in payload
    assert payload['response_format']=={'type':'json_object'} and 'temperature' not in payload
    assert result.content=='{"ok":true}' and 'PRIVATE_REASONING_MUST_NOT_LEAK' not in json.dumps(asdict(result))


def test_primary_configured_qwen_stays_primary_and_fallback_only_configuration_works(tmp_path,normal_provider_owner):
    posts=[]
    def transport(req):posts.append(req);return response(req)
    primary=run(settings(tmp_path,model_provider='qwen',model_base_url=OFFICIAL,model_name='qwen3.7-plus'),request('answer'),transport)
    assert primary.provider=='qwen' and primary.fallback_used is False
    fallback_only=run(settings(tmp_path,model_api_key=None),request('answer'),transport)
    assert fallback_only.provider=='qwen' and fallback_only.fallback_used is True
    assert len(posts)==2


@pytest.mark.parametrize('changes',[
 {'fallback_model_api_key':None},
 {'fallback_model_base_url':'https://dashscope.aliyuncs.com.evil.invalid/compatible-mode/v1'},
 {'fallback_model_name':'qwen2.5-plus'},
 {'fallback_model_name':'qwen3.7-plus-instruct'},
 {'fallback_model_name':'qwen3.7-plus-thinking'},
 {'fallback_model_name':'qwen3-asr-flash'},
])
def test_missing_or_nonhybrid_qwen_fails_before_transport(tmp_path,normal_provider_owner,changes):
    posts=[]
    def transport(req):posts.append(req);return response(req)
    with pytest.raises(ModelResponseError) as failure:run(settings(tmp_path,**changes),request('answer'),transport)
    assert failure.value.code==FIXED and failure.value.fallback_eligible is False
    assert posts==[]


@pytest.mark.parametrize('entry,provider', [('complete_on_provider','deepseek'),('complete_on_fallback','qwen')])
def test_explicit_entrypoints_cannot_bypass_finite_route(tmp_path,normal_provider_owner,entry,provider):
    posts=[]
    def transport(req):posts.append(req);return response(req)
    config=settings(tmp_path)
    if entry=='complete_on_fallback':config=replace(config,fallback_model_provider='deepseek',fallback_model_base_url='https://api.deepseek.com',fallback_model_name='deepseek-v4-pro')
    with pytest.raises(ModelResponseError) as failure:run(config,request('answer'),transport,entry,provider)
    assert failure.value.code==FIXED
    assert posts==[]


@pytest.mark.parametrize('entry',['complete','complete_on_provider','complete_on_fallback'])
@pytest.mark.parametrize('fault',[503,'network'])
def test_finite_requests_never_retry_or_fall_back_after_physical_attempt(tmp_path,normal_provider_owner,entry,fault):
    posts=[]
    def transport(req):
        posts.append(req)
        if fault=='network':raise httpx.ConnectError('public disconnected',request=req)
        return httpx.Response(fault,request=req)
    with pytest.raises(ModelResponseError):run(settings(tmp_path),request('answer'),transport,entry)
    assert len(posts)==1
    assert posts[0].url.host=='dashscope.aliyuncs.com'


def test_old_tutor_voice_and_nonofficial_payloads_unchanged():
    official=SimpleNamespace(provider='deepseek',base_url='https://api.deepseek.com',model='deepseek-v4-pro')
    other=SimpleNamespace(provider='qwen',base_url=OFFICIAL,model='qwen3.7-plus')
    messages=[{'role':'user','content':'Public JSON.'}]
    for kind in ('tutor_whole_explanation','tutor_whole_explanation_check'):
        payload=ModelGateway.request_payload(official,messages,kind)
        assert payload['thinking']=={'type':'enabled'} and payload['reasoning_effort']=='high'
        assert payload['max_tokens']==4096 and 'thinking_budget' not in payload and 'temperature' not in payload
    for kind in ('voice_agent_intent','voice_interaction','companion_dialogue','agent_plan'):
        payload=ModelGateway.request_payload(official,messages,kind)
        assert payload['thinking']=={'type':'disabled'} and 'reasoning_effort' not in payload and 'thinking_budget' not in payload
    qwen=ModelGateway.request_payload(other,messages,'tutor_whole_explanation')
    assert qwen['enable_thinking'] is False and 'thinking_budget' not in qwen and qwen['max_tokens']==4096
    assert messages==[{'role':'user','content':'Public JSON.'}]


@pytest.mark.parametrize('kind',KINDS)
def test_length_rejects_even_valid_json_without_reasoning_fallback(tmp_path,normal_provider_owner,kind):
    posts=[]
    def transport(req):posts.append(req);return response(req,finish='length')
    with pytest.raises(ModelResponseError) as failure:run(settings(tmp_path),request(kind),transport)
    assert failure.value.code=='MODEL_OUTPUT_TRUNCATED'
    assert len(posts)==1
    assert 'PRIVATE_REASONING' not in str(failure.value)


def test_reasoning_only_response_never_becomes_child_content(tmp_path,normal_provider_owner):
    posts=[]
    def transport(req):posts.append(req);return response(req,content='')
    with pytest.raises(ModelResponseError) as failure:run(settings(tmp_path),request('coach'),transport)
    assert failure.value.code=='MODEL_EMPTY_RESPONSE'
    assert len(posts)==1


def test_nonfinite_explicit_provider_and_standard_voice_routes_keep_original_models(tmp_path,normal_provider_owner):
    posts=[]
    def transport(req):posts.append(json.loads(req.content));return response(req)
    config=settings(tmp_path,voice_intent_model_name='public-existing-low-latency')
    voice=replace(request(),request_type='voice_interaction')
    run(config,voice,transport,entry='complete_on_provider',provider='deepseek')
    run(config,voice,transport)
    assert [p['model'] for p in posts]==['deepseek-v4-pro','public-existing-low-latency']
    assert all(p['thinking']=={'type':'disabled'} and 'thinking_budget' not in p and p['max_tokens']==500 for p in posts)


def test_household_policy_binds_text_receipts_and_never_dispatches_legacy_routes(tmp_path, normal_provider_owner):
    from home_study_agent.model_gateway import ModelNotConfiguredError

    config = settings(tmp_path, unified_deepseek=True, model_base_url='https://household.example.test/v1',
                      model_name='deepseek-fixture', voice_intent_api_key='synthetic-obsolete-intent')
    posts = []
    def transport(req):
        posts.append(req)
        assert str(req.url) == config.model_base_url + '/chat/completions'
        assert req.headers['Authorization'] == 'Bearer ' + config.model_api_key
        assert json.loads(req.content)['model'] == config.model_name
        return response(req)

    for kind in ('mistake_learning_answer', 'mistake_learning_analyze', 'tutor_whole_explanation',
                 'native_curriculum_intent', 'voice_agent_intent', 'voice_interaction', 'agent_plan',
                 'paper_scoring_authority_draft', 'learning_outcome_evaluation', 'companion_dialogue'):
        req = replace(request(), request_type=kind)
        result = run(config, req, transport)
        assert result.provider == 'deepseek' and result.model == config.model_name
        assert result.fallback_used is False and result.scorer_provenance['requested_model'] == config.model_name
        payload = json.loads(posts[-1].content)
        assert 'enable_thinking' not in payload
        if kind in ('mistake_learning_answer', 'mistake_learning_analyze', 'tutor_whole_explanation'):
            assert payload['thinking'] == {'type': 'enabled'}
        else:
            assert payload['thinking'] == {'type': 'disabled'}
        with pytest.raises((ModelNotConfiguredError, ModelResponseError)):
            run(config, req, transport, entry='complete_on_provider', provider='qwen')
        with pytest.raises((ModelNotConfiguredError, ModelResponseError)):
            run(config, req, transport, entry='complete_on_fallback')
    assert len(posts) == 10
    gateway = ModelGateway(config, transport=httpx.MockTransport(transport))
    assert gateway.independent_provider('deepseek') is None
    asyncio.run(gateway.close())


@pytest.mark.parametrize('fault', ['legacy_provider', 'legacy_domain', 'shared_audio_key', 'missing_key', 'wrong_model'])
def test_household_invalid_primary_leaves_audio_available_and_blocks_text(tmp_path, normal_provider_owner, fault):
    from home_study_agent.model_gateway import ModelNotConfiguredError

    changes = {'legacy_provider': {'model_provider': 'qwen'}, 'legacy_domain': {'model_base_url': OFFICIAL},
               'shared_audio_key': {'model_api_key': 'synthetic-audio-only'}, 'missing_key': {'model_api_key': None},
               'wrong_model': {'model_name': 'qwen3.7-plus'}}[fault]
    config = settings(tmp_path, unified_deepseek=True, cloud_asr_api_key='synthetic-audio-only', **changes)
    assert config.cloud_asr_api_key == 'synthetic-audio-only'
    for kind in ('mistake_learning_answer', 'native_curriculum_intent', 'agent_plan'):
        req = replace(request(), request_type=kind)
        for entry in ('complete', 'complete_on_provider', 'complete_on_fallback'):
            with pytest.raises((ModelNotConfiguredError, ModelResponseError)):
                run(config, req, lambda _: pytest.fail('unexpected dispatch'), entry=entry, provider='deepseek')


def test_household_vision_requires_same_authorized_route_and_explicit_ink_enablement(tmp_path, monkeypatch):
    for name, value in {
        'HOME_STUDY_UNIFIED_DEEPSEEK': '1', 'HSC_DATA_DIR': str(tmp_path),
        'HSC_MODEL_PROVIDER': 'deepseek', 'HSC_MODEL_BASE_URL': 'https://household.example.test',
        'HSC_MODEL_NAME': 'deepseek-fixture', 'HSC_MODEL_API_KEY': 'public-fixture-credential',
        'HSC_ASR_API_KEY': 'public-speech-fixture', 'HSC_DOCUMENT_VISION_ENABLED': '1',
        'HSC_DOCUMENT_VISION_PROVIDER': 'openai_compatible', 'HSC_DOCUMENT_VISION_CREDENTIAL_SOURCE': 'dedicated_vision',
        'HSC_DOCUMENT_VISION_MODEL': 'deepseek-fixture', 'HSC_DOCUMENT_VISION_BASE_URL': 'https://household.example.test/v1',
        'HSC_DOCUMENT_VISION_API_KEY': 'public-fixture-credential',
    }.items():
        monkeypatch.setenv(name, value)
    config = Settings.from_environment()
    assert config.unified_deepseek and config.document_vision_enabled
    assert config.document_vision_base_url == config.model_base_url == config.tutor_explanation_base_url
    assert config.cloud_asr_api_key == 'public-speech-fixture'
    for change in ({'document_vision_base_url': 'https://old.example.test'}, {'document_vision_model':'qwen3-vl-plus'},
                   {'document_vision_api_key': config.cloud_asr_api_key}, {'document_vision_provider': 'dashscope'},
                   {'document_vision_credential_source': 'asr_same_origin'}, {'document_vision_enabled': False}):
        disabled = replace(config, **change)
        assert not disabled.document_vision_enabled and disabled.document_vision_api_key is None


def test_household_refuses_other_models_and_accepts_versioned_snapshots(tmp_path, normal_provider_owner):
    config = settings(tmp_path, unified_deepseek=True, model_name='deepseek-fixture.1')
    def transport(req):
        return httpx.Response(200, request=req, json={'model': 'qwen3.7-plus',
            'choices': [{'message': {'content':'{"ok":true}'}}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 3}})
    with pytest.raises(ModelResponseError, match='MODEL_REPORTED_IDENTITY_MISMATCH') as error:
        run(config, request('answer'), transport)
    assert error.value.response_received and error.value.completion_tokens == 3 and not error.value.fallback_eligible
    for snapshot in ('deepseek-fixture.1', 'deepseek-fixture-1-260901', 'deepseek-fixture.1-2026-09-01',
                     'deepseek-fixture.1-latest', None):
        assert config.accepts_reported_model(snapshot)
    for other in ('deepseek-fixture.12', 'deepseek-fixture.1-pro', 'qwen', {}):
        assert not config.accepts_reported_model(other)
