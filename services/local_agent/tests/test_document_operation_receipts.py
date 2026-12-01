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
            c.execute("""INSERT INTO document_operation_delivery(client_action_id,session_id,child_id,operation,
                      acknowledged,prepared_at) VALUES (?,?,?,'ocr',0,'2026-01-01T00:00:00+00:00')""",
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


def test_same_round_supersession_preserves_inflight_results_and_only_fences_named_same_kind(inspection):
    runtime, _, _ = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    for name in ('late-ocr', 'ocr-action', 'independent-ocr'):
        service.prepare(sid, name, 'ocr')
    service.prepare(sid, 'unrelated-page-save', 'revision')
    service.require_current_delivery(sid, 'ocr-action', 'ocr', claim=True)
    with pytest.raises(ValueError, match='UNCONFIRMED'):
        service.require_current_delivery(sid, 'ocr-action', 'ocr', claim=True)
    named = ['late-ocr', 'ocr-action', 'unrelated-page-save', 'prepare-that-never-arrived']
    service.prepare(sid, 'fresh-ocr', 'ocr', named)
    service.prepare(sid, 'fresh-ocr', 'ocr', named)
    restarted = DocumentOperationReceipts(db)
    for name in ['late-ocr', 'ocr-action']:
        assert restarted.read(sid, name, 'ocr')['status'] == 'unconfirmed'
        with pytest.raises(ValueError, match='SUPERSEDED'):
            restarted.require_current_delivery(sid, name, 'ocr', claim=True)
    restarted.require_current_delivery(sid, 'independent-ocr', 'ocr', claim=True)
    restarted.require_current_delivery(sid, 'unrelated-page-save', 'revision', claim=True)
    restarted.record(sid, 'ocr-action', 'ocr', 'artifact')
    assert {r['client_action_id']: r['status'] for r in restarted.pending(sid)} == {
        'fresh-ocr': 'unconfirmed', 'independent-ocr': 'unconfirmed',
        'unrelated-page-save': 'unconfirmed', 'ocr-action': 'saved'}


def test_saved_unacknowledged_and_named_unfinished_operations_cannot_exhaust_a_new_capture(inspection):
    runtime, _, _ = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    service.record(sid, 'ocr-action', 'ocr', 'artifact')
    service.prepare(sid, 'ocr-action', 'ocr')
    with db.connect() as c:
        for i in range(128):
            c.execute("""INSERT INTO capture_artifact
                SELECT ?,child_id,session_id,artifact_type,NULL,extracted_text,confidence,details_json,status,created_at,?
                FROM capture_artifact WHERE artifact_id='artifact'""", (f'art-{i}', f'saved-{i}'))
            c.execute("""INSERT INTO document_operation_delivery
                (client_action_id,session_id,child_id,operation,prepared_at,monitor_generation)
                SELECT ?,session_id,child_id,operation,prepared_at,monitor_generation
                FROM document_operation_delivery WHERE client_action_id='ocr-action'""", (f'saved-{i}',))
            c.execute("""INSERT INTO document_operation_receipt
                SELECT ?,session_id,child_id,operation,?,revision_id,content_sha256,completed_at
                FROM document_operation_receipt WHERE client_action_id='ocr-action'""", (f'saved-{i}', f'art-{i}'))
        c.commit()
    uncertain = [f'busy-{i}' for i in range(128)]
    for action in uncertain:
        service.prepare(sid, action, 'ocr')
    displayed = service.pending(sid)
    assert {r['client_action_id'] for r in displayed} == set(uncertain)
    service.prepare(sid, 'next-ocr', 'ocr', uncertain)
    assert service.pending(sid)[0]['client_action_id'] == 'next-ocr'
    assert service.acknowledge(sid, 'ocr-action', 'ocr')['status'] == 'saved'


@pytest.mark.parametrize('scenario', ['different pixels', 'new camera round', 'old body never arrived', 'independent client'])
def test_identical_frame_guard_requires_received_bytes_and_explicit_same_round_replacement(inspection, scenario):
    runtime, _, monitor = inspection
    db, _, sid, _ = runtime
    service = DocumentOperationReceipts(db)
    original = 'earlier-picture'
    service.prepare(sid, original, 'ocr')
    if scenario != 'old body never arrived':
        service.require_current_delivery(sid, original, 'ocr', claim=True, frame_sha256='a' * 64)
    if scenario == 'new camera round':
        monitor.start(sid, 'next-round')
    service.prepare(sid, 'new-picture', 'ocr', [] if scenario == 'independent client' else [original])
    digest = ('b' if scenario == 'different pixels' else 'a') * 64
    DocumentOperationReceipts(db).require_current_delivery(sid, 'new-picture', 'ocr', claim=True, frame_sha256=digest)


def test_same_session_late_posts_cannot_restore_the_old_page_and_final_page_receipt_is_atomic(tmp_path, monkeypatch):
    from test_app import client_for
    from test_document_ocr_preview import configure, image_request, start_homework

    with client_for(tmp_path) as client:
        configure(client)
        root, db, generation = start_homework(client)
        receipt = root + '/receipts/'
        old_ocr, fresh_ocr = 'missed-original-ocr', 'fresh-captured-ocr'
        old_page, fresh_page = 'delayed-original-revision', 'fresh-actual-revision'
        for kind, original, fresh in [('ocr', old_ocr, fresh_ocr), ('revision', old_page, fresh_page)]:
            assert client.post(receipt + kind + '/' + original + '/prepare').is_success
            assert client.post(receipt + kind + '/' + fresh + '/prepare', json={'supersedes': [original]}).is_success
        frame_data = image_request(generation)['image_base64']
        stale = client.post(root + '/ocr', json={'image_base64': frame_data, 'client_action_id': old_ocr})
        assert stale.status_code == 409 and stale.json()['detail'] == 'DOCUMENT_DELIVERY_SUPERSEDED'
        ocr = client.post(root + '/ocr', json={'image_base64': frame_data, 'client_action_id': fresh_ocr})
        assert ocr.is_success, ocr.text
        page_body = {'artifact_id': ocr.json()['artifact_id'], 'client_action_id': old_page, 'content_signature': 'fresh-sheet'}
        stale = client.post(root + '/revisions', json=page_body)
        assert stale.status_code == 409 and stale.json()['detail'] == 'DOCUMENT_DELIVERY_SUPERSEDED'
        page_body['client_action_id'] = fresh_page
        record = DocumentOperationReceipts.record
        def fail_before_commit(self, *args, **kwargs):
            record(self, *args, **kwargs)
            assert kwargs['connection'].in_transaction
            raise ValueError('INJECTED_BEFORE_COMMIT')
        with monkeypatch.context() as injected:
            injected.setattr(DocumentOperationReceipts, 'record', fail_before_commit)
            failed = client.post(root + '/revisions', json=page_body)
            assert failed.status_code == 409 and failed.json()['detail'] == 'INJECTED_BEFORE_COMMIT'
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 0
            assert c.execute("SELECT count(*) FROM document_operation_receipt WHERE operation='revision'").fetchone()[0] == 0
        saved = client.post(root + '/revisions', json=page_body)
        assert saved.is_success, saved.text
        page_id = saved.json()['revision_id']
        assert client.post(root + '/start', json={'client_action_id': 'next-camera-generation'}).is_success
        stale = client.post(root + '/ocr', json={'image_base64': frame_data, 'client_action_id': fresh_ocr})
        assert stale.status_code == 409 and stale.json()['detail'] == 'DOCUMENT_DELIVERY_PREVIOUS_GENERATION'

    with client_for(tmp_path) as restarted:
        assert restarted.get(receipt + 'ocr/' + old_ocr).json()['status'] == 'unconfirmed'
        assert restarted.get(receipt + 'revision/' + old_page).json()['status'] == 'unconfirmed'
        assert restarted.get(receipt + 'revision/' + fresh_page).json()['revision_id'] == page_id
        with restarted.app.state.document_monitoring.database.connect() as c:
            assert c.execute('SELECT count(*) FROM capture_artifact').fetchone()[0] == 1
            assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 1
