"""Colloquial lesson resumption must traverse the same Tutor endpoint and durable note store."""
import asyncio
import json

import pytest

from home_study_agent.model_gateway import ModelResult, TUTOR_LESSON_INTENT
from home_study_agent.tutor_lesson_recall import parse_intent
from test_app import client_for
from test_tutor_teaching_notes_http import ask, switch


def test_learner_may_ask_to_try_the_prior_step_without_a_demonstration():
    words = '数学，昨天的那一步我想独立再试试。'
    assert parse_intent(json.dumps({'intent':'resume_alone','focus':'我想独立再试试'}), words) == (
        'resume_alone','我想独立再试试')
    assert parse_intent(json.dumps({'intent':'resume_alone','focus':'我想独立再试试'}), '请示范一次。')[0] == 'unavailable'


class RecallGateway:
    configured = True

    def __init__(self):
        self.requests = []
        self.decision = {'intent': 'resume', 'focus': ''}
        self.seed = True
        self.after_classification = None
        self.note_override = None

    async def complete(self, request):
        self.requests.append(request)
        if request.request_type == TUTOR_LESSON_INTENT:
            if self.after_classification:
                self.after_classification()
            content = self.decision
        else:
            question = '请指出你想先算的那段线。'
            content = {'blackboard': {'title': '先看第一步', 'segments': [
                {'narration': question, 'blocks': [{'kind': 'question', 'text': question}]}]}}
            if self.seed:
                self.seed = False
                content['teaching_note'] = {
                    'topic': '圆综合题的线段计算', 'observed': '证明会了，第一行算式不知道怎么列。',
                    'move': '指出证明中已经相等的量',
                    'uncertainty': '能否把相等关系写成算式', 'next_check': '独立列出关于线段长度的第一行算式',
                }
            elif self.note_override:
                content['teaching_note'] = self.note_override
        return ModelResult(content=json.dumps(content, ensure_ascii=False), provider='test', model='test', latency_ms=1)


def test_named_topic_finds_same_step_from_observation_after_restart(tmp_path):
    gateway = RecallGateway()
    gateway.seed = False
    words = '求速度的话，1000米除什么？'
    gateway.note_override = {
        'topic': '单位量中的等分关系', 'observed': words, 'move': '请孩子补充用时',
        'uncertainty': '能否解释每分钟表示什么', 'next_check': '请孩子独立判断平均分的是哪个量',
    }
    with client_for(tmp_path, model_gateway=gateway) as client:
        parent = client.post('/v1/parent/setup', json={'pin': '2468'}).json()['parent_token']
        client.put('/v1/parent/privacy', headers={'X-HSC-Parent': parent},
                   json={'cloud_model_text_allowed': True}).raise_for_status()
        sid = client.post('/v1/sessions', json={'child_id': 'child-primary-4',
                          'client_action_id': 'rate-first-lesson'}).json()['session_id']
        ask(client, sid, '数学', words, 'rate-quantity')
        other = switch(client, sid, 'child-junior-3', 'rate-away')
        sid = switch(client, other, 'child-primary-4', 'rate-next')
    gateway.note_override = None
    with client_for(tmp_path, model_gateway=gateway) as client:
        for ix, (focus, related) in enumerate([
            ('求速度的话，1000米除什么', True),
            ('求速度，1000米到底除什么', True),
            ('每分钟走多少米', True),
            ('速度是每分钟200米，5分钟一共走多少米', False),
            ('1000米等于多少千米', False),
            ('三角形面积', False),
        ]):
            gateway.requests.clear()
            gateway.decision = {'intent':'topic', 'focus':focus}
            reply = ask(client, sid, '数学', '想再看看' + focus, f'rate-resume-{ix}')
            classifier, tutor = gateway.requests
            assert '平均分的是哪个量' not in str(classifier.messages)
            assert ('平均分的是哪个量' in str(tutor.messages)) == related, focus
            assert bool(reply['output_envelope'].get('consulted_teaching_notes')) == related
            assert 'resumed_teaching_note' not in reply['output_envelope']


def seed_session(tmp_path, gateway):
    child = 'child-junior-3'
    with client_for(tmp_path, model_gateway=gateway) as client:
        parent = client.post('/v1/parent/setup', json={'pin': '2468'}).json()['parent_token']
        assert client.put('/v1/parent/privacy', headers={'X-HSC-Parent': parent},
                          json={'cloud_model_text_allowed': True}).status_code == 200
        first = client.post('/v1/sessions', json={'child_id': child, 'client_action_id': 'recall-intent-seed'})
        sid = first.json()['session_id']
        ask(client, sid, '数学', '圆综合题要怎么计算？证明会了，第一行算式不知道怎么列。', 'recall-seed-question')
        with client.app.state.repository.database.connect() as c:
            note_id = c.execute('SELECT note_id FROM lesson_teaching_note').fetchone()[0]
        other = switch(client, sid, 'child-primary-4', 'recall-other-learner')
        return switch(client, other, child, 'recall-returning-learner'), note_id


def test_resuming_switching_topics_and_declining_in_a_reopened_lesson(tmp_path):
    gateway = RecallGateway()
    sid, note_id = seed_session(tmp_path, gateway)
    cases = [
        ('数学，上回没整明白的那个，咱们再来一遍', 'resume', '', True),
        ('昨天那半截，今天捡起来呗', 'resume', '', True),
        ('昨晚的圆综合题就跳过，想先弄明白概率', 'topic', '概率', False),
        ('先放下以前的，这节不复习圆综合题', 'other', '', False),
        ('想再看看怎么列圆综合题的算式', 'topic', '圆综合题', True),
    ]
    with client_for(tmp_path, model_gateway=gateway) as client:
        invented_observation = {
            'topic': '圆综合题的线段计算', 'observed': cases[0][0], 'move': '指出证明中已知的量',
            'uncertainty': '能否独立列式', 'next_check': '写出第一个关系式',
        }
        for index, (words, relation, focus, recalled) in enumerate(cases):
            gateway.requests.clear()
            gateway.note_override = invented_observation if relation == 'resume' else None
            gateway.decision = {'intent': relation, 'focus': focus}
            result = ask(client, sid, '数学', words, f'recall-new-class-{index}')
            classifier, tutor = gateway.requests
            assert classifier.request_type == TUTOR_LESSON_INTENT
            assert json.loads(classifier.messages[1]['content']) == {'本次学科': '数学', '孩子原话': words}
            assert '线段长度的第一行' not in str(classifier.messages)
            assert ('线段长度的第一行' in str(tutor.messages)) == recalled
            envelope = result['output_envelope']
            assert envelope.get('consulted_teaching_notes', []) == ([note_id] if recalled else [])
            assert envelope.get('resumed_teaching_note') == (note_id if relation == 'resume' else None)
            if relation == 'resume':
                assert 'teaching_note_source' not in envelope
                with client.app.state.repository.database.connect() as c:
                    row = c.execute('SELECT COUNT(*),MAX(superseded_by) FROM lesson_teaching_note').fetchone()
                    assert tuple(row) == (1, None)
        # A malformed classifier cannot trigger old context or prevent the current lesson.
        gateway.requests.clear()
        gateway.decision = {'intent': 'topic', 'focus': '圆综合题'}
        response = ask(client, sid, '数学', '这节换个方向吧', 'recall-invalid-focus')
        assert 'consulted_teaching_notes' not in response['output_envelope']
        assert gateway.requests[-1].context_manifest['lesson_recall_intent'] == 'unavailable'
        assert '只问一个能定位上次卡点' in gateway.requests[-1].messages[0]['content']
    with client_for(tmp_path, model_gateway=gateway) as client:
        gateway.requests.clear()
        replay = ask(client, sid, '数学', cases[0][0], 'recall-new-class-0')
        assert not gateway.requests and replay['output_envelope']['resumed_teaching_note'] == note_id


def test_interrupted_classification_cannot_dispatch_a_late_lesson_or_claim_success(tmp_path):
    import httpx
    gateway = RecallGateway()
    sid, _ = seed_session(tmp_path, gateway)
    body = {'subject':'数学', 'question':'昨天那个再教教我', 'hint_level':4, 'client_action_id':'interrupt-recall'}
    path = f'/v1/sessions/{sid}/tutor'
    with client_for(tmp_path, model_gateway=gateway) as client:
        complete = gateway.complete
        async def interrupt():
            entered = asyncio.Event()
            async def wait_for_reply(req):
                if req.request_type == TUTOR_LESSON_INTENT:
                    entered.set()
                    await asyncio.sleep(30)
                return await complete(req)
            gateway.complete = wait_for_reply
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                         base_url='http://testserver',headers=client.headers) as sender:
                request = asyncio.create_task(sender.post(path,json=body))
                await asyncio.wait_for(entered.wait(), timeout=5)
                request.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await request
        asyncio.run(interrupt())
        gateway.complete = complete
        with client.app.state.repository.database.connect() as c:
            row = c.execute('SELECT status,error_code FROM model_call WHERE purpose=?', (TUTOR_LESSON_INTENT,)).fetchone()
            assert tuple(row) == ('failed','TUTOR_LESSON_INTENT_INTERRUPTED')
            assert not c.execute('SELECT 1 FROM tutor_turn WHERE client_action_id=?',(body['client_action_id'],)).fetchone()
        gateway.requests.clear()
        assert client.post(path,json=body).status_code == 409
        assert not gateway.requests
        assert client.post(path,json=dict(body,confirm_unknown_outcome_retry=True)).is_success


def test_revoking_text_permission_during_classification_never_sends_the_note(tmp_path):
    gateway = RecallGateway()
    sid, _ = seed_session(tmp_path, gateway)
    with client_for(tmp_path, model_gateway=gateway) as client:
        db = client.app.state.repository.database

        def revoke():
            with db.connect() as c:
                c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
                c.commit()

        gateway.requests.clear()
        gateway.after_classification = revoke
        response = client.post(f'/v1/sessions/{sid}/tutor', json={'subject': '数学', 'question': '昨天那个再教教我',
            'hint_level': 4, 'client_action_id': 'recall-revocation-case'})
        assert response.status_code == 409
        assert [req.request_type for req in gateway.requests] == [TUTOR_LESSON_INTENT]
        with db.connect() as c:
            row = c.execute('SELECT status,error_code FROM model_call WHERE purpose=?', (TUTOR_LESSON_INTENT,)).fetchone()
            assert tuple(row) == ('failed', 'TUTOR_SOURCE_AUTHORIZATION_CHANGED')
            assert not c.execute('SELECT 1 FROM tutor_turn WHERE client_action_id=?', ('recall-revocation-case',)).fetchone()


@pytest.mark.parametrize('decision', [
    {'intent': 'resume', 'focus': '猜出来的'}, {'intent': 'topic', 'focus': '另一门课'},
    {'intent': 'topic', 'focus': []}, {'intent': 'resume', 'focus': '', 'id': 'foreign'}, ['resume'],
])
def test_invalid_or_invented_decisions_have_no_authority(decision):
    assert parse_intent(json.dumps(decision, ensure_ascii=False), '这节课从昨天接着来') == ('unavailable', '')


@pytest.mark.parametrize('clarification_timeout', [False, True])
def test_signed_voice_route_cannot_force_an_unrelated_lesson_or_forge_its_claim(tmp_path, monkeypatch, clarification_timeout):
    from fastapi.testclient import TestClient
    from home_study_agent.app import create_app
    from home_study_agent.config import Settings
    from test_realtime_native_curriculum import KEY, TOKEN, native_voice, propose, signed_post, teach

    gateway = RecallGateway()
    sid, note_id = seed_session(tmp_path, gateway)
    path = tmp_path / 'test.db'
    monkeypatch.setenv('HSC_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('HSC_DATABASE_PATH', str(path))
    settings = Settings(data_dir=tmp_path, database_path=path, session_token=TOKEN, data_encryption_key=b'0' * 32,
                        native_launch_attestation_key=KEY, maintenance_enabled=False)
    with TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1', 50000),
                    headers={'X-HSC-Session': TOKEN}) as client:
        token = client.post('/v1/parent/unlock', json={'pin': '2468'}).json()['parent_token']
        assert client.put('/v1/parent/privacy', headers={'X-HSC-Parent': token},
                          json={'cloud_audio_allowed': True}).status_code == 200
        root = '/v1/sessions/' + sid
        for key, words, relation, focus in [
            ('return', '数学，前天卡住那块咱们接上吧', 'resume', ''),
            ('switch', '数学，今天先讲概率', 'topic', '概率'),
            ('clarify', '上回卡住的那个，咱们再来一遍', 'resume', ''),
            ('subject', '数学', 'resume', ''),
        ]:
            gateway.decision = {'intent': relation, 'focus': focus}
            identity = native_voice(client, root, key, words)
            admission = propose(client, root, identity, 'learning.explain', {'subject': '数学',
                'question_source': 'spoken_request', 'material_scope': 'standalone_concept', 'support_level': 6,
                'question_relation': 'next_lesson'})
            dispatch = admission['client_dispatch']
            action = dispatch['turn']['action']
            before = len(gateway.requests)
            denied = client.post(root + '/tutor', json={'subject': '数学', 'question': words, 'hint_level': 6,
                                 'client_action_id': action['tutor_request_action_id']})
            assert denied.status_code == 409 and len(gateway.requests) == before
            assert signed_post(client, root, 'client', {**identity, 'phase': 'claim',
                               'dispatch_id': dispatch['dispatch_id']})['status'] == 'claimed'
            def timeout():
                raise asyncio.TimeoutError()

            gateway.after_classification = timeout if key == 'clarify' and clarification_timeout else None
            result = teach(client, root, identity, dispatch)
            expected = key in ('return', 'subject')
            assert result['output_envelope'].get('resumed_teaching_note') == (note_id if expected else None)
            assert (note_id in result['output_envelope'].get('consulted_teaching_notes', [])) == expected
            if key == 'clarify':
                assert result['answer'] == '你想接着上哪一科？' and result['output_envelope']['needs_lesson_subject']
                assert [r.request_type for r in gateway.requests[before:]] == [TUTOR_LESSON_INTENT]
                assert result['output_envelope']['request_id'] == gateway.requests[-1].request_id
                assert result['output_envelope']['presentation_origin'] == 'local_subject_clarification'
                assert result['output_envelope']['fallback_used'] is clarification_timeout
                with client.app.state.repository.database.connect() as c:
                    row = c.execute('SELECT purpose,status FROM model_call WHERE call_id=?',
                                    (gateway.requests[-1].request_id,)).fetchone()
                    assert row['purpose'] == TUTOR_LESSON_INTENT
                    assert row['status'] == ('failed' if clarification_timeout else 'completed')
            if key == 'subject':
                assert not any(r.request_type == TUTOR_LESSON_INTENT for r in gateway.requests[before:])
