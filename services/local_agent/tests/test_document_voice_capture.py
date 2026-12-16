"""Owned ordinary page references through real HTTP/SQLite, synthetic OCR only."""
import base64
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import cv2
import numpy as np
from fastapi.testclient import TestClient
import pytest

from home_study_agent.app import create_app
from home_study_agent.agent_runtime import AgentRuntimeStore
from home_study_agent.document_voice_source import validate_reference
from home_study_agent.local_ocr.service import RapidOcrEngine
from home_study_agent.voice_capture_binding import normalize_question_reference, VoiceCaptureBindingError
from test_diagnostic_prompt_http import environment, start, CHILD, OTHER
from test_agent_continuation import Gateway


@pytest.fixture
def page_context(environment, monkeypatch):
    settings, db = environment
    settings = replace(settings, data_encryption_key=b'D' * 32)
    gateway = Gateway({}); gateway.configured = False
    lines = [{'text': '1. Calculate (24 + 6) x 3.', 'confidence': .99,
              'box': [[35, 90], [730, 90], [730, 155], [35, 155]]}]
    monkeypatch.setattr(RapidOcrEngine, 'recognize', lambda *a, **k: lines)
    monkeypatch.setattr(RapidOcrEngine, 'recognize_page_orientation', lambda *a, **k: lines)
    with ExitStack() as parent_lifetime:
        client = parent_lifetime.enter_context(TestClient(create_app(settings, model_gateway=gateway)))
        sid = start(client)
        with db.connect() as c:
            c.execute("UPDATE daily_session SET state='study' WHERE session_id=?", (sid,)); c.commit()
        assert client.post(f'/v1/sessions/{sid}/document-monitor/start', json={'client_action_id':'start-owned-page'}).status_code == 200
        image = np.full((260, 800, 3), 230, dtype=np.uint8)
        cv2.putText(image, 'Calculate (24 + 6) x 3', (35, 145), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 2)
        ok, encoded = cv2.imencode('.png', image); assert ok
        def save(key):
            captured = client.post(f'/v1/sessions/{sid}/document-monitor/ocr', json={
                'image_base64': base64.b64encode(encoded.tobytes()).decode(), 'client_action_id':'ocr-' + key})
            assert captured.status_code == 200, captured.text
            revision = client.post(f'/v1/sessions/{sid}/document-monitor/revisions', json={
                'artifact_id':captured.json()['artifact_id'], 'content_signature':key, 'client_action_id':'revision-' + key})
            assert revision.status_code == 200, revision.text
            return revision.json()
        original = save('ordinary-original')
        reference = {'kind':'document', 'binding':{
            'revision_id':original['revision_id'], 'artifact_id':original['artifact_id'],
            'content_sha256':original['content_sha256'], 'page_sha256':original['page_source']['sha256']}}
        parent_close_attempted = False

        def close_parent_app():
            # One handoff of the original App, not HTTP client.close(). The
            # TestClient exit consumes lifespan and joins its original portal.
            nonlocal parent_close_attempted
            assert parent_close_attempted is False, 'PARENT_APP_CLOSE_ALREADY_ATTEMPTED'
            parent_close_attempted = True
            portal, lifespan = client.portal, client.task
            owner = client.app.state.money_owner
            app_db = client.app.state.agent_orchestrator.database
            maintain_code = client.app.state.visual_capture.maintain.__func__.__code__
            def original_visual_tasks():
                return tuple(task for task in asyncio.all_tasks()
                             if getattr(task.get_coro(), 'cr_code', None) is maintain_code)
            visual_tasks = portal.call(original_visual_tasks)
            assert len(visual_tasks) == 1, 'PARENT_ORIGINAL_VISUAL_TASK_REQUIRED'
            parent_lifetime.close()
            assert client.portal is None and portal._event_loop_thread_id is None, 'PARENT_PORTAL_CLOSE_UNCONFIRMED'
            assert lifespan.done() and not lifespan.cancelled(), 'PARENT_LIFESPAN_CLOSE_UNCONFIRMED'
            assert lifespan.result(timeout=0) is None, 'PARENT_LIFESPAN_CLOSE_UNCONFIRMED'
            assert client.app.state.money_owner is owner and owner.closed is True, 'PARENT_MONEY_OWNER_CLOSE_UNCONFIRMED'
            assert all(task.done() and (task.cancelled() or task.exception() is None)
                       for task in visual_tasks), 'PARENT_VISUAL_TASK_CLOSE_UNCONFIRMED'
            assert all(task.done() for task in client.app.state.background_tasks), 'PARENT_BACKGROUND_TASK_CLOSE_UNCONFIRMED'
            assert not app_db._original_connections and not db._original_connections, 'PARENT_DATABASE_CONNECTION_CLOSE_UNCONFIRMED'
            return {'lifespan_consumed': True, 'portal_joined': True,
                    'money_owner_closed': True, 'visual_task_closed': True,
                    'background_tasks_closed': True, 'database_connections_closed': True}

        yield dict(client=client, db=db, sid=sid, settings=settings, gateway=gateway, original=original,
                   reference=reference, save=save, close_parent_app=close_parent_app)


def begin(j, key='ordinary-voice-onset', reference=None, sid=None):
    return j['client'].post(f"/v1/sessions/{sid or j['sid']}/voice/realtime/begin", json={
        'client_action_id':key, 'model_label':'synthetic-asr',
        'captured_at_ms':int(datetime.now(timezone.utc).timestamp() * 1000),
        'capture_reference':{'child_id': CHILD if sid is None else OTHER,
                             'question_reference':reference or j['reference']}})


def complete(j, key='ordinary-voice-onset', text='小知，关闭摄像头'):
    result = j['client'].post(f"/v1/sessions/{j['sid']}/voice/realtime/complete", json={
        'client_action_id':key, 'transcript':text})
    assert result.status_code == 200, result.text
    return result.json()


def test_original_page_survives_turning_page_and_runtime_restart_without_answer_authority(page_context):
    j = page_context
    with j['db'].connect() as c:
        validate_reference(c, j['sid'], CHILD, j['reference']['binding'],
                           page_source_store=j['client'].app.state.media_ai)
    accepted = begin(j)
    assert accepted.status_code == 200, accepted.text
    current = j['save']('later-ordinary-page')
    assert current['revision_id'] != j['original']['revision_id']
    original = complete(j)
    assert original['question_reference'] == j['reference']
    assert original['question_validation'] == 'valid'
    binding = j['reference']['binding']
    for action in ['submit_diagnostic_answer', 'submit_exam_answer', 'submit_pet_vocabulary_answer', 'continue_mistake_dialogue']:
        assert not AgentRuntimeStore.capture_matches_answer(original, action, binding)
    body = {'transcript':original['original_transcript'], 'voice_input_id':original['voice_input_id'],
            'client_action_id':'runtime-ordinary-page-voice', 'cloud_text_allowed':True}
    result = j['client'].post(f"/v1/sessions/{j['sid']}/agent-turn", json=body)
    assert result.status_code == 200, result.text
    turn = result.json()
    assert turn['action']['voice_input_binding']['question_reference'] == j['reference']
    j['client'].__exit__(None, None, None)
    with TestClient(create_app(j['settings'], model_gateway=j['gateway'])) as restarted:
        recovered = restarted.post(f"/v1/sessions/{j['sid']}/agent-turn", json=body)
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()['agent_turn_id'] == turn['agent_turn_id']
        assert recovered.json()['action']['voice_input_binding']['question_reference'] == j['reference']
    with j['db'].connect() as c:
        assert json.loads(c.execute('SELECT question_reference_json FROM voice_capture_binding WHERE voice_input_id=?',
                                   (original['voice_input_id'],)).fetchone()[0]) == j['reference']
        assert c.execute('SELECT count(*) FROM diagnostic_attempt').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM mistake_case').fetchone()[0] == 0
    assert not j['gateway'].requests


@pytest.mark.parametrize('change', ['text', 'page_hash', 'deleted', 'artifact_owner', 'revision_owner', 'corrupt_original'])
def test_changed_original_is_preserved_as_stale_not_replaced_by_latest(page_context, change):
    j = page_context
    accepted = begin(j)
    assert accepted.status_code == 200, accepted.text
    with j['db'].connect() as c:
        if change == 'text':
            c.execute("UPDATE capture_artifact SET extracted_text='different problem' WHERE artifact_id=?", (j['original']['artifact_id'],))
        elif change == 'page_hash':
            row = c.execute('SELECT details_json FROM capture_artifact WHERE artifact_id=?', (j['original']['artifact_id'],)).fetchone()
            value = json.loads(row[0]); value['page_source']['sha256'] = '0' * 64
            c.execute('UPDATE capture_artifact SET details_json=? WHERE artifact_id=?', (json.dumps(value), j['original']['artifact_id']))
        elif change == 'deleted':
            c.execute('UPDATE capture_artifact SET local_path=NULL WHERE artifact_id=?', (j['original']['artifact_id'],))
        elif change == 'artifact_owner':
            c.execute('UPDATE capture_artifact SET child_id=? WHERE artifact_id=?', (OTHER, j['original']['artifact_id']))
        elif change == 'revision_owner':
            c.execute('UPDATE document_page_revision SET child_id=? WHERE revision_id=?', (OTHER, j['original']['revision_id']))
        else:
            path = c.execute('SELECT local_path FROM capture_artifact WHERE artifact_id=?', (j['original']['artifact_id'],)).fetchone()[0]
            Path(path).write_bytes(b'HSC1' + b'broken-ciphertext' * 4)
        c.commit()
    saved = complete(j)
    assert saved['question_reference'] == j['reference']
    assert saved['question_validation'] == 'stale'
    assert saved['original_transcript'] == '小知，关闭摄像头'


def test_runtime_rechecks_original_bytes_after_completed_speech(page_context):
    j = page_context
    assert begin(j).status_code == 200
    saved = complete(j)
    assert saved['question_validation'] == 'valid'
    with j['db'].connect() as c:
        path = c.execute('SELECT local_path FROM capture_artifact WHERE artifact_id=?', (j['original']['artifact_id'],)).fetchone()[0]
    Path(path).write_bytes(b'HSC1' + b'broken-ciphertext' * 4)
    result = j['client'].post(f"/v1/sessions/{j['sid']}/agent-turn", json={
        'transcript':saved['original_transcript'], 'voice_input_id':saved['voice_input_id'],
        'client_action_id':'runtime-corrupt-original-after-speech', 'cloud_text_allowed':True})
    assert result.status_code == 200, result.text
    assert result.json()['action']['voice_input_binding']['question_validation'] == 'stale'
    assert not j['gateway'].requests


def test_natural_help_reads_the_frozen_page_not_latest_and_does_not_export_ocr(page_context):
    j = page_context
    quote = '刚才这道题我卡住了，能陪我理一理吗'
    j['gateway'].configured = True
    j['gateway'].output = {'role':'control', 'control':'document.review', 'quote':quote, 'confidence':.95}
    assert begin(j).status_code == 200
    voice = complete(j, text=quote)
    latest = j['save']('next-page-while-thinking')
    turn_response = j['client'].post(f"/v1/sessions/{j['sid']}/agent-turn", json={
        'transcript':quote,'voice_input_id':voice['voice_input_id'],
        'client_action_id':'original-document-natural-help','cloud_text_allowed':True})
    assert turn_response.status_code == 200, turn_response.text
    turn = turn_response.json()
    assert turn['action']['type'] == 'control_document_monitor' and turn['action']['command'] == 'review'
    source = j['client'].get(f"/v1/sessions/{j['sid']}/agent-turns/{turn['agent_turn_id']}/document-source")
    assert source.status_code == 200, source.text
    assert source.json()['revision_id'] == j['original']['revision_id'] != latest['revision_id']
    assert source.headers['cache-control'] == 'no-store'
    assert turn['requires_control_admission'] is True
    admission = j['client'].post(f"/v1/sessions/{j['sid']}/agent-turns/{turn['agent_turn_id']}/control-admission")
    assert admission.status_code == 200 and admission.json()['status'] == 'admitted', admission.text
    output = {'artifact_id': j['original']['artifact_id'], 'revision_id': j['original']['revision_id'],
              'page_status': source.json()['page_status'], 'response_text':'原页已读取，尚未讲解或评分。'}
    receipt = {'capability':'document.monitor_control', 'execution_location':'client_device_bridge',
        'action_type':'control_document_monitor', 'status':'completed',
        'completed_at':datetime.now(timezone.utc).isoformat(), 'output':output}
    body = {'final_response':output['response_text'], 'tool_status':'completed',
            'result':{'execution_receipt':receipt, 'client_bridge_receipt':deepcopy(receipt)}}
    wrong = deepcopy(body)
    for value in wrong['result'].values():
        value['output']['revision_id'] = latest['revision_id']
        value['output']['artifact_id'] = latest['artifact_id']
    assert j['client'].put(f"/v1/agent-turns/{turn['agent_turn_id']}/outcome", json=wrong).status_code == 409
    unsaved = j['client'].put(f"/v1/agent-turns/{turn['agent_turn_id']}/outcome", json=body)
    assert unsaved.status_code == 409
    assert unsaved.json()['code'] == 'DEVICE_RECEIPT_DOCUMENT_REVIEW_NOT_SAVED'
    review = {'artifactId': j['original']['artifact_id'], 'text': j['original']['extracted_text'],
              'status': 'uncertain' if j['original']['review_required'] else 'needs_confirmation',
              'createdAt': j['original']['created_at']}
    stored = j['client'].put(f"/v1/sessions/{j['sid']}/drafts/study", json={
        'payload':{'question':'', 'tutor_ocr_review':review, 'tutor_ocr_review_text':review['text']}})
    assert stored.status_code == 200, stored.text
    for key, value in [('artifactId', latest['artifact_id']), ('text', 'not the original text'), ('status', 'confirmed')]:
        changed = {**review, key:value}
        assert j['client'].put(f"/v1/sessions/{j['sid']}/drafts/study", json={
            'payload':{'tutor_ocr_review':changed,'tutor_ocr_review_text':review['text']}}).status_code == 200
        refused = j['client'].put(f"/v1/agent-turns/{turn['agent_turn_id']}/outcome", json=body)
        assert refused.status_code == 409 and refused.json()['code'] == 'DEVICE_RECEIPT_DOCUMENT_REVIEW_NOT_SAVED'
    assert j['client'].put(f"/v1/sessions/{j['sid']}/drafts/study", json={
        'payload':{'question':'','tutor_ocr_review':review,'tutor_ocr_review_text':review['text']}}).status_code == 200
    finished = j['client'].put(f"/v1/agent-turns/{turn['agent_turn_id']}/outcome", json=body)
    assert finished.status_code == 200, finished.text
    assert finished.json()['tool_status'] == 'completed'
    assert len(j['gateway'].requests) == 1
    request = j['gateway'].requests[0]
    payload = json.loads(request.messages[-1]['content'])
    assert set(payload) == {'transcript','state'}
    assert payload['state']['has_frozen_document_page'] is True
    assert all(type(v) is bool for v in payload['state'].values())
    serialized = json.dumps([request.messages, request.context_manifest, request.evidence_refs], ensure_ascii=False)
    for private in [j['original']['extracted_text'], *j['reference']['binding'].values(), j['sid'], CHILD]:
        assert private not in serialized
    j['client'].__exit__(None, None, None)
    with TestClient(create_app(j['settings'], model_gateway=j['gateway'])) as restarted:
        j['client'] = restarted
        recovered = restarted.get(f"/v1/sessions/{j['sid']}/agent-turns/{turn['agent_turn_id']}/document-source")
        assert recovered.status_code == 200, recovered.text
        assert recovered.json()['revision_id'] == j['original']['revision_id']
        workspace = restarted.get(f"/v1/sessions/{j['sid']}")
        assert workspace.status_code == 200, workspace.text
        study = workspace.json()['drafts']['study']['payload']
        assert study['tutor_ocr_review'] == review
        with j['db'].connect() as c:
            path = c.execute('SELECT local_path FROM capture_artifact WHERE artifact_id=?', (j['original']['artifact_id'],)).fetchone()[0]
        Path(path).write_bytes(b'HSC1' + b'broken-ciphertext' * 4)
        assert j['client'].get(f"/v1/sessions/{j['sid']}/agent-turns/{turn['agent_turn_id']}/document-source").status_code == 409
        assert len(j['gateway'].requests) == 1


def test_quote_from_frozen_ocr_is_not_exported_for_control_classification(page_context):
    j = page_context
    quote = '这页上的 ' + j['original']['extracted_text'] + ' 该怎么理解？'
    j['gateway'].configured = True
    j['gateway'].output = {'role':'control','control':'document.review','quote':quote,'confidence':.95}
    assert begin(j).status_code == 200
    voice = complete(j, text=quote)
    reply = j['client'].post(f"/v1/sessions/{j['sid']}/agent-turn", json={
        'transcript':quote,'voice_input_id':voice['voice_input_id'],
        'client_action_id':'ocr-quote-stays-local','cloud_text_allowed':True})
    assert reply.status_code == 200, reply.text
    assert not j['gateway'].requests
    assert reply.json()['action']['voice_input_binding']['question_reference'] == j['reference']
    with j['db'].connect() as c:
        assert c.execute('SELECT transcript FROM voice_input WHERE voice_input_id=?', (voice['voice_input_id'],)).fetchone()[0] == quote
        assert c.execute('SELECT count(*) FROM diagnostic_attempt').fetchone()[0] == 0


def test_foreign_child_cannot_bind_the_other_original_at_onset(page_context):
    j = page_context
    with j['db'].connect() as c:
        c.execute("UPDATE daily_session SET status='completed',state='completed' WHERE session_id=?", (j['sid'],)); c.commit()
    sid = start(j['client'], child=OTHER, action='start-other-page-owner')
    response = begin(j, sid=sid)
    assert response.status_code == 409, response.text
    with j['db'].connect() as c:
        assert c.execute('SELECT count(*) FROM voice_capture_binding').fetchone()[0] == 0


@pytest.mark.parametrize('bad', [None, '', 'x' * 64, 'A' * 64, '0' * 63, 1])
def test_document_content_hash_is_exact_not_an_arbitrary_version(bad):
    source = {'kind':'document', 'binding':{'revision_id':'r', 'artifact_id':'a',
        'content_sha256':bad, 'page_sha256':'0' * 64}}
    with pytest.raises(VoiceCaptureBindingError, match='VOICE_CAPTURE_QUESTION_INVALID'):
        normalize_question_reference(source)


def test_selected_local_question_is_read_and_receipted_after_cloud_transport_timeout(page_context):
    j=page_context; sid=j['sid']; client=j['client']
    from home_study_agent.document_vision import PRIVACY_GATE_VERSION
    # Inject only a synthetic transport-failure receipt. The OCR job, encrypted
    # original, child, page binding, ASR turn, durable draft and outcome are real.
    with j['db'].connect() as c:
        artifact=j['original']['artifact_id']
        details=json.loads(c.execute('SELECT details_json FROM capture_artifact WHERE artifact_id=?',(artifact,)).fetchone()[0])
        details['cloud_vision_fallback']=dict(status='blocked',reason='DOCUMENT_VISION_TIMEOUT',
            privacy=dict(gate_version=PRIVACY_GATE_VERSION,original_frame_uploaded=False,
                raw_image_stored=False,video_uploaded=False,transmission_attempted=True,
                provider_response_received=False,uploaded=None),
            provenance=dict(source='qwen_vl',local_text_preserved=True))
        c.execute('UPDATE capture_artifact SET details_json=? WHERE artifact_id=?',(json.dumps(details),artifact))
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=1 WHERE singleton_id=1')
        c.commit()
    quote='帮我读第一题，我卡在这一步'
    j['gateway'].configured=True
    j['gateway'].output={'role':'control','control':'document.review','quote':quote,'confidence':.95}
    assert begin(j).status_code==200
    voice=complete(j,text=quote)
    reply=client.post(f'/v1/sessions/{sid}/agent-turn',json=dict(transcript=quote,
        voice_input_id=voice['voice_input_id'],client_action_id='selected-local-question',cloud_text_allowed=True))
    assert reply.status_code==200,reply.text
    turn=reply.json(); tid=turn['agent_turn_id']
    assert turn['action'].get('command')=='review'
    page=client.get(f'/v1/sessions/{sid}/agent-turns/{tid}/document-source').json()
    assert page['observed_question_selection']=='selected' and page['page_status']=='text_available'
    selected=page['selected_observed_question']
    assert selected['number']==1 and not page['cloud_transmission_allowed'] and not page['mastery_update_allowed']
    assert client.post(f'/v1/sessions/{sid}/agent-turns/{tid}/control-admission').json()['status']=='admitted'
    msg='已读回你开口时选的题。'
    output=dict(artifact_id=artifact,revision_id=j['original']['revision_id'],
                page_status='text_available',response_text=msg,observed_question_selection='selected')
    receipt=dict(capability='document.monitor_control',execution_location='client_device_bridge',
        action_type='control_document_monitor',status='completed',completed_at=datetime.now(timezone.utc).isoformat(),output=output)
    body=dict(final_response=msg,tool_status='completed',result=dict(execution_receipt=receipt,client_bridge_receipt=deepcopy(receipt)))
    review=dict(artifactId=artifact,text=selected['question_text'],createdAt=j['original']['created_at'],
                status='needs_confirmation',observedQuestionId='not-this-occurrence')
    for observed_id,expected in [('not-this-occurrence',409),(selected['occurrence_id'],200)]:
        review['observedQuestionId']=observed_id
        assert client.put(f'/v1/sessions/{sid}/drafts/study',json={'payload':{
            'question':'','tutor_ocr_review':review,'tutor_ocr_review_text':review['text']}}).status_code==200
        actual=client.put(f'/v1/agent-turns/{tid}/outcome',json=body)
        assert actual.status_code==expected,actual.text
    # Changing the permission must hide the question on subsequent reads.
    with j['db'].connect() as c:
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0 WHERE singleton_id=1')
        c.commit()
    again=client.get(f'/v1/sessions/{sid}/agent-turns/{tid}/document-source').json()
    assert again['page_status']=='blocked' and 'selected_observed_question' not in again


@pytest.mark.parametrize(('phase', 'text', 'label'), [
    ('study', '小知，帮我讲一下第七题。', '第7题'),
    ('homework_capture', '第七题第二问', '第7题第2问'),
    ('plan_review', '第７题（２）怎么做？', '第7题第2问'),
])
def test_numbered_voice_without_a_frozen_page_never_reuses_current_ocr(page_context, phase, text, label):
    j = page_context
    sid = j['sid']
    client = j['client']
    with j['db'].connect() as c:
        c.execute("UPDATE daily_session SET state=? WHERE session_id=?", (phase, sid))
        c.execute("UPDATE capture_artifact SET status='quality_warning',local_path=NULL WHERE artifact_id=?",
                  (j['original']['artifact_id'],))
        c.execute("UPDATE privacy_preference SET cloud_model_text_allowed=1 WHERE singleton_id=1")
        c.commit()
    j['gateway'].configured = True
    onset = client.post(f'/v1/sessions/{sid}/voice/realtime/begin', json={
        'client_action_id':'ordinary-voice-onset', 'model_label':'synthetic-asr',
        'captured_at_ms':int(datetime.now(timezone.utc).timestamp() * 1000),
        'capture_reference':{'child_id':CHILD}})
    assert onset.status_code == 200, onset.text
    voice = complete(j, text=text)
    payload = dict(transcript=text, voice_input_id=voice['voice_input_id'],
                   client_action_id='clarify-unbound-number', cloud_text_allowed=True)
    response = client.post(f'/v1/sessions/{sid}/agent-turn', json=payload)
    assert response.status_code == 200, response.text
    turn = response.json()
    action = turn['action']
    assert action.get('source') == 'numbered_page_clarification', (turn['intent'], action.get('type'), action.get('source'))
    assert action['type'] == 'none' and action['local_only'] and not action['cloud_transmission_allowed']
    assert not action['mastery_update_allowed'] and not action['independent_evidence']
    assert label in turn['response_text'] and '哪一题' not in turn['response_text']
    assert turn['response_text'].count('？') == 1 and 'Calculate' not in turn['response_text']
    assert not j['gateway'].requests
    assert client.post(f'/v1/sessions/{sid}/agent-turn', json=payload).json()['agent_turn_id'] == turn['agent_turn_id']
    with j['db'].connect() as c:
        saved = c.execute('SELECT response_text FROM agent_turn WHERE agent_turn_id=?', (turn['agent_turn_id'],)).fetchone()
        assert saved[0] == turn['response_text']
        assert c.execute('SELECT count(*) FROM diagnostic_attempt').fetchone()[0] == 0


@pytest.mark.parametrize('blocked', [False, True])
def test_frozen_subquestion_returns_only_a_locator_hint_and_completes_without_a_tutor_draft(page_context, blocked):
    j = page_context
    sid, client, message = j['sid'], j['client'], '帮我讲第七题第二问'
    if not blocked:
        with j['db'].connect() as c:
            c.execute("""UPDATE capture_artifact SET details_json=json_remove(details_json,'$.cloud_vision_fallback')
                WHERE artifact_id=?""", (j['original']['artifact_id'],))
            c.commit()
    j['gateway'].configured = True
    j['gateway'].output = {'role':'control', 'control':'document.review', 'quote':message, 'confidence':.95}
    assert begin(j).status_code == 200
    voice = complete(j, text=message)
    reply = client.post(f'/v1/sessions/{sid}/agent-turn', json=dict(transcript=message, cloud_text_allowed=True,
        voice_input_id=voice['voice_input_id'], client_action_id='subquestion-clarification'))
    assert reply.status_code == 200, reply.text
    turn = reply.json()
    assert turn['action'].get('command') == 'review', (turn['intent'], turn['action'].get('source'))
    tid = turn['agent_turn_id']
    page = client.get(f'/v1/sessions/{sid}/agent-turns/{tid}/document-source').json()
    assert page['observed_question_selection'] == 'ambiguous'
    assert page['observed_question_clarification'] == dict(number=7, part=2, example=False, reason='blocked' if blocked else 'incomplete')
    assert 'selected_observed_question' not in page and page['local_only']
    assert client.post(f'/v1/sessions/{sid}/agent-turns/{tid}/control-admission').json()['status'] == 'admitted'
    response = ('第7题第2问的题面我暂时核对不了，你能把题干读给我听吗？' if blocked else
                '第7题第2问的条件我还没看全，你能把题干和第2问一起读给我听吗？')
    output = dict(artifact_id=page['artifact_id'], revision_id=page['revision_id'], page_status=page['page_status'],
                  response_text=response, observed_question_selection='ambiguous')
    receipt = dict(capability='document.monitor_control', execution_location='client_device_bridge',
        action_type='control_document_monitor', status='completed', completed_at=datetime.now(timezone.utc).isoformat(), output=output)
    outcome = client.put(f'/v1/agent-turns/{tid}/outcome', json=dict(final_response=response, tool_status='completed',
        result=dict(execution_receipt=receipt, client_bridge_receipt=deepcopy(receipt))))
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()['response_text'] == response
    with j['db'].connect() as c:
        assert c.execute('SELECT count(*) FROM diagnostic_attempt').fetchone()[0] == 0
        assert c.execute('SELECT count(*) FROM tutor_turn').fetchone()[0] == 0
    if not blocked:
        stem = '题目是长方形长12厘米，宽8厘米，周长是多少？'
        oral = _native_spoken(j, stem, 'supplement', reference=j['reference'])
        assert oral['action']['type'] == 'ask_tutor', (oral['intent'], oral['action'].get('source'))
        assert '第7题第2问' in oral['action']['question'] and stem in oral['action']['question']
        assert not oral['action'].get('ocr_confirmation_id') and 'Calculate' not in oral['action']['question']


def test_valid_voice_answer_keeps_original_diagnostic_even_with_a_visible_worksheet(page_context):
    from test_diagnostic_prompt_http import prepare, binding, answer
    j = page_context
    sid, client = j['sid'], j['client']
    prompt = prepare(client, sid)['prompt']
    bound = {'kind': 'diagnostic', 'binding': binding(prompt)}
    assert begin(j, reference=bound).status_code == 200
    voice = complete(j, text='12')
    response = client.post(f'/v1/sessions/{sid}/agent-turn', json=dict(transcript='12',
        voice_input_id=voice['voice_input_id'], client_action_id='answer-bound-diagnostic', cloud_text_allowed=False))
    assert response.status_code == 200, response.text
    turn = response.json()
    assert turn['action']['type'] == 'submit_diagnostic_answer', turn['intent']
    assert turn['action']['diagnostic_prompt_id'] == prompt['prompt_id']
    assert turn['action']['voice_input_binding']['question_reference'] == bound
    outcome = answer(client, sid, prompt, authorized_turn_id=turn['agent_turn_id'])
    assert outcome.status_code == 200, outcome.text
    assert outcome.json()['attempt']['submitted_answer'] == '12'


def test_native_manual_numbered_request_is_not_orphaned_or_exported_again_on_reconnect(page_context):
    from home_study_agent.realtime_native_input import record_native_input
    from home_study_agent.realtime_native_context import load_native_context
    from home_study_agent.realtime_capability_tools import RealtimeCapabilityTools
    from home_study_agent.voice_capture_binding import VoiceCaptureBindingService
    j = page_context
    sid, client = j['sid'], j['client']
    with j['db'].connect() as c:
        c.execute("UPDATE privacy_preference SET cloud_audio_allowed=1,cloud_model_text_allowed=1 WHERE singleton_id=1")
        c.commit()
    text = '第七题第二问'
    captures = VoiceCaptureBindingService(j['db'], page_source_store=client.app.state.media_ai)
    voice = record_native_input(captures,sid,dict(version=1,local_input_id='numbered-manual',transcript=text,
        captured_at_ms=int(datetime.now(timezone.utc).timestamp() * 1000), capture_reference={'child_id':CHILD}),
        authorize=lambda *a: True)
    def context():
        runtime = RealtimeCapabilityTools(j['db'], page_source_store=client.app.state.media_ai)
        return load_native_context(runtime, sid, authorize=lambda *a: True)
    assert context()['pending_inputs'][0]['voice_input_id'] == voice['voice_input_id']
    j['gateway'].configured = True
    response = client.post(f'/v1/sessions/{sid}/agent-turn', json=dict(transcript=text,
        voice_input_id=voice['voice_input_id'], client_action_id='native-page-request', cloud_text_allowed=True))
    assert response.status_code == 200, response.text
    turn = response.json()
    assert turn['action']['source'] == 'numbered_page_clarification'
    assert turn['action']['voice_input_id'] == voice['voice_input_id']
    assert '第7题第2问' in turn['response_text']
    assert not j['gateway'].requests
    recovered = context()
    assert not recovered['pending_inputs'] and not recovered['recent_dialogue']

def _native_spoken(j, text, key, reference=None, *, shift_ms=0):
    from home_study_agent.realtime_native_input import record_native_input
    from home_study_agent.voice_capture_binding import VoiceCaptureBindingService
    sid, client = j['sid'], j['client']
    with j['db'].connect() as c:
        c.execute("UPDATE privacy_preference SET cloud_audio_allowed=1,cloud_model_text_allowed=1 WHERE singleton_id=1")
        c.commit()
    captures = VoiceCaptureBindingService(j['db'], page_source_store=client.app.state.media_ai)
    ref = {'child_id': CHILD}
    if reference:
        ref.update(question_reference=reference)
    voice = record_native_input(captures, sid, dict(version=1, local_input_id=key, transcript=text,
        captured_at_ms=int(datetime.now(timezone.utc).timestamp()*1000) + shift_ms, capture_reference=ref),
        authorize=lambda *a: True)
    payload = dict(transcript=text, voice_input_id=voice['voice_input_id'], client_action_id='oral-'+key, cloud_text_allowed=True)
    response = client.post(f'/v1/sessions/{sid}/agent-turn', json=payload)
    assert response.status_code == 200, response.text
    turn = response.json()
    assert client.post(f'/v1/sessions/{sid}/agent-turn', json=payload).json()['agent_turn_id'] == turn['agent_turn_id']
    return turn


def _ask_seventh(j):
    first = _native_spoken(j, '帮我讲第七题第二问', 'locator')
    assert first['action']['source'] == 'numbered_page_clarification'
    complete = j['client'].put(f"/v1/agent-turns/{first['agent_turn_id']}/outcome",
        json=dict(final_response=first['response_text'], tool_status='completed'))
    assert complete.status_code == 200, complete.text


def test_following_spoken_stem_routes_to_tutor_once_with_number_without_grading_or_ocr(page_context):
    from home_study_agent.realtime_native_context import load_native_context
    from home_study_agent.realtime_capability_tools import RealtimeCapabilityTools
    j = page_context
    j['gateway'].configured = True
    _ask_seventh(j)
    question = '小明走了1000米，用了5分钟，平均每分钟走多少米？'
    oral = _native_spoken(j, question, 'full-stem')
    action = oral['action']
    assert action['type'] == 'ask_tutor', (oral['intent'], action.get('source'))
    assert '第7题第2问' in action['question'] and question in action['question']
    assert action['hint_level'] == 1
    assert 'Calculate' not in action['question']
    assert not action.get('ocr_confirmation_id') and not action.get('tutor_followup_binding')
    assert action['independent_evidence'] is False and action['mastery_update_allowed'] is False
    runtime = RealtimeCapabilityTools(j['db'], page_source_store=j['client'].app.state.media_ai)
    assert not load_native_context(runtime, j['sid'], authorize=lambda *a: True)['pending_inputs']
    with j['db'].connect() as c:
        assert c.execute('SELECT count(*) FROM diagnostic_attempt').fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM agent_turn WHERE transcript=?", (question,)).fetchone()[0] == 1
    j['gateway'].output = {'blackboard': {'title': '求每分钟的路程', 'segments': [
        {'narration': '先找到总路程和时间。', 'blocks': [{'kind': 'text', 'text': '总路程和时间'}]},
        {'narration': '要平均分成几份？', 'blocks': [{'kind': 'question', 'text': '要分成几份？'}]},
        {'narration': '直接写出结果是200。', 'blocks': [{'kind': 'text', 'text': '结果是200。'}]}]}}
    path = f"/v1/sessions/{j['sid']}/tutor"
    body = dict(subject=action['subject'], question=action['question'], hint_level=action['hint_level'],
                client_action_id='oral-tutor-complete')
    result = j['client'].post(path, json=body)
    assert result.status_code == 200, result.text
    assert j['client'].post(path, json=body).json()['turn_id'] == result.json()['turn_id']
    assert '几份' in result.json()['answer']
    assert '结果是200' not in result.json()['answer']
    with j['db'].connect() as c:
        assert c.execute("SELECT question FROM tutor_turn WHERE turn_id=?", (result.json()['turn_id'],)).fetchone()[0] == action['question']


@pytest.mark.parametrize('first,last', [
    ('题目是果园里有八棵苹果树和四棵梨树。', '第二问是苹果树比梨树多多少棵？'),
    ('小明走了1000米，用了5分钟。', '求速度。'),
    ('小明走了1000米，用了5分钟。', '速度。'),
    ('小明走了1000米，用了5分钟。', '要求速度'),
    ('小明走了1000米，用了5分钟。', '是求速度'),
    ('题目是小明走了一千米，用了五分钟。', '应该除什么？'),
    ('小明走了一千米，用了五分钟。', '平均每分钟走多少米？'),
])
def test_partial_spoken_stem_keeps_only_childs_own_conditions_and_number(page_context,first,last):
    j = page_context
    _ask_seventh(j)
    clarified = _native_spoken(j, first, 'conditions')
    assert clarified['action'].get('source') == 'numbered_page_clarification'
    assert '第7题第2问' in clarified['response_text']
    done = j['client'].put(f"/v1/agent-turns/{clarified['agent_turn_id']}/outcome",
        json=dict(final_response=clarified['response_text'], tool_status='completed'))
    assert done.status_code == 200, done.text
    turn = _native_spoken(j, last, 'end')
    assert turn['action']['type'] == 'ask_tutor'
    assert all(s in turn['action']['question'] for s in ('第7题第2问', first, last))
    assert '。，' not in turn['action']['question']


@pytest.mark.parametrize('goal,facts', [
    ('求速度。', '小明走了1000米用了5分钟。'),
    ('平均每分钟走多少米？', '小明走了一千米，用了五分钟。'),
    ('题目问的是周长。', '长8米宽6米'),
    ('要求面积', '长8米，宽6米。'),
])
def test_spoken_goal_first_waits_for_childs_conditions_not_unread_page(page_context, goal, facts):
    j = page_context
    _ask_seventh(j)
    reply = _native_spoken(j, goal, 'spoken-goal')
    assert reply['action']['type'] == 'none'
    assert reply['action'].get('awaiting_spoken_conditions') is True
    assert not reply['action'].get('awaiting_spoken_goal')
    assert '第7题第2问' in reply['response_text'] and '条件' in reply['response_text']
    assert not j['gateway'].requests
    done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
        json=dict(final_response=reply['response_text'], tool_status='completed'))
    assert done.status_code == 200
    action = _native_spoken(j, facts, 'spoken-facts')['action']
    assert action['type'] == 'ask_tutor' and action['subject'] == '数学'
    assert action['question'] == '第7题第2问（口述）\n' + facts + ('' if facts.endswith('。') else '，') + goal
    assert not action.get('ocr_confirmation_id') and action['independent_evidence'] is False
    assert action['mastery_update_allowed'] is False


@pytest.mark.parametrize('next_words', [
    '说错了，是求时间。', '第八题长8米宽6米。', '小明走了1000米。', '长8米，宽6米，求面积。', '今天几时睡觉？',
])
def test_goal_first_never_fills_from_wrong_target_or_insufficient_facts(page_context, next_words):
    j = page_context
    _ask_seventh(j)
    reply = _native_spoken(j, '求速度', 'spoken-goal')
    assert reply['action'].get('awaiting_spoken_conditions')
    done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
        json=dict(final_response=reply['response_text'], tool_status='completed'))
    assert done.status_code == 200
    outcome = _native_spoken(j, next_words, 'next-utterance')
    assert '求速度' not in outcome['action'].get('question', '')
    if '说错了' in next_words:
        assert '改好' in outcome['response_text']
        assert not outcome['action'].get('awaiting_spoken_conditions')


@pytest.mark.parametrize('last', ['用了5分钟。', '第8题用了5分钟', '我读错了，走了800米。', '走了1000米。', '小明跑了800米，用了4分钟。'])
def test_goal_then_two_short_utterances_use_only_current_child_facts(page_context, last):
    j = page_context
    _ask_seventh(j)
    for key, text in [('goal','求速度'), ('distance','小明走了1000米。')]:
        reply = _native_spoken(j, text, key)
        assert reply['action'].get('awaiting_spoken_conditions')
        assert reply['action']['type'] == 'none' and not j['gateway'].requests
        done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
            json=dict(final_response=reply['response_text'], tool_status='completed'))
        assert done.status_code == 200
    action = _native_spoken(j, last, 'last-phrase')['action']
    if last.startswith('用了'):
        assert action['question'] == '第7题第2问（口述）\n小明走了1000米。用了5分钟。求速度'
        assert action['mastery_update_allowed'] is False
    else:
        assert '1000米' not in action.get('question','')
        if last.startswith('小明跑'):
            assert action['question'] == '第7题第2问（口述）\n小明跑了800米，用了4分钟。求速度'
        else:
            assert action.get('source') != 'numbered_page_dictation'


def _continue_oral(j, phrases):
    _ask_seventh(j)
    for index, text in enumerate(phrases):
        reply = _native_spoken(j, text, f'fragment-{index}')
        assert reply['action'].get('source') == 'numbered_page_clarification'
        assert reply['action']['type'] == 'none' and not j['gateway'].requests
        done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
            json=dict(final_response=reply['response_text'], tool_status='completed'))
        assert done.status_code == 200
    return reply


@pytest.mark.parametrize('phrases,last', [
    (['求速度', '小明走了1000米。'], '走了八百米。'),
    (['求速度', '小明走了1000米。'], '走了一千米。'),
    (['求速度'], '第一段走了一千米，第二段走了800米。'),
    (['小明走了1000米，又走了800米。'], '平均每分钟走多少米？'),
    (['题目问的是周长。'], '带了5元，买了8本。'),
])
def test_fragmented_goal_checks_evidence_before_tutor(page_context, phrases, last):
    j = page_context
    _continue_oral(j, phrases)
    reply = _native_spoken(j, last, 'not-a-match')
    assert reply['action'].get('source') == 'numbered_page_clarification'
    assert reply['action']['type'] == 'none' and not j['gateway'].requests
    assert '第7题第2问' in reply['response_text']
    assert not reply['action']['mastery_update_allowed']


@pytest.mark.parametrize('phrases,last', [
    (['小明走了1000米。','用了五分钟。'], '求速度。'),
    (['小明走了1000米。','求速度。'], '用了五分钟。'),
    (['长方形的长是8厘米。', '宽是5厘米。'], '求面积。'),
])
def test_reading_one_fact_before_goal_does_not_lose_the_first_clause(page_context, phrases, last):
    j = page_context
    _continue_oral(j, phrases)
    action = _native_spoken(j, last, 'close-question')['action']
    assert action.get('source') == 'numbered_page_dictation'
    assert action['type'] == 'ask_tutor' and not action['mastery_update_allowed']
    assert all(action['question'].count(phrase)==1 for phrase in ['第7题第2问', *phrases, last])


@pytest.mark.parametrize('last', ['为什么要用1000米除以5分钟？', '帮我计时5分钟，再休息10分钟。'])
def test_two_numbers_in_unrelated_speech_do_not_supply_missing_facts(page_context, last):
    j = page_context
    _continue_oral(j, ['求速度'])
    action = _native_spoken(j, last, 'unrelated')['action']
    assert action.get('source') != 'numbered_page_dictation'
    assert '第7题第2问' not in action.get('question','')


@pytest.mark.parametrize('change', ['first_source','second_source','another_page','another_question'])
def test_split_facts_do_not_cross_revised_or_superseded_inputs(page_context, change):
    j = page_context
    _continue_oral(j, ['小明走了1000米。', '用了5分钟。'])
    if change in ('first_source', 'second_source'):
        with j['db'].connect() as c:
            previous = '小明走了1000米。' if change=='first_source' else '用了5分钟。'
            assert c.execute("UPDATE voice_input SET transcript='原输入已更正' WHERE session_id=? AND transcript=?",
                             (j['sid'], previous)).rowcount == 1
            c.commit()
    action = _native_spoken(j, '第8题求速度' if change=='another_question' else '求速度', 'new-goal',
                            reference=j['reference'] if change=='another_page' else None)['action']
    assert action.get('source') != 'numbered_page_dictation'
    assert '1000米' not in action.get('question', '') and '5分钟' not in action.get('question','')


def test_corrected_quantities_require_new_stem_without_reusing_old_conditions(page_context):
    j = page_context
    _ask_seventh(j)
    for key, text in [('first', '小明走了1000米用了5分钟。'), ('repair', '我说错了，是1200米，求速度。')]:
        reply = _native_spoken(j, text, key)
        assert reply['action']['source'] == 'numbered_page_clarification'
        assert reply['action']['awaiting_spoken_goal'] == (key == 'first')
        assert reply['action']['type'] == 'none'
        done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
            json=dict(final_response=reply['response_text'], tool_status='completed'))
        assert done.status_code == 200, done.text
    corrected = '小明走了1200米用了6分钟求速度'
    action = _native_spoken(j, corrected, 'corrected')['action']
    assert action['type'] == 'ask_tutor' and action['subject'] == '数学'
    assert '第7题第2问' in action['question'] and corrected in action['question']
    assert '1000米' not in action['question'] and '5分钟' not in action['question']


def test_ordinary_bedtime_question_does_not_take_previous_conditions(page_context):
    j = page_context
    _ask_seventh(j)
    reply = _native_spoken(j, '小明走了1000米用了5分钟。', 'facts')
    done = j['client'].put(f"/v1/agent-turns/{reply['agent_turn_id']}/outcome",
        json=dict(final_response=reply['response_text'], tool_status='completed'))
    assert done.status_code == 200, done.text
    action = _native_spoken(j, '今天几时睡觉？', 'bedtime')['action']
    assert action.get('source') != 'numbered_page_dictation'
    assert '1000米' not in action.get('question', '')


@pytest.mark.parametrize('change', ['page','phase','expired','other_question','command','unrelated'])
def test_clarified_number_never_crosses_a_changed_owner_or_expired_turn(page_context,change):
    j = page_context
    _ask_seventh(j)
    speech = '题目是长方形长12厘米宽6厘米，周长是多少？'
    reference = None
    if change == 'page':
        reference = j['reference']
    if change == 'command':
        speech = '请打开错题本。'
    if change == 'unrelated':
        speech = '今天我们换个问题，为什么月亮有圆缺？'
    if change == 'other_question':
        speech = '第八题是长方形长12厘米宽6厘米，周长是多少？'
    if change in ('phase','expired'):
        with j['db'].connect() as c:
            if change == 'phase':
                c.execute("UPDATE daily_session SET state='plan_review' WHERE session_id=?", (j['sid'],))
            else:
                c.execute("UPDATE agent_turn SET completed_at='2001-05-01T00:00:00+00:00' WHERE session_id=?", (j['sid'],))
            c.commit()
    action = _native_spoken(j, speech, 'other', reference=reference)['action']
    assert action.get('source') != 'numbered_page_dictation'
    assert '第7题第2问' not in action.get('question','')
