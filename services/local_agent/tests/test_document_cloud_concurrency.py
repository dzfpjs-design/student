"""Exercise capture, revocation and playback during slow worksheet review, without network."""
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from threading import Event

import httpx
import pytest

from home_study_agent import document_vision, worksheet_photo
from test_document_ocr_preview import start_homework
from test_visual_capture_producer import configure
from test_worksheet_photo_capture import worksheet
from test_worksheet_photo_consent import app_options, client, parent, status, toggle


def setup_paper(c, monkeypatch):
    root,db,generation=start_homework(c)
    token=parent(c)
    assert toggle(c,token,status(c,token),True).is_success
    service=c.app.state.document_vision
    local=c.app.state.local_ocr
    assert all(engine is not service._gate.ocr_engine for engine in local.engines)
    configure(c)
    recognize=local._process
    samples=[worksheet(),worksheet(visible_answer='8 - 4 = 13')]
    inputs=dict(samples)
    def process(raw,*args,**kwargs):
        full=recognize(raw,*args,**kwargs)
        result=inputs[raw]
        return {**full,**result,'text':'\n'.join(row['text'] for row in result['lines']),
                'quality':{**full['quality'],**result['quality'],'passed':False}}
    monkeypatch.setattr(local,'_process',process)
    monkeypatch.setattr(document_vision,'_public_vision_peer',lambda url:url)
    def request(index,action,route='previews'):
        raw=samples[index][0]
        body={'image_base64':base64.b64encode(raw).decode(),'client_action_id':action}
        if route=='previews':
            body.update(expected_generation=generation,expected_lease_id='preview-lease',
                        expected_phase='homework_capture',
                        page_token=f'00000000-0000-4000-8000-{index+1:012d}')
        return c.post(root+'/'+route,json=body)
    return request,root,db,token


def model_reply():
    return httpx.Response(200,json={'model':'deepseek-v4.1-flash','choices':[{'finish_reason':'stop',
        'message':{'content':json.dumps({'rows':[dict(slot=2,reading='8 + 4 = 13',visibility='readable')]})}}],
        'usage':{'total_tokens':27}})


@pytest.mark.parametrize('first_route',['previews','ocr'])
def test_slow_physical_post_does_not_block_next_local_page_or_voice(tmp_path,monkeypatch,first_route):
    with client(app_options(tmp_path,document_vision_min_interval_seconds=0)) as c:
        request,root,db,_=setup_paper(c,monkeypatch)
        received,release=Event(),Event()
        posts=[]
        def provider(req):
            posts.append(req.url.path)
            if len(posts)==1:
                received.set()
                assert release.wait(15)
            return model_reply()
        c.app.state.document_vision._transport=httpx.MockTransport(provider)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(request,0,'capture-first-slow-review',first_route)
            try:
                if not received.wait(8):
                    if first.done():
                        pytest.fail(str(first.result().json())[:550])
                    pytest.fail('first local capture never reached the provider')
                next_page=pool.submit(request,1,'capture-second-while-offline')
                result=next_page.result(timeout=6)
                assert result.status_code==200,result.text[:600]
                with db.connect() as conn:
                    assert conn.execute('SELECT frame_sha256 FROM document_ocr_preview WHERE preview_id=?',
                                        (result.json()['preview_id'],)).fetchone()[0]==sha256(worksheet(visible_answer='8 - 4 = 13')[0]).hexdigest()
                heard=c.post(root.replace('/document-monitor','/voice-playback'),json={
                    'playback_id':'speaking-while-document-in-flight','text':'现在看第二步。','event':'started'})
                assert heard.is_success,heard.text
                assert not first.done()
            finally:
                release.set()
            saved=first.result(timeout=6)
            assert saved.status_code==200,saved.text[:500]
            field=saved.json() if first_route=='previews' else saved.json()['details']
            assert field['cloud_vision_fallback']['region_review']['rows'][1]['reading']=='8 + 4 = 13'
            count=len(posts)
            replay=request(0,'capture-first-slow-review',first_route)
            assert replay.is_success and len(posts)==count
            field=replay.json() if first_route=='previews' else replay.json()['details']
            assert field['cloud_vision_fallback']['region_review']['rows'][1]['reading']=='8 + 4 = 13'


@pytest.mark.parametrize('moment',['before_send','during_post'])
def test_photo_revocation_between_local_save_and_cloud_receipt(tmp_path,monkeypatch,moment):
    with client(app_options(tmp_path,document_vision_min_interval_seconds=0)) as c:
        request,root,db,token=setup_paper(c,monkeypatch)
        sent=[]
        def revoke():
            assert toggle(c,token,status(c,token),False).is_success
        def provider(req):
            sent.append(req.url.path)
            revoke()
            return model_reply()
        c.app.state.document_vision._transport=httpx.MockTransport(provider)
        if moment=='before_send':
            prepare=worksheet_photo.prepare
            def revoke_after_crop(*args,**kwargs):
                photo=prepare(*args,**kwargs)
                assert photo and photo.rows
                revoke()
                return photo
            monkeypatch.setattr(worksheet_photo,'prepare',revoke_after_crop)
        response=request(0,'synthetic-revoke-photo')
        assert response.is_success,response.text[:500]
        assert len(sent)==int(moment=='during_post')
        with db.connect() as conn:
            assert not conn.execute("SELECT 1 FROM document_vision_request WHERE status='succeeded' OR result_json IS NOT NULL").fetchone()
            assert conn.execute('SELECT 1 FROM document_ocr_preview WHERE preview_id=?',(response.json()['preview_id'],)).fetchone()
        latest=c.get(root+'/previews')
        assert latest.status_code==200
        [item]=latest.json()['items']
        assert item['preview_id']==response.json()['preview_id'] and not item.get('cloud_vision_fallback',{}).get('region_review')
