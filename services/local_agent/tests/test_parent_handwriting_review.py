import json
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.local_ocr.service import OCR_PIPELINE_VERSION
from home_study_agent.mistake_learning_privacy import export_learning, purge_learning
from test_document_ocr_preview import image_request, start_homework
from test_document_page_question_inventory import A, B, add_work, source
from test_parent_assisted_pages import BASE, CHILD, LOCAL, unlock


def test_two_local_transcripts_share_one_reversible_parent_decision_across_restart(tmp_path,monkeypatch):
    from test_document_page_question_inventory import _conflicting_strokes
    settings = Settings(data_dir=tmp_path,database_path=tmp_path/'paper.sqlite',
                        maintenance_enabled=False,session_token=LOCAL['X-HSC-Session'])
    def app():
        return TestClient(create_app(settings),client=('127.0.0.1',4139))
    with app() as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        pin = unlock(client,setup=True)
        result = _conflicting_strokes()['result']
        monkeypatch.setattr(client.app.state.local_ocr,'_process',lambda *_a,**_kw:{
            **result,'engine':'rapidocr-onnx','pipeline_version':OCR_PIPELINE_VERSION})
        preview = client.post(route+'/previews',json={**image_request(generation,signed=True),
                              'client_action_id':'local-reread-camera'}).json()
        payload=dict(session_id=route.split('/')[3],preview_ids=[preview['preview_id']],subject='数学',
                     helper='mother',whole_page_assisted=True,client_action_id='local-reread-register')
        p=client.post(BASE+'/assisted-pages',json=payload,headers=pin).json()
        row,=p['written_response_candidates']
        assert not p['questions'] and row['same_frame_reread']['text']=='36÷6=6（个）'
        detail=BASE+'/assisted-pages/'+p['page_id']
        review=dict(line_key=row['line_key'],expected_revision=0,client_action_id='verify-alt',
                    action='save',text=row['same_frame_reread']['text'],question_mistake_id=None)
        for _ in range(2):
            saved=client.post(detail+'/handwriting-reviews',json=review,headers=pin).json()
            updated,=saved['written_response_candidates']
            assert updated['parent_review_revision']==1
    with app() as client:
        client.headers.update(LOCAL)
        pin=unlock(client,setup=False)
        reopened,=client.get(detail,headers=pin).json()['written_response_candidates']
        assert reopened['parent_review']['text']==row['same_frame_reread']['text']
        assert reopened['text']==row['text'] and reopened['reading_conflict']
        undo=dict(action='revoke',line_key=row['line_key'],expected_revision=1,client_action_id='undo-alt')
        restored,=client.post(detail+'/handwriting-reviews',json=undo,headers=pin).json()['written_response_candidates']
        assert restored['parent_review'] is None and restored['parent_review_revision']==2
        assert restored['same_frame_reread']==row['same_frame_reread']
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM mistake_learning_original_review').fetchone()[0]==0


def test_parent_transcription_is_owned_versioned_reversible_and_separate_from_ocr_and_grades(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path,database_path=tmp_path/'parent.sqlite',
                        maintenance_enabled=False,session_token=LOCAL['X-HSC-Session'])
    def open_app():
        return TestClient(create_app(settings),client=('127.0.0.1',4139))
    with open_app() as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        pin = unlock(client,setup=True)
        orig='24×12=288'
        reading=add_work(source('photo',[('question','1. '+A+'\n'+orig,False),('question','2. '+B,False)]))['result']
        monkeypatch.setattr(client.app.state.local_ocr,'_process',lambda *_a,**_kw:{
            **reading,'engine':'rapidocr-onnx','pipeline_version':OCR_PIPELINE_VERSION})
        response=client.post(route+'/previews',json={**image_request(generation,signed=True),'client_action_id':'paper-review-camera'})
        assert response.status_code==200
        preview_id=response.json()['preview_id']
        base=BASE+'/assisted-pages'
        payload=dict(session_id=route.split('/')[3],preview_ids=[preview_id],subject='数学',helper='mother',
                     whole_page_assisted=True,client_action_id='paper-review-save')
        p=client.post(base,json=payload,headers=pin).json()
        row=p['written_response_candidates'][0]
        page_id=p['page_id']; detail=f'{base}/{page_id}'; endpoint=detail+'/handwriting-reviews'
        assert row['parent_review'] is None and row['parent_review_revision']==0
        key=row['line_key']; assert len(key)==64
        q1,q2=[q['mistake_id'] for q in p['questions']]
        request=dict(line_key=key,expected_revision=0,client_action_id='review-action-0',action='save',text='24×12=280',question_mistake_id=q2)
        assert client.post(endpoint,json=request).status_code==401
        assert client.post(endpoint.replace(CHILD,'other-child'),json=request,headers=pin).status_code==404
        assert client.post(endpoint.replace(page_id,'other-page'),json=request,headers=pin).status_code==404
        for delta,status in [(dict(line_key='1'*64),404),(dict(question_mistake_id='foreign-question'),422),
                             (dict(text='  '),422),(dict(text='x'*301),422),(dict(action='revoke'),422)]:
            assert client.post(endpoint,json={**request,**delta},headers=pin).status_code==status
        def post(req):
            return client.post(endpoint,json=req,headers=pin)
        first=post(request)
        assert first.status_code==200
        line=first.json()['written_response_candidates'][0]
        assert line['parent_review_revision']==1 and line['parent_review']['number']==2
        assert line['text']==orig and line['number']==1
        assert post(request).json()['written_response_candidates'][0] == line
        assert post({**request,'text':'different'}).status_code==409
        assert post({**request,'client_action_id':'review-action-stale'}).status_code==409
        def concurrent(j):
            return post({**request,'client_action_id':f'review-revise-{j}','expected_revision':1,
                         'text':f'改读{j}','question_mistake_id':None})
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes=list(pool.map(concurrent,(1,2)))
        assert sorted(r.status_code for r in outcomes)==[200,409]
        active=next(r for r in outcomes if r.status_code==200).json()['written_response_candidates'][0]
        assert active['parent_review_revision']==2 and active['parent_review']['number'] is None
        # A source refresh can change the OCR text. Its previous reviewed
        # pixels remain privately retrievable and cannot be applied to a new row.
        with db.connect() as c:
            raw=c.execute('SELECT written_response_candidates FROM parent_assisted_page_reading WHERE page_id=?',(page_id,)).fetchone()[0]
            evidence=json.loads(raw); evidence[0]['text']+='?'
            c.execute('UPDATE parent_assisted_page_reading SET written_response_candidates=? WHERE page_id=?',(json.dumps(evidence),page_id))
            c.commit()
    with open_app() as client:
        client.headers.update(LOCAL)
        assert client.get(detail).status_code==401
        pin=unlock(client,setup=False)
        reopened=client.get(detail,headers=pin).json()
        assert reopened['written_response_candidates'][0]['line_key'] != key
        detached=reopened['detached_parent_reviews']
        assert len(detached)==1 and detached[0]['parent_review']==active['parent_review']
        assert client.post(endpoint,headers=pin,json={**request,'client_action_id':'reuse-old-row','expected_revision':2}).status_code==404
        remove=dict(line_key=key,expected_revision=2,client_action_id='revoke-one-line',action='revoke')
        revoked=client.post(endpoint,headers=pin,json=remove)
        assert revoked.status_code==200 and not revoked.json()['detached_parent_reviews']
        assert client.post(endpoint,headers=pin,json=remove).json()==revoked.json()
        db=client.app.state.document_monitoring.database
        with db.connect() as c:
            rows=export_learning(c,CHILD)['parent_handwriting_review']
            assert len(rows)==3 and rows[-1]['action']=='revoke'
            assert not c.execute("SELECT 1 FROM mistake_learning_card WHERE submitted_answer<>''").fetchone()
            assert c.execute('SELECT COUNT(*) FROM mistake_case').fetchone()[0]==0
            purge_learning(c,CHILD)
            assert not c.execute('SELECT 1 FROM parent_handwriting_review WHERE child_id=?',(CHILD,)).fetchone()
            c.commit()


def test_cloud_disagreement_on_secondary_frame_survives_restart_without_overwriting_parent(tmp_path, monkeypatch):
    from uuid import uuid4
    settings = Settings(data_dir=tmp_path,database_path=tmp_path/'second-frame.sqlite',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    def open_app():
        return TestClient(create_app(settings),client=('127.0.0.1',4139))
    with open_app() as client:
        client.headers.update(LOCAL)
        route, db, generation = start_homework(client)
        headers = unlock(client, setup=True)
        token, previews, regions = str(uuid4()), [], {}
        for i, offset in enumerate([0,6]):
            frame = source(str(i), [('question', '1. '+A+'\n24×12=288',False)])
            for line in frame['result']['lines']:
                for point in line['box']:
                    point[1] += offset
            frame['result']['question_blocks'][0]['bbox_xywh'][1] += offset
            reading = add_work(frame)['result']
            monkeypatch.setattr(client.app.state.local_ocr, '_process', lambda *_a,**_kw:{
                **reading, 'engine':'rapidocr-onnx','pipeline_version':OCR_PIPELINE_VERSION})
            body = dict(image_request(generation,signed=True,diagonal=bool(i)),
                        page_token=token,client_action_id='second-frame-screen-'+str(i))
            preview = client.post(route+'/previews',json=body).json()
            previews.append(preview['preview_id'])
            regions[preview['preview_id']] = dict(x=40,y=80+offset,width=720,height=20)
        base = BASE+'/assisted-pages'
        body = dict(session_id=route.split('/')[3],preview_ids=previews,subject='数学',helper='mother',
                    whole_page_assisted=True,parent_confirms_same_page=True,client_action_id='two-aligned-readings')
        page = client.post(base,headers=headers,json=body).json()
        url = base+'/'+page['page_id']
        work, = page['written_response_candidates']
        assert work['binding']=='question' and set(work['source_ids']) == set(previews)
        secondary, = set(previews)-{work['region_source_id']}
        assert work['region'] != regions[secondary]
        parent = dict(line_key=work['line_key'], expected_revision=0,client_action_id='parent-original-notes',
                      action='save',text='24×12=288',question_mistake_id=page['questions'][0]['mistake_id'])
        assert client.post(url+'/handwriting-reviews',headers=headers,json=parent).status_code == 200
        with db.connect() as c:
            sha = c.execute('SELECT frame_sha256 FROM document_ocr_preview WHERE preview_id=?',(secondary,)).fetchone()[0]
            for suffix, status, text in [('', 'conflicts', '24×12=283'), (':retry1','agrees','24×12=288')]:
                row = dict(role='work',local_text='24×12=288',reading=text,status=status,prepared_region=regions[secondary])
                receipt = dict(region_review=dict(source_frame_sha256=sha,rows=[row]))
                c.execute("""INSERT INTO document_vision_request(child_id,request_id,image_hash,status,reserved_tokens,
                    charged_tokens,created_at,result_json) VALUES(?,?,?,'succeeded',1,1,?,?)""",
                    (CHILD, 'preview:'+secondary+suffix, sha, page['created_at'], json.dumps(receipt)))
            c.commit()
        current = client.get(url,headers=headers).json()
        row, = current['written_response_candidates']
        assert {r['status'] for r in row['cloud_readings']} == {'agrees','conflicts'}
        assert row['number'] is None and row['binding']=='page_only' and row['region_question']['number']==1
        assert row['reading_review_reason']=='cloud_disagreement' and 'unmatched_cloud_work' not in current
        assert row['parent_review']['number']==1 and row['parent_review']['text']=='24×12=288'
        assert row['line_key']==work['line_key'] and 'additional_regions' not in row
    with open_app() as client:
        restored = client.get(url,headers=unlock(client,setup=False)).json()
        assert restored['written_response_candidates']==[row]
        with client.app.state.document_monitoring.database.connect() as c:
            for table in ('observed_answer_evidence', 'paper_scoring_decision','learning_evidence'):
                assert not c.execute('SELECT 1 FROM '+table).fetchone()


def test_open_existing_page_from_before_parent_reviews_and_revoke_after_restart(tmp_path, monkeypatch):
    settings = Settings(data_dir=tmp_path,database_path=tmp_path/'legacy.sqlite',maintenance_enabled=False,
                        session_token=LOCAL['X-HSC-Session'])
    def open_app():
        return TestClient(create_app(settings),client=('127.0.0.1',4139))
    with open_app() as client:
        client.headers.update(LOCAL)
        route,db,generation=start_homework(client)
        pin=unlock(client,setup=True)
        reading=add_work(source('photo',[('question','1. '+A+'\n24×12=288',False)]))['result']
        monkeypatch.setattr(client.app.state.local_ocr,'_process',lambda *_a,**_kw:{
            **reading,'engine':'rapidocr-onnx','pipeline_version':OCR_PIPELINE_VERSION})
        preview=client.post(route+'/previews',json={**image_request(generation,signed=True),'client_action_id':'legacy-camera-source'}).json()
        page=client.post(BASE+'/assisted-pages',headers=pin,json=dict(session_id=route.split('/')[3],whole_page_assisted=True,
            preview_ids=[preview['preview_id']],client_action_id='legacy-one-paper')).json()
        page_id=page['page_id']; url=BASE+'/assisted-pages/'+page_id
        with db.connect() as c:
            c.execute('DROP TABLE parent_handwriting_review')
            # Old receipts identify the sole source via source_id; they have
            # no review ids and might not carry separate provenance arrays.
            rows=page['written_response_candidates']
            for r in rows:
                for field in ('region_source_id','source_ids','line_key','parent_review','parent_review_revision'):
                    r.pop(field,None)
            c.execute('UPDATE parent_assisted_page_reading SET written_response_candidates=? WHERE page_id=?',(json.dumps(rows),page_id))
            c.commit()
    with open_app() as client:
        client.headers.update(LOCAL)
        pin=unlock(client,setup=False)
        row=client.get(url,headers=pin).json()['written_response_candidates'][0]
        key=row['line_key']
        req=dict(line_key=key,expected_revision=0,client_action_id='legacy-save-note',action='save',text='原卷待核对')
        response=client.post(url+'/handwriting-reviews',headers=pin,json=req)
        assert response.status_code==200 and response.json()['written_response_candidates'][0]['parent_review']['text']==req['text']
    with open_app() as client:
        client.headers.update(LOCAL)
        pin=unlock(client,setup=False)
        row=client.get(url,headers=pin).json()['written_response_candidates'][0]
        assert row['line_key']==key and row['parent_review_revision']==1
        assert row['parent_review']['text']==req['text'] and row['parent_review']['number'] is None
        response=client.post(url+'/handwriting-reviews',headers=pin,json=dict(line_key=key,expected_revision=1,
                             client_action_id='legacy-revoke-note',action='revoke'))
        reverted=response.json()['written_response_candidates'][0]
        assert reverted['parent_review_revision']==2 and reverted['parent_review'] is None
        assert (reverted['text'],reverted['number'])==(row['text'],row['number'])
