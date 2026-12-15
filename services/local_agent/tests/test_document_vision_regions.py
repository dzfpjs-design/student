import base64
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json

import cv2
import httpx
import numpy as np
from PIL import Image
from fastapi.testclient import TestClient
import pytest

from home_study_agent import document_vision_regions as regions
from home_study_agent.document_vision import DocumentVisionError, PageOnlySafetyGate
from home_study_agent.local_ocr.text_geometry import build

from test_app import client_for
from test_document_vision import BASE, KEY, RegionEngine
from test_document_ocr_preview import start_homework


def synthetic_source():
    """Blue worksheet ink with a known operator and unit; all geometry is local."""
    image = np.full((380,780,3),245,np.uint8)
    text = '42 + 7 = 49 cm'
    cv2.putText(image,text,(88,188),cv2.FONT_HERSHEY_SIMPLEX,1.3,(170,66,35),2,cv2.LINE_AA)
    w,h = cv2.getTextSize(text,cv2.FONT_HERSHEY_SIMPLEX,1.3,2)[0]
    polygon = [[84,184-h],[92+w,184-h],[92+w,197],[84,197]]
    local = '42 - 7 = 49 cm'
    line = dict(text=local,box=polygon,confidence=.82,local_reread_conflict=True)
    raw = cv2.imencode('.png',image)[1].tobytes()
    geometry = build([line],frame_sha256=sha256(raw).hexdigest(),frame_size=[780,380],prepared_size=[780,380],
                     frame_to_prepared=np.eye(3).tolist(),degrees=0)
    result = dict(lines=[line],question_blocks=[],text_geometry=geometry,
                  quality={'orientation_evidence':{'ambiguous':False}})
    return raw,result


class StripOcr(RegionEngine):
    def __init__(self):
        super().__init__('42 + 7 = 49 cm')

    def recognize(self,image,route):
        return [dict(item,confidence=.96) for item in super().recognize(image,route)]


def cloud(rows):
    return {'choices':[{'finish_reason':'stop','message':{'content':json.dumps({'rows':rows})}}],
            'model':'qwen3-vl-plus','usage':{'total_tokens':53}}


def read(slot=1,reading='42 + 7 = 49 cm',visibility='readable'):
    return dict(slot=slot,reading=reading,visibility=visibility)


def test_only_ink_reaches_provider_and_rotation_and_source_are_bound():
    raw,result = synthetic_source()
    sheet = regions.prepare(raw,result,(),StripOcr())
    with Image.open(BytesIO(sheet.png)) as out:
        assert set(out.getdata())=={0,255}
        assert out.width<780 and out.height<100
    evidence = regions.parse(cloud([read()]),sheet,())['region_review']
    assert evidence['source_frame_sha256']==sha256(raw).hexdigest() and evidence['needs_recapture']
    [row] = evidence['rows']
    assert row['reading']=='42 + 7 = 49 cm' and row['local_text']=='42 - 7 = 49 cm'
    assert row['status']=='conflicts' and row['question_number'] is None and row['subject'] is None
    assert row['frame_polygon']==result['lines'][0]['box'] and row['prepared_region']['width']>150
    assert regions.parse(cloud([]),sheet,())['region_review']['rows'][0]['status']=='unreadable'
    assert regions.parse(cloud([read(reading='entirely different question')]),sheet,())['region_review']['rows'][0]['reading']==''
    with pytest.raises(DocumentVisionError,match='REGIONS_UNPROVEN'):
        regions.prepare(raw+b'x',result,(),StripOcr())
    result['quality']['orientation_evidence']['ambiguous']=True
    with pytest.raises(DocumentVisionError,match='REGIONS_UNPROVEN'):
        regions.prepare(raw,result,(),StripOcr())


def test_tight_line_uses_aligned_recognition_and_checks_all_transcripts_for_privacy():
    raw,result = synthetic_source()
    class TightLine(StripOcr):
        def __init__(self):
            self.detected = ''
            self.aligned = '42 + 7 = 49 cm'
        def recognize(self,image,route):
            return [{'text':self.detected}] if self.detected else []
        def read_rectified_line(self,image):
            return self.aligned,.99,list(range(len(self.aligned))),len(self.aligned)
    engine = TightLine()
    assert regions.prepare(raw,result,(),engine)
    engine.detected = '姓名：合成'
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),engine)
    engine.detected,engine.aligned = engine.aligned,engine.detected
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),engine)


def test_printed_fragment_cannot_be_completed_or_supply_work_owner():
    raw,result = synthetic_source()
    sheet = regions.prepare(raw,result,(),StripOcr())
    subject_line = dict(sheet.rows[0],role='printed',local_text='物理练习 测量当前导线长度',partial=True)
    sheet = replace(sheet,rows=(subject_line,*sheet.rows))
    seen = regions.parse(cloud([read(1,'物理练习 测量当前导线长度'),read(2)]),sheet,())['region_review']['rows']
    assert seen[0]['status']=='partial' and seen[0]['subject']=='物理'
    assert seen[1]['question_number'] is None and seen[1]['subject'] is None
    hidden = regions.parse(cloud([read(1,'物理练习 测量当前导线长度10m')]),sheet,())['region_review']['rows']
    assert hidden[0]['status']=='unreadable' and not hidden[0]['reading']
    with pytest.raises(DocumentVisionError,match='INVALID_RESPONSE'):
        regions.parse(cloud([read(1),read(1)]),sheet,())
    response = cloud([])
    response['choices'][0]['finish_reason']='length'
    response['choices'][0]['message']['content']=''
    with pytest.raises(DocumentVisionError,match='RESPONSE_TRUNCATED'):
        regions.parse(response,sheet,())


def test_cloud_gate_rejects_pii_in_source_or_ink_derivative():
    raw,result = synthetic_source()
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),RegionEngine('姓名：合成人'))
    result['lines'][0]['text']+=' 联系电话：13800000000'
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),StripOcr())


def seed(client, monkeypatch, handler, *, fixture=None):
    root,db,generation = start_homework(client)
    sid = root.split('/')[3]
    raw,result = fixture if fixture is not None else synthetic_source()
    # Keep the OCR worker, HTTP validation, permission checks, persistence and
    # real ink gate. This local recognizer returns a deliberately rival reading.
    local = client.app.state.local_ocr
    original = local._process
    def pipeline(*a,**kw):
        full = original(*a,**kw)
        return {**full,**result,'quality':{**full['quality'],**result['quality']}}
    monkeypatch.setattr(local,'_process',pipeline)
    from test_visual_capture_producer import configure
    configure(client)
    with db.connect() as c:
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=1')
        c.commit()
    service = client.app.state.document_vision
    service.settings = replace(service.settings,document_vision_enabled=True,cloud_asr_provider='dashscope',
        cloud_asr_base_url=BASE,document_vision_base_url=BASE,document_vision_api_key=KEY)
    service._gate=PageOnlySafetyGate(StripOcr())
    service._transport=httpx.MockTransport(handler)
    body=dict(expected_generation=generation,client_action_id='review-synthetic-region-preview',
              expected_lease_id='preview-lease',image_base64=base64.b64encode(raw).decode())
    return root,body,db,sid


def parent_test_client(tmp_path,**options):
    local_token='synthetic-worksheet-review-local'
    application=client_for(tmp_path,session_token=local_token,**options).app
    return TestClient(application,headers={'X-HSC-Session':local_token},client=('127.0.0.1',4215))


def parent(client,*,unlock=False):
    receipt = client.post('/v1/parent/'+('unlock' if unlock else 'setup'),json={'pin':'6174'})
    return {'X-HSC-Parent':receipt.json()['parent_token']}


def approved_scope(client, route, token):
    response=client.get(route,headers=token)
    assert response.is_success,response.text
    return {'manifest_sha256':response.json()['manifest_sha256']}


def test_parent_explicit_review_is_idempotent_and_survives_restart(tmp_path,monkeypatch):
    posts=[]
    def handler(request):
        payload=json.loads(request.content)
        uri=payload['messages'][0]['content'][1]['image_url']['url']
        outbound=base64.b64decode(uri.split(',')[1])
        with Image.open(BytesIO(outbound)) as img:
            assert set(img.getdata())=={0,255} and img.width<780
        posts.append(1)
        return httpx.Response(200,json=cloud([read()]))
    with parent_test_client(tmp_path) as client:
        root,body,db,sid=seed(client,monkeypatch,handler)
        response=client.post(root+'/previews',json=body)
        assert response.is_success,response.text
        pid=response.json()['preview_id']
        route='/v1/parent/children/child-primary-4/document-previews/'+pid+'/cloud-review'
        assert posts==[] and not client.post(route).is_success
        token=parent(client)
        assert client.post(route.replace('child-primary-4','child-other'),headers=token).status_code==409
        with db.connect() as c:
            c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
            c.commit()
        assert client.post(route,headers=token).json()['detail']['code']=='DOCUMENT_VISION_CLOUD_NOT_ALLOWED'
        with db.connect() as c:
            c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=1')
            c.commit()
        assert client.post(route,headers=token).json()['detail']['code']=='DOCUMENT_VISION_SCOPE_CHANGED' and not posts
        agreed=approved_scope(client,route,token)
        response=client.post(route,headers=token,json=agreed)
        assert response.is_success,response.text
        receipt=response.json()
        assert receipt['region_review']['rows'][0]['status']=='conflicts'
        assert receipt['blocks']==[] and receipt['can_judge_correctness'] is False
        assert client.post(route,headers=token).json()==receipt and posts==[1]
    with parent_test_client(tmp_path) as other:
        assert other.post(route,headers=parent(other,unlock=True)).json()==receipt


def test_active_cost_hold_blocks_physical_post(tmp_path,monkeypatch):
    from home_study_agent import money_egress
    from home_study_agent.money_r4.money_budget import BudgetHold
    class Hold:
        def deny(self,operation):
            assert operation=='document_vision.physical_post'
            raise BudgetHold('MONEY_UNKNOWN_PRICING')
    posts=[]
    with parent_test_client(tmp_path) as client:
        root,body,db,sid=seed(client,monkeypatch,lambda req:posts.append(1))
        response=client.post(root+'/previews',json=body)
        assert response.is_success,response.text
        route='/v1/parent/children/child-primary-4/document-previews/'+response.json()['preview_id']+'/cloud-review'
        token=parent(client)
        monkeypatch.setattr(money_egress,'current_owner',lambda:Hold())
        result=client.post(route,headers=token,json=approved_scope(client,route,token))
        assert result.status_code==409 and result.json()['detail']['code']=='MONEY_UNKNOWN_PRICING' and not posts


@pytest.mark.parametrize('kind', ['dim_blue','solid_color','skin','black'])
def test_dim_strokes_are_readable_and_broad_objects_stay_local(kind):
    raw,result=synthetic_source()
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    polygon=np.asarray(result['lines'][0]['box'])
    left,top=polygon.min(axis=0)
    right,bottom=polygon.max(axis=0)
    if kind=='dim_blue':
        gradient=np.linspace(.26,.48,image.shape[1])[None,:,None]
        image=np.uint8(image*gradient)
    elif kind=='black':
        image.fill(4)
    else:
        color=(190,65,0) if kind=='solid_color' else (65,135,193)
        cv2.rectangle(image,(left+20,top+2),(right-30,bottom-3),color,-1)
    raw=cv2.imencode('.png',image)[1].tobytes()
    line=result['lines'][0]
    result['text_geometry']=build([line],frame_sha256=sha256(raw).hexdigest(),frame_size=[780,380],
          prepared_size=[780,380],frame_to_prepared=np.eye(3).tolist(),degrees=0)
    if kind=='dim_blue':
        assert regions.prepare(raw,result,(),StripOcr()).rows[0]['role']=='work'
    else:
        with pytest.raises(DocumentVisionError,match='REGIONS_UNPROVEN'):
            regions.prepare(raw,result,(),StripOcr())


def test_zoom_is_a_subset_of_the_checked_strip():
    raw,result=synthetic_source()
    base=regions.prepare(raw,result,(),StripOcr())
    line=result['lines'][0]
    x,y=line['box'][0]
    bottom=line['box'][2][1]
    focus={'component':'operator','basis':'bounded_character_alignment',
           'box':[[x+45,y],[x+94,y],[x+94,bottom],[x+45,bottom]]}
    line['arithmetic_focus']=focus
    enlarged=regions.prepare(raw,result,(),StripOcr())
    assert enlarged.rows[0]['focus_component']=='operator' and enlarged.width>base.width
    focus['box'][0][0]=-5000
    assert regions.prepare(raw,result,(),StripOcr()).png==base.png


def test_short_subject_heading_only_accompanies_disputed_work_without_assigning_it():
    _,result=synthetic_source()
    result['lines'].insert(0,{'text':'数学练习'})
    assert regions.select_rows(result)==[(0,'printed',None,False),(1,'work',None,False)]
    result['lines'].insert(0,{'text':'物理试卷'})
    assert regions.select_rows(result)==[(2,'work',None,False)]
    result['lines']=[{'text':'我买了数学课本。'}]
    assert not regions.select_rows(result)


def test_known_dispute_with_missing_geometry_cannot_fall_back_to_page_upload():
    raw,result=synthetic_source()
    result['lines']=[]
    result['question_blocks']=[{'text':'1. Question','written_response_candidates':[
        {'text':'1=3','reading_conflict':True}]}]
    with pytest.raises(DocumentVisionError,match='REGIONS_UNPROVEN'):
        regions.prepare(raw,result,(),StripOcr())


def test_formal_capture_returns_only_bound_review_and_replays(tmp_path,monkeypatch):
    posts=[]
    def handler(request):
        posts.append(1)
        return httpx.Response(200,json=cloud([read()]))
    with client_for(tmp_path) as client:
        root,body,db,_=seed(client,monkeypatch,handler)
        action='synthetic-formal-crop-reconciliation'
        route=root+'/receipts/ocr/'+action
        assert client.post(route+'/prepare').is_success
        payload=dict(client_action_id=action,image_base64=body['image_base64'])
        response=client.post(root+'/ocr',json=payload)
        assert response.is_success,response.text
        artifact=response.json()
        evidence=artifact['details']['cloud_vision_fallback']
        [row]=evidence['region_review']['rows']
        assert row['status']=='conflicts' and row['question_number'] is None
        assert evidence['request_id']=='artifact:'+artifact['artifact_id'] and not evidence['blocks']
        assert '42 - 7 = 49 cm' in artifact['extracted_text']
        assert client.post(root+'/ocr',json=payload).json()['details']['cloud_vision_fallback']==evidence and posts==[1]


@pytest.mark.parametrize('mode',['inspection','withdrawn','cache_purged'])
def test_preview_inspection_and_revocation(tmp_path,monkeypatch,mode):
    from test_document_ocr_preview import inspection_turn
    posts=[]
    def handler(request):
        posts.append(1)
        if mode=='withdrawn':
            with db.connect() as c:
                c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
                c.commit()
        return httpx.Response(200,json=cloud([read()]))
    with parent_test_client(tmp_path,agent_runtime_enabled=True) as client:
        root,body,db,sid=seed(client,monkeypatch,handler)
        if mode=='inspection':
            turn=inspection_turn(client,root)
            body.update(expected_phase='homework_capture',inspection_turn_id=turn['agent_turn_id'])
        preview=client.post(root+'/previews',json=body)
        assert preview.is_success,preview.text
        if mode=='inspection':
            assert preview.json()['cloud_vision_fallback']['region_review']['needs_recapture'] and posts==[1]
            assert '仍有看不清或读法不一致' in preview.json()['inspection_response_text']
            return
        pid=preview.json()['preview_id']
        if mode=='cache_purged':
            from home_study_agent.document_visual_registration import clear_registered_landmarks
            clear_registered_landmarks(db,'child-primary-4')
        route='/v1/parent/children/child-primary-4/document-previews/'+pid+'/cloud-review'
        token=parent(client)
        approval=approved_scope(client,route,token) if mode!='cache_purged' else {'manifest_sha256':'0'*64}
        response=client.post(route,headers=token,json=approval)
        assert response.status_code==409,response.text
        if mode=='cache_purged':
            assert not posts and response.json()['detail']['code']=='DOCUMENT_VISION_RECAPTURE_REQUIRED'
        else:
            assert posts==[1] and response.json()['detail']['code']=='DOCUMENT_VISION_CLOUD_NOT_ALLOWED'
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM document_vision_request WHERE result_json IS NOT NULL').fetchone()[0]==0


@pytest.mark.parametrize(('failure','expected'), [
    (503, 'DOCUMENT_VISION_HTTP_503'),
    (404, 'DOCUMENT_VISION_UPSTREAM_REJECTED'),
])
def test_explicit_parent_retry_keeps_both_receipts_and_replays_once(tmp_path,monkeypatch,failure,expected):
    codes=iter([failure,200])
    posts=[]
    trace_id = '202611302205123456789012345aB3456789Xya'
    def handler(request):
        code=next(codes)
        posts.append(code)
        if code == 404:
            return httpx.Response(code,headers={'x-request-id': 'private-info@example.test', 'x-oneapi-request-id': trace_id},
                json={'error':{'code':'upstream_invalid_request_error',
                'type':'invalid_request_error','message':'synthetic provider detail'}})
        return httpx.Response(code,json=cloud([read()]))
    with parent_test_client(tmp_path) as client:
        root,body,db,_=seed(client,monkeypatch,handler)
        service=client.app.state.document_vision
        service.settings=replace(service.settings,document_vision_min_interval_seconds=0)
        preview=client.post(root+'/previews',json=body).json()
        route='/v1/parent/children/child-primary-4/document-previews/'+preview['preview_id']+'/cloud-review'
        token=parent(client)
        agreed=approved_scope(client,route,token)
        first = client.post(route,headers=token,json=agreed)
        assert first.json()['detail']['code']==expected and 'synthetic provider detail' not in first.text
        receipt = service.request_status(child_id='child-primary-4',request_id='preview:'+preview['preview_id'])
        assert receipt['error_code']==expected
        assert receipt.get('provider_request_id')==(trace_id if failure==404 else None)
        assert 'private-info' not in json.dumps(receipt)
        again=client.post(route,headers=token,json=approved_scope(client,route,token))
        assert again.is_success and again.json()['request_id'].endswith(':retry1')
        assert client.post(route,headers=token).json()==again.json() and posts==[failure,200]
        with db.connect() as c:
            assert [r[0] for r in c.execute('SELECT status FROM document_vision_request ORDER BY request_id')]==['failed','succeeded']


def test_explicit_glyph_disputes_and_visible_stem_take_precedence_on_busy_page():
    lines=[{'text':f'{i}+1=7','local_reread_conflict':True} for i in range(7)]
    for index in (1,3,6):
        lines[index]['arithmetic_focus']={'component':'operator'}
    lines.append({'text':'另一辆小车又接到了三位乘客，'})
    block={'block_kind':'fragment','text':lines[-1]['text']}
    assert [row[0] for row in regions.select_rows({'lines':lines,'question_blocks':[block]})]==[1,3,6,7]


def source_with_label(*others):
    raw,result=synthetic_source()
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    lines=result['lines']
    for text,x,y,w,h in others:
        cv2.putText(image,text,(x,y+h-2),cv2.FONT_HERSHEY_SIMPLEX,.5,(10,10,10),1,cv2.LINE_AA)
        lines.append(dict(text=text,confidence=.96,box=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]))
    raw=cv2.imencode('.png',image)[1].tobytes()
    result['text_geometry']=build(lines,frame_sha256=sha256(raw).hexdigest(),frame_size=[780,380],
        prepared_size=[780,380],frame_to_prepared=np.eye(3).tolist(),degrees=0)
    return raw,result


def test_unreadable_first_targets_do_not_hide_later_verified_ink():
    # The saved transcript reports four disputed rows. Their actual boxes are
    # blank or clipped. Only the fifth row can pass both local ink checks.
    raw, result = source_with_label(('School: Example',30,20,190,20))
    original, label = result['lines']
    result['lines'] = [dict(original, text=f'{n}+1=8',
                           box=[[250, 48+n*16],[310,48+n*16],[310,61+n*16],[250,61+n*16]])
                       for n in range(4)] + [original, label]
    result['text_geometry'] = build(result['lines'], frame_sha256=sha256(raw).hexdigest(),
        frame_size=[780,380],prepared_size=[780,380],frame_to_prepared=np.eye(3).tolist(),degrees=0)
    assert [r[0] for r in regions.select_rows(result)] == [0,1,2,3]
    sheet = regions.prepare(raw,result,(),StripOcr())
    assert [(r['line_index'], r['role']) for r in sheet.rows] == [(4,'work')]
    assert sheet.skipped_regions == 4
    assert regions.prepare(raw,result,(),StripOcr()).png == sheet.png
    with pytest.raises(DocumentVisionError, match='PII_DETECTED'):
        regions.prepare(raw,result,(),RegionEngine('School: Example'))


def test_orientation_failure_has_an_actionable_local_reason_before_screening():
    raw, result = synthetic_source()
    result['quality']['orientation_evidence']['ambiguous'] = True
    with pytest.raises(DocumentVisionError, match='REGIONS_UNPROVEN') as error:
        regions.prepare(raw,result,(),StripOcr())
    assert error.value.diagnostic_stage == 'page_direction'
    assert not error.value.transmission_attempted
    assert error.value.local_region_details() == {'region_stage': 'page_direction'}
    error.value.transmission_attempted = True
    assert error.value.local_region_details() == {}
    assert DocumentVisionError('DOCUMENT_VISION_REGIONS_UNPROVEN',
                               diagnostic_stage='untrusted').local_region_details() == {}


def test_private_label_elsewhere_releases_only_isolated_arithmetic():
    raw,result=source_with_label(('School: Example',30,20,190,20),('数学练习',310,30,80,20))
    sheet=regions.prepare(raw,result,(),StripOcr())
    assert len(sheet.rows)==1 and sheet.rows[0]['role']=='work' and sheet.rows[0]['line_index']==0
    original,base=source_with_label(('School: Other',45,15,175,20))
    assert regions.prepare(original,base,(),StripOcr()).png==sheet.png


@pytest.mark.parametrize('case',['touches','within_margin','other_contact_fragment','unlocalized','other_reading'])
def test_private_geometry_and_secondary_readings_fail_closed(case):
    other=('School: Example',30,20,190,20)
    if case=='touches':
        other=('School: Example',88,190,178,18)
    if case=='within_margin':
        other=('School: Example',88,208,178,18)
    extra=[]
    if case=='other_contact_fragment':
        extra.append(('12345',92,217,70,17))
    if case=='unlocalized':
        other=('student',20,35,60,20)
        extra.append((' id: EXAMPLE',20,70,125,18))
    raw,result=source_with_label(other,*extra)
    reread=RegionEngine('toy 42 + 7 = 49 cm') if case=='other_reading' else StripOcr()
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),reread)


@pytest.mark.parametrize('text',['135 0100 1234=5','Email42+7=49','卡号12+22=34','123456-4=123452',
                                  '13800000-123=45','42+7=49微信','42+7=49@','电话：42+7=49'])
def test_arithmetic_release_excludes_identifiers_and_contact_fragments(text):
    assert not regions._only_arithmetic(text)


def test_private_mode_scrubs_ordinary_neighbor_pixels_and_checks_aligned_math():
    # The ordinary line grazes the bottom of the work rectangle. Its pixels
    # must disappear even though that source line contains no privacy label.
    raw,result=source_with_label(('School: Example',30,20,190,20),('An ordinary printed problem.',215,189,170,20))
    class SingleLine(StripOcr):
        def recognize(self,image,route):
            ys,xs=np.nonzero(image[:,:,0]==0)
            l,r,t,b=int(xs.min()),int(xs.max()),int(ys.min()),int(ys.max())
            return [{'text':'42 + 7 = 49 cm','confidence':.96,'box':[[l,t],[r,t],[r,b],[l,b]]}]
    sheet=regions.prepare(raw,result,(),SingleLine())
    assert [r['line_index'] for r in sheet.rows]==[0]
    class UnsafeAligned(SingleLine):
        def read_rectified_line(self,image):
            text='unlabelled pupil code'
            return text,.99,list(range(len(text))),len(text)
    with pytest.raises(DocumentVisionError,match='PII_DETECTED'):
        regions.prepare(raw,result,(),UnsafeAligned())
    polygon=result['lines'][0]['box']
    image=cv2.imdecode(np.frombuffer(raw,np.uint8),cv2.IMREAD_COLOR)
    plain=regions._strip(image,polygon,[],excluded_polygons=[result['lines'][1]['box']])
    scrubbed=regions._strip(image,polygon,[],excluded_polygons=[result['lines'][-1]['box']])
    assert scrubbed is not None and (scrubbed>=plain).all() and (scrubbed!=plain).any()


@pytest.mark.parametrize('value',['45÷3=15(岁)','15+30=45°','5x12=60cm','12X(5+2)=84米'])
def test_strict_arithmetic_preserves_visible_units_and_multiplication(value):
    assert regions._only_arithmetic(value)

def test_parent_preflights_exact_cached_work_and_printed_strips(tmp_path,monkeypatch):
    printed='Find the missing distance'
    raw, local=source_with_label((printed,65,48,225,25))
    local['question_blocks']=[dict(block_kind='fragment',text=printed)]
    class ReadsBoth(StripOcr):
        def recognize(self,image,route):
            # The printed prompt uses a smaller font than the worked equation.
            reading=printed if image.shape[1]<500 else '42 + 7 = 49 cm'
            return [{'text':reading}]
    posts=[]
    def handler(request):
        url=json.loads(request.content)['messages'][0]['content'][1]['image_url']['url']
        posts.append(base64.b64decode(url.split(',')[1]))
        return httpx.Response(200,json=cloud([read(1,reading='',visibility='unreadable')]))
    with parent_test_client(tmp_path) as client:
        root,body,db,sid=seed(client,monkeypatch,handler,fixture=(raw,local))
        service=client.app.state.document_vision
        service._gate=PageOnlySafetyGate(ReadsBoth())
        preview=client.post(root+'/previews',json=body).json()
        pid=preview['preview_id']; child='child-primary-4'
        route=f'/v1/parent/children/{child}/document-previews/{pid}/cloud-review'
        token=parent(client)
        manifest=client.get(route,headers=token)
        assert manifest.status_code==200 and manifest.headers['Cache-Control']=='no-store' and not posts
        assert client.get(route,headers={**token,'X-HSC-Session':'wrong-local-session'}).status_code==401
        approved=manifest.json()
        assert [(r['role'],r['local_text']) for r in approved['rows']]==[('work',local['lines'][0]['text']),('printed',printed)]
        assert 'data:image' not in manifest.text and approved['source_frame_sha256']==sha256(raw).hexdigest()
        sheet=service._preview_sheets.access(child,pid)
        request={'manifest_sha256':approved['manifest_sha256']}
        assert client.post(route,headers=token).status_code==409 and not posts
        service._preview_sheets.access(child,pid,replace(sheet,rows=sheet.rows[::-1]))
        assert client.post(route,headers=token,json=request).json()['detail']['code']=='DOCUMENT_VISION_SCOPE_CHANGED' and not posts
        service._preview_sheets.access(child,pid,sheet)
        with db.connect() as c:
            expires=c.execute("SELECT expires_at FROM sensor_lease WHERE lease_id='preview-lease'").fetchone()[0]
            c.execute("UPDATE sensor_lease SET expires_at=datetime('now','-1 minute') WHERE lease_id='preview-lease'")
            c.commit()
        assert client.post(route,headers=token,json=request).status_code==409 and not posts
        with db.connect() as c:
            c.execute("UPDATE sensor_lease SET expires_at=? WHERE lease_id='preview-lease'",(expires,))
            c.commit()
        reviewed=client.post(route,headers=token,json=request)
        assert reviewed.status_code==200 and posts==[sheet.png]
        result=reviewed.json()['region_review']
        assert result['manifest_sha256']==request['manifest_sha256'] and all(r['status']=='unreadable' for r in result['rows'])
        readback=client.get(route,headers=token).json()
        assert readback['status']=='reviewed' and readback['result']==reviewed.json() and posts==[sheet.png]


def test_restricted_strip_needs_confident_spatial_read_and_no_unexplained_ink():
    text='12+3=15'
    strip=np.full((30,100),255,np.uint8)
    cols=[10,20,30,40,50,60,70]
    for x in cols:
        strip[7:23,x:x+3]=0
    aligned=(text,.94,cols,100)
    assert regions._checked_math(strip,text,[],aligned)
    assert not regions._checked_math(strip,text,[],(text,.83,cols,100))
    assert not regions._checked_math(strip,text,[],(text,.96,[2,3,4,5,6,7,8],100))
    row={'text':text,'confidence':.96,'box':[[8,5],[75,5],[75,25],[8,25]]}
    assert regions._checked_math(strip,text,[row],None)
    assert not regions._checked_math(strip,text,[dict(row,confidence=.6)],None)
    strip[8:13,91:95]=0
    assert not regions._checked_math(strip,text,[],aligned)
    assert not regions._checked_math(strip,text,[row],None)


def test_blue_paper_requires_several_separate_textured_printed_regions():
    frame=np.full((440,760,3),(174,145,130),np.uint8)
    lines=[]
    regions_geo=[]
    for i in range(4):
        y=55+i*82
        text='Calculate the total.'
        cv2.putText(frame,text,(90,y),cv2.FONT_HERSHEY_SIMPLEX,.9,(28,21,20),2,cv2.LINE_AA)
        lines.append({'text':text,'confidence':.95})
        regions_geo.append({'frame_polygon':[[86,y-27],[367,y-27],[367,y+6],[86,y+6]]})
    geometry={'lines':regions_geo}
    assert regions._blue_paper_reference(frame,lines,geometry,{3}) is not None
    assert regions._blue_paper_reference(frame,lines,geometry,{2,3}) is None
    frame[:]=(174,145,130)
    assert regions._blue_paper_reference(frame,lines,geometry,set()) is None


def test_explicit_photograph_route_publishes_only_safely_isolated_math(tmp_path,monkeypatch):
    import sys
    raw,result=source_with_label(('School: Example',30,20,190,20))
    monkeypatch.setattr(sys.modules[__name__],'synthetic_source',lambda:(raw,result))
    posts=[]
    def provider(request):
        payload=json.loads(request.content)
        assert 'School: Example' not in str(payload['messages'][0]['content'][0])
        posts.append(1)
        return httpx.Response(200,json=cloud([read()]))
    with client_for(tmp_path) as client:
        root,body,db,sid=seed(client,monkeypatch,provider)
        with db.connect() as c:
            c.execute("UPDATE daily_session SET state='study' WHERE session_id=?",(sid,))
            c.commit()
        response=client.post('/v1/sessions/'+sid+'/ocr',json={'client_action_id':'current-safe-math-only',
                                                             'image_base64':body['image_base64']})
        assert response.is_success,response.text
        reading=response.json()['details']['cloud_vision_fallback']
        assert [row['role'] for row in reading['region_review']['rows']]==['work']
        assert reading['privacy']['uploaded']=='selected_line_binary_ink' and posts==[1]


def test_cloud_only_reading_stays_source_bound_when_the_detector_missed_text():
    from home_study_agent.worksheet_photo import WorksheetPhoto
    raw, result = synthetic_source()
    ink = regions.prepare(raw, result, (), StripOcr())
    known = ink.rows[0]
    gap = dict(known, role='unread', local_text='', question_number=8, glyph_count_min=3, glyph_count_max=12)
    photo = WorksheetPhoto(b'', (known, gap), ink.frame_sha256, 'b' * 64, 0, 'material')
    def outcome(text, visibility='readable', source=photo):
        single = replace(source, rows=(gap,))
        parsed = regions.parse(cloud([read(1, text, visibility)]), single, (), isolated_gap=True)
        assert not parsed['can_judge_correctness'] and not parsed['can_update_mastery']
        return parsed['region_review']['rows'][0]
    # Never trust inferred answers generated with an adjacent printed question in view.
    bulk = regions.parse(cloud([read(2, '7×9=63')]),photo,())
    assert bulk['region_review']['rows'][1]['status']=='unreadable'
    new = outcome('7×5＝31')
    assert new['status'] == 'cloud_only' and new['reading'] == '7×5＝31'
    assert new['local_disputed'] and new['question_number'] is None and new['subject'] is None
    assert outcome('7×', 'partial')['visibility'] == 'partial'
    for bad in ('7', 'this invented line exceeds the ink', ''):
        rejected = outcome(bad, 'readable' if bad else 'unreadable')
        assert rejected['status'] == 'unreadable' and rejected['reading'] == ''
    assert outcome('7×5＝31', source=ink)['reading'] == ''


def test_ink_strips_reject_cross_row_swaps_and_keep_digit_boundaries():
    raw, source = synthetic_source()
    sheet = regions.prepare(raw, source, (), StripOcr())
    first = dict(sheet.rows[0], local_text='42+7=49', local_disputed=False, question_number=2)
    second = dict(first, local_text='43+7=49', question_number=3)
    ink = regions.RegionSheet(b'', 200, 90, (first, second), sheet.frame_sha256, 0)
    rows = regions.parse(cloud([read(1,'43+7=49'), read(2,'43+7=4 9')]), ink, ())['region_review']['rows']
    assert [(row['status'],row['question_number']) for row in rows]==[('unreadable',None),('conflicts',None)]
    assert rows[0]['reading']=='' and rows[1]['reading']=='43+7=4 9'
    rows = regions.parse(cloud([read(1,'42 ＋ 7 ＝ 49'), read(2,'43+7=49')]), ink, ())['region_review']['rows']
    assert [(row['status'],row['question_number']) for row in rows]==[('agrees',2),('agrees',3)]


def test_rejects_photo_result_shifted_to_near_identical_neighbor():
    from home_study_agent.worksheet_photo import WorksheetPhoto
    raw, result = synthetic_source()
    ink = regions.prepare(raw, result, (), StripOcr())
    first = ink.rows[0]
    second = dict(first, local_text=first['local_text'].replace('42', '43'))
    photo = WorksheetPhoto(b'', (first, second), ink.frame_sha256, 'b' * 64, 0, 'material')
    result = regions.parse(cloud([read(1, second['local_text']), read(2, second['local_text'])]), photo, ())
    assert [r['status'] for r in result['region_review']['rows']] == ['unreadable', 'agrees']
