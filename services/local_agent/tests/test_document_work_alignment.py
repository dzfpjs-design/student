"""Complementary printed boundaries may suggest locations, never authorize answers."""
import base64
from hashlib import sha256
import json
from uuid import uuid4

import pytest

from home_study_agent.document_page_question_inventory import inventory_page_questions
from home_study_agent.document_work_alignment import _suggest, suggest_work
from home_study_agent.local_ocr.service import OCR_PIPELINE_VERSION
from home_study_agent.local_ocr.text_geometry import build
from test_document_page_question_inventory import source
from test_document_work_lanes import row
from test_document_ocr_preview import image_request, start_homework
from test_parent_assisted_pages import CHILD, BASE, LOCAL, Settings, TestClient, create_app, unlock

OPEN = '学校为四个班准备了12盒彩笔，'
END = '每盒有8支彩笔，可以分给学生多少支？'
NEXT = '图书馆本周购入6袋种子用于观察。'


def pair():
    prior = source('earlier', [('question', '1. '+OPEN+END, False),
                               ('question','2. '+NEXT+'每袋有20粒种子，一共有多少粒？',False)])
    current = source('current', [])
    ink = row('12×8=96',110,190,158,35,angle=3,profile=(.22,.51))
    lines = [row(OPEN,40,100,375),row(END,40,128,390),ink,row(NEXT,40,252,380)]
    work = dict(text=ink['text'],bbox=[110/800,190/1200,268/800,233/1200],basis='response_layout',
                confidence=.98,binding='page_only',review_required=True)
    current['result'].update(lines=lines,written_response_candidates=[work])
    return prior,current


def test_candidate_is_never_an_answer_or_a_confirmed_page():
    a,b = pair()
    raw = json.dumps([a,b])
    assert _suggest([a,b]) == dict(review_required=True,source_preview_ids=['earlier','current'],
                                  groups=[dict(number=1,line_count=1,conflict_count=0)])
    assert json.dumps([a,b]) == raw
    assert inventory_page_questions([a,b])['written_response_candidates'][0]['binding']=='page_only'


@pytest.mark.parametrize('case',['changed_digit','wrong_number','different_next','duplicate','solution',
                                 'other_column','print','untrusted','no_heading'])
def test_do_not_suggest_for_conflicting_or_unlocated_ink(case):
    a,b = pair()
    lines = b['result']['lines']
    if case=='changed_digit': lines[0]['text']=OPEN.replace('12','13')
    if case=='wrong_number': lines[0]['text']='4. '+OPEN
    if case=='different_next': lines[-1]['text']=NEXT.replace('6','7')
    if case=='duplicate': lines.insert(0,lines[0].copy())
    if case=='solution': lines.insert(2,row('参考答案',65,160,160))
    if case=='other_column': lines[-1]=row(NEXT,500,252,265)
    if case=='print': lines[2]['paper_ink_contrast']=[.73,.93]
    if case=='untrusted': lines[-1]['confidence']=.5
    if case=='no_heading': lines.clear()
    assert _suggest([a,b]) is None


def preview(cl,route,generation,monkeypatch,result,second,token):
    data=image_request(generation,signed=True,diagonal=second)
    data.update(client_action_id=str(uuid4()),page_token=token)
    digest=sha256(base64.b64decode(data['image_base64'])).hexdigest()
    geometry=build(result['lines'],frame_sha256=digest,frame_size=[800,1200],prepared_size=[800,1200],
                   frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]],degrees=0)
    monkeypatch.setattr(cl.app.state.local_ocr,'_process',lambda *_a,**_kw: {
        **result,'engine':'rapidocr-onnx','pipeline_version':OCR_PIPELINE_VERSION,'text_geometry':geometry})
    response=cl.post(route+'/previews',json=data)
    assert response.status_code==200,response.text
    return response.json()


def test_live_capture_parent_readback_and_restart_revalidate_sources(tmp_path,monkeypatch):
    settings=Settings(data_dir=tmp_path,database_path=tmp_path/'app.db',
                      maintenance_enabled=False,session_token=LOCAL['X-HSC-Session'])
    token=str(uuid4())
    with TestClient(create_app(settings),client=('127.0.0.1',4151)) as cl:
        cl.headers.update(LOCAL)
        route,db,generation=start_homework(cl)
        session=route.split('/')[3]
        unlock(cl,setup=True)
        a,b=pair()
        old=preview(cl,route,generation,monkeypatch,a['result'],True,str(uuid4()))
        with db.connect() as c:
            c.execute("UPDATE document_ocr_preview SET history_reason='fixed_flicker' WHERE preview_id=?",(old['preview_id'],))
            c.commit()
        p=preview(cl,route,generation,monkeypatch,a['result'],False,token)
        q=preview(cl,route,generation,monkeypatch,b['result'],True,token)
        expected=dict(review_required=True,source_preview_ids=[p['preview_id'],q['preview_id']],
                      groups=[dict(number=1,line_count=1,conflict_count=0)])
        assert q['page_draft'].get('suggested_work')==expected
    with TestClient(create_app(settings),client=('127.0.0.1',4151)) as cl:
        cl.headers.update(LOCAL)
        headers=unlock(cl,setup=False)
        db=cl.app.state.document_monitoring.database
        def listed():
            rows=cl.get(BASE+'/assisted-page-previews',params={'session_id':session},headers=headers).json()['items']
            return next(r for r in rows if r.get('preview_id')==q['preview_id'])
        assert listed().get('suggested_work')==expected
        assert cl.get(route+'/previews').json()['items'][0]['page_draft']['suggested_work']==expected
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0]==0
            assert c.execute('SELECT count(*) FROM parent_assisted_page').fetchone()[0]==0
            assert not c.execute("SELECT 1 FROM document_ocr_preview WHERE instr(page_draft_json,'suggested_work')").fetchone()
            for change in (
                "UPDATE document_ocr_preview SET monitor_generation=monitor_generation+1 WHERE preview_id=?",
                "UPDATE document_ocr_preview SET lease_id='another' WHERE preview_id=?",
                "UPDATE document_ocr_preview SET page_token='another' WHERE preview_id=?",
                "UPDATE document_ocr_preview SET phase='study' WHERE preview_id=?",
                "UPDATE document_ocr_preview SET history_reason='fixed_flicker' WHERE preview_id=?",
                "UPDATE document_ocr_preview SET created_at='2020-01-01T00:00:00Z' WHERE preview_id=?",
                "UPDATE document_ocr_preview SET geometry_json=NULL WHERE preview_id=?",
                "UPDATE document_ocr_preview SET page_draft_json=json_set(page_draft_json,'$.registration.status','conflicting_page') WHERE preview_id=?",
                "UPDATE ocr_job SET owner_epoch='old' WHERE request_id='document-preview:'||(SELECT client_action_id FROM document_ocr_preview WHERE preview_id=?)",
                "UPDATE ocr_job SET child_id='another' WHERE request_id='document-preview:'||(SELECT client_action_id FROM document_ocr_preview WHERE preview_id=?)",
            ):
                c.execute('SAVEPOINT check_source')
                c.execute(change,(p['preview_id'],))
                assert not suggest_work(c,session,CHILD,q['preview_id']),change
                c.execute('ROLLBACK TO check_source')
                c.execute('RELEASE check_source')
            c.execute("DELETE FROM document_ocr_preview WHERE preview_id=?",(p['preview_id'],))
            c.commit()
        assert 'suggested_work' not in listed()
        assert 'suggested_work' not in cl.get(route+'/previews').json()['items'][0]['page_draft']


@pytest.mark.parametrize('warning',[False,True])
def test_formal_shutter_links_only_its_exact_printed_window(tmp_path,monkeypatch,warning):
    from test_visual_capture_producer import configure, revise
    settings=Settings(data_dir=tmp_path,database_path=tmp_path/'app.db',
                      maintenance_enabled=False,session_token=LOCAL['X-HSC-Session'])
    token=str(uuid4())
    with TestClient(create_app(settings),client=('127.0.0.1',4151)) as cl:
        cl.headers.update(LOCAL)
        configure(cl)
        route,db,generation=start_homework(cl)
        sid=route.split('/')[3]
        hdr=unlock(cl,setup=True)
        a,b=pair()
        original=cl.app.state.local_ocr._process
        prior=preview(cl,route,generation,monkeypatch,a['result'],False,token)
        calls=[]
        def current(image,*args,**kw):
            calls.append(True)
            value=original(image,*args,**kw)
            lines=b['result']['lines']
            geometry=build(lines,frame_sha256=sha256(image).hexdigest(),frame_size=[800,1200],
                           prepared_size=[800,1200],frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]],degrees=0)
            return {**value,**b['result'],'engine':'rapidocr-onnx','text_geometry':geometry,
                    'quality':{**b['result']['quality'],'passed':True,'issues':[],'messages':[]}}
        monkeypatch.setattr(cl.app.state.local_ocr,'_process',current)
        context=dict(page_token=token,expected_generation=generation,expected_lease_id='preview-lease')
        payload=dict(image_base64=image_request(generation,diagonal=True)['image_base64'],
                     client_action_id=str(uuid4()),paper_context=context)
        for wrong in (dict(expected_generation=generation+1),dict(expected_lease_id='previous')):
            assert cl.post(route+'/ocr',json={**payload,'paper_context':{**context,**wrong}}).status_code==409
        assert calls==[]
        res=cl.post(route+'/ocr',json=payload)
        assert res.status_code==200,res.text[:190]
        artifact=res.json()
        assert cl.post(route+'/ocr',json={**payload,'paper_context':{**context,'page_token':str(uuid4())}}).status_code==409
        saved=revise(cl,sid,artifact)
        assert saved.status_code==200,saved.text[:210]
        assert len(calls)==1
        pid=prior['preview_id']
        expected=dict(review_required=True,source_preview_ids=[pid],groups=[dict(number=1,line_count=1,conflict_count=0)])
        assert saved.json().get('suggested_work')==expected
        assert not saved.json()['paper_work_readings']
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM document_ocr_preview').fetchone()[0]==1
            assert c.execute('SELECT count(*) FROM ocr_job').fetchone()[0]==2
            assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0]==0
            if warning:
                c.execute("UPDATE capture_artifact SET status='quality_warning' WHERE artifact_id=?",(artifact['artifact_id'],))
                c.commit()
    with TestClient(create_app(settings),client=('127.0.0.1',4151)) as cl:
        cl.headers.update(LOCAL)
        hdr=unlock(cl,setup=False)
        db=cl.app.state.document_monitoring.database
        assert cl.get(route).json()['latest_revision']['suggested_work']==expected
        listings=cl.get(BASE+'/assisted-page-previews',params={'session_id':sid,'include_published':True},headers=hdr)
        paper,=[f for f in listings.json()['items'] if f.get('artifact_id')==artifact['artifact_id']]
        assert paper.get('suggested_work')==expected
        data=dict(session_id=sid,preview_ids=[pid],artifact_id=artifact['artifact_id'],helper='guardian',
                  subject='数学',expected_count=2,client_action_id=str(uuid4()),whole_page_assisted=True)
        if warning:
            assert paper['review_only']
            data.update(parent_confirms_same_page=True)
            assert cl.post(BASE+'/assisted-pages',json=data,headers=hdr).status_code==404
            with db.connect() as c:
                assert c.execute('SELECT count(*) FROM mistake_learning_card').fetchone()[0]==0
            return
        assert cl.post(BASE+'/assisted-pages',json=data,headers=hdr).status_code==409
        data.update(parent_confirms_same_page=True,client_action_id=str(uuid4()))
        page=cl.post(BASE+'/assisted-pages',json=data,headers=hdr)
        assert page.status_code==200,page.text[:144]
        assert page.json()['recognized_count']==2 and page.json()['needs_independent_retest']
        assert page.json()['written_response_candidates'][0]['number']==1
        with db.connect() as c:
            c.execute("UPDATE document_ocr_preview SET page_token=? WHERE preview_id=?",(str(uuid4()),pid))
            c.commit()
        assert 'suggested_work' not in cl.get(route).json()['latest_revision']
        assert cl.post(BASE+'/assisted-pages',json=data,headers=hdr).json()==page.json()
        assert cl.post(BASE+'/assisted-pages',json={**data,'client_action_id':str(uuid4())},headers=hdr).status_code==409
