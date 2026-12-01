from hashlib import sha256

from test_app import client_for
from test_document_ocr_preview import start_homework
from test_visual_capture_producer import capture, configure, revise


def test_read_original_document_result_after_lost_reply_without_replaying_or_crossing_capture_scope(tmp_path):
    with client_for(tmp_path, session_token='synthetic-session-token') as client:
        client.headers.update({'X-HSC-Session': 'synthetic-session-token'})
        configure(client)
        root, db, generation = start_homework(client)
        base = root.rsplit('/', 1)[0]
        sid = base.rsplit('/', 1)[1]
        registered = client.post(base + '/devices/register', json={
            'device_type': 'document_camera', 'system_id_hash': sha256(b'delivery-test-camera').hexdigest(),
            'capabilities': {}})
        assert registered.status_code == 200
        ocr = root + '/receipts/ocr/original-ocr'
        page = root + '/receipts/revision/original-page'
        assert client.post(ocr + '/prepare').status_code == 200
        assert client.get(ocr + '/result').status_code == 409
        artifact, _ = capture(client, sid, 'original-ocr')
        restored = client.get(ocr + '/result')
        assert restored.status_code == 200
        assert restored.json()['result']['artifact_id'] == artifact['artifact_id']
        assert restored.json()['result']['extracted_text'] == artifact['extracted_text']
        assert client.post(page + '/prepare').status_code == 200
        saved = revise(client, sid, artifact, 'original-page')
        assert saved.status_code == 200
        for _ in range(2):
            recovered = client.get(page + '/result')
            assert recovered.status_code == 200
            assert recovered.json()['result']['revision_id'] == saved.json()['revision_id']
            assert recovered.json()['result']['artifact_id'] == artifact['artifact_id']
        assert client.get(ocr + '/result', headers={'X-HSC-Session': 'invalid'}).status_code == 401
        with db.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM document_page_revision').fetchone()[0] == 1
            assert c.execute('SELECT COUNT(*) FROM capture_artifact').fetchone()[0] == 1
            assert c.execute('SELECT COUNT(*) FROM ocr_job').fetchone()[0] == 1
            c.execute("UPDATE daily_session SET observation_status='paused' WHERE session_id=?", (sid,))
            c.commit()
        for route in (ocr, page):
            assert client.get(route + '/result').status_code == 409
        with db.connect() as c:
            c.execute("UPDATE daily_session SET observation_status='enabled' WHERE session_id=?", (sid,))
            c.commit()
        assert client.post(root + '/start', json={'client_action_id': 'new-monitor-generation'}).json()['generation'] > generation
        for route in (ocr, page):
            refusal = client.get(route + '/result')
            assert refusal.status_code == 409
            assert 'result' not in refusal.json()
            assert client.get(route).json()['status'] == 'saved'


def test_read_same_action_while_ocr_is_running_then_save_one_page_after_its_response_is_lost(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from test_document_ocr_preview import image_request

    with client_for(tmp_path) as client:
        configure(client)
        root, db, generation = start_homework(client)
        base = root.rsplit('/', 1)[0]
        sid = base.rsplit('/', 1)[1]
        assert client.post(base + '/devices/register', json={
            'device_type': 'document_camera', 'system_id_hash': sha256(b'slow-ocr-camera').hexdigest(),
            'capabilities': {}}).is_success
        engine = client.app.state.local_ocr.engines[0]
        recognize = engine.recognize
        entered, resume = Event(), Event()

        def paused_recognizer(image, route):
            entered.set()
            assert resume.wait(5), 'Test did not release OCR'
            return recognize(image, route)

        monkeypatch.setattr(engine, 'recognize', paused_recognizer)
        action = 'one-slow-camera-capture'
        ocr = root + '/receipts/ocr/' + action
        assert client.post(ocr + '/prepare').is_success
        body = {'client_action_id': action, 'image_base64': image_request(generation)['image_base64']}
        with ThreadPoolExecutor(max_workers=1) as worker:
            original = worker.submit(client.post, root + '/ocr', json=body)
            try:
                assert entered.wait(5), 'OCR did not start'
                pending = client.get(ocr + '/result')
                assert pending.status_code == 409 and pending.json()['detail'] == 'DOCUMENT_OPERATION_RESULT_UNCONFIRMED'
                assert client.get(ocr).json()['status'] == 'unconfirmed'
                with db.connect() as c:
                    assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 0
            finally:
                resume.set()
            assert original.result(timeout=10).is_success  # Discard the original response body.

        recovered = client.get(ocr + '/result')
        assert recovered.is_success, recovered.text
        artifact = recovered.json()['result']
        assert artifact['extracted_text'] == '1. Calculate the perimeter.'
        assert client.post(ocr + '/acknowledge').json()['artifact_id'] == artifact['artifact_id']
        page_action = 'one-page-from-slow-camera'
        receipt = root + '/receipts/revision/' + page_action
        assert client.post(receipt + '/prepare').is_success
        assert revise(client, sid, artifact, page_action).is_success
        revision_id = client.get(receipt + '/result').json()['result']['revision_id']
        assert client.post(receipt + '/acknowledge').json()['revision_id'] == revision_id
        assert client.get(root).json()['generation'] == generation
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM ocr_job').fetchone()[0] == 1
            assert [r[0] for r in c.execute('SELECT client_action_id FROM capture_artifact')] == [action]
            assert [tuple(r) for r in c.execute('SELECT revision_id,artifact_id FROM document_page_revision')] == [
                (revision_id, artifact['artifact_id'])]
