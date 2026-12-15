"""One independent review per candidate, using synthetic speech and an isolated SQLite store."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway
from home_study_agent.tutor_followup_source import snapshot
from home_study_agent.tutor_request_reservation import TutorRequestReservationService, TutorReservationUnknownOutcomeError


@pytest.mark.parametrize('fault', [
    'wrong_math', 'off_topic', 'made_up_ref', 'missing_fit', 'missing_math', 'timeout', 'both_rejected',
    'stale_poll', 'stale_attempt', 'revoke_during_retry', 'switch_child', 'interrupt_retry',
    'interrupt_first_generation', 'interrupt_second_generation',
])
def test_combined_checks_must_both_pass_on_the_same_candidate(tmp_path, fault):
    child = 'child-primary-4'
    settings = Settings(data_dir=tmp_path, database_path=tmp_path / 'review.db', session_token='synthetic',
                        model_provider='deepseek', model_base_url='https://school.example/v1',
                        model_name='deepseek-v4.1-flash', model_api_key='synthetic-household-token',
                        unified_deepseek=True, maintenance_enabled=False, model_timeout_seconds=0.65)
    headers = {'X-HSC-Session': 'synthetic'}
    payload = {'subject': '数学', 'hint_level': 6, 'question': '求速度时我分不清谁是被除数。',
               'client_action_id': 'review-test'}
    calls, mutations = [], []
    generations = ['先看整段路。', '五分钟画五格。', '每格代表一分钟。']
    review_started = None

    async def respond(req):
        body = json.loads(req.content)
        prompt = body['messages'][0]['content']
        material = '\n'.join(m['content'] for m in body['messages'][1:])
        assert 'review-test' not in material and child not in material
        if '数学核验器' not in prompt:
            assert '教学呈现核查员' not in prompt
            index = calls.count('teach')
            if index:
                assert generations[0] not in material
            calls.append('teach')
            if (index == 0 and fault == 'interrupt_first_generation'
                    or index == 1 and fault == 'interrupt_second_generation'):
                review_started.set()
                await asyncio.sleep(30)
            text = generations[index]
            result = {'blackboard': {'title': '总路程', 'segments': [{'narration': text,
                      'blocks': [{'kind': 'text', 'text': text}]}]}, 'teaching_note': {
                      'topic': '总路程的含义', 'observed': payload['question'], 'move': text,
                      'uncertainty': '能否找到应当被平均分的那个量', 'next_check': '请孩子独立指出谁是被除数'}}
        else:
            assert '教学呈现核查员' in prompt and body['thinking']['type'] == 'disabled'
            assert body['response_format'] == {'type': 'json_object'}
            index = calls.count('check')
            calls.append('check')
            assert json.loads(material)['passages']['B1.1'] == generations[index]
            result = {'math': {'kind': 'guidance', 'source': 'B1.1'}, 'turn_fit': {'status': 'aligned'},
                      'applicability': 'not_needed', 'reason': 'unsuitable'}
            if index == 0:
                if fault in {'wrong_math', 'both_rejected', 'revoke_during_retry', 'interrupt_retry', 'interrupt_second_generation'}:
                    result['math']['kind'] = 'error'
                elif fault == 'off_topic':
                    result['turn_fit'] = {'status': 'mismatch', 'ref': 'N1'}
                elif fault == 'made_up_ref':
                    result['math']['source'] = 'B3.8'
                elif fault == 'missing_fit':
                    del result['turn_fit']
                elif fault == 'missing_math':
                    del result['math']
                elif fault == 'timeout':
                    await asyncio.sleep(30)
                elif fault in {'stale_poll', 'stale_attempt'}:
                    with db.connect() as c:
                        c.execute("UPDATE tutor_request_reservation SET updated_at=?",
                                  ((datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),))
                        identity = c.execute("SELECT request_hash FROM tutor_request_reservation").fetchone()[0]
                        c.commit()
                    with pytest.raises(TutorReservationUnknownOutcomeError):
                        TutorRequestReservationService(db).lookup_completed_or_pending(payload['client_action_id'], identity)
                    if fault == 'stale_attempt':
                        with db.connect() as c:
                            c.execute("UPDATE tutor_request_reservation SET status='pending', attempts=attempts+1")
                            c.commit()
                elif fault == 'switch_child':
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                 base_url='http://testserver', headers=headers) as c:
                        changed = await c.post(root + '/switch-child', json={'target_child_id': 'child-junior-3',
                                               'client_action_id': 'review-switch'})
                        mutations.append(changed.status_code)
            elif index == 1:
                if fault == 'both_rejected':
                    result['turn_fit'] = {'status': 'mismatch', 'ref': 'N1'}
                elif fault == 'revoke_during_retry':
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                 base_url='http://testserver', headers=headers) as c:
                        changed = await c.put('/v1/parent/privacy', headers=auth, json={'cloud_model_text_allowed': False})
                        mutations.append(changed.status_code)
                elif fault == 'interrupt_retry':
                    review_started.set()
                    await asyncio.sleep(30)
        return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(result, ensure_ascii=False)},
                                                     'finish_reason': 'stop'}]})

    async def interrupt():
        nonlocal review_started
        review_started = asyncio.Event()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://testserver', headers=headers) as c:
            task = asyncio.create_task(c.post(root + '/tutor', json=payload))
            await asyncio.wait_for(review_started.wait(), timeout=10)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    app = create_app(settings, model_gateway=ModelGateway(settings, transport=httpx.MockTransport(respond)))
    with TestClient(app, client=('127.0.0.1', 50120), headers=headers) as client:
        db = client.app.state.repository.database
        auth = {'X-HSC-Parent': client.post('/v1/parent/setup', json={'pin': '3297'}).json()['parent_token']}
        client.put('/v1/parent/privacy', headers=auth, json={'cloud_model_text_allowed': True}).raise_for_status()
        sid = client.post('/v1/sessions', json={'child_id': child, 'client_action_id': 'review-start'}).json()['session_id']
        root = '/v1/sessions/' + sid
        if fault.startswith('interrupt_'):
            asyncio.run(interrupt())
        response = client.post(root + '/tutor', json=payload)
        if fault in {'interrupt_first_generation', 'interrupt_second_generation'}:
            assert response.status_code == 409 and response.json()['code'] == 'TUTOR_RESULT_UNCONFIRMED'
            expected = ['teach'] if fault == 'interrupt_first_generation' else ['teach', 'check', 'teach']
            assert calls == expected
            with db.connect() as c:
                assert not c.execute('SELECT 1 FROM tutor_turn').fetchone()
                attempts = c.execute("SELECT status,error_code FROM model_call WHERE purpose='tutor_hint_level_6'").fetchall()
                assert [tuple(r) for r in attempts] == [('failed', 'TUTOR_GENERATION_INTERRUPTED')] * expected.count('teach')
            return
        if fault in {'stale_attempt', 'revoke_during_retry', 'switch_child', 'interrupt_retry', 'both_rejected'}:
            if fault in {'switch_child', 'revoke_during_retry'}:
                assert mutations == [200]
            assert response.status_code == (503 if fault == 'both_rejected' else 409), response.text
            assert calls == ['teach', 'check'] * (1 if fault in {'stale_attempt', 'switch_child'} else 2)
            with db.connect() as c:
                assert not c.execute('SELECT 1 FROM tutor_turn').fetchone()
                assert not c.execute('SELECT 1 FROM lesson_teaching_note').fetchone()
                assert not c.execute("SELECT 1 FROM model_call WHERE status NOT IN ('failed', 'completed')").fetchone()
                if fault == 'stale_attempt':
                    assert tuple(c.execute("SELECT status,attempts FROM tutor_request_reservation").fetchone()) == ('pending', 2)
            if fault == 'interrupt_retry':
                assert response.json()['code'] == 'TUTOR_RESULT_UNCONFIRMED'
                response = client.post(root + '/tutor', json=dict(payload, confirm_unknown_outcome_retry=True))
            elif fault == 'both_rejected':
                response = client.post(root + '/tutor', json=payload)
            else:
                return
        assert response.status_code == 200, response.text
        turn = response.json()
        count = 3 if fault in {'interrupt_retry', 'both_rejected'} else 1 if fault == 'stale_poll' else 2
        assert calls == ['teach', 'check'] * count
        assert turn['answer'] == generations[count - 1]
        assert turn['verification_status'] == 'same_provider_method_reviewed'
        quality = turn['output_envelope']['example_quality']
        assert quality['math_ref'] == 'B1.1' and quality['status'] == 'not_needed'
        assert client.post(root + '/tutor', json=payload).json()['turn_id'] == turn['turn_id']
        assert len(calls) == 2 * count
        with db.connect() as c:
            rows = list(c.execute("SELECT * FROM model_call WHERE session_id=? ORDER BY rowid", (sid,)))
            assert len(rows) == 2 * count
            for original, review in zip(rows[::2], rows[1::2]):
                manifest = json.loads(review['context_manifest_json'])
                assert manifest['candidate_request_id'] == original['call_id']
                assert manifest['reviews'] == ['math_method', 'teaching_quality']
                assert review['prompt_version'] == 'tutor_math_quality_v1'
                if original['call_id'] != turn['output_envelope']['request_id']:
                    assert original['verification_status'] == 'rejected'
            assert rows[-1]['call_id'] == quality['review_request_id']
            if fault == 'timeout':
                assert rows[1]['error_code'] == 'TUTOR_REVIEW_TIMEOUT'
            source = snapshot(c, session_id=sid, child_id=child, turn_id=turn['turn_id'])
            assert source['answer'] == generations[count - 1]
            assert not any(w in json.dumps(source, ensure_ascii=False) for w in generations[:count - 1])
