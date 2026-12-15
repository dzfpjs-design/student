"""Crash-restart contracts using an isolated queue and synthetic camera frames."""

from datetime import datetime, timedelta, timezone
import subprocess
import sys

import pytest

from home_study_agent.document_operation_receipts import DocumentOperationReceipts
from home_study_agent.local_ocr.resource_budget import CpuResourceQueue, ResourceSnapshot
from home_study_agent.local_ocr.workflow import OcrWorkflowDeferredError
from test_device_receipt_validation import runtime
from test_document_inspection_receipt import inspection
from test_local_ocr_pipeline import image_bytes
from test_ocr_cache_lifecycle import env

IDLE = ResourceSnapshot(cpu_percent=0, memory_mb=0)


def _exit_with_reserved_camera_slots(path):
    script = """
import sys
from home_study_agent.local_ocr.resource_budget import CpuResourceQueue, ResourceSnapshot
queue = CpuResourceQueue(sys.argv[1])
for name in ('preview', 'worksheet'):
    queue.enqueue('ocr', task_id=name)
    assert queue.claim(name, ResourceSnapshot(0, 0))
"""
    subprocess.run([sys.executable, '-B', '-c', script, str(path)], check=True, timeout=30)


def test_quick_restart_after_worker_exit_cannot_exhaust_ocr_capacity(tmp_path):
    path = tmp_path/'resources.db'
    _exit_with_reserved_camera_slots(path)
    restarted = CpuResourceQueue(path)
    assert restarted.recover_orphaned() == 2
    assert restarted.behavior_fps_cap() == .5
    assert restarted.next(IDLE) is None
    restarted.enqueue('ocr', task_id='new-sheet')
    assert restarted.claim('new-sheet', IDLE)
    restarted.finish('new-sheet')
    assert restarted.behavior_fps_cap() == .5
    assert restarted.claim('preview', IDLE)


def test_live_worker_claims_not_recovered_by_fresh_queue(tmp_path):
    path = tmp_path/'resources.db'
    owner = CpuResourceQueue(path)
    for name in ('preview', 'sheet'):
        owner.enqueue('ocr', task_id=name)
        assert owner.claim(name, IDLE)
    restarted = CpuResourceQueue(path)
    assert restarted.recover_orphaned() == 0
    assert restarted.recover_orphaned(now=datetime.now(timezone.utc)+timedelta(minutes=5)) == 0
    restarted.enqueue('ocr', task_id='new-sheet')
    assert restarted.claim('new-sheet', IDLE) is None
    owner.finish('preview')
    assert restarted.claim('new-sheet', IDLE)


def test_recycled_windows_process_number_cannot_leave_an_unowned_claim(tmp_path):
    queue = CpuResourceQueue(tmp_path/'cpu.db')
    queue.enqueue('ocr', task_id='interrupted')
    assert queue.claim('interrupted', IDLE)
    with queue._connect() as c:
        c.execute('UPDATE cpu_reservation_owner SET worker_epoch=worker_epoch-1')
    restarted = CpuResourceQueue(queue.path)
    assert restarted.recover_orphaned() == 1
    assert restarted.claim('interrupted', IDLE)


def test_owner_from_an_earlier_reservation_of_the_same_task_is_not_reused(tmp_path):
    queue = CpuResourceQueue(tmp_path/'cpu.db')
    queue.enqueue('ocr', task_id='before-upgrade')
    assert queue.claim('before-upgrade', IDLE)
    with queue._connect() as c:
        c.execute("UPDATE cpu_task SET started_at='2020-01-01T00:00:00+00:00'")
    restarted = CpuResourceQueue(queue.path)
    assert restarted.recover_orphaned() == 1
    assert restarted.claim('before-upgrade', IDLE)


def test_protected_job_during_restart_can_finish_after_ocr_timeout(env):
    db, _, sid, _, queue, adapter, workflow = env
    data = image_bytes()
    scheduled = adapter.enqueue_ocr(data, 'pipeline:interrupted', session_id=sid)
    claim = adapter.claim_ocr(scheduled, IDLE)
    job_id = claim['payload']['ocr_job_id']
    with db.connect() as c:
        c.execute("""UPDATE ocr_job SET status='running',started_at=?,run_token='former-owner'
                     WHERE job_id=?""", (datetime.now(timezone.utc).isoformat(), job_id))
        c.commit()
    # Simulate the older format with no process identity.
    with queue._connect() as c:
        c.execute('DROP TABLE cpu_reservation_owner')
    restarted = CpuResourceQueue(queue.path)
    assert restarted.recover_orphaned(now=datetime.now(timezone.utc)+timedelta(seconds=50)) == 1
    with pytest.raises(OcrWorkflowDeferredError, match='still running'):
        workflow.process(sid, data, 'interrupted', False)
    with db.connect() as c:
        assert not c.execute('SELECT 1 FROM capture_artifact').fetchone()
        assert c.execute('SELECT run_token FROM ocr_job WHERE job_id=?', (job_id,)).fetchone()[0] == 'former-owner'
        c.execute("UPDATE ocr_job SET started_at=? WHERE job_id=?",
                  ((datetime.now(timezone.utc)-timedelta(days=1)).isoformat(), job_id))
        c.commit()
    result = workflow.process(sid, data, 'interrupted', False)
    assert workflow.process(sid, data, 'interrupted', False)['artifact_id'] == result['artifact_id']
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM capture_artifact').fetchone()[0] == 1


def test_historical_uncertain_backlog_does_not_starve_saved_receipts(inspection):
    runtime_data, _, monitor = inspection
    db, _, sid, _ = runtime_data
    service = DocumentOperationReceipts(db)
    service.prepare(sid, 'ocr-action', 'ocr')
    service.record(sid, 'ocr-action', 'ocr', 'artifact')
    with db.connect() as c:
        c.executemany("""INSERT INTO document_operation_delivery
            (client_action_id,session_id,child_id,operation,prepared_at,monitor_generation)
            SELECT ?,session_id,child_id,operation,prepared_at,monitor_generation
            FROM document_operation_delivery WHERE client_action_id='ocr-action'""",
            [(f'interrupted-{i}',) for i in range(128)])
        c.commit()
    monitor.start(sid, 'new-generation')
    restarted = DocumentOperationReceipts(db)
    pending = restarted.pending(sid)
    assert len(pending) == 128
    assert pending[0]['status'] == 'saved' and pending[0]['client_action_id'] == 'ocr-action'
    restarted.acknowledge(sid, 'ocr-action', 'ocr')
    assert all(r['previous_monitor_generation'] for r in restarted.pending(sid))


def test_older_claims_inside_the_startup_grace_window_expire_without_another_restart(tmp_path, monkeypatch):
    from home_study_agent.local_ocr import resource_budget
    path = tmp_path/'resources.db'
    queue = CpuResourceQueue(path)
    for task in ('first', 'second'):
        queue.enqueue('ocr', task_id=task)
        assert queue.claim(task, IDLE)
    with queue._connect() as c:
        c.execute('DROP TABLE cpu_reservation_owner')
    restarted = CpuResourceQueue(path)
    assert restarted.recover_orphaned() == 0
    restarted.enqueue('ocr', task_id='new-sheet')
    assert restarted.claim('new-sheet', IDLE) is None
    # The first task finished and was newly claimed inside the original window.
    restarted.finish('first', 'failed')
    restarted.retry('first')
    assert restarted.claim('first', IDLE)

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(minutes=2)

    monkeypatch.setattr(resource_budget, 'datetime', Later)
    assert restarted.claim('new-sheet', IDLE)
    assert restarted.claim('first', IDLE) is None
    with restarted._connect() as c:
        assert dict(c.execute('SELECT task_id,status FROM cpu_task')) == {
            'first': 'running', 'new-sheet': 'running', 'second': 'queued'}


def test_application_startup_after_worker_exit_saves_fresh_sheet_once_and_keeps_receipts(tmp_path):
    from test_app import client_for
    from test_document_ocr_preview import configure, image_request, start_homework
    _exit_with_reserved_camera_slots(tmp_path/'cpu-resource-queue.db')
    with client_for(tmp_path) as client:
        configure(client)
        root, _, generation = start_homework(client)
        for action in ('ocr/after-restart', 'revision/new-page'):
            assert client.post(f'{root}/receipts/{action}/prepare').is_success
        capture = client.post(root+'/ocr', json={'client_action_id': 'after-restart',
            'image_base64': image_request(generation)['image_base64']})
        assert capture.is_success, capture.text
        aid = capture.json()['artifact_id']
        saved = client.post(root+'/revisions', json={'artifact_id': aid, 'content_signature': 'new-paper',
                                                     'client_action_id': 'new-page'})
        assert saved.is_success, saved.text
        revision = saved.json()['revision_id']
    with client_for(tmp_path) as reopened:
        assert reopened.get(root+'/receipts/ocr/after-restart').json()['artifact_id'] == aid
        assert reopened.get(root+'/receipts/revision/new-page').json()['revision_id'] == revision
        with reopened.app.state.document_monitoring.database.connect() as c:
            assert c.execute('SELECT count(*) FROM capture_artifact').fetchone()[0] == 1
            assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 1
