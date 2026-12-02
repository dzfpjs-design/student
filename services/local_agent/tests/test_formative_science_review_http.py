"""A rejected spoken or written science claim cannot become tomorrow's lesson."""
import json
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway


@pytest.mark.parametrize('repair_succeeds', [True, False])
def test_science_board_repair_and_saved_lesson(tmp_path, repair_succeeds):
    db = tmp_path / 'science.db'
    question = '我分得清元素的质量，但还不知道怎样比较原子个数。'
    wrong, fixed = '总质量除以相对原子质量就是实际原子个数。', '质量除以相对原子质量得到的数与原子个数成正比。'
    generated, judgments = [], []

    def reply(req):
        messages = json.loads(req.content)['messages']
        if '教学呈现核查员' in messages[0]['content']:
            passages = json.loads(messages[1]['content'])['passages']
            bad = wrong in passages.values()
            judgments.append(bad)
            ref = next(ref for ref, text in passages.items() if text == (wrong if bad else fixed))
            payload = {'turn_fit': {'status': 'aligned'}, 'science': {'status': 'incorrect' if bad else 'checked', 'ref': ref},
                       'applicability': {'applicability': 'not_needed', 'reason': 'unsuitable'}}
        else:
            shown = fixed if repair_succeeds and generated else wrong
            topic = '独立比较两种元素' if shown == fixed else '被拒绝的错误解法'
            generated.append(shown)
            payload = {'blackboard': {'title': '比较个数', 'segments': [{'narration': '先核对这一步的物理意义。',
                        'blocks': [{'kind': 'text', 'text': shown}]}]},
                       'teaching_note': {'topic': topic, 'observed': '@1', 'move': '对照量纲',
                        'uncertainty': '能否独立说明所得数的含义', 'next_check': '独立写出新的质量到个数比的关系'}}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(payload, ensure_ascii=False)}, 'finish_reason': 'stop'}]})

    settings = Settings(data_dir=tmp_path, database_path=db, session_token='synthetic',
                        model_provider='deepseek', model_base_url='https://school.example/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-household-token',
                        unified_deepseek=True, maintenance_enabled=False)
    def client():
        return TestClient(create_app(settings, model_gateway=ModelGateway(settings, transport=httpx.MockTransport(reply))),
                          client=('127.0.0.1', 40112), headers={'X-HSC-Session': 'synthetic'})
    body = {'subject': '化学', 'hint_level': 4, 'question': question, 'client_action_id': 'science-actual-request'}
    with client() as app:
        token = app.post('/v1/parent/setup', json={'pin': '3927'}).json()['parent_token']
        app.put('/v1/parent/privacy', headers={'X-HSC-Parent': token}, json={'cloud_model_text_allowed': True}).raise_for_status()
        sid = app.post('/v1/sessions', json={'child_id': 'child-junior-3', 'client_action_id': 'begin-science-review'}).json()['session_id']
        url = f'/v1/sessions/{sid}/tutor'
        response = app.post(url, json=body)
        assert judgments == [True, not repair_succeeds]
        if repair_succeeds:
            assert response.status_code == 200, response.text
            delivered = response.json()
            assert fixed in str(delivered['output_envelope']['result']) and wrong not in response.text
        else:
            assert response.status_code == 503 and response.json()['detail']['code'] == 'TUTOR_EXPLANATION_REVIEW_FAILED'
    with sqlite3.connect(db) as connection:
        notes = [json.loads(row[0]) for row in connection.execute('SELECT content_json FROM lesson_teaching_note')]
        assert len(notes) == int(repair_succeeds)
        if notes:
            assert notes[0]['observed'] == question and '第一步' in notes[0]['next_check']
            assert '被拒绝' not in str(notes[0])
        assert connection.execute('SELECT COUNT(*) FROM tutor_turn').fetchone()[0] == int(repair_succeeds)
    if repair_succeeds:
        with client() as restarted:
            replay = restarted.post(url, json=body)
            assert replay.json()['turn_id'] == delivered['turn_id'] and len(generated) == 2


@pytest.mark.parametrize('bad_target', [True, False])
def test_notebook_reviews_science_handoff_separately_from_the_spoken_question(tmp_path, bad_target):
    from home_study_agent.mistake_learning_intake import MistakeLearningIntake
    db = tmp_path / 'notebook.db'
    question = '样品里两种元素的质量已知，怎么求原子个数比？'
    child_quote = '我以为质量比就是原子个数比。'
    target = '独立写出铁原子个数=112÷56' if bad_target else '用另一组数据，独立说明为何需要比较两个商。'
    spoken = '若两种原子的质量不同，同样重的两份样品里原子个数一定相同吗？'
    seen = []

    def reply(req):
        messages = json.loads(req.content)['messages']
        prompt = messages[0]['content']
        if '中立事实核查员' in prompt:
            value = {'claim_status': 'incorrect', 'facts': '原子个数比还取决于各自原子的质量。'}
        elif '理科教学事实核查员' in prompt:
            evidence = json.loads(messages[1]['content'])
            assert evidence['speech'] == spoken and evidence['handoff']['next_check'] == target
            seen.append(evidence['phase'])
            # Even an overly approving reviewer cannot store an already computed
            # equality as the goal of an independent attempt.
            value = {'speech': 'ok', 'handoff': 'open'}
        else:
            value = {'phase': 'question', 'text': spoken, 'teaching_note': {'topic': '原子个数比',
                     'observed': '@1', 'uncertainty': '是否能比较粒子数', 'move': '区分两种比较',
                     'next_check': target}}
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(value, ensure_ascii=False)}, 'finish_reason': 'stop'}]})

    settings = Settings(data_dir=tmp_path, database_path=db, session_token='synthetic',
                        model_provider='deepseek', model_base_url='https://school.example/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-household-token',
                        unified_deepseek=True, maintenance_enabled=False)
    app = create_app(settings, model_gateway=ModelGateway(settings, transport=httpx.MockTransport(reply)))
    with TestClient(app, client=('127.0.0.1', 40112), headers={'X-HSC-Session': 'synthetic'}) as client:
        token = client.post('/v1/parent/setup', json={'pin': '3927'}).json()['parent_token']
        client.put('/v1/parent/privacy', headers={'X-HSC-Parent': token}, json={'cloud_model_text_allowed': True}).raise_for_status()
        child = 'child-junior-3'
        sid = client.post('/v1/sessions', json={'child_id': child, 'client_action_id': 'notebook-science-setup'}).json()['session_id']
        mid = MistakeLearningIntake(app.state.repository.database).create(child_id=child, session_id=sid, subject='化学',
            question=question, submitted_answer=child_quote, client_action_id='notebook-science-original')['mistake_id']
        response = client.post(f'/v1/mistakes/{mid}/learning/coach', json={'child_id': child, 'session_id': sid,
            'original_review': True, 'client_action_id': 'notebook-science-coach', 'utterance': child_quote})
        assert response.status_code == 200 and response.json()['action_status'] == 'completed', response.text
    with sqlite3.connect(db) as c:
        note = json.loads(c.execute("SELECT content_json FROM lesson_teaching_note WHERE source_kind='mistake'").fetchone()[0])
        info = json.loads(c.execute("SELECT provider_json FROM mistake_learning_action WHERE client_action_id='notebook-science-coach'").fetchone()[0])
    assert note['observed'] == child_quote and note['topic'] == '原子个数比' and seen == ['question']
    assert info['science_handoff_review'] == ('grounded_probe' if bad_target else 'checked')
    if bad_target:
        assert '112' not in str(note) and '第一步' in note['next_check']
    else:
        assert note['next_check'] == target
