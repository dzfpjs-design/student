"""A child who reported help gets a scaffold when the same lesson resumes."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway
from test_tutor_teaching_notes_http import ask, switch


@pytest.mark.parametrize("invalid_first_demo", [False, True])
def test_childs_assisted_step_changes_real_ordinary_lesson_after_restart(tmp_path, invalid_first_demo):
    generators = []
    guided_attempts = []
    words = '这道题是妈妈教了我才写的。'
    note = dict(topic='路程如何平均分', observed=words, move='先看一份是哪段路',
                uncertainty='还要核对独立列式', next_check='请孩子自己指出一个时间单位走了多远')
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'state.db', session_token='synthetic',
        model_provider='deepseek', model_base_url='https://school.example/v1', model_api_key='synthetic-household-token',
        model_name='deepseek-v4.1-flash', unified_deepseek=True, maintenance_enabled=False)

    def respond(req):
        messages = json.loads(req.content)['messages']
        if '数学核验器' in messages[0]['content']:
            result = {'kind':'guidance', 'source':'1'}
        elif '教学呈现核查员' in messages[0]['content']:
            result = {'turn_fit':{'status':'aligned'}, 'applicability':'not_needed', 'reason':'unsuitable'}
        elif 'guided_step' in messages[0]['content']:
            generators.append(messages)
            guided_attempts.append(True)
            demo = ('每一格代表什么？' if invalid_first_demo and len(guided_attempts) == 1 else
                    '三分钟对应三格一样长的路，每格是一分钟的路程。')
            result = {'guided_step':{'demonstration':demo,
                                     'task':'哪一部分代表全部路程？'}}
        else:
            generators.append(messages)
            speech = '我们先画三个一样大的格子。每一格代表几分钟？'
            result = {'teaching_move':'explain_step', 'teaching_note': note, 'blackboard': {'title':'时间格',
                'segments':[{'narration': speech, 'blocks':[{'kind':'question','text':'每格代表什么？'}]}]}}
        return httpx.Response(200, json={'choices':[{'message': {'content': json.dumps(result, ensure_ascii=False)},
                                                    'finish_reason':'stop'}]})

    def launch():
        gateway = ModelGateway(settings, transport=httpx.MockTransport(respond))
        return TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1',35210),
                          headers={'X-HSC-Session':'synthetic'})

    with launch() as client:
        parent = client.post('/v1/parent/setup', json={'pin':'3297'}).json()['parent_token']
        client.put('/v1/parent/privacy', headers={'X-HSC-Parent':parent}, json={'cloud_model_text_allowed':True}).raise_for_status()
        sid = client.post('/v1/sessions', json={'child_id':'child-primary-4','client_action_id':'start-pacing'}).json()['session_id']
        first = ask(client, sid, '数学', '路程怎么平均分？'+words, 'state-policy-first')
        assert 'learner_teaching_policy' not in first['output_envelope']
        other = switch(client, sid, 'child-junior-3', 'state-policy-away')
    with launch() as client:
        unrelated = ask(client, other, '数学', '开始上数学课', 'state-policy-other')
        assert 'learner_teaching_policy' not in unrelated['output_envelope']
        current = switch(client, other, 'child-primary-4', 'state-policy-back')
        resumed = ask(client, current, '数学', '开始上数学课', 'state-policy-reopened')
        applied = resumed['output_envelope']['learner_teaching_policy']
        assert applied['action'] == 'scaffold' and len(applied['basis']) == 64
        assert '三分钟对应三格' in resumed['answer']
        assert len(guided_attempts) == (2 if invalid_first_demo else 1)
        assert applied['basis'] not in json.dumps(generators[-1])
        assert ask(client,current,'数学','开始上数学课','state-policy-reopened')['turn_id'] == resumed['turn_id']
