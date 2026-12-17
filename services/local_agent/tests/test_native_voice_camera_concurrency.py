"""Exercise camera SQL and the native permission GET inside one real application loop."""
import asyncio
import base64
import socket
import time
from contextlib import contextmanager
from threading import Event

import httpx
import pytest

from test_native_runtime_hmac_integration import TOKEN, env, native
from test_visual_material import frame

POLICY = '/v1/private/money-egress'


def _start_paper(client, sid):
    root = f'/v1/sessions/{sid}'
    for before, after in [('check_in', 'classroom_recall'), ('classroom_recall', 'homework_capture')]:
        if before == 'classroom_recall':
            assert client.post(root + '/recalls', json={
                'subject': '数学', 'summary': '合成练习', 'client_action_id': 'camera-concurrent-recall'
            }).status_code in (200, 201)
        moved = client.post(root + '/transition', json={
            'expected_state': before, 'target_state': after, 'reason': 'synthetic-test',
            'client_action_id': 'camera-concurrent-' + after,
        })
        assert moved.status_code == 200, moved.text
    path = root + '/document-monitor'
    started = client.post(path + '/start', json={'client_action_id': 'concurrent-camera-start'})
    assert started.status_code == 200, started.text
    db = client.app.state.document_monitoring.database
    with db.connect() as c:
        c.execute("""INSERT INTO device_profile(device_id,device_type,system_id_hash,capabilities_json,status)
            VALUES ('test-document','document_camera','synthetic-test-camera','{}','ready')""")
        c.execute("""INSERT INTO sensor_lease(lease_id,session_id,device_id,device_type,status,
            opened_at,last_renewed_at,expires_at) VALUES ('test-camera-lease',?,'test-document','document_camera',
            'active',datetime('now'),datetime('now'),datetime('now','+10 minutes'))""", (sid,))
        c.commit()
    return db, path


@pytest.mark.parametrize('operation,statement', [
    ('status', 'SELECT m.* FROM document_monitor_session'),
    ('event', 'INSERT INTO document_monitor_event('),
    ('receipt', 'INSERT INTO document_operation_delivery'),
    ('scope', 'SELECT * FROM document_monitor_session WHERE session_id='),
])
def test_camera_sql_does_not_stall_native_policy_or_escape_pause(native, monkeypatch, operation, statement):
    client, _, gateway, sid, parent, _, calls, _ = native
    db, camera = _start_paper(client, sid)
    started, release, timed_out = Event(), Event(), Event()
    connect = db.connect

    def hold_one_statement(sql):
        if not started.is_set() and ' '.join(sql.split()).startswith(statement):
            started.set()
            # Trace callbacks swallow exceptions. Record an explicit failure if
            # an accidental synchronous handler blocks the entire ASGI loop.
            if not release.wait(10):
                timed_out.set()

    @contextmanager
    def traced(*args, **kwargs):
        with connect(*args, **kwargs) as c:
            c.set_trace_callback(hold_one_statement)
            try:
                yield c
            finally:
                c.set_trace_callback(None)

    monkeypatch.setattr(db, 'connect', traced)
    event = {'event_type':'stable', 'confidence':.95, 'metrics':{}, 'client_action_id':'camera-concurrent-event'}
    routes = {
        'status': ('GET', camera, None),
        'event': ('POST', camera + '/events', event),
        'receipt': ('POST', camera + '/receipts/ocr/concurrent-snapshot/prepare', None),
        'scope': ('POST', camera + '/ocr', {
            'image_base64': base64.b64encode(frame()).decode(), 'client_action_id':'camera-concurrent-ocr'}),
    }
    method, path, body = routes[operation]

    async def exercise():
        loop = asyncio.get_running_loop()
        observed = []

        async def instrument(scope, receive, send):
            assert asyncio.get_running_loop() is loop
            observed.append(scope['path'])
            await client.app(scope, receive, send)

        # Reuse TestClient's lifespan and portal. No secondary server, network,
        # controller thread serving HTTP, or permission-reader replacement.
        transport = httpx.ASGITransport(app=instrument, client=('127.0.0.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver',
                                     headers={'X-HSC-Session': TOKEN}, trust_env=False) as http:
            pending = asyncio.create_task(http.request(method, path, json=body))
            try:
                assert await asyncio.to_thread(started.wait, 5), 'camera did not reach the intended SQL statement'
                # Use the desktop caller's deadline, including loop scheduling.
                started_at = loop.time()
                policy = await asyncio.wait_for(http.get(POLICY), timeout=2)
                assert loop.time() - started_at < 2
                assert policy.status_code == 200 and policy.json() == {'version':1, 'capture':'configured'}
                assert policy.headers['cache-control'] == 'no-store'
                assert observed[:2] == [path, POLICY]
                assert not pending.done() and not timed_out.is_set()
                if operation == 'scope':
                    # A pause that lands while the read transaction still sees
                    # its old snapshot must invalidate the subsequent OCR.
                    paused = await http.post(camera+'/pause',json={'client_action_id':'stop-during-scope'})
                    assert paused.status_code == 200 and paused.json()['status'] == 'paused'
                    assert not timed_out.is_set()
            finally:
                release.set()
                result = await asyncio.wait_for(pending, timeout=10)
            assert not timed_out.is_set()
            if operation == 'scope':
                assert result.status_code == 409, result.text
            else:
                assert result.status_code == 200, result.text
                paused = await http.post(camera+'/pause', json={'client_action_id':'stop-after-snapshot'})
                assert paused.status_code == 200 and paused.json()['status'] == 'paused'
            late = await http.post(camera+'/events', json={**event, 'client_action_id':'after-camera-pause'})
            assert late.status_code == 409
            revoked = await http.put('/v1/parent/privacy', headers=parent,
                                     json={'cloud_model_text_allowed':True,'cloud_audio_allowed':False})
            assert revoked.status_code == 200, revoked.text
            assert (await http.get(POLICY)).json() == {'version':1, 'capture':'bounded_segmented'}
            assert (await http.get(POLICY, headers={'X-HSC-Session':'untrusted'})).status_code == 401

    client.portal.call(exercise)
    assert not calls and not gateway.transports
    with db.connect() as c:
        assert c.execute("SELECT status FROM document_monitor_session WHERE session_id=?", (sid,)).fetchone()[0] == 'paused'
        assert not c.execute("SELECT 1 FROM capture_artifact WHERE session_id=?", (sid,)).fetchone()
        assert not c.execute("SELECT 1 FROM document_monitor_event WHERE client_action_id='after-camera-pause'").fetchone()


def test_real_printed_page_and_voice_heartbeats_share_the_worker(native, monkeypatch):
    """Exercise the installed recognizer, without sending the synthetic page anywhere."""
    import cv2
    import numpy as np
    from home_study_agent.local_ocr.service import RapidOcrEngine

    if not RapidOcrEngine().health()['ready']:
        pytest.skip('requires verified offline RapidOCR models')
    client, _, gateway, sid, _, _, calls, _ = native
    db, camera = _start_paper(client, sid)
    connections = []

    def prohibit(*args, **kwargs):
        connections.append(True)
        raise AssertionError('Local worksheet must stay offline')

    monkeypatch.setattr(socket.socket, 'connect', prohibit)
    monkeypatch.setattr(socket.socket, 'connect_ex', prohibit)
    image = np.full((900, 1200, 3), 244, dtype=np.uint8)
    for n in range(10):
        cv2.putText(image, f'{n+1}. A train travels {100+n} miles in ten hours.',
                    (80, 100 + n*72), cv2.FONT_HERSHEY_SIMPLEX, 1.15, (25, 25, 25), 2, cv2.LINE_AA)
    ok, png = cv2.imencode('.png', image)
    assert ok

    async def exercise():
        transport = httpx.ASGITransport(app=client.app, client=('127.0.0.1', 1234))
        async with httpx.AsyncClient(transport=transport, base_url='http://testserver',
                                     headers={'X-HSC-Session': TOKEN}, trust_env=False) as http:
            async def read_and_save():
                read = await http.post(camera+'/ocr', json={'client_action_id':'local-print-frame',
                    'image_base64':base64.b64encode(png).decode()})
                assert read.status_code == 200, read.text[:150]
                artifact = read.json()
                assert 'train' in artifact['extracted_text'].lower()
                saved = await http.post(camera+'/revisions', json={'client_action_id':'local-print-revision',
                    'artifact_id':artifact['artifact_id'], 'content_signature':'printed-train-problems'})
                assert saved.status_code == 200, saved.text[:150]
                return artifact['artifact_id']

            paper = asyncio.create_task(read_and_save())
            gaps = []
            previous = time.monotonic()
            try:
                while not paper.done():
                    result = await asyncio.wait_for(http.get(POLICY), timeout=2)
                    assert result.status_code == 200 and result.json()['capture'] == 'configured'
                    now = time.monotonic()
                    gaps.append(now - previous)
                    previous = now
                    await asyncio.wait([paper], timeout=.4)
            finally:
                key = await paper
            assert gaps and max(gaps) < 2.5
            print('Concurrent local OCR checks', len(gaps), 'max gap ms', round(1000 * max(gaps)))
            return key

    artifact_id = client.portal.call(exercise)
    with db.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM document_page_revision WHERE artifact_id=?",
                         (artifact_id,)).fetchone()[0] == 1
    assert not connections and not calls and not gateway.transports
