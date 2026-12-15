"""The household route can teach a step while keeping final-answer verification honest."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway


def test_short_primary_hint_replaces_an_unrequested_later_stage_method_even_on_plain_text(tmp_path):
    written = []
    def respond(req):
        messages = json.loads(req.content)['messages']
        if '教学呈现核查员' in messages[0]['content']:
            assert '数学核验器' in messages[0]['content']
            content = json.dumps({'math': {'kind': 'guidance', 'source': 'N1'},
                                  'turn_fit': {'status': 'aligned'}, 'applicability': 'not_needed', 'reason': 'unsuitable'})
        elif '数学核验器' in messages[0]['content']:
            sources = json.loads(messages[1]['content'])['讲述和板书片段']
            content = json.dumps({'kind': 'guidance', 'source': next(iter(sources))})
        elif not written:
            content = '这一步要先求导。'
            written.append(content)
        else:
            content = json.dumps({'blackboard': {'title': '每分钟的距离', 'segments': [
                {'narration': '先看看总路程要平均分成几份。', 'blocks': [{'kind': 'text', 'text': '每一分钟是一份'}]}]}},
                ensure_ascii=False)
            written.append(content)
        return httpx.Response(200, json={'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]})

    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'grade.db', session_token='synthetic',
                        model_provider='deepseek', model_base_url='https://school.example/v1', model_name='deepseek-v4.1-flash',
                        model_api_key='synthetic-household-token', unified_deepseek=True, maintenance_enabled=False)
    gateway = ModelGateway(settings, transport=httpx.MockTransport(respond))
    with TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1', 51234),
                    headers={'X-HSC-Session': 'synthetic'}) as client:
        parent = client.post('/v1/parent/setup', json={'pin': '3297'}).json()['parent_token']
        client.put('/v1/parent/privacy', headers={'X-HSC-Parent': parent}, json={'cloud_model_text_allowed': True}).raise_for_status()
        sid = client.post('/v1/sessions', json={'child_id': 'child-primary-4', 'client_action_id': 'grade-scope-start'}).json()['session_id']
        result = client.post(f'/v1/sessions/{sid}/tutor', json={'subject': '数学', 'hint_level': 4,
            'question': '我知道走路用了五分钟，怎么算每分钟走多少？', 'client_action_id': 'grade-scope-plain-hint'})
        assert result.status_code == 200, result.text
        assert len(written) == 2 and '求导' not in result.text and '几份' in result.json()['answer']


@pytest.mark.parametrize(('title', 'narration', 'verdict', 'expected', 'may_teach'), [
    ('平均分', '把整段路画成一样长的几份，每一份代表什么？',
     'METHOD_ONLY', 'same_provider_method_reviewed', True),
    ('最终答案是42', '先告诉我你准备怎么列式？',
     'VERIFIED', 'final_answer_requires_independent_check', False),
    ('错误的单位', '每分钟走的路程以分钟为单位。',
     'CONFLICT', 'method_review_conflict', False),
    ('暂时无法核对', '题目给了哪个已知条件？',
     'UNAVAILABLE', 'verification_unavailable_method_only', False),
    ('12÷3=5', '你准备怎样平均分？',
     'METHOD_ONLY', 'method_review_numeric_conflict', False),
])
def test_actual_household_gateway_reviews_board_and_speech(tmp_path, title, narration, verdict, expected, may_teach):
    reviews = []

    def respond(req):
        body = json.loads(req.content)
        assert req.url.host == 'school.example'
        messages = body['messages']
        if '数学核验器' in messages[0]['content']:
            reviews.append(messages)
            if verdict == 'UNAVAILABLE':
                return httpx.Response(400, json={'error': 'review unavailable'})
            assert title in messages[1]['content'] and narration in messages[1]['content']
            assert body['response_format'] == {'type': 'json_object'}
            assert '教学呈现核查员' in messages[0]['content']
            sources = json.loads(messages[1]['content'])['passages']
            evidence = next(k for k, text in sources.items() if title in text)
            kinds = {'METHOD_ONLY': 'guidance', 'VERIFIED': 'solution', 'CONFLICT': 'error'}
            content = json.dumps({'math': {'kind': kinds[verdict], 'source': evidence},
                                  'turn_fit': {'status': 'aligned'}, 'applicability': 'not_needed', 'reason': 'unsuitable'})
        elif '教学呈现核查员' in messages[0]['content']:
            content = json.dumps({'turn_fit': {'status': 'aligned'}, 'applicability': 'not_needed', 'reason': 'unsuitable'})
        else:
            content = json.dumps({'blackboard': {'title': title, 'segments': [
                {'narration': narration, 'blocks': [{'kind': 'question', 'text': '这一步怎样列式？'}]}]}},
                ensure_ascii=False)
        return httpx.Response(200, json={'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]})

    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'lesson.db', session_token='synthetic',
                        model_provider='deepseek', model_base_url='https://school.example/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-household-token',
                        unified_deepseek=True, maintenance_enabled=False)
    gateway = ModelGateway(settings, transport=httpx.MockTransport(respond))
    with TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1', 51234),
                    headers={'X-HSC-Session': 'synthetic'}) as client:
        parent = client.post('/v1/parent/setup', json={'pin': '3297'}).json()['parent_token']
        assert client.put('/v1/parent/privacy', headers={'X-HSC-Parent': parent},
                          json={'cloud_model_text_allowed': True}).status_code == 200
        sid = client.post('/v1/sessions', json={'child_id': 'child-primary-4',
                                                'client_action_id': 'unified-math-start'}).json()['session_id']
        url = f'/v1/sessions/{sid}/tutor'
        payload = {'subject': '数学', 'hint_level': 6, 'question': '为什么用路程除以时间？',
                   'client_action_id': 'unified-math-question'}
        response = client.post(url, json=payload)
        if not may_teach:
            assert response.status_code == 503, response.text
            assert response.json()['detail']['code'] == 'TUTOR_EXPLANATION_REVIEW_FAILED'
            with client.app.state.repository.database.connect() as c:
                assert not c.execute('SELECT 1 FROM tutor_turn').fetchone()
                assert not c.execute('SELECT 1 FROM lesson_teaching_note').fetchone()
                record = c.execute("SELECT verification_status FROM model_call WHERE purpose='tutor_hint_level_6' ORDER BY rowid").fetchall()
                assert len(record) == 2 and all(row[0] == 'rejected' for row in record)
            assert len(reviews) == (0 if expected == 'method_review_numeric_conflict' else 2)
            return
        assert response.status_code == 200, response.text
        turn = response.json()
        assert turn['verification_status'] == expected
        assert (narration in turn['answer']) == may_teach
        shown = json.dumps(turn['output_envelope']['result']['blackboard'], ensure_ascii=False)
        assert (title in shown) == may_teach
        assert turn['output_envelope']['verification_status'] != 'verified'
        assert client.post(url, json=payload).json()['turn_id'] == turn['turn_id']
        expected_reviews = 0 if expected == 'method_review_numeric_conflict' else (1 if may_teach else 2)
        assert len(reviews) == expected_reviews


def test_independent_attempt_has_identical_unsolved_task_in_speech_and_visible_board():
    from home_study_agent.tutor_blackboard import interactive_presentation, presentation_visible_text

    raw = {'blackboard': {'title': 'solved', 'segments': [{'narration': '开口向下。',
           'blocks': [{'kind': 'text', 'text': '开口向下'}]}]},
           'teaching_move': 'independent_attempt', 'independent_check': {
               'given': '二次函数 y = -2x² + 4x - 1。', 'task': '这个图像的开口朝哪个方向？'}}
    spoken, board, practice, deliverable = interactive_presentation(json.dumps(raw), '数学', 6)
    assert practice and deliverable
    for field in raw['independent_check'].values():
        assert field in spoken and field in presentation_visible_text(board)
    assert '开口向下' not in spoken + presentation_visible_text(board)
    del raw['independent_check']
    _, _, practice, deliverable = interactive_presentation(json.dumps(raw), '数学', 6, require_attempt=True)
    assert practice and not deliverable
