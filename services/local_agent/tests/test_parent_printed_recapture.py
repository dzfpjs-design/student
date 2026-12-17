from base64 import b64encode
from hashlib import sha256
from io import BytesIO
from uuid import uuid4

from PIL import Image
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from test_document_page_question_inventory import A, B, lane_page, source
from test_parent_assisted_pages import BASE, CHILD, LOCAL, start_homework, unlock


def test_never_infer_a_question_number_from_count_or_an_ambiguous_tail():
    from home_study_agent.document_printed_history import full_recapture_target
    part = dict(observed_text=A+B, number=None, region=[.1,.2,.7,.9], region_source_id='second',
                missing=['question_start_unconfirmed'])
    inv = dict(questions=[dict(number=2, question_text=B)], partial_questions=[part], pending=[])
    assert full_recapture_target(inv,2,[2,7])[1]['expected_number'] == 7
    assert full_recapture_target(inv,2,[]) is None
    assert full_recapture_target(inv,None,[2,4,7]) is None
    assert full_recapture_target(inv,3,[2,7]) is None
    for change in (dict(pending=[dict(reason='conflicting_question')]),
                   dict(partial_questions=[part,dict(part,region_source_id='third')]),
                   dict(partial_questions=[dict(part,observed_text=B)]),
                   dict(partial_questions=[dict(part,missing=part['missing']+['low_ocr_confidence'])]),
                   dict(partial_questions=[dict(part,region=None)]),
                   dict(partial_questions=[dict(part,section='二')])):
        assert full_recapture_target({**inv, **change},2,[2,7]) is None


@pytest.mark.parametrize('has_history', [True, False])
def test_parent_supplements_one_old_question_across_homework_sessions_and_restarts(tmp_path,monkeypatch,has_history):
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'app.db',maintenance_enabled=False,
                        session_token=LOCAL['X-HSC-Session'])
    def action(**values):
        return {**values, 'client_action_id':str(uuid4())}
    def post(path, data, headers=None):
        response=client.post(path,json=data,headers=headers)
        assert response.status_code in (200,201), (response.status_code,response.text)
        return response.json()
    def scan(route,generation,lease,token,index,result):
        picture=BytesIO()
        Image.new('RGB',(240,160),(index,100,120)).save(picture,'PNG')
        raw=picture.getvalue()
        monkeypatch.setattr(client.app.state.local_ocr,'_process',
                            lambda *_args,**_kwargs: {**result, 'engine':'rapidocr-onnx'})
        return post(route+'/previews',action(image_base64=b64encode(raw).decode(),expected_generation=generation,
                    expected_lease_id=lease,expected_phase='homework_capture',page_token=token,
                    frame_signature=sha256(raw).hexdigest()))['preview_id']
    printed=[('question','1. '+A,False),('question','2. '+B,False)]
    words=['上一次活动的记录','附表','学校为24个小组准备故事书，每组12本。','如果再买16本，','一共有多少本？']
    boxes=[(130,130,460,30),(1240,450,160,30),(205,760,540,30),(100,801,380,30),(100,842,290,30)]
    prompt='3. 阅读节前，'+''.join(words[2:])
    path=BASE+'/assisted-pages'
    with TestClient(create_app(settings),client=('127.0.0.1',4123)) as client:
        client.headers.update(LOCAL)
        route,db,gen=start_homework(client)
        old_session=route.split('/')[3]
        headers=unlock(client,setup=True)
        token=str(uuid4())
        old_print=scan(route,gen,'preview-lease',token,1, source('print',printed)['result'])
        tail=scan(route,gen,'preview-lease',token,2,lane_page('tail',words,boxes)['result'])
        history=source('history',printed+[('question',prompt,False)])['result']
        for i in ((3,4) if has_history else ()):
            scan(route,gen,'preview-lease',token,i,history)
        initial=action(session_id=old_session,preview_ids=[old_print,tail],expected_count=3,
                       whole_page_assisted=True,parent_confirms_same_page=True,helper='mother')
        if not has_history:
            initial['expected_question_numbers']=[1,2,3]
        old=post(path,initial,headers)
        target,=[p for p in old['partial_questions'] if ('possible_printed_reading' if has_history else 'full_recapture') in p]
        if not has_history:
            assert target['full_recapture']=={'expected_number':3,'overlap':words[2].split('，')[0]}
            assert 'possible_printed_reading' not in target
        assert old['recognized_count']==2 and not old['complete']
        oldbase='/v1/sessions/'+old_session
        post(oldbase+'/homework/none',action())
        post(oldbase+'/plan/generate',action())
        for before,after in [('plan_review','study'),('study','reflection')]:
            post(oldbase+'/transition',action(expected_state=before,target_state=after,reason='day end'))
        post(oldbase+'/reflection/complete',action(skipped=True))
        session=post('/v1/sessions',action(child_id=CHILD))['session_id']
        assert session!=old_session
        base='/v1/sessions/'+session
        post(base+'/transition',action(expected_state='check_in',target_state='classroom_recall',reason='begin'))
        post(base+'/recalls/none',action())
        post(base+'/transition',action(expected_state='classroom_recall',target_state='homework_capture',reason='paper'))
        generation=post(base+'/document-monitor/start',action())['generation']
        lease=post(base+'/devices/register',{'device_type':'document_camera','system_id_hash':'synthetic-recognizer-for-second-session',
                   'capabilities':{}})['lease_id']
        route,token=base+'/document-monitor',str(uuid4())
        supplement=path+'/'+old['page_id']+'/printed-recapture'
        def request(preview):
            return action(partial_id=target['partial_id'],source_session_id=session,
                          preview_id=preview,parent_confirms_original_page=True)
        for i, entries in enumerate((
                [('question',prompt[:28].replace('阅读节','科技节'),False)],
                [('question','1. '+A.replace('24','28'),False),('question',prompt[:28],False)]),10):
            different=scan(route,generation,lease,token,i,source('copy',entries)['result'])
            assert client.post(supplement,json=request(different),headers=headers).status_code==409
        duplicate=source('twice',[('question',prompt[:28],False)])['result']
        duplicate['lines'].append({**duplicate['lines'][0], 'box': [[50,555],[770,555],[770,575],[50,575]]})
        duplicate_id=scan(route,generation,lease,token,15,duplicate)
        assert client.post(supplement,json=request(duplicate_id),headers=headers).status_code==409
        if not has_history:
            for i, wrong in enumerate((prompt[:28],prompt.replace('24','27'),prompt.replace('3.','8.')),16):
                other=scan(route,generation,lease,token,i,source('changed',[('question',wrong,False)])['result'])
                assert client.post(supplement,json=request(other),headers=headers).status_code==409
        # A complete unrelated problem in the new picture must stay in its own session.
        new=scan(route,generation,lease,token,20,source('closer',[('question',prompt[:28] if has_history else prompt,False),
                 ('question','9. '+B,False)])['result'])
        body=request(new)
        assert client.post(supplement,json=body).status_code==401
        assert client.post(supplement.replace(CHILD,'another-child'),json=body,headers=headers).status_code==404
        assert client.post(supplement,json={**body,'source_session_id':old_session},headers=headers).status_code==404
        assert client.post(supplement,json={**body,'parent_confirms_original_page':False},headers=headers).status_code==422
        assert client.get(path+'/'+old['page_id'],headers=headers).json()==old
        saved=post(supplement,body,headers)
        assert saved['session_id']==old_session and saved['preview_ids']==old['preview_ids']
        assert saved['questions'][:2]==old['questions'] and saved['written_response_candidates']==old['written_response_candidates']
        assert saved['complete'] and [q['number'] for q in saved['questions']]==[1,2,3]
        added=saved['questions'][2]
        assert added['selected_text_spans'][0]['source_id']==new and added['printed_recapture_partial_id']==target['partial_id']
        assert post(supplement,body,headers)==saved
    with TestClient(create_app(settings),client=('127.0.0.1',4123)) as client:
        client.headers.update(LOCAL);headers=unlock(client,setup=False)
        assert client.get(path+'/'+old['page_id'],headers=headers).json()==saved
        assert post(supplement,body,headers)==saved
        assert post(supplement,{**body,'client_action_id':str(uuid4())},headers)==saved
        rebuilt=post(path,{**initial,'client_action_id':str(uuid4())},headers)
        assert rebuilt['questions']==saved['questions'] and rebuilt['complete']
        from home_study_agent.mistake_learning_privacy import export_learning,purge_learning
        with client.app.state.document_monitoring.database.connect() as c:
            exported=export_learning(c,CHILD)
            assert len(exported['parent_assisted_page_printed_recapture'])==1
            assert len(exported['mistake_learning_card'])==3 and not exported['mistake_learning_original_review']
            assert not any(q['submitted_answer'] for q in exported['mistake_learning_card'])
            purge_learning(c,CHILD)
            assert c.execute('SELECT count(*) FROM parent_assisted_page_printed_recapture').fetchone()[0]==0
