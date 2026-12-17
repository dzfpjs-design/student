"""Interrupted OCR remains local evidence, never a new source for grading."""
from datetime import datetime

from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.local_ocr.cache_lifecycle import request_digest
from test_document_ocr_preview import image_request, start_homework
from test_parent_assisted_pages import BASE, CHILD, LOCAL, unlock
from test_visual_capture_producer import configure


PATH = BASE + '/assisted-page-history'


def _client(path, remote=False):
    settings = Settings(data_dir=path, database_path=path/'app.db', maintenance_enabled=False,
                        session_token=LOCAL['X-HSC-Session'])
    return TestClient(create_app(settings), client=('2001:db8::1' if remote else '127.0.0.1', 4151),
                      headers=LOCAL)


def _archive(client, root, generation, action):
    source = image_request(generation, signed=True)
    response = client.post(root+'/ocr', json={'image_base64': source['image_base64'], 'client_action_id': action})
    assert response.status_code == 200, response.text
    artifact = response.json()['artifact_id']
    archived = client.post(root+'/previews/interrupted', json=dict(
        artifact_id=artifact, expected_generation=generation, expected_lease_id=source['expected_lease_id']))
    assert archived.status_code == 200, archived.text
    return artifact, archived.json()['preview_id']


def test_parent_reads_interrupted_page_after_restart_but_cannot_select_it(tmp_path, monkeypatch):
    with _client(tmp_path) as client:
        configure(client)
        root, db, generation = start_homework(client)
        sid = root.split('/')[3]
        headers = unlock(client, setup=True)
        artifact, history = _archive(client, root, generation, 'archived-full-page')
        assert client.get(PATH).status_code == 401
        assert client.get(PATH, headers={**headers, 'X-HSC-Session':'invalid'}).status_code == 401
        response = client.get(PATH, headers=headers)
        assert response.status_code == 200 and response.headers['Cache-Control'] == 'no-store'
        with db.connect() as c:
            created = c.execute("SELECT created_at FROM ocr_job WHERE request_id='pipeline:archived-full-page'").fetchone()[0]
            warning = c.execute("SELECT status FROM capture_artifact WHERE artifact_id=?", (artifact,)).fetchone()[0]
            assert datetime.fromisoformat(created).tzinfo is not None
        expected = dict(child_id=CHILD, next_before=None, items=[
            dict(history_id=history, created_at=created, text='1. Calculate the perimeter.',
                 quality_warning=warning == 'quality_warning', review_only=True, history_reason='interrupted')])
        assert response.json() == expected
        assert not client.get(PATH.replace(CHILD, 'child-junior-3'), headers=headers).json()['items']
        assert client.get(PATH.replace(CHILD, 'child-junior-3'), headers=headers,
                          params={'before': history}).status_code == 409
        options = client.get(BASE+'/assisted-page-previews', headers=headers,
                             params={'session_id': sid, 'include_published': True}).json()
        assert options == {'items': [], 'has_more': False}
        for source in ({'preview_ids': [history]}, {'artifact_id': artifact}):
            result = client.post(BASE+'/assisted-pages', headers=headers, json={
                'session_id': sid, 'whole_page_assisted': True, 'client_action_id': 'history-no-intake', **source})
            assert result.status_code in {404, 409}, result.text
        # Re-lock while material is being read. The endpoint must not deliver
        # the successful snapshot after parent access has expired.
        auth = client.app.state.parent_auth
        require = auth.require

        def revoke(token):
            require(token)
            auth._tokens.pop(token)
        monkeypatch.setattr(auth, 'require', revoke)
        assert client.get(PATH, headers=headers).status_code == 401
    with _client(tmp_path) as client:
        headers = unlock(client, setup=False)
        assert client.get(PATH, headers=headers).json() == expected
        with db.connect() as c:
            assert not c.execute('SELECT 1 FROM document_page_revision').fetchone()
            assert not c.execute('SELECT 1 FROM observed_answer_evidence').fetchone()
            assert not c.execute('SELECT 1 FROM daily_report').fetchone()
            c.execute('DELETE FROM capture_artifact WHERE artifact_id=?', (artifact,))
            c.commit()
        assert not client.get(PATH, headers=headers).json()['items']
    with _client(tmp_path, remote=True) as client:
        assert client.get(PATH, headers=headers).status_code == 403


def test_interrupted_archive_rejects_mismatched_or_withdrawn_sources(tmp_path):
    with _client(tmp_path) as client:
        configure(client)
        root, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        artifact, _ = _archive(client, root, generation, 'withdraw-history')

        def read():
            response = client.get(PATH, headers=headers)
            assert response.status_code == 200, response.text
            return response.json()['items']

        assert len(read()) == 1
        # Mutate independently so a previous failure cannot mask a later one.
        for table, field, value in (
            ('ocr_job', 'owner_key', 'untrusted'),
            ('ocr_job', 'owner_epoch', 'obsolete'),
            ('ocr_job', 'created_at', '2025-01-01'),
            ('ocr_job', 'image_hash', 'a'*64),
            ('ocr_job', 'result_json', '{}'),
            ('ocr_job', 'result_json', 'broken'),
            ('ocr_job', 'child_id', 'child-junior-3'),
            ('capture_artifact', 'extracted_text', 'other text'),
            ('capture_artifact', 'details_json', '{}'),
            ('document_operation_receipt', 'content_sha256', 'b'*64),
            ('sensor_lease', 'device_type', 'microphone'),
            ('sensor_lease', 'expires_at', '2000-01-01T00:00:00+00:00'),
        ):
            with db.connect() as c:
                initial, = c.execute(f'SELECT {field} FROM {table}').fetchall()
                c.execute(f'UPDATE {table} SET {field}=?', (value,))
                c.commit()
                assert not read(), (table, field)
                c.execute(f'UPDATE {table} SET {field}=?', (initial[0],))
                c.commit()
        with db.connect() as c:
            original = c.execute('SELECT details_json FROM capture_artifact').fetchone()[0]
            for path, value in (('monitor_capture_kind', 'multiframe_candidate'),
                                ('monitor_history_at', '2025-01-01'), ('quality', 'invalid'),
                                ('monitor_capture_phase', 'study'), ('monitor_generation', generation + 1),
                                ('monitor_lease_digest', 'wrong'), ('monitor_frame_sha256', 'wrong'),
                                ('local_pipeline.image_sha256', 'wrong')):
                c.execute('UPDATE capture_artifact SET details_json=json_set(?,?,?)', (original, '$.'+path, value))
                c.commit()
                assert not read(), path
            c.execute('UPDATE capture_artifact SET details_json=?', (original,))
            c.commit()
            assert len(read()) == 1
            c.execute("""INSERT INTO deletion_job(deletion_id,child_id,scope,target_type,target_id,status,created_at,updated_at)
                VALUES ('delete-history',?,'one','capture_artifact',?,'pending',datetime('now'),datetime('now'))""",
                (CHILD, artifact))
            c.commit()
            assert client.get(PATH, headers=headers).status_code == 409
            c.execute("UPDATE deletion_job SET status='completed' WHERE deletion_id='delete-history'")
            c.commit()
            assert not read()
            c.execute("DELETE FROM deletion_job WHERE deletion_id='delete-history'")
            c.execute("INSERT INTO ocr_request_tombstone VALUES (?, 'deleted')",
                      (request_digest('pipeline:withdraw-history'),))
            c.commit()
            assert not read()


def test_interrupted_history_uses_independent_cursor_despite_new_capture_and_a_bad_record(tmp_path):
    with _client(tmp_path) as client:
        configure(client)
        root, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        ids = [_archive(client, root, generation, f'history-page-{i}')[1] for i in range(12)]
        with db.connect() as c:
            c.execute("UPDATE ocr_job SET owner_key='isolated' WHERE request_id='pipeline:history-page-6'")
            c.commit()
        first = client.get(PATH, headers=headers).json()
        assert first['next_before'] == ids[1]
        assert [r['history_id'] for r in first['items']] == [i for i in reversed(ids[1:]) if i != ids[6]]
        _archive(client, root, generation, 'history-after-read')
        last = client.get(PATH, headers=headers, params={'before':first['next_before']}).json()
        assert last['next_before'] is None
        assert [r['history_id'] for r in last['items']] == [ids[0]]
        assert not client.get(BASE+'/assisted-page-previews', headers=headers,
                              params={'include_published':True}).json()['sessions']
