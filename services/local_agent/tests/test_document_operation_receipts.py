import pytest

from home_study_agent.document_operation_receipts import DocumentOperationReceipts
from test_device_receipt_validation import runtime
from test_document_inspection_receipt import inspection


@pytest.mark.parametrize('operation', ['ocr', 'revision'])
def test_only_final_receipt_survives_restart_without_reexecuting(inspection, operation):
    runtime, result, _ = inspection
    db, _, sid, _ = runtime
    revision = result['execution_receipt']['output']['revision_id']
    action = 'ocr-action' if operation == 'ocr' else 'save-inspection-page'
    service = DocumentOperationReceipts(db)
    assert service.read(sid, action, operation)['status'] == 'unconfirmed'
    service.record(sid, action, operation, 'artifact', revision if operation == 'revision' else None)
    service.record(sid, action, operation, 'artifact', revision if operation == 'revision' else None)
    restarted = DocumentOperationReceipts(db)
    assert restarted.read(sid, action, operation) == dict(
        session_id=sid, client_action_id=action, operation=operation, status='saved',
        local_only=True, replay_allowed=False, artifact_id='artifact',
        revision_id=revision if operation == 'revision' else None)
    assert restarted.read('another-session', action, operation)['status'] == 'unconfirmed'
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM document_operation_receipt').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 1


def test_changed_or_deleted_source_is_not_restored(inspection):
    runtime, result, _ = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    service.record(sid, 'ocr-action', 'ocr', 'artifact')
    with db.connect() as c:
        c.execute("UPDATE capture_artifact SET extracted_text='Changed material'")
        c.commit()
    assert service.read(sid, 'ocr-action', 'ocr')['status'] == 'unconfirmed'
    with db.connect() as c:
        c.execute('DELETE FROM document_page_revision')
        c.execute('DELETE FROM capture_artifact')
        c.commit()
    assert DocumentOperationReceipts(db).read(sid, 'ocr-action', 'ocr')['status'] == 'unconfirmed'


def test_fabricated_source_cannot_be_completed(inspection):
    runtime, _, _ = inspection
    service = DocumentOperationReceipts(runtime[0])
    with pytest.raises(ValueError, match='SOURCE_INVALID'):
        service.record(runtime[2], 'some-other-action', 'ocr', 'artifact')


def test_prepared_but_unknown_operation_is_durable_and_not_acknowledged(inspection):
    runtime, _, _ = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    service.prepare(sid, 'not-yet-sent', 'ocr')
    pending = DocumentOperationReceipts(db).pending(sid)
    assert len(pending) == 1 and pending[0]['status'] == 'unconfirmed'
    with pytest.raises(ValueError, match='NOT_CONFIRMED'):
        service.acknowledge(sid, 'not-yet-sent', 'ocr')
    with pytest.raises(ValueError, match='IDENTITY_CONFLICT'):
        service.prepare(sid, 'not-yet-sent', 'revision')
    assert service.pending(sid) == pending



@pytest.mark.parametrize('legacy', [False, True])
def test_new_camera_generation_can_save_without_replaying_prior_unconfirmed_delivery(inspection, legacy):
    runtime, _, monitor = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    if legacy:
        with db.connect() as c:
            c.execute("ALTER TABLE document_operation_delivery DROP COLUMN monitor_generation")
            c.execute("INSERT INTO document_operation_delivery VALUES (?,?,?,'ocr',0,'2026-01-01T00:00:00+00:00')",
                      ('old', sid, c.execute('SELECT child_id FROM daily_session WHERE session_id=?', (sid,)).fetchone()[0]))
            c.commit()
        service = DocumentOperationReceipts(db)
    else:
        service.prepare(sid, 'old', 'ocr')
        assert 'previous_monitor_generation' not in service.pending(sid)[0]
    monitor.start(sid, 'reconnected')
    assert service.pending(sid)[0]['previous_monitor_generation'] is True
    with pytest.raises(ValueError, match='PREVIOUS_GENERATION'):
        service.require_current_delivery(sid, 'old', 'ocr')
    service.prepare(sid, 'ocr-action', 'ocr')
    service.require_current_delivery(sid, 'ocr-action', 'ocr')
    service.record(sid, 'ocr-action', 'ocr', 'artifact')
    assert service.acknowledge(sid, 'ocr-action', 'ocr')['status'] == 'saved'
    assert [(r['client_action_id'], r['status']) for r in DocumentOperationReceipts(db).pending(sid)] == [('old', 'unconfirmed')]


def test_full_old_delivery_queue_cannot_hide_new_generation_work(inspection):
    runtime, _, monitor = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    with db.connect() as c:
        child = c.execute("SELECT child_id FROM daily_session WHERE session_id=?", (sid,)).fetchone()[0]
        generation = monitor.status(sid)['generation']
        c.executemany("""INSERT INTO document_operation_delivery
            (client_action_id,session_id,child_id,operation,prepared_at,monitor_generation)
            VALUES (?,?,?,'ocr',CURRENT_TIMESTAMP,?)""", [(f'old-{i}', sid, child, generation) for i in range(128)])
        c.commit()
    with pytest.raises(ValueError, match='QUEUE_FULL'):
        service.prepare(sid, 'next', 'ocr')
    monitor.start(sid, 'next-camera')
    service.prepare(sid, 'next', 'ocr')
    pending = service.pending(sid)
    assert len(pending) == 128 and pending[0]['client_action_id'] == 'next'
    assert not pending[0].get('previous_monitor_generation')
    assert all(r.get('previous_monitor_generation') for r in pending[1:])
