"""A live microphone must remain independent of the size of OCR history."""
import asyncio
from contextlib import contextmanager

import pytest

from test_document_monitoring import _service, _vision_artifact, _vision_requests


def test_camera_guard_checks_live_scope_without_loading_activity_or_scanning_history(tmp_path, monkeypatch):
    database, monitor = _service(tmp_path)
    monitor.start("study", "start")
    _vision_requests(database)
    _vision_artifact(database, 'old', 'r')
    connect = database.connect
    statements = []

    @contextmanager
    def tracked(*args, **kwargs):
        with connect(*args, **kwargs) as c:
            c.set_trace_callback(statements.append)
            yield c

    monkeypatch.setattr(database, 'connect', tracked)
    phase, generation = monitor.capture_scope('study')
    assert phase == 'study'
    assert not any(table in q.lower() for q in statements for table in (
        'document_vision_request', 'capture_artifact', 'document_monitor_event', 'document_page_revision'))
    with pytest.raises(ValueError, match="phase changed"):
        monitor.capture_scope('study', 'homework_capture', generation)
    with pytest.raises(ValueError, match="superseded"):
        monitor.capture_scope('study', phase, generation + 1)
    monitor.pause('study', 'pause')
    with pytest.raises(ValueError):
        monitor.capture_scope('study', phase, generation)


def test_camera_status_json_parse_count_does_not_multiply_by_number_of_requests(tmp_path, monkeypatch):
    database, monitor = _service(tmp_path)
    monitor.start("study", "start")
    _vision_requests(database)
    for i in range(6):
        _vision_artifact(database, 'page-' + str(i), 'r' + str(i))
    with database.connect() as c:
        c.executemany("INSERT INTO document_vision_request VALUES('child',?,'succeeded')",
                      [('r' + str(i),) for i in range(24)])
        c.commit()
    connect = database.connect
    reads = []

    @contextmanager
    def tracked(*args, **kwargs):
        with connect(*args, **kwargs) as c:
            c.create_function('json_valid', 1, lambda value: reads.append(1) or 1)
            yield c

    monkeypatch.setattr(database, 'connect', tracked)
    assert monitor.status('study')['cloud_image_calls'] == 6
    assert 0 < len(reads) <= 6


def test_http_ocr_does_not_run_status_or_live_authorization_on_the_voice_loop(tmp_path, monkeypatch):
    from test_visual_capture_producer import local_client, advance_to_study, configure, capture
    with local_client(tmp_path) as client:
        configure(client)
        sid, _ = advance_to_study(client, action_prefix='speech-with-camera')
        root = f'/v1/sessions/{sid}/document-monitor'
        assert client.post(root+'/start', json={'client_action_id': 'camera-start'}).status_code == 200
        monitor = client.app.state.document_monitoring
        check = monitor.capture_scope
        scopes = []

        def off_loop(*args):
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            scope = check(*args)
            scopes.append(scope)
            return scope

        monkeypatch.setattr(monitor, 'capture_scope', off_loop)
        monkeypatch.setattr(monitor, 'status', lambda *_: pytest.fail("full projection in live OCR"))
        artifact, _ = capture(client, sid)
        assert artifact['extracted_text']
        assert len(scopes) >= 4 and len(set(scopes)) == 1
