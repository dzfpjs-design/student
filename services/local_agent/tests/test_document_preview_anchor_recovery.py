import base64
from hashlib import sha256
from uuid import uuid4

import pytest

from home_study_agent.document_visual_registration import LandmarkCache, extract_landmarks
from home_study_agent.local_ocr.service import OCR_PIPELINE_VERSION
from test_app import client_for
from test_document_ocr_preview import start_homework
from test_document_visual_registration import PAGE, math_paper


# One arithmetic sheet. Each tuple omits whole question areas to model a hand.
FIRST = (0, 2, 4)
INTERVENING = (1, 2, 5, 6)
COMPLEMENT = (0, 1, 4, 7)
AMBIGUOUS = (7,)


@pytest.fixture
def paper_camera(tmp_path, monkeypatch):
    with client_for(tmp_path) as client:
        root, database, generation = start_homework(client)
        readings = {}
        # The recognizer exposes known text boxes. Encoded ink, ORB, transforms,
        # registration decisions, HTTP, storage and readback all run normally.
        monkeypatch.setattr(client.app.state.local_ocr, '_process', lambda image, *_a, **_k: readings[sha256(image).hexdigest()])

        def upload(hidden, *, page=PAGE, changed=None):
            raw, _, reading = math_paper(hidden=hidden, changed=changed)
            signature = sha256(raw).hexdigest()
            readings[signature] = {**reading, 'question_blocks': [], 'pipeline_version': OCR_PIPELINE_VERSION}
            result = client.post(root + '/previews', json={
                'image_base64': base64.b64encode(raw).decode(), 'frame_signature': signature,
                'client_action_id': str(uuid4()), 'expected_generation': generation,
                'expected_lease_id': 'preview-lease', 'expected_phase': 'homework_capture', 'page_token': page})
            assert result.status_code == 200, result.text
            return result.json()

        yield upload, lambda: client.get(root + '/previews').json()['items'], database


def test_complementary_writing_directly_recovers_the_unique_earlier_anchor(paper_camera):
    upload, history, database = paper_camera
    first, intervening = upload(FIRST), upload(INTERVENING)
    assert all(item['page_draft']['anchor_preview_id'] == item['preview_id'] for item in (first, intervening))
    result = upload(COMPLEMENT)
    draft = result['page_draft']
    assert draft['merged'] and draft['frame_count'] == 2
    assert draft['anchor_preview_id'] == first['preview_id']
    assert draft['registration']['anchor_frame_sha256'] == first['frame_signature']
    assert {line['preview_id'] for line in draft['lines']} == {first['preview_id'], result['preview_id']}
    assert result in history()
    with database.connect() as connection:
        assert connection.execute('SELECT COUNT(*) FROM document_page_revision').fetchone()[0] == 0
    repeated = upload(COMPLEMENT)
    assert repeated['page_draft']['reason'] == 'duplicate_frame'
    assert repeated['page_draft']['anchor_preview_id'] == first['preview_id']


def test_two_unrelated_candidate_groups_matching_a_new_frame_cannot_choose_each_others_history(paper_camera):
    upload, _, _ = paper_camera
    first, intervening = upload(FIRST), upload(INTERVENING)
    assert first['page_draft']['reason'] == intervening['page_draft']['reason'] == 'anchor_started'
    current = upload(AMBIGUOUS)
    draft = current['page_draft']
    assert not draft['merged'] and draft['frame_count'] == 1
    assert draft['registration']['status'] == 'ambiguous_anchor'
    assert {line['preview_id'] for line in draft['lines']} == {current['preview_id']}


def test_replaying_an_older_candidate_never_revives_its_accumulated_history(paper_camera):
    upload, _, _ = paper_camera
    first = upload(FIRST)
    linked = upload(COMPLEMENT)
    assert linked['page_draft']['merged']
    intervening = upload(INTERVENING)
    assert not intervening['page_draft']['merged']
    replay = upload(FIRST)
    assert not replay['page_draft']['merged'] and replay['page_draft']['frame_count'] == 1
    assert replay['page_draft']['anchor_preview_id'] == replay['preview_id'] != first['preview_id']
    assert {line['preview_id'] for line in replay['page_draft']['lines']} == {replay['preview_id']}
    assert upload(FIRST)['page_draft']['reason'] == 'duplicate_frame'


def test_different_arithmetic_content_on_the_same_printed_template_never_inherits_a_candidate(paper_camera):
    upload, _, _ = paper_camera
    first, intermediate = upload(FIRST), upload(INTERVENING)
    assert not intermediate['page_draft']['merged']
    changed = {(question, i): str(800 + question * 13 + i * 7)
               for question in range(8) for i in (1, 3, 4, 5, 6)}
    new_sheet = upload(AMBIGUOUS, changed=changed)
    draft = new_sheet['page_draft']
    assert not draft['merged'] and draft['frame_count'] == 1
    assert draft['anchor_preview_id'] not in (first['preview_id'], intermediate['preview_id'])
    assert {line['preview_id'] for line in draft['lines']} == {new_sheet['preview_id']}
    # Explicitly replacing the source token must discard every prior candidate.
    next_source = upload(COMPLEMENT, page=str(uuid4()))
    assert next_source['page_draft']['anchor_preview_id'] == next_source['preview_id']
    assert next_source['page_draft']['frame_count'] == 1


def test_candidate_pool_caps_work_expires_each_anchor_and_erases_the_whole_child_scope():
    raw, frame, _ = math_paper()
    landmarks = extract_landmarks(raw, frame)
    scope = ('session', 'child', 'homework_capture', 'lease', 1, PAGE)
    elapsed = [0.]
    pool = LandmarkCache(ttl=60, clock=lambda: elapsed[0])
    try:
        for index in range(4):
            pool.put(scope, str(index), landmarks)
        assert pool.anchor_ids(scope) == ('3', '2', '1')
        elapsed[0] = 50
        assert pool.touch(scope, '1', frame['frame_sha256'])
        assert pool.get(scope, '2', frame['frame_sha256']) is landmarks
        elapsed[0] = 61
        assert pool.anchor_ids(scope) == ('1',)
        pool.put(scope, '4', landmarks)
        pool.clear('child')
        assert not pool.anchor_ids(scope)
    finally:
        pool.clear()
