import base64
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import socket

import httpx
import pytest
from PIL import Image

from home_study_agent.document_vision import DocumentVisionError, PageOnlySafetyGate, needs_document_vision
from test_app import client_for
from test_document_ocr_preview import start_homework
from test_document_vision import BASE, KEY, COMPATIBLE_SETTINGS, RegionEngine, public_test_dns, response_body, synthetic_frame
from test_visual_capture_producer import LocalLines, configure, revise


class WeakLines(LocalLines):
    def recognize(self, image, route):
        return [dict(row, confidence=.61) for row in super().recognize(image, route)]


def setup_homework_vision(client, handler):
    configure(client)
    client.app.state.local_ocr.engines = [WeakLines()]
    root, db, generation = start_homework(client)
    sid = root.split('/')[3]
    assert client.post(f'/v1/sessions/{sid}/devices/register', json={
        'device_type': 'document_camera', 'system_id_hash': sha256(b'homework-camera').hexdigest(),
        'capabilities': {}}).is_success
    with db.connect() as connection:
        connection.execute('UPDATE privacy_preference SET cloud_model_text_allowed=1 WHERE singleton_id=1')
        connection.commit()
    service = client.app.state.document_vision
    service.settings = replace(service.settings, document_vision_enabled=True, cloud_asr_provider='dashscope',
                               cloud_asr_base_url=BASE, document_vision_base_url=BASE, document_vision_api_key=KEY)
    service._gate = PageOnlySafetyGate(RegionEngine())
    service._transport = httpx.MockTransport(handler)
    return root, db, sid, service


def test_failed_local_region_check_keeps_the_page_and_safe_reason_after_restart(tmp_path, monkeypatch):
    posts = []
    with client_for(tmp_path) as client:
        root, db, sid, service = setup_homework_vision(client, lambda req: posts.append(1))
        def fail_local(*args):
            raise DocumentVisionError('DOCUMENT_VISION_REGIONS_UNPROVEN', diagnostic_stage='line_readback')
        monkeypatch.setattr(service, '_prepare_regions', fail_local)
        action = 'local-ink-retry'
        request = {'client_action_id': action, 'image_base64': base64.b64encode(synthetic_frame()).decode()}
        assert client.post(root + '/receipts/ocr/' + action + '/prepare').is_success
        saved = client.post(root + '/ocr', json=request)
        assert saved.is_success, saved.text
        artifact = saved.json()
        fallback = artifact['details']['cloud_vision_fallback']
        assert fallback['region_stage'] == 'line_readback'
        assert fallback['privacy']['transmission_attempted'] is False and not posts
        assert client.post(root + '/ocr', json=request).json()['artifact_id'] == artifact['artifact_id']
        assert revise(client, sid, artifact).is_success
    with client_for(tmp_path):
        with db.connect() as c:
            rows = c.execute("""SELECT a.extracted_text, a.details_json FROM capture_artifact a
                JOIN document_page_revision r ON r.artifact_id=a.artifact_id
                WHERE a.artifact_id=? AND a.session_id=?""", (artifact['artifact_id'], sid)).fetchall()
        assert len(rows) == 1 and rows[0][0] == '1. Calculate the perimeter.'
        assert json.loads(rows[0][1])['cloud_vision_fallback'] == fallback


@pytest.mark.parametrize('route', ['dashscope', 'dedicated', 'unified'])
def test_homework_ocr_saves_transcribed_regions_separately_and_recovers_them(tmp_path, route, monkeypatch):
    compatible = route != 'dashscope'
    expected_model = 'deepseek-fixture' if route == 'unified' else 'vision-test'
    reported_model = expected_model + ('-260901' if route == 'unified' else '-snapshot')
    source = synthetic_frame()
    posts = []
    def provider(request):
        payload = json.loads(request.content)
        if compatible:
            assert request.url.host == '93.184.216.34' and request.url.port == 8443
            assert request.url.path == '/v1/chat/completions'
            assert request.extensions['sni_hostname'] == 'vision.example.com'
            assert request.headers['Host'] == 'vision.example.com:8443'
            assert request.headers['Authorization'] == 'Bearer ' + COMPATIBLE_SETTINGS['document_vision_api_key']
            assert 'enable_thinking' not in payload
            assert payload.get('thinking') == ({'type':'disabled'} if route=='unified' else None)
            assert set(payload['messages'][0]['content'][1]) == {'type', 'image_url'}
            assert payload['model'] == expected_model and payload['response_format'] == {'type': 'json_object'}
        uri = payload['messages'][0]['content'][1]['image_url']['url']
        binary = base64.b64decode(uri.split(',', 1)[1])
        assert binary != source
        with Image.open(BytesIO(binary)) as picture:
            assert len(picture.getcolors(256)) == 2
        posts.append(1)
        blocks = [
            {'kind': 'text', 'text': '1. Calculate 12 + 8', 'source': 'printed',
             'bbox': [.1, .1, .8, .2], 'confidence': .96},
            {'kind': 'text', 'text': '20', 'source': 'handwritten', 'bbox': [.2, .23, .4, .3], 'confidence': .87},
        ]
        return httpx.Response(200, json=response_body(model=reported_model, choices=[{'finish_reason': 'stop', 'message': {
            'content': json.dumps({'blocks': blocks})}}]))
    with client_for(tmp_path) as client:
        root, db, sid, service = setup_homework_vision(client, provider)
        if compatible:
            monkeypatch.setattr(socket, 'getaddrinfo', public_test_dns)
            selected = {**COMPATIBLE_SETTINGS, 'document_vision_model': expected_model, 'cloud_asr_api_key': KEY}
            if route == 'unified':
                selected.update(unified_deepseek=True, model_provider='deepseek',
                                model_base_url=selected['document_vision_base_url'], model_name=expected_model,
                                model_api_key=selected['document_vision_api_key'])
            service.settings = replace(service.settings, **selected)
        with pytest.raises(DocumentVisionError, match='DOCUMENT_VISION_STUDY_NOT_ACTIVE'):
            service.analyze_page(source, child_id='child-primary-4', session_id=sid, request_id='unscoped-cloud',
                                 local_ocr_insufficient=True)
        action = 'homework-weak-local-text'
        request = {'client_action_id': action, 'image_base64': base64.b64encode(source).decode()}
        receipt = root + '/receipts/ocr/' + action
        assert client.post(receipt + '/prepare').is_success
        saved = client.post(root + '/ocr', json=request)
        assert saved.is_success, saved.text
        artifact = saved.json()
        cloud = artifact['details']['cloud_vision_fallback']
        assert cloud['status'] in {'needs_review', 'succeeded'}, cloud
        assert cloud['text'] == '1. Calculate 12 + 8\n20'
        assert cloud['needs_confirmation']
        assert cloud['provenance']['source'] == ('openai_compatible_vision' if compatible else 'qwen_vl')
        if compatible:
            assert cloud['provenance']['model'] == expected_model
            assert cloud['provenance']['provider_model'] == reported_model
            assert cloud['provenance']['provider_origin'] == 'https://vision.example.com:8443'
        assert cloud['can_judge_correctness'] is cloud['can_update_mastery'] is False
        assert artifact['extracted_text'] == '1. Calculate the perimeter.'
        assert client.post(root + '/ocr', json=request).json()['details']['cloud_vision_fallback'] == cloud
        assert posts == [1]
        result = revise(client, sid, artifact)
        assert result.is_success, result.text
        revision_id = result.json()['revision_id']
    with client_for(tmp_path) as reopened:
        # Reopening terminates prior capture leases. Rebind the same camera
        # before asking the protected receipt endpoint to return any family text.
        assert reopened.post(f'/v1/sessions/{sid}/devices/register', json={
            'device_type': 'document_camera', 'system_id_hash': sha256(b'homework-camera').hexdigest(),
            'capabilities': {}}).is_success
        recovered = reopened.get(receipt + '/result')
        assert recovered.is_success, recovered.text
        assert recovered.json()['result']['details']['cloud_vision_fallback'] == cloud
        with db.connect() as c:
            row = c.execute("""SELECT q.canonical_text,e.answer_text,e.scoring_status,e.correctness
                FROM observed_answer_evidence e JOIN observed_question q USING(question_id)
                WHERE e.revision_id=? AND q.canonical_text=?""", (revision_id, '1. Calculate 12 + 8')).fetchone()
            assert row is not None and tuple(row) == ('1. Calculate 12 + 8', '20', 'unverified', None)
            assert c.execute('SELECT COUNT(*) FROM document_vision_request WHERE status=\'succeeded\'').fetchone()[0] == 1


@pytest.mark.parametrize('mode', ['disabled', 'withdrawn', 'lease_replaced', 'timeout', 'unauthorized', 'missing_model', 'missing_route'])
def test_homework_vision_keeps_permissions_current(tmp_path, mode):
    posts = []
    def provider(_):
        posts.append(1)
        if mode == 'timeout':
            raise httpx.ReadTimeout('synthetic timed-out provider')
        if mode == 'missing_model':
            return httpx.Response(404, json={'error': {'code': 'model_not_found', 'message': 'arbitrary synthetic text'}})
        if mode == 'missing_route':
            return httpx.Response(404, text='arbitrary synthetic text')
        if mode == 'unauthorized':
            return httpx.Response(401)
        if mode == 'withdrawn':
            with db.connect() as c:
                c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
                c.commit()
            return httpx.Response(200, json=response_body())
        with db.connect() as c:
            c.execute("UPDATE sensor_lease SET status='closed' WHERE session_id=? AND status='active'", (sid,))
            c.execute("""INSERT INTO sensor_lease VALUES
                ('newer-homework-lease',?,'preview-device','document_camera','active',datetime('now'),datetime('now'),
                 datetime('now','+10 minutes'),NULL,NULL)""", (sid,))
            c.commit()
        return httpx.Response(200, json=response_body())
    with client_for(tmp_path) as client:
        root, db, sid, service = setup_homework_vision(client, provider)
        if mode == 'disabled':
            with db.connect() as c:
                c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
                c.commit()
        action = 'homework-cloud-permission'
        receipt = root + '/receipts/ocr/' + action
        assert client.post(receipt + '/prepare').is_success
        r = client.post(root + '/ocr', json={'client_action_id': action,
                        'image_base64': base64.b64encode(synthetic_frame()).decode()})
        if mode == 'disabled':
            assert r.is_success, r.text
            assert r.json()['details']['cloud_vision_fallback']['error_code'] == 'DOCUMENT_VISION_CLOUD_DISABLED'
            assert not posts
        elif mode in {'timeout', 'unauthorized', 'missing_model', 'missing_route'}:
            assert r.is_success, r.text
            cloud = r.json()['details']['cloud_vision_fallback']
            assert cloud['status'] == 'blocked' and 'blocks' not in cloud
            assert cloud['error_code'] == {
                'timeout': 'DOCUMENT_VISION_TIMEOUT', 'unauthorized': 'DOCUMENT_VISION_HTTP_401',
                'missing_model': 'DOCUMENT_VISION_MODEL_UNAVAILABLE', 'missing_route': 'DOCUMENT_VISION_HTTP_404',
            }[mode]
            assert cloud['privacy']['provider_response_received'] == (mode != 'timeout')
            assert 'arbitrary synthetic text' not in json.dumps(cloud)
            local = client.get(receipt + '/result').json()['result']
            assert local['extracted_text'] == '1. Calculate the perimeter.'
            assert revise(client, sid, local, 'homework-after-provider-failure').is_success
            assert posts == [1]
        elif mode == 'withdrawn':
            assert r.is_success, r.text
            cloud = r.json()['details']['cloud_vision_fallback']
            assert cloud['error_code'] == 'DOCUMENT_VISION_CLOUD_NOT_ALLOWED'
            assert cloud['privacy']['provider_response_received'] and 'blocks' not in cloud
            assert posts == [1]
            with db.connect() as c:
                assert c.execute('SELECT result_json FROM document_vision_request').fetchone()[0] is None
            assert client.get(receipt + '/result').json()['result']['extracted_text'] == '1. Calculate the perimeter.'
        else:
            assert r.status_code == 409, r.text
            assert posts == [1]
            assert client.get(receipt + '/result').status_code == 409
            with db.connect() as c:
                row = c.execute('SELECT result_json,error_code FROM document_vision_request').fetchone()
                assert tuple(row) == (None, 'DOCUMENT_VISION_HOMEWORK_SOURCE_CHANGED')


def test_conflicting_math_triggers_review_even_with_high_page_confidence():
    artifact = {'confidence': .98, 'extracted_text': '1. Calculate', 'details': {'local_pipeline': {
        'quality': {'passed': True}, 'question_blocks': [{'boundary_review_reasons': []}]}}}
    assert not needs_document_vision(artifact)
    block = artifact['details']['local_pipeline']['question_blocks'][0]
    block['written_response_candidates'] = [{'reading_conflict': True}]
    assert needs_document_vision(artifact)
