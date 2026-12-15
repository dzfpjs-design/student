"""Synthetic published sheets, parent-only transcriptions and durable source isolation."""
import json

import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.mistake_learning_privacy import export_learning, purge_learning
from home_study_agent.parent_worksheet_reading import WorksheetReadings
from test_document_ocr_preview import start_homework
from test_parent_assisted_pages import BASE, CHILD, LOCAL, unlock
from test_visual_capture_producer import configure, capture, revise
from test_worksheet_review_sections import synthetic

URL = BASE + '/worksheet-readings'


def open_app(settings):
    return TestClient(create_app(settings), client=('127.0.0.1', 4170))


def publish(client, db, sid, key, new_width=None):
    artifact, _ = capture(client, sid, key=key)
    aid = artifact['artifact_id']
    with db.connect() as c:
        receipt = json.loads(c.execute('SELECT details_json FROM capture_artifact WHERE artifact_id=?',
                                       (aid,)).fetchone()[0])
        sheet, text = synthetic(digest=receipt['monitor_frame_sha256'])
        if new_width is not None:
            from home_study_agent.local_ocr.text_geometry import build
            lines = sheet['lines']
            lines[1]['text'] = f'如图3-5，长方形中有两个三角形，底为{new_width}厘米，'
            sheet['local_pipeline']['text_geometry'] = build(
                lines, frame_sha256=receipt['monitor_frame_sha256'], frame_size=(1200,800),
                prepared_size=(1200,800), frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]], degrees=180)
            text = '\n'.join(line['text'] for line in lines)
        receipt.update(sheet)
        c.execute("""UPDATE capture_artifact SET status='quality_warning',extracted_text=?,
                     details_json=? WHERE artifact_id=?""", (text, json.dumps(receipt), aid))
        c.commit()
    assert revise(client, sid, artifact, key='rev-' + key).is_success
    return aid, text


def scenario(settings, client):
    client.headers.update(LOCAL)
    configure(client)
    route, db, _ = start_homework(client)
    sid = route.split('/')[3]
    headers = unlock(client, setup=True)
    aid, text = publish(client, db, sid, 'example-original')
    return sid, db, headers, aid, text


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',
                    maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])


def request_for(sid, item, action='save'):
    req = dict(session_id=sid, revision_id=item['revision_id'], source_key=item['source_key'],
               action=action, expected_version=item['version'], client_action_id='transcribe-' + str(item['version']))
    if action == 'save':
        req['text'] = '原卷上长方形宽 3 厘米。'
    return req


def test_parent_correction_is_separate_from_ocr_and_idempotent_across_restart(settings):
    with open_app(settings) as client:
        sid, db, headers, aid, text = scenario(settings, client)
        params = dict(session_id=sid)
        assert client.get(URL, params=params).status_code == 401
        first = client.get(URL, headers=headers, params=params)
        assert first.headers['cache-control'] == 'no-store'
        left, right = first.json()['items']
        assert left['figure'] != right['figure']
        req = request_for(sid, right)
        assert client.post(URL, json=req).status_code == 401
        for change in (dict(source_key='0'*64),dict(session_id='other'),dict(revision_id='other')):
            assert client.post(URL, headers=headers, json={**req, **change}).status_code == 404
        for change in (dict(text='   '),dict(text='a\x00b'),dict(text='x'*1501),dict(expected_version=True)):
            assert client.post(URL, headers=headers, json={**req, **change}).status_code == 422
        saved = client.post(URL, headers=headers, json=req).json()['item']
        assert saved['version']==1 and saved['correction']==req['text'] and saved['lines']==right['lines']
    with open_app(settings) as client:
        headers = unlock(client, setup=False)
        assert client.get(URL, headers=headers, params=params).json()['items'] == [left, saved]
        assert client.post(URL, headers=headers, json=req).json()['item']==saved
        for change in (dict(text='another'),dict(client_action_id='outdated-version')):
            assert client.post(URL,headers=headers,json={**req, **change}).status_code==409
        edited = client.post(URL, headers=headers, json={**request_for(sid, saved),'text':'核对后为 5 厘米。'}).json()['item']
        assert edited['version']==2
        assert client.post(URL,headers=headers,json=req).status_code==409
        undo = request_for(sid, edited, 'revoke')
        assert client.post(URL, headers=headers, json=undo).is_success
    with open_app(settings) as client:
        headers = unlock(client, setup=False)
        now = client.get(URL, headers=headers, params=params).json()['items'][1]
        assert now['version']==3 and now['correction'] is None and now['lines']==right['lines']
        assert client.post(URL, headers=headers, json=undo).json()['item']==now
        with db.connect() as c:
            assert c.execute('SELECT extracted_text FROM capture_artifact WHERE artifact_id=?',(aid,)).fetchone()[0]==text
            assert not c.execute('SELECT 1 FROM parent_assisted_page').fetchone()
            assert not c.execute('SELECT 1 FROM mistake_learning_card').fetchone()
            assert len(export_learning(c,CHILD)['parent_worksheet_reading'])==3
            assert purge_learning(c,CHILD)['parent_worksheet_reading']==3
            c.commit()
        assert client.get(URL, headers=headers, params=params).json()['items']==[left,right]


def test_changed_source_or_lost_parent_session_cannot_commit(settings):
    with open_app(settings) as client:
        sid, db, headers, aid, text = scenario(settings, client)
        params = dict(session_id=sid)
        item = client.get(URL, headers=headers, params=params).json()['items'][0]
        req = request_for(sid,item)
        checks = []
        def guard():
            checks.append(True)
            if len(checks)==2:
                raise PermissionError()
        with pytest.raises(PermissionError):
            WorksheetReadings(db).edit(CHILD, req, guard)
        with db.connect() as c:
            assert not c.execute('SELECT 1 FROM parent_worksheet_reading').fetchone()
            c.execute("UPDATE capture_artifact SET extracted_text=? WHERE artifact_id=?",(text+'！',aid))
            c.commit()
        assert client.get(URL, headers=headers, params=params).json()['items']==[]
        assert client.post(URL, headers=headers, json=req).status_code==404


def test_numeric_keys_include_parts_without_guessing_an_answer():
    from home_study_agent.parent_worksheet_reading import _comparison
    def comparison(value, wording='求两个长方形的面积与周长的和'):
        return _comparison(dict(figure='图3-5',lines=['如图3-5，'+wording],
                                parts=[dict(number=1,lines=['（1）如果宽为'+value+'厘米。'])]),'source')
    assert comparison('3')[0]==comparison('8')[0] and comparison('3')[1]!=comparison('8')[1]
    assert comparison('3')[0]!=comparison('3','看图求两个正方形的面积和周长')[0]


def test_across_batches_same_label_and_later_insert_never_replace_original_page(settings, monkeypatch):
    monkeypatch.setattr('home_study_agent.parent_worksheet_reading._BATCH', 1)
    with open_app(settings) as client:
        sid, db, headers, aid, _ = scenario(settings, client)
        publish(client,db,sid,'wide-original',3)
        def read(**extra):
            return client.get(URL,headers=headers,params=dict(session_id=sid,**extra))
        first = read().json()
        assert first['before'] and len(first['items'])==2
        publish(client,db,sid,'corresponding-new',8)
        earlier = read(before=first['before']).json()
        assert not earlier['before'] and len(earlier['items'])==2
        new = read().json()
        assert new['items'][1]['wording']==first['items'][1]['wording']
        assert new['items'][1]['numbers']!=first['items'][1]['numbers']
        assert read(before='wrong').status_code==409
        assert read(before=new['before']).json()==first
        with db.connect() as c:
            c.execute('UPDATE document_page_revision SET content_sha256=? WHERE artifact_id=?',('a'*64,aid))
            c.commit()
        assert not read(before=first['before']).json()['items']
