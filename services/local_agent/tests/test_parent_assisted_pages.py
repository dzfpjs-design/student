from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.local_ocr.service import OCR_PIPELINE_VERSION
from test_document_ocr_preview import image_request, start_homework
from test_document_page_question_inventory import A, B, source

CHILD = 'child-primary-4'
BASE = f'/v1/parent/children/{CHILD}/mistake-learning'
LOCAL = {'X-HSC-Session': 'synthetic-assistance-local'}


def unlock(client, *, setup):
    response = client.post('/v1/parent/'+('setup' if setup else 'unlock'), json={'pin': '2468'}, headers=LOCAL)
    assert response.status_code == 200
    return {'X-HSC-Parent': response.json()['parent_token'], **LOCAL}


def create_reading(client, monkeypatch, route, generation, action, *, diagonal=False, items=(), page_token=None):
    reading = source(action, items)['result']
    monkeypatch.setattr(client.app.state.local_ocr, '_process', lambda *_a, **_k: {
        **reading, 'engine': 'rapidocr-onnx', 'pipeline_version': OCR_PIPELINE_VERSION})
    response = client.post(route+'/previews', json={**image_request(generation, signed=True, diagonal=diagonal),
                                                    'client_action_id': action, 'page_token': page_token})
    assert response.status_code == 200, response.text
    return response.json()['preview_id']


def test_assisted_paper_auth_cards_review_and_recovery(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4151)) as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        sid = route.split('/')[3]
        headers = unlock(client, setup=True)
        p1 = create_reading(client, monkeypatch, route, generation, 'synthetic-page-left',
                            items=[('question', '1. '+A, False), ('question', '2. '+B, False)])
        p2 = create_reading(client, monkeypatch, route, generation, 'synthetic-other-original', diagonal=True)
        path = BASE+'/assisted-pages'
        data = {'session_id': sid, 'preview_ids': [p1], 'subject': '数学', 'expected_question_numbers': [1, 2, 3], 'expected_count': 3,
                'helper': 'mother', 'whole_page_assisted': True, 'client_action_id': 'assisted-source-v1'}
        assert client.post(path, json=data).status_code == 401
        assert client.get(BASE+'/assisted-page-previews').status_code == 401
        assert client.get(BASE+'/assisted-page-previews',
                          headers=headers).json()['sessions'][0]['session_id'] == sid
        assert {r['preview_id'] for r in client.get(
            BASE+'/assisted-page-previews', params={'session_id': sid}, headers=headers).json()['items']} == {p1, p2}
        assert client.post(path, json={**data, 'preview_ids': [p1, p2]}, headers=headers).status_code == 409
        assert client.post(path, json={**data, 'session_id': 'wrong-session'}, headers=headers).status_code == 404
        assert client.post(path.replace(CHILD, 'another-child'), json=data, headers=headers).status_code == 404
        saved = client.post(path, json=data, headers=headers)
        assert saved.status_code == 200, saved.text
        result = saved.json()
        assert result['helper'] == 'mother' and result['observation'] == 'completed_with_parent_explanation'
        assert result['recognized_count'] == 2 and not result['complete']
        assert any(row['reason'] == 'expected_question_unresolved' and row['number']
                   == 3 for row in result['pending'])
        assert all(r['source_ids'] == [p1] for r in result['questions'])
        assert client.post(path, json=data, headers=headers).json() == result
        assert client.post(path, json={**data, 'helper': 'father'}, headers=headers).status_code == 409
        supplemented = client.post(
            path, json={**data, 'client_action_id': 'another-parent-confirmation'}, headers=headers).json()
        assert [q['mistake_id'] for q in supplemented['questions']] == [
            q['mistake_id'] for q in result['questions']]
        empty = client.post(path, json={**data, 'preview_ids': [p2], 'expected_question_numbers': [],
                                        'expected_count': None, 'client_action_id': 'unreadable-entire-page'}, headers=headers).json()
        assert empty['recognized_count'] == 0 and empty['pending'] and not empty['complete']
        with db.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM mistake_learning_card').fetchone()[0] == 2
            assert c.execute('SELECT COUNT(*) FROM mistake_learning_original_review').fetchone()[0] == 0
            assert c.execute('SELECT COUNT(*) FROM mistake_case').fetchone()[0] == 0
            for card in c.execute('SELECT * FROM mistake_learning_card'):
                assert card['submitted_answer'] == '' and card['source_type'] == 'parent_assisted_page'
                assert result['page_id'] in card['source_ref']
    with TestClient(create_app(settings), client=('127.0.0.1', 4151)) as restarted:
        headers = unlock(restarted, setup=False)
        page = restarted.get(path+'/'+result['page_id'], headers=headers).json()
        assert page == supplemented
        items = restarted.get(f'/v1/children/{CHILD}/mistake-learning', headers=LOCAL).json()['items']
        assert {item['mistake_id'] for item in items} == {q['mistake_id'] for q in page['questions']}
        assert all(item['review_due'] and item['original_review']['status'] == 'not_started' for item in items)
        assert all(item['source']['parent_assistance']['helper'] == 'mother' and
                   item['source']['parent_assistance']['requested_review'] == 'independent_retest' for item in items)
        from home_study_agent.mistake_learning_privacy import export_learning, purge_learning
        with restarted.app.state.document_monitoring.database.connect() as c:
            assert len(export_learning(c, CHILD)['parent_assisted_page']) == 2
            purge_learning(c, CHILD)
            c.commit()
        assert restarted.get(path, headers=headers).json()['items'] == []


def test_explicit_parent_same_page_groups_only_exact_continuous_source_and_amends_saved_page(tmp_path, monkeypatch):
    from uuid import uuid4
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4130)) as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        token = str(uuid4())
        p1 = create_reading(client, monkeypatch, route, generation, 'first-parent-verified-paper',
                            items=[('question', '1. '+A, False)], page_token=token)
        p2 = create_reading(client, monkeypatch, route, generation, 'second-parent-verified-paper', diagonal=True,
                            items=[('question', '2. '+B, False)], page_token=token)
        foreign = create_reading(client, monkeypatch, route, generation, 'parent-verified-new-source',
                                 items=[('question', '1. '+A, False)], page_token=str(uuid4()))
        path = BASE+'/assisted-pages'
        data = {'session_id': route.split('/')[3], 'preview_ids': [p1], 'subject': '数学', 'expected_question_numbers': [1, 2],
                'helper': 'mother', 'whole_page_assisted': True, 'client_action_id': 'parent-single-first'}
        one = client.post(path, json=data, headers=headers).json()
        assert one['recognized_count'] == 1
        combined = {**data, 'preview_ids': [p1, p2], 'client_action_id': 'parent-group-agreement'}
        assert client.post(path, json=combined, headers=headers).status_code == 409
        combined['parent_confirms_same_page'] = True
        assert client.post(
            path, json={**combined, 'preview_ids': [p1, foreign]}, headers=headers).status_code == 409
        response = client.post(path, json=combined, headers=headers)
        assert response.status_code == 200, response.text
        two = response.json()
        assert two['complete'] and two['recognized_count'] == 2 and two['parent_confirms_same_page']
        assert two['page_id'] == one['page_id']
        assert [q['source_ids'] for q in two['questions']] == [[p1], [p2]]
        assert {s['source_id'] for s in two['sources']} == {p1, p2}
        assert two['questions'][0]['mistake_id'] == one['questions'][0]['mistake_id']
        assert client.post(path, json=combined, headers=headers).json() == two


def test_disputed_number_after_supplement_is_held_without_a_false_mastery_or_an_active_bad_card(tmp_path, monkeypatch):
    from uuid import uuid4
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4160)) as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        token = str(uuid4())
        first = create_reading(client, monkeypatch, route, generation, 'first-clear-question',
                               items=[('question', '1. '+A, False)], page_token=token)
        changed = create_reading(client, monkeypatch, route, generation, 'new-conflicting-reading', diagonal=True,
                                 items=[('question', '1. '+A.replace('24', '28'), False)], page_token=token)
        path = BASE+'/assisted-pages'
        data = {'session_id': route.split('/')[3], 'preview_ids': [first], 'expected_count': 1, 'whole_page_assisted': True,
                'helper': 'mother', 'client_action_id': 'assistance-before-conflict'}
        page = client.post(path, json=data, headers=headers).json()
        assert page['recognized_count'] == 1 and page['complete']
        disputed = client.post(path, json={**data, 'client_action_id': 'assistance-with-conflict',
                                           'preview_ids': [first, changed], 'parent_confirms_same_page': True}, headers=headers)
        assert disputed.status_code == 200, disputed.text
        assert not disputed.json()['complete'] and disputed.json()['questions'] == []
        assert any(p['reason'] == 'conflicting_readings' for p in disputed.json()['pending'])
        assert not client.get(f'/v1/children/{CHILD}/mistake-learning').json()['items']
        with db.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM mistake_learning_original_review').fetchone()[0] == 0


def test_published_warning_keeps_full_text_after_restart_without_granting_intake(tmp_path):
    from test_visual_capture_producer import configure, capture, revise
    from home_study_agent.parent_assisted_pages import ParentAssistedPages
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    listing = BASE+'/assisted-page-previews'
    text = ('分栏练习，部分线条被遮住。\n' * 48) + '26 + 74 = 48'
    with TestClient(create_app(settings), client=('127.0.0.1', 4170)) as client:
        client.headers.update(LOCAL)
        configure(client)
        route, db, _ = start_homework(client)
        sid = route.split('/')[3]
        headers = unlock(client, setup=True)
        artifact, _ = capture(client, sid, key='warning-sheet')
        aid = artifact['artifact_id']
        with db.connect() as c:
            c.execute("""UPDATE capture_artifact SET status='quality_warning',extracted_text=?,
                details_json=json_set(details_json,'$.local_pipeline.quality.metrics.unread_boundary_ink',json('true'),
                    '$.local_pipeline.boundary_sign_review',json('[{"whole":"26+74=48","crop":"-26+74=48"},
                    {"whole":"38+1=39","crop":"-38+1=39"},{"whole":"26+74=48","crop":"-26+74=96"}]'))
                WHERE artifact_id=?""", (text, aid))
            c.commit()
        params = {'include_published': True, 'session_id': sid}
        assert client.get(listing, params=params, headers=headers).json()['items'] == []
        assert revise(client, sid, artifact).is_success
        assert client.get(listing, params={'session_id':sid}, headers=headers).json()['items'] == []
        assert not client.get(listing, params=params).is_success
        assert sid in [s['session_id'] for s in client.get(listing, params={'include_published':True},
                                                           headers=headers).json()['sessions']]
        shown = client.get(listing, params=params, headers=headers).json()['items']
        assert len(shown) == 1 and shown[0]['review_only'] is True
        assert shown[0]['unread_boundary_ink'] is True
        assert shown[0]['boundary_sign_review'] == [{'whole':'26+74=48','crop':'-26+74=48'}]
        assert shown[0]['text'] == text and shown[0]['artifact_id'] == aid
        assert 'preview_id' not in shown[0] and shown[0]['question_count'] is None
        data = {'session_id':sid,'artifact_id':aid,'expected_count':1,'helper':'mother',
                'whole_page_assisted':True,'client_action_id':'do-not-register-warning'}
        assert client.post(BASE+'/assisted-pages', json=data, headers=headers).status_code == 404
        with db.connect() as c:
            assert ParentAssistedPages._matching_formal(c,CHILD,sid,[]) is None
            assert not c.execute('SELECT 1 FROM parent_assisted_page').fetchone()
    with TestClient(create_app(settings), client=('127.0.0.1',4170)) as client:
        headers = unlock(client, setup=False)
        assert client.get(listing, params=params, headers=headers).json()['items'] == shown


def test_warning_sections_are_local_to_one_frame_and_reconstructed_after_restart(tmp_path):
    import json
    from test_visual_capture_producer import configure, capture, revise
    from test_worksheet_review_sections import synthetic
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    listing = BASE+'/assisted-page-previews'
    with TestClient(create_app(settings), client=('127.0.0.1', 4170)) as client:
        client.headers.update(LOCAL)
        configure(client)
        route, db, _ = start_homework(client)
        sid = route.split('/')[3]
        headers = unlock(client, setup=True)
        artifact, _ = capture(client, sid, key='warning-spread')
        aid = artifact['artifact_id']
        with db.connect() as c:
            receipt = json.loads(c.execute('SELECT details_json FROM capture_artifact WHERE artifact_id=?',
                                           (aid,)).fetchone()[0])
            sheet, text = synthetic(digest=receipt['monitor_frame_sha256'])
            receipt.update(sheet)
            c.execute("""UPDATE capture_artifact SET status='quality_warning',extracted_text=?,
                         details_json=? WHERE artifact_id=?""", (text, json.dumps(receipt), aid))
            c.commit()
        assert revise(client, sid, artifact).is_success
        params = {'include_published':True, 'session_id':sid}
        shown, = client.get(listing, params=params, headers=headers).json()['items']
        assert shown['text'] == text and shown['review_only'] is True
        assert [s['figure'] for s in shown['paper_sections']] == ['图3-2', '图3-5']
        assert [p['number'] for p in shown['paper_sections'][1]['parts']] == [1, 2]
        data = {'session_id':sid, 'artifact_id':aid, 'expected_count':2, 'helper':'mother',
                'whole_page_assisted':True, 'client_action_id':'never-register-sections'}
        assert client.post(BASE+'/assisted-pages', json=data, headers=headers).status_code == 404
    with TestClient(create_app(settings), client=('127.0.0.1', 4170)) as client:
        headers = unlock(client, setup=False)
        assert client.get(listing, params=params, headers=headers).json()['items'] == [shown]
        with db.connect() as c:
            c.execute("UPDATE capture_artifact SET extracted_text=? WHERE artifact_id=?", (text+'。', aid))
            c.commit()
        changed, = client.get(listing, params=params, headers=headers).json()['items']
        assert changed['text'] == text+'。' and 'paper_sections' not in changed


def test_formal_artifact_reads_its_own_completed_job_and_requires_same_image_for_preview_join(tmp_path, monkeypatch):
    from test_visual_capture_producer import configure, capture, revise
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4170)) as client:
        client.headers.update(LOCAL)
        configure(client)
        route, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        sid = route.split('/')[3]
        original = client.app.state.local_ocr._process

        def recognize(image, *args, **kwargs):
            result = original(image, *args, **kwargs)
            reading = source('printed', [('question', '1. '+A, False)])['result']
            # The text and orientation in this synthesized receipt are known.
            return {**result, 'quality': {**result['quality'], 'issues': [], 'messages': []},
                    'lines': reading['lines'], 'question_blocks': reading['question_blocks']}
        monkeypatch.setattr(client.app.state.local_ocr, '_process', recognize)
        artifact, _ = capture(client, sid, key='assisted-formal-source')
        revision = revise(client, sid, artifact)
        assert revision.status_code == 200, revision.text
        listing = BASE+'/assisted-page-previews'
        assert client.get(listing, params={'session_id': sid}, headers=headers).json()['items'] == []
        assert sid in [s['session_id'] for s in client.get(listing, params={'include_published': True}, headers=headers).json()['sessions']]
        paper = client.get(listing, params={'session_id': sid, 'include_published': True}, headers=headers).json()['items']
        assert [row['artifact_id'] for row in paper] == [artifact['artifact_id']]
        assert paper[0]['text'] and 'preview_id' not in paper[0]
        path = BASE+'/assisted-pages'
        data = {'session_id': sid, 'artifact_id': artifact['artifact_id'], 'expected_count': 1,
                'helper': 'mother', 'whole_page_assisted': True, 'client_action_id': 'record-formal-page'}
        saved = client.post(path, json=data, headers=headers)
        assert saved.status_code == 200, saved.text
        first = saved.json()
        assert first['recognized_count'] == 1 and first['complete']
        different = create_reading(client, monkeypatch, route, generation, 'another-camera-picture', diagonal=True)
        assert client.post(path, json={**data, 'preview_ids': [different], 'parent_confirms_same_page': True,
                                       'client_action_id': 'different-source-denied'}, headers=headers).status_code == 409
        same = create_reading(client, monkeypatch, route, generation, 'another-capture-same-image',
                              items=[('question', '1. '+A, False)])
        preview_only = {k: v for k, v in data.items() if k != 'artifact_id'}
        joined = client.post(path, json={**preview_only, 'preview_ids': [same],
                                         'client_action_id': 'same-source-joined'}, headers=headers)
        assert joined.status_code == 200, joined.text
        assert joined.json()['page_id'] == first['page_id']
        assert joined.json()['questions'][0]['mistake_id'] == first['questions'][0]['mistake_id']
        assert joined.json()['artifact_id'] == artifact['artifact_id']
    with TestClient(create_app(settings), client=('127.0.0.1', 4170)) as restarted:
        restored = restarted.get(path+'/'+first['page_id'], headers=unlock(restarted, setup=False))
        assert restored.status_code == 200 and restored.json() == joined.json()


def test_recheck_retires_only_the_old_unverifiable_history_card(tmp_path, monkeypatch):
    from home_study_agent.parent_assisted_pages import ParentAssistedPages
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings), client=('127.0.0.1', 4166)) as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        sid = route.split('/')[3]
        primary = create_reading(client, monkeypatch, route, generation, 'clear-primary-record',
                                 items=[('question', '1. '+A, False)])
        body = dict(session_id=sid, preview_ids=[primary], expected_count=2, whole_page_assisted=True,
                    helper='mother', subject='数学', client_action_id='save-old-sheet')
        path = BASE+'/assisted-pages'
        saved = client.post(path, json=body, headers=headers).json()
        # Migrate a legacy receipt which credited a second card to supplementary frames.
        old_extra = dict(number=2, section='', question_text='2. '+B, source_ids=['older-extra'],
                         corroborating_preview_ids=['older-extra'])
        with db.connect() as c:
            ParentAssistedPages._record_questions(c, CHILD, sid, saved['page_id'], '数学', saved['created_at'],
                                                  {'questions':[old_extra]}, [])
            c.commit()
        old = client.get(path+'/'+saved['page_id'], headers=headers).json()
        assert len(old['questions']) == 2
        checked = client.post(path, json={**body,'client_action_id':'recheck-old-sheet'}, headers=headers).json()
        assert not checked['complete'] and checked['questions'] == saved['questions']
        assert {'section':'','number':2,'reason':'historical_support_unavailable'} in checked['pending']
        active = client.get(f'/v1/children/{CHILD}/mistake-learning').json()['items']
        assert [card['mistake_id'] for card in active] == [saved['questions'][0]['mistake_id']]
        with db.connect() as c:
            assert c.execute('SELECT COUNT(*) FROM parent_assisted_page_question WHERE page_id=?',
                             (saved['page_id'],)).fetchone()[0] == 2
