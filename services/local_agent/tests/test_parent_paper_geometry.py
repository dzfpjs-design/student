"""Parent paper history must only display a current, matching worksheet receipt."""
from dataclasses import replace

from test_document_vision_regions import parent
from test_visual_capture_producer import capture, revise
from test_worksheet_photo_consent import CHILD, OTHER, app_options, client, status, toggle
from test_worksheet_geometry import paper, setup as prepare_camera


URL = '/v1/parent/children/{}/mistake-learning/assisted-page-previews'
PLAIN = {'figure_label': '图4-9', 'question_number': None, 'printed_conditions': ['两个正方形'],
         'marks': [], 'visibility': 'readable', 'status': 'needs_review'}
DRAWING = {**PLAIN, 'marks': [{'kind': 'partition', 'origin': 'uncertain'}]}


def _seed(c, token, monkeypatch):
    # Exercise the actual upload gate, parser, and local persistence against synthetic
    # paper, synthetic OCR lines and an in-process transport. No network calls.
    assert toggle(c, token, status(c, token), True).is_success
    calls = []
    route, preview, _ = prepare_camera(c, monkeypatch, calls, allow=False)
    session = route.split('/')[3]
    preview(0)
    artifact, _ = capture(c, session, raw=paper('added')[0])
    revised = revise(c, session, artifact)
    assert revised.is_success, revised.text
    assert len(calls) == 2
    return session


def _expected(item):
    return DRAWING if 'artifact_id' in item else PLAIN


def _items(c, token, session, child=CHILD, **extra):
    response = c.get(URL.format(child), headers=token,
                     params={'session_id': session, 'include_published': True, **extra})
    assert response.is_success, response.text
    return response.json()['items']


def test_review_display_is_minimal_per_child_and_rechecks_consent_after_restart(tmp_path, monkeypatch):
    options = app_options(tmp_path, document_vision_min_interval_seconds=0)
    with client(options) as c:
        token = parent(c)
        session = _seed(c, token, monkeypatch)
        assert c.get(URL.format(CHILD), params={'session_id': session}).status_code == 401
        items = _items(c, token, session)
        assert len(items) == 2
        for item in items:
            assert item.get('geometry') == [_expected(item)]
        assert not _items(c, token, session, child=OTHER)
        assert not _items(c, token, 'different-session')
        assert len(_items(c, token, session, include_published=False)) == 1
        assert len(_items(c, token, session, offset=1)) == 1
    with client(options) as c:
        token = parent(c, unlock=True)
        restored = _items(c, token, session)
        assert len(restored) == 2 and all(i.get('geometry') == [_expected(i)] for i in restored)
        service = c.app.state.document_vision
        service.settings = replace(options, document_vision_base_url='https://other.example.org/v1')
        assert all('geometry' not in i for i in _items(c, token, session))
        service.settings = replace(options, document_vision_enabled=False)
        assert all('geometry' not in i for i in _items(c, token, session))
        service.settings = replace(options, document_vision_api_key='changed-synthetic-api-key')
        assert all('geometry' not in i for i in _items(c, token, session))
        service.settings = options
        assert toggle(c, token, status(c, token), False).is_success
        assert all('geometry' not in i for i in _items(c, token, session))
        assert toggle(c, token, status(c, token), True).is_success
        assert all('geometry' not in i for i in _items(c, token, session))


def test_history_ignores_corrupt_ambiguous_or_unbound_receipts(tmp_path, monkeypatch):
    with client(app_options(tmp_path, document_vision_min_interval_seconds=0)) as c:
        token = parent(c)
        session = _seed(c, token, monkeypatch)
        database = c.app.state.document_vision.database
        with database.connect() as db:
            rid, encoded = db.execute("""SELECT request_id, result_json FROM document_vision_request
                WHERE request_id LIKE 'preview:%' AND status='succeeded'""").fetchone()
            for field in ('$.request_id', '$.model', '$.privacy.consent_revision', '$.privacy.uploaded',
                          '$.privacy.original_frame_uploaded', '$.privacy.transmission_attempted',
                          '$.region_review.source_frame_sha256', '$.region_review.source_ocr_sha256',
                          '$.region_review.rows[0].line_index', '$.region_review.rows[0].frame_polygon',
                          '$.region_review.geometry[0].status', '$.region_review.geometry[0].figure_label'):
                db.execute("""UPDATE document_vision_request SET result_json=json_set(?,?,'different')
                    WHERE request_id=?""", (encoded, field, rid))
                db.commit()
                items = _items(c, token, session)
                assert len(items) == 2
                for item in items:
                    assert item.get('geometry') == ([DRAWING] if 'artifact_id' in item else None), field
            db.execute("UPDATE document_vision_request SET result_json='[' WHERE request_id=?", (rid,))
            db.commit()
            assert all('geometry' not in i for i in _items(c, token, session, include_published=False))
            db.execute('UPDATE document_vision_request SET result_json=? WHERE request_id=?', (encoded, rid))
            db.execute("""INSERT INTO document_vision_request
                (child_id,request_id,image_hash,status,reserved_tokens,charged_tokens,created_at,result_json,photo_material)
                SELECT child_id,request_id||':retry1',image_hash,status,reserved_tokens,charged_tokens,created_at,
                       json_set(result_json,'$.request_id',request_id||':retry1'),photo_material
                FROM document_vision_request WHERE request_id=?""", (rid,))
            db.commit()
            assert all('geometry' not in i for i in _items(c, token, session, include_published=False))
            db.execute("UPDATE document_vision_request SET status='failed' WHERE request_id=?", (rid,))
            db.commit()
            assert _items(c, token, session, include_published=False)[0]['geometry'] == [PLAIN]
            db.execute("UPDATE ocr_job SET result_json='{}' WHERE artifact_id IS NULL")
            db.commit()
            assert all('geometry' not in i for i in _items(c, token, session, include_published=False))
