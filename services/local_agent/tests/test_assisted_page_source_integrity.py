"""The parent may see a local reading without being allowed to teach from it."""
from uuid import uuid4

import pytest

from fastapi.testclient import TestClient
from home_study_agent.app import create_app
from home_study_agent.config import Settings
from test_parent_assisted_pages import BASE, LOCAL, create_reading, image_request, start_homework, unlock
from test_document_page_question_inventory import A, B, source
from test_visual_capture_producer import capture, configure, revise

PATH = BASE + '/assisted-pages'


@pytest.fixture
def household(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db', maintenance_enabled=False,
                        session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4151)) as client:
        client.headers.update(LOCAL)
        configure(client)
        route, db, generation = start_homework(client)
        client.headers.update(unlock(client, setup=True))
        sid = route.split('/')[3]
        original = client.app.state.local_ocr._process

        def synthetic(image, *args, **kwargs):
            result = original(image, *args, **kwargs)
            reading = source('paper', [('question', '1. ' + A, False)])['result']
            return {**result, 'quality': {**result['quality'], 'issues': [], 'messages': []},
                    'lines': reading['lines'], 'question_blocks': reading['question_blocks']}
        monkeypatch.setattr(client.app.state.local_ocr, '_process', synthetic)
        payload = {'session_id': sid, 'expected_count': 1, 'helper': 'mother', 'whole_page_assisted': True,
                   'client_action_id': 'record-test-page'}
        yield client, route, db, generation, payload


def untouched(db):
    with db.connect() as c:
        for table in ('parent_assisted_page', 'parent_assisted_page_action', 'mistake_learning_card'):
            assert c.execute('SELECT count(*) FROM '+table).fetchone()[0] == 0


def test_fixed_flicker_history_is_visible_but_cannot_be_a_source(household):
    client, route, db, gen, data = household
    response = client.post(route+'/previews', json={**image_request(gen, signed=True),
                           'expected_phase': 'homework_capture', 'history_only': True})
    assert response.status_code == 200, response.text
    pid = response.json()['preview_id']
    attempt = client.post(PATH, json={**data, 'preview_ids': [pid], 'parent_confirms_same_page': True})
    assert attempt.status_code == 409, attempt.text[:320]
    untouched(db)
    listing = client.get(BASE+'/assisted-page-previews', params={'session_id': data['session_id']}).json()['items']
    assert len(listing) == 1 and listing[0]['preview_id'] == pid
    assert listing[0]['text'] and listing[0]['review_only'] is True
    assert listing[0]['history_reason'] == 'fixed_flicker' and 'printed_pair' not in listing[0]


@pytest.mark.parametrize('formal', [True, False])
def test_a_revoked_request_cannot_issue_cards_even_if_its_job_remains(household, formal):
    from home_study_agent.local_ocr.cache_lifecycle import request_digest
    client, route, db, gen, data = household
    sid = data['session_id']
    if formal:
        artifact, _ = capture(client, sid, key='retention-test')
        revise(client, sid, artifact).raise_for_status()
        data['artifact_id'] = artifact['artifact_id']
    else:
        preview = client.post(route+'/previews', json=image_request(gen, signed=True))
        preview.raise_for_status()
        data['preview_ids'] = [preview.json()['preview_id']]
    with db.connect() as c:
        job, = c.execute('SELECT request_id FROM ocr_job WHERE session_id=?', (sid,)).fetchall()
        c.execute('INSERT INTO ocr_request_tombstone VALUES(?,?)', (request_digest(job[0]), 'deleted'))
        c.commit()
    listing = client.get(BASE+'/assisted-page-previews', params={'session_id': sid, 'include_published': True})
    item, = listing.json()['items']
    assert item['review_only'] and 'suggested_work' not in item
    assert client.post(PATH, json=data).status_code == 409
    untouched(db)


def test_unpublished_and_mismatched_pipeline_receipts_cannot_issue_cards(household):
    client, route, db, gen, data = household
    sid = data['session_id']
    artifact, _ = capture(client, sid, key='paper-identity-check')
    data['artifact_id'] = artifact['artifact_id']
    assert client.post(PATH, json=data).status_code in (404, 409)
    untouched(db)
    revise(client, sid, artifact).raise_for_status()
    with db.connect() as c:
        c.execute('UPDATE ocr_job SET monitor_generation=monitor_generation+1 WHERE artifact_id=?', (data['artifact_id'],))
        c.commit()
    denied = client.post(PATH, json=data)
    assert denied.status_code in (404, 409), denied.text[:320]
    untouched(db)


def test_preview_ownership_mismatch_is_not_a_blank_parent_registration(household, monkeypatch):
    client, route, db, gen, data = household
    pid = create_reading(client, monkeypatch, route, gen, 'mixed-owner-request', items=[('question', '1. '+A, False)])
    with db.connect() as c:
        c.execute("UPDATE ocr_job SET child_id='child-junior-3' WHERE request_id='document-preview:mixed-owner-request'")
        c.commit()
    item, = client.get(BASE+'/assisted-page-previews', params={'session_id': data['session_id']}).json()['items']
    assert item['review_only'] and item['history_reason'] == 'source_unverified'
    denied = client.post(PATH, json={**data, 'preview_ids': [pid]})
    assert denied.status_code in (404, 409), denied.text[:320]
    untouched(db)


def test_same_pixels_from_later_generation_do_not_join_published_page(household, monkeypatch):
    client, route, db, gen, data = household
    sid = data['session_id']
    artifact, _ = capture(client, sid, key='original-image')
    revise(client, sid, artifact).raise_for_status()
    new_gen = client.post(route+'/start', json={'client_action_id': 'restarted-capture'}).json()['generation']
    assert new_gen != gen
    pid = create_reading(client, monkeypatch, route, new_gen, 'new-identical-frame', items=[('question','1. '+A,False)])
    denied = client.post(PATH, json={**data, 'artifact_id': artifact['artifact_id'], 'preview_ids': [pid],
                                     'parent_confirms_same_page': True})
    assert denied.status_code == 409, denied.text[:320]
    untouched(db)
    independent = client.post(PATH, json={**data, 'preview_ids': [pid]})
    assert independent.status_code == 200 and independent.json()['artifact_id'] is None


def _publish_shutter(household, token):
    client, route, _, generation, data = household
    body = {'image_base64': image_request(generation, signed=True)['image_base64'],
            'client_action_id': 'parent-source-shutter'}
    if token is not None:
        body['paper_context'] = dict(page_token=token, expected_generation=generation, expected_lease_id='preview-lease')
    response = client.post(route+'/ocr', json=body)
    response.raise_for_status()
    revise(client, data['session_id'], response.json()).raise_for_status()
    return response.json()['artifact_id']


@pytest.mark.parametrize('reason', ['different_token', 'missing_token', 'incomplete_window'])
def test_same_pixels_cannot_link_different_paper_windows(household, monkeypatch, reason):
    client, route, db, gen, data = household
    token = str(uuid4())
    artifact = _publish_shutter(household, token)
    if reason == 'incomplete_window':
        with db.connect() as c:
            c.execute("""UPDATE capture_artifact SET details_json=json_remove(details_json,
                '$.monitor_paper_window.scope') WHERE artifact_id=?""", (artifact,))
            c.commit()
    else:
        token = str(uuid4()) if reason == 'different_token' else None
    pid = create_reading(client, monkeypatch, route, gen, 'other-window-preview',
                         items=[('question', '2. '+B, False)], page_token=token)
    body = {**data, 'expected_count': 2, 'preview_ids': [pid]}
    denied = client.post(PATH, json={**body, 'artifact_id': artifact, 'parent_confirms_same_page': True})
    assert denied.status_code == 409
    untouched(db)
    independent = client.post(PATH, json=body)
    assert independent.status_code == 200 and independent.json()['artifact_id'] is None
    assert independent.json()['recognized_count'] == 1
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0] == 1


@pytest.mark.parametrize('legacy', [False, True])
def test_same_frame_can_link_same_window_and_pre_window_shutters(household, monkeypatch, legacy):
    client, route, _, gen, data = household
    token = str(uuid4())
    artifact = _publish_shutter(household, None if legacy else token)
    pid = create_reading(client, monkeypatch, route, gen, 'same-window-preview',
                         items=[('question', '1. '+A, False)], page_token=token)
    linked = client.post(PATH, json={**data, 'preview_ids': [pid]})
    assert linked.status_code == 200 and linked.json()['artifact_id'] == artifact
    assert linked.json()['recognized_count'] == 1


def test_formal_fragment_uses_only_same_window_history_aliases(household, monkeypatch):
    from home_study_agent import document_printed_history
    from test_document_printed_history import TAIL
    client, route, _, gen, data = household
    token = str(uuid4())
    items = [('question', '1. '+A, False), ('fragment', TAIL, True)]
    original = client.app.state.local_ocr._process

    def read_fragment(*args, **kwargs):
        result = original(*args, **kwargs)
        reading = source('fragment', items)['result']
        return {**result, 'lines': reading['lines'], 'question_blocks': reading['question_blocks']}

    monkeypatch.setattr(client.app.state.local_ocr, '_process', read_fragment)
    artifact = _publish_shutter(household, token)
    eligible = create_reading(client, monkeypatch, route, gen, 'same-window-fragment', items=items, page_token=token)
    create_reading(client, monkeypatch, route, gen, 'other-window-fragment', items=items, page_token=str(uuid4()))
    recover = document_printed_history.recover_missing_printed_questions
    seen = []

    def inspect(c, child, session, selected_ids, *args, **kwargs):
        seen.append((selected_ids, kwargs['source_aliases']))
        return recover(c, child, session, selected_ids, *args, **kwargs)

    monkeypatch.setattr(document_printed_history, 'recover_missing_printed_questions', inspect)
    recorded = client.post(PATH, json={**data, 'artifact_id': artifact, 'expected_count': 2})
    assert recorded.status_code == 200 and recorded.json()['partial_questions']
    assert seen == [([eligible], {artifact: [eligible]})]


def test_new_action_cannot_relabel_preview_token_after_original_save(household, monkeypatch):
    client, route, db, gen, data = household
    pid = create_reading(client, monkeypatch, route, gen, 'page-identity-original', page_token=str(uuid4()),
                         items=[('question', '1. '+B, False)])
    body = {**data, 'preview_ids': [pid]}
    saved = client.post(PATH, json=body)
    assert saved.status_code == 200 and saved.json()['complete']
    with db.connect() as c:
        c.execute("UPDATE document_ocr_preview SET page_token=? WHERE preview_id=?", (str(uuid4()), pid))
        c.commit()
    assert client.post(PATH, json=body).json() == saved.json()  # historical ACK, no new card
    result = client.post(PATH, json={**body, 'client_action_id': 'new-action-after-relabel'})
    assert result.status_code == 409
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM parent_assisted_page_action').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0] == 1


def test_restored_receipts_remain_readable_but_cannot_create_fresh_evidence(household, monkeypatch):
    from home_study_agent.local_ocr.cache_lifecycle import quarantine_after_restore
    client, route, db, gen, data = household
    sid = data['session_id']
    artifact, _ = capture(client, sid, key='published-before-restore')
    revise(client, sid, artifact).raise_for_status()
    pid = create_reading(client, monkeypatch, route, gen, 'preview-before-restore',
                         items=[('question', '1. '+A, False)])
    body = {**data, 'preview_ids': [pid]}
    saved = client.post(PATH, json=body).json()
    assert saved['artifact_id'] == artifact['artifact_id'] and saved['complete']
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        quarantine_after_restore(c, 'synthetic-parent-review-restore')
        c.commit()
    listing = client.get(BASE+'/assisted-page-previews', params={
        'session_id': sid, 'include_published': True}).json()['items']
    assert len(listing) == 2
    assert all(row['review_only'] and row['history_reason'] == 'quarantined' and row['text'] for row in listing)
    assert client.get(PATH+'/'+saved['page_id']).json() == saved
    assert client.post(PATH, json=body).json() == saved
    for binding in ({'preview_ids': [pid]}, {'artifact_id': artifact['artifact_id']}):
        assert client.post(PATH, json={**data, **binding, 'client_action_id': str(uuid4())}).status_code in (404, 409)
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM parent_assisted_page_action').fetchone()[0] == 1
        assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0] == 1


def test_unsigned_legacy_preview_with_no_phase_still_uses_its_own_receipt(household):
    client, route, db, gen, data = household
    pid = client.post(route+'/previews', json=image_request(gen)).json()['preview_id']
    with db.connect() as c:
        c.execute("UPDATE document_ocr_preview SET phase=NULL WHERE preview_id=?", (pid,))
        c.commit()
    item, = client.get(BASE+'/assisted-page-previews', params={'session_id': data['session_id']}).json()['items']
    assert not item.get('review_only') and item['preview_id'] == pid
    saved = client.post(PATH, json={**data, 'preview_ids': [pid]})
    assert saved.status_code == 200 and saved.json()['recognized_count'] == 1


def test_invalid_formal_result_does_not_disqualify_verified_same_frame_preview(household, monkeypatch):
    client, route, db, gen, data = household
    sid = data['session_id']
    artifact, _ = capture(client, sid, key='unusable-formal-details')
    revise(client, sid, artifact).raise_for_status()
    pid = create_reading(client, monkeypatch, route, gen, 'separate-readable-preview',
                         items=[('question', '1. '+A, False)])
    with db.connect() as c:
        c.execute("UPDATE ocr_job SET result_json='{}' WHERE artifact_id=?", (artifact['artifact_id'],))
        c.commit()
    listing = client.get(BASE+'/assisted-page-previews', params={
        'session_id': sid, 'include_published': True}).json()['items']
    warning, = (row for row in listing if row.get('artifact_id'))
    assert warning['review_only'] and warning['history_reason'] == 'source_unverified'
    independent = client.post(PATH, json={**data, 'preview_ids': [pid]})
    assert independent.status_code == 200 and independent.json()['artifact_id'] is None
    assert independent.json()['recognized_count'] == 1
