"""Synthetic worksheet photographs exercise diagram isolation without any network."""
import base64
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest

from home_study_agent import document_vision, document_vision_regions as regions
from home_study_agent import worksheet_geometry as geometry, worksheet_photo
from home_study_agent.local_ocr.text_geometry import build
from test_document_ocr_preview import start_homework
from test_visual_capture_producer import configure
from test_worksheet_photo_consent import app_options, client, parent, status, toggle

QUESTION = '1. 如图4-9，两个正方形怎样分割？'
OTHER = '2. 有8个苹果，分给2个人，每人几个？'
MARK = dict(kind='partition', points=[[0,500],[1000,500]])


def paper(ink='none', *, caption=True, duplicate=False, hidden_text=False, degrees=0, mirrored=False):
    image = np.full((650,800,3),40,np.uint8)
    cv2.rectangle(image,(70,35),(730,615),(247,247,247),-1)
    lines, blocks = [], []
    def line(text, display, x,y,w,h, *, printed=False):
        cv2.putText(image,display,(x+2,y+h-4),cv2.FONT_HERSHEY_SIMPLEX,.70,(40,40,40),2)
        lines.append(dict(text=text,confidence=.97,box=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]))
        if printed:
            blocks.append(dict(block_kind='question',text=text,confidence=.97,page_index=0,
                               bbox_xywh=[x,y,w,h],needs_manual_boundary_check=False,boundary_review_reasons=[]))
    line(QUESTION,'1. Figure 4-9: divide two squares?',150,95,500,28,printed=True)
    if ink=='pair':
        cv2.rectangle(image,(220,165),(390,335),(0,0,0),2)
        cv2.rectangle(image,(410,165),(580,335),(0,0,0),2)
        cv2.line(image,(220,250),(390,250),(0,0,0),2)
    elif ink!='blank':
        cv2.rectangle(image,(315,165),(485,335),(0,0,0),2)
    if ink=='added':
        cv2.line(image,(315,250),(485,250),(0,0,0),2)
    elif ink=='dashed':
        for x in range(315,480,18):
            cv2.line(image,(x,250),(x+6,250),(0,0,0),2)
    elif ink=='dense_dashes':
        for x in range(315,480,10):
            cv2.line(image,(x,250),(x+6,250),(0,0,0),2)
    elif ink=='color':
        cv2.line(image,(315,250),(485,250),(220,0,0),3)
    if hidden_text:
        line('姓名：小红','private',330,192,120,24)
    if caption:
        line('图4-9','4-9',350,360,100,25)
    if duplicate:
        line('图4-9','4-9',350,395,100,25)
    line(OTHER,'2. Share 8 apples between 2 children?',150,440,500,28,printed=True)
    if degrees:
        image = cv2.rotate(image,cv2.ROTATE_90_COUNTERCLOCKWISE)
    if mirrored:
        image = cv2.flip(image,1)
    raw = cv2.imencode('.png',image)[1].tobytes()
    size = [image.shape[1],image.shape[0]]
    geo = build(lines,frame_sha256=sha256(raw).hexdigest(),frame_size=size,prepared_size=size,
                frame_to_prepared=np.eye(3).tolist(),degrees=degrees,mirror_horizontal=mirrored)
    result = dict(text_geometry=geo,lines=lines,question_blocks=blocks,written_response_candidates=[],
                  quality={'orientation_evidence':{'ambiguous':False},'transforms':{'prepared_size':size}})
    return raw,result


class EmptyCropOcr:
    def recognize(self, crop, device):
        return []


def prepare(*args, **kwargs):
    raw, result = paper(*args, **kwargs)
    return worksheet_photo.prepare(raw,result,(),'f'*64,diagram_gate=document_vision.DiagramRegionGate(EmptyCropOcr()))


def reply(marks=(), **overrides):
    item=dict(slot=1,figure_label='图4-9',visibility='readable',
              printed_conditions=['两个正方形'],marks=list(marks))
    item.update(overrides)
    data=dict(rows=[dict(slot=i,reading=text,visibility='readable') for i,text in enumerate((QUESTION,OTHER),1)],
              geometry=[item])
    return dict(model='deepseek-v4.1-flash',usage={'total_tokens':50},choices=[
        dict(finish_reason='stop',message=dict(content=json.dumps(data)))])


def test_diagram_is_material_even_when_the_same_text_was_seen():
    before = prepare()
    after = prepare('added')
    assert before and after
    assert [row['local_text'] for row in after.rows] == [QUESTION,OTHER]
    assert len(before.diagrams) == len(after.diagrams) == 1
    assert after.material_key != before.material_key
    assert after.diagrams[0].digest == prepare('added',degrees=90,mirrored=True).diagrams[0].digest
    review = regions.parse(reply([MARK]),after,())['region_review']
    assert review['geometry'][0]['marks']==[{**MARK,'origin':'uncertain'}]
    assert review['geometry'][0]['printed_conditions']==['两个正方形']

@pytest.mark.parametrize('options',[
    {'ink':'blank'}, {'ink':'color'}, {'caption':False}, {'duplicate':True}, {'hidden_text':True},
])
def test_unbound_or_private_diagram_cannot_travel_with_text(options):
    sheet = prepare(**options)
    assert not sheet or not sheet.diagrams


@pytest.mark.parametrize('ink',['none','dashed','dense_dashes'])
def test_claimed_partition_not_supported_by_continuous_interior_ink(ink):
    sheet = prepare(ink)
    observation = regions.parse(reply([MARK]),sheet,())['region_review']['geometry'][0]
    assert observation['marks'] == [] and observation['visibility']=='partial'


@pytest.mark.parametrize('bad',[
    dict(figure_label='图7-1'), dict(answer='随意解答'), dict(slot=True),
    dict(marks=[{**MARK,'origin':'possible_added'}]), dict(marks=[dict(kind='curve',points=[[2,3],[2,3]])])
])
def test_model_cannot_assign_a_stroke_or_answer_to_another_drawing(bad):
    sheet=prepare('added')
    result=regions.parse(reply(**bad),sheet,())
    figure=result['region_review']['geometry'][0]
    assert not figure['marks'] and figure['visibility'] in ('unreadable','partial')
    assert result['blocks']==[] and not result['can_judge_correctness'] and not result['can_update_mastery']


def test_no_diagram_without_requested_photo_or_two_matching_transcripts():
    raw,result = paper()
    sheet = worksheet_photo.prepare(raw,result,(),'e'*64)
    assert sheet and not sheet.diagrams
    with pytest.raises(document_vision.DocumentVisionError):
        regions.parse(reply([MARK]),sheet,())
    after = prepare('added')
    observation = regions.parse(reply(printed_conditions=['面积是100','两个正方形','怎样分割','图号是算式']),
                                after,())['region_review']['geometry'][0]
    assert observation['printed_conditions']==['两个正方形']
    data = reply([MARK])
    message = data['choices'][0]['message']
    message['content'] = message['content'].replace('4-9','4-8',1)
    assert regions.parse(data,after,())['region_review']['geometry'][0]['visibility']=='unreadable'


def test_receipt_validates_source_authority_and_single_ownership_on_readback():
    response = regions.parse(reply([MARK]),prepare('added'),())
    response['privacy'].update(gate_version=worksheet_photo.GATE,uploaded='worksheet_photo_regions',consent_revision='test')
    assert worksheet_photo.readback(deepcopy(response))['region_review']['geometry']
    for damage in ('wrong_gate','no_consent','wrong_hash','duplicate','duplicate_label','unknown','false_origin','coords'):
        cloud = deepcopy(response)
        review = cloud['region_review']
        item = review['geometry'][0]
        if damage=='wrong_gate':
            cloud['privacy']['gate_version']='older'
        elif damage=='no_consent':
            del cloud['privacy']['consent_revision']
        elif damage=='wrong_hash':
            review['source_ocr_sha256']=''
        elif damage=='duplicate':
            review['geometry'].append(deepcopy(item))
        elif damage=='duplicate_label':
            review['rows'][1]['local_text']=QUESTION
        elif damage=='unknown':
            item['student_name']='hidden'
        elif damage=='false_origin':
            item['marks'][0]['origin']='student'
        else:
            item['marks'][0]['points'][1][0]=1001
        assert not worksheet_photo.readback(cloud)['region_review'].get('geometry'), damage


def setup(c, monkeypatch, calls, *, allow=True):
    root,db,generation = start_homework(c)
    if allow:
        token = parent(c)
        assert toggle(c,token,status(c,token),True).is_success
    configure(c)
    local = c.app.state.local_ocr
    service = c.app.state.document_vision
    service._gate.ocr_engine = EmptyCropOcr()
    recognize = local._process
    samples = [paper(),paper('added'),paper('blank'),paper(caption=False)]
    inputs = dict(samples)
    def process(raw,*args,**kwargs):
        full = recognize(raw,*args,**kwargs)
        result = inputs[raw]
        return {**full,**result,'confidence':.97,'manual_review':dict(required=False,reasons=[]),
                'text':'\n'.join(row['text'] for row in result['lines']),
                'quality':{**full['quality'],**result['quality'],'passed':True,'issues':[],'messages':[]}}
    def provider(req):
        calls.append(json.loads(req.content))
        return httpx.Response(200,json=reply([MARK] if len(calls)>1 else []))
    monkeypatch.setattr(local,'_process',process)
    monkeypatch.setattr(document_vision,'_public_vision_peer',lambda url:url)
    service._transport = httpx.MockTransport(provider)
    def capture(index,*,token=1,action=None):
        body=dict(expected_generation=generation,expected_lease_id='preview-lease',
                  expected_phase='homework_capture',client_action_id=action or f'page-geometry-{index}-test',
                  image_base64=base64.b64encode(samples[index][0]).decode(),
                  page_token=f'00000000-0000-4000-8000-{token:012d}')
        response=c.post(root+'/previews',json=body)
        assert response.is_success,response.text[:320]
        return response.json()
    return root,capture,db


def test_real_preview_persists_readback_after_restart_without_duplicate_calls(tmp_path,monkeypatch):
    options = app_options(tmp_path,document_vision_min_interval_seconds=0)
    calls=[]
    with client(options) as c:
        root,capture,db=setup(c,monkeypatch,calls)
        initial = capture(0)
        assert 'cloud_vision_fallback' in initial, list(initial)
        assert len(calls)==1 and 'geometry' in json.dumps(calls[0])
        first=initial['cloud_vision_fallback']['region_review']['geometry'][0]
        assert not first['marks']
        changed = capture(1)
        saved=changed['cloud_vision_fallback']['region_review']['geometry']
        assert saved[0]['marks']==[{**MARK,'origin':'possible_added'}]
        assert first['panel_sha256']!=saved[0]['panel_sha256']
        assert capture(1)['cloud_vision_fallback']['region_review']['geometry']==saved
        assert len(calls)==2
        with db.connect() as conn:
            row=conn.execute("SELECT result_json FROM document_vision_request WHERE status='succeeded' AND request_id=?",
                             ('preview:'+changed['preview_id'],)).fetchone()
            assert json.loads(row[0])['region_review']['geometry']==saved
    with client(options) as reopened:
        response=reopened.get(root+'/previews')
        assert response.is_success,response.text[:220]
        items={item['preview_id']:item for item in response.json()['items']}
        assert items[changed['preview_id']]['cloud_vision_fallback']['region_review']['geometry']==saved


def test_page_token_change_prevents_new_stroke_inference(tmp_path,monkeypatch):
    with client(app_options(tmp_path,document_vision_min_interval_seconds=0)) as c:
        calls=[]
        _, capture, _=setup(c,monkeypatch,calls)
        capture(0)
        other=capture(1,token=2)
        assert other['cloud_vision_fallback']['region_review']['geometry'][0]['marks']==[{**MARK,'origin':'uncertain'}]


def test_no_worksheet_consent_means_no_automatic_photo(tmp_path,monkeypatch):
    with client(app_options(tmp_path)) as c:
        calls=[]
        _,capture,_=setup(c,monkeypatch,calls,allow=False)
        capture(0)
        assert not calls

@pytest.mark.parametrize('case',['authorized','no_consent','failed_crop','blank','lost_caption'])
def test_formal_ocr_only_requests_an_authorized_proven_drawing_and_keeps_local_text(tmp_path,monkeypatch,case):
    with client(app_options(tmp_path)) as c:
        calls=[]
        root,_,db=setup(c,monkeypatch,calls,allow=case!='no_consent')
        if case=='failed_crop':
            def reject(*args,**kwargs):
                raise RuntimeError('synthetic unavailable detector')
            monkeypatch.setattr(worksheet_photo,'prepare',reject)
        raw=paper('blank' if case=='blank' else 'none', caption=case!='lost_caption')[0]
        body=dict(image_base64=base64.b64encode(raw).decode(),client_action_id='geometry-formal-synthetic')
        response=c.post(root+'/ocr',json=body)
        assert response.is_success,response.text[:320]
        artifact=response.json()
        assert not document_vision.needs_document_vision(artifact,include_diagram_hint=False), (
            artifact['confidence'],artifact['details'].get('manual_review'),
            artifact['details']['local_pipeline']['quality'].get('passed'))
        assert not regions.select_rows(c.app.state.document_vision.artifact_review_source(artifact))
        assert QUESTION in artifact['extracted_text']
        cloud=artifact['details'].get('cloud_vision_fallback')
        if case=='no_consent':
            assert not calls and not cloud
        elif case=='authorized':
            assert len(calls)==1 and 'geometry' in json.dumps(calls[0])
            saved=cloud['region_review']['geometry']
            assert saved[0]['printed_conditions']==['两个正方形']
            replay=c.post(root+'/ocr',json=body)
            assert replay.is_success and len(calls)==1
            assert replay.json()['details']['cloud_vision_fallback']['region_review']['geometry']==saved
        else:
            assert not calls
            assert cloud['status']=='blocked' and cloud['error_code']=='DOCUMENT_VISION_WORKSHEET_AREA_UNPROVEN'
            assert not cloud['privacy']['transmission_attempted']


def test_paired_squares_have_one_drawing_and_only_the_supported_line():
    sheet=prepare('pair')
    assert len(sheet.diagrams)==1
    left=dict(kind='segment',points=[[0,500],[470,500]])
    right=dict(kind='segment',points=[[530,500],[1000,500]])
    opposite=dict(kind='partition',points=left['points'][::-1])
    figure=regions.parse(reply([left,opposite,right]),sheet,())['region_review']['geometry'][0]
    assert figure['marks']==[{**left,'origin':'uncertain'}]
    assert figure['visibility']=='partial'


def test_printed_figure_number_is_never_an_arithmetic_dispute():
    lines=[dict(text=t,arithmetic_focus=True) for t in ('图4−9','如图4−9，有两个正方形。','如图4−9，20−5')]
    assert regions.select_rows(dict(lines=lines),all_targets=True)==[(2,'work',None,False)]


@pytest.mark.parametrize('changed',['child','order','text','consent','purge','lease','generation'])
def test_prior_ink_cannot_be_compared_with_conflicting_scope_or_different_printed_neighbors(changed):
    previous, after = prepare(), prepare('added')
    first=regions.parse(reply(),previous,())['region_review']
    second=regions.parse(reply([MARK]),after,())['region_review']
    scope=SimpleNamespace(page_token='page-token',capture_order=10,session_id='session',generation=3,lease_id='lease')
    cache=regions.RecentRegionSheets()
    for key, descriptor in geometry.compare_ink(first,previous.diagrams,'child',scope,'revision',cache):
        cache.access('child',key,descriptor)
    scope.capture_order=9 if changed=='order' else 11
    if changed=='lease':
        scope.lease_id='new lease'
    elif changed=='generation':
        scope.generation+=1
    elif changed=='purge':
        cache.clear('child')
    elif changed=='text':
        second['rows'][1]['local_text']='2. 下一页不同的题目。'
    geometry.compare_ink(second,after.diagrams,'other' if changed=='child' else 'child',scope,
                         'revoked' if changed=='consent' else 'revision',cache)
    assert second['geometry'][0]['marks']==[{**MARK,'origin':'uncertain'}]
