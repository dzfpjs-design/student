"""Concurrent HTTP requests against one real camera-session lock, using synthetic frames only."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from home_study_agent.document_operation_receipts import DocumentOperationReceipts
from test_app import client_for
from test_document_ocr_preview import image_request, start_homework
from test_visual_capture_producer import configure


@pytest.mark.parametrize('change', ['none', 'pause', 'resume', 'replace_lease', 'superseded', 'timeout'])
def test_one_formal_frame_can_wait_for_its_preview_but_cannot_cross_ownership_changes(
        tmp_path, monkeypatch, change):
    with client_for(tmp_path) as c:
        configure(c)
        route, db, generation = start_homework(c)
        preview = {**image_request(generation, signed=True), 'expected_phase': 'homework_capture'}
        formal = {'image_base64': image_request(generation, diagonal=True)['image_base64'],
                  'client_action_id': 'handoff-formal-first'}
        second = {**formal, 'client_action_id': 'handoff-formal-second'}

        receipt = route + '/receipts/ocr/' + formal['client_action_id']
        assert c.post(receipt + '/prepare').is_success

        # Hold the actual local preview worker, outside any transaction. Its HTTP
        # request owns the reader, while pause and other requests must still run.
        entered, release, checked = Event(), Event(), Event()
        workflow = c.app.state.ocr_workflow
        finish = workflow.finish_recognition
        require = DocumentOperationReceipts.require_current_delivery

        def hold_first(scheduled, image):
            if not entered.is_set():
                entered.set()
                assert release.wait(15), 'preview was never released'
            return finish(scheduled, image)

        def observe_delivery(self, session_id, action_id, operation, **kwargs):
            result = require(self, session_id, action_id, operation, **kwargs)
            if action_id == formal['client_action_id'] and not kwargs.get('claim'):
                # Signal on the next loop turn, after the first request has
                # yielded to the event loop. No arbitrary sleep or lock mocks.
                asyncio.get_running_loop().call_soon(checked.set)
            return result

        monkeypatch.setattr(workflow, 'finish_recognition', hold_first)
        monkeypatch.setattr(DocumentOperationReceipts, 'require_current_delivery', observe_delivery)
        with ThreadPoolExecutor(max_workers=3) as pool:
            reading = pool.submit(c.post, route + '/previews', json=preview)
            try:
                assert entered.wait(5)
                pending = pool.submit(c.post, route + '/ocr', json=formal)
                assert checked.wait(5)
                busy = pool.submit(c.post, route + '/ocr', json=second).result(timeout=2)
                assert busy.status_code == 409 and 'DOCUMENT_OCR_BUSY' in busy.text
                assert not pending.done(), 'the first formal frame was dropped while its preview was busy'
                # Waiting must not mark a frame as dispatched. A cancelled wait
                # may be retried without being counted as a duplicate upload.
                with db.connect() as conn:
                    assert conn.execute('SELECT dispatched FROM document_operation_delivery WHERE client_action_id=?',
                                        (formal['client_action_id'],)).fetchone()[0] == 0
                if change == 'timeout':
                    expired = pending.result(timeout=7)
                    assert expired.status_code == 409 and 'DOCUMENT_OCR_BUSY' in expired.text
                    # Expiry frees only the waiting place. The preview is still
                    # running and the original request is safe to retry once.
                    checked.clear()
                    pending = pool.submit(c.post, route + '/ocr', json=formal)
                    assert checked.wait(2)
                    assert not pending.done()
                elif change in ('pause', 'resume'):
                    paused = pool.submit(c.post, route + '/pause',
                                         json={'client_action_id': 'pause-reader-handoff'}).result(timeout=2)
                    assert paused.is_success, paused.text
                    if change == 'resume':
                        resumed = c.post(route + '/resume', json={'client_action_id': 'resume-reader-handoff'})
                        assert resumed.is_success and resumed.json()['generation'] != generation
                elif change == 'superseded':
                    assert c.post(route + '/receipts/ocr/next-page-reading/prepare',
                                  json={'supersedes': [formal['client_action_id']]}).is_success
                elif change == 'replace_lease':
                    with db.connect() as conn:
                        conn.execute("UPDATE sensor_lease SET status='released' WHERE lease_id='preview-lease'")
                        conn.execute("""INSERT INTO sensor_lease SELECT 'replacement-lease',session_id,device_id,
                            device_type,'active',opened_at,last_renewed_at,expires_at,NULL,NULL
                            FROM sensor_lease WHERE lease_id='preview-lease'""")
                        conn.commit()
            finally:
                release.set()
            first = reading.result(timeout=10)
            result = pending.result(timeout=10)
        with db.connect() as conn:
            saved = conn.execute("""SELECT client_action_id,artifact_id FROM capture_artifact
                WHERE client_action_id LIKE 'handoff-formal-%'""").fetchall()
            jobs = conn.execute("""SELECT request_id FROM ocr_job
                WHERE request_id LIKE 'pipeline:handoff-formal-%'""").fetchall()
            if change not in ('none', 'timeout'):
                assert result.status_code == 409 and 'DOCUMENT_OCR_BUSY' not in result.text
                assert not saved and not jobs
                return
            assert first.is_success, first.text
            assert result.is_success, result.text
            assert [tuple(row) for row in saved] == [(formal['client_action_id'], result.json()['artifact_id'])]
            assert [row[0] for row in jobs] == ['pipeline:' + formal['client_action_id']]
            assert conn.execute("SELECT 1 FROM document_ocr_preview WHERE preview_id=?",
                                (first.json()['preview_id'],)).fetchone()
        assert c.get(receipt).json()['status'] == 'saved'
        replay = c.post(route + '/ocr', json=formal)
        assert replay.is_success and replay.json()['artifact_id'] == result.json()['artifact_id']
        revision = c.post(route + '/revisions', json={'artifact_id': result.json()['artifact_id'],
                          'content_signature': 'synthetic-page-handoff', 'client_action_id': 'handoff-publish-page'})
        assert revision.is_success, revision.text
        with db.connect() as conn:
            assert conn.execute('SELECT count(*) FROM document_page_revision WHERE artifact_id=?',
                                (result.json()['artifact_id'],)).fetchone()[0] == 1
