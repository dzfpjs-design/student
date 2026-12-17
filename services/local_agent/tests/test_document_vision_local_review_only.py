"""An oblique reading can inform local review without authorizing any image route."""
import asyncio
from hashlib import sha256
import json

import pytest

from home_study_agent import document_vision
from home_study_agent.document_vision import DocumentVisionError
from test_document_vision import context, seed_artifact, service, synthetic_frame
from test_document_vision_regions import parent, seed, synthetic_source
from test_worksheet_photo_consent import CHILD, app_options, client, status, toggle


def _local_only():
    return {'quality': {'passed': False, 'orientation_evidence': {
        'ambiguous': False, 'local_review_only': True}}}


def _forbidden(*args, **kwargs):
    pytest.fail('A local-only page must stop before image preparation, reservation or transmission')


def _deny_routes(monkeypatch, vision):
    monkeypatch.setattr(vision._gate, 'prepare', _forbidden)
    monkeypatch.setattr(vision, '_prepare_regions', _forbidden)
    monkeypatch.setattr(document_vision.worksheet_photo, 'prepare', _forbidden)
    monkeypatch.setattr(vision, '_reserve', _forbidden)


@pytest.mark.parametrize('prior_result', [False, True])
def test_explicit_capture_obeys_the_stored_local_only_marker_without_a_region(context, monkeypatch, prior_result):
    database = context[1]
    artifact = seed_artifact(database)
    with database.connect() as db:
        details = {**artifact['details'], 'local_pipeline': _local_only()}
        if prior_result:
            details['cloud_vision_fallback'] = dict(status='needs_review', text='previous reading')
        db.execute('UPDATE capture_artifact SET details_json=?', (json.dumps(details),))
        db.commit()
    vision = service(context, _forbidden)
    _deny_routes(monkeypatch, vision)
    # The caller's stale artifact lacks the flag. Read the authoritative copy.
    response = asyncio.run(vision.analyze_if_needed('session-one', artifact, synthetic_frame(), allowed=True))
    cloud = response['details']['cloud_vision_fallback']
    assert response['extracted_text'] == artifact['extracted_text']
    assert cloud['status'] == 'blocked' and cloud['reason'] == 'DOCUMENT_VISION_REGIONS_UNPROVEN'
    assert cloud['protocol_stage'] == 'page_direction' and not cloud['privacy']['transmission_attempted']
    with database.connect() as db:
        stored = json.loads(db.execute('SELECT details_json FROM capture_artifact').fetchone()[0])
        assert stored['cloud_vision_fallback'] == (details['cloud_vision_fallback'] if prior_result else cloud)
        assert not db.execute('SELECT 1 FROM document_vision_request').fetchone()


@pytest.mark.parametrize('consent', [False, True])
def test_local_only_shutter_and_manual_or_automatic_preview_cannot_release_a_photo(tmp_path, monkeypatch, consent):
    settings = app_options(tmp_path)
    with client(settings) as app:
        frame, result = synthetic_source()
        result.update(_local_only())
        root, body, database, sid = seed(app, monkeypatch, _forbidden, fixture=(frame, result))
        vision = app.app.state.document_vision
        vision.settings = settings
        assert vision.configured
        token = parent(app)
        if consent:
            assert toggle(app, token, status(app, token), True).json()['enabled']
        _deny_routes(monkeypatch, vision)
        preview = app.post(root+'/previews', json=body)
        assert preview.status_code == 200, preview.text
        pid = preview.json()['preview_id']
        assert preview.json()['text'] == result['lines'][0]['text']
        route = f'/v1/parent/children/{CHILD}/document-previews/{pid}/cloud-review'
        for method in ('GET', 'POST'):
            blocked = app.request(method, route, headers=token)
            assert blocked.status_code == 409, blocked.text
            assert blocked.json()['detail']['code'] == 'DOCUMENT_VISION_REGIONS_UNPROVEN'
        capture = app.post(root+'/ocr', json={'image_base64':body['image_base64'],
                                               'client_action_id':'oblique-single-source'})
        assert capture.status_code == 200, capture.text
        local = capture.json()
        assert local['extracted_text'] == result['lines'][0]['text']
        fallback = local['details']['cloud_vision_fallback']
        assert fallback['status'] == 'blocked' and fallback['region_stage'] == 'page_direction'
        assert fallback['privacy']['transmission_attempted'] is False
        with database.connect() as db:
            assert not db.execute('SELECT 1 FROM document_vision_request').fetchone()
            saved = document_vision._preview_job(db, CHILD, pid)
            scope = document_vision._preview_scope(saved)
        # A previously prepared strip must still consult the persisted source.
        with pytest.raises(DocumentVisionError, match='DOCUMENT_VISION_REGIONS_UNPROVEN'):
            vision.analyze_page(b'', child_id=CHILD, session_id=sid, request_id='preview:'+pid,
                                local_ocr_insufficient=True, homework_capture=scope, prepared_sheet=object())
        # Previously retained results remain readable. There is no new provider call.
        receipt = {'status':'needs_review', 'region_review':{
            'source_frame_sha256':sha256(frame).hexdigest(), 'source_ocr_sha256':scope.result_sha256}}
        with database.connect() as db:
            db.execute("""INSERT INTO document_vision_request(child_id,request_id,image_hash,status,
                reserved_tokens,charged_tokens,created_at,result_json)
                VALUES (?,?,?,'succeeded',0,0,datetime('now'),?)""",
                (CHILD, 'preview:'+pid, scope.frame_sha256, json.dumps(receipt)))
            db.commit()
        assert app.get(route, headers=token).json()['result'] == receipt
        assert app.post(route, headers=token).json() == receipt
