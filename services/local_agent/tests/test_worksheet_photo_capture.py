"""Exercise the photo that would leave the machine, using synthetic paper only."""
from hashlib import sha256
import json

import cv2
import numpy as np
import pytest

from home_study_agent import worksheet_photo
from home_study_agent.local_ocr.text_geometry import build


def worksheet(degrees=0, mirrored=False, *, visible_answer='8 + 4 = 13', side_note=False, numeric=False):
    image=np.full((420,720,3),232,np.uint8)
    lines=[]
    blocks=[]
    def line(text,x,y,w,h,printed=False,display=None):
        cv2.putText(image, text if display is None else display, (x+3,y+h-4),
                    cv2.FONT_HERSHEY_SIMPLEX, .70, (50,50,50),2,cv2.LINE_AA)
        lines.append(dict(text=text, confidence=.95, box=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]))
        if printed:
            blocks.append(dict(block_kind='question',text=text,confidence=.97,page_index=0,
                               bbox_xywh=[x,y,w,h],needs_manual_boundary_check=False,boundary_review_reasons=[]))
    line('1. 670 / 67 = ?' if numeric else '1. Count 8 green and 4 red blocks?',160,80,450,32,True)
    line('8 + 4 = 13',173,147,165,31,display=visible_answer)
    line('2. 300 / 25 = ?' if numeric else '2. What is the sum of 2 and 5?',160,245,440,34,True)
    if side_note:
        # An unrelated neighboring page cuts across a tall detected question
        # envelope. Its center falls inside even though none of its words belong.
        blocks[0]['bbox_xywh'][3]=104
        line('Reminder for Friday',72,123,213,18)
    if degrees:
        image=cv2.rotate(image,{90:cv2.ROTATE_90_COUNTERCLOCKWISE,180:cv2.ROTATE_180,270:cv2.ROTATE_90_CLOCKWISE}[degrees])
    if mirrored:
        image=cv2.flip(image,1)
    raw=cv2.imencode('.png',image)[1].tobytes()
    size=[image.shape[1],image.shape[0]]
    geo=build(lines,frame_sha256=sha256(raw).hexdigest(),frame_size=size,prepared_size=size,
              frame_to_prepared=np.eye(3).tolist(),degrees=degrees,mirror_horizontal=mirrored)
    x,y,w,h=173,147,165,31
    work=dict(text='8 + 4 = 13', bbox=[x/720,y/420,(x+w)/720,(y+h)/420],
              review_required=True,basis='response_layout',confidence=.95)
    return raw,dict(text_geometry=geo,lines=lines,question_blocks=blocks,written_response_candidates=[work],
                    quality={'orientation_evidence':{'ambiguous':False},
                             'transforms':{'prepared_size':[720,420]}})


def prepare(raw,result):
    return worksheet_photo.prepare(raw,result,(),'b'*64)


@pytest.mark.parametrize(('degrees','mirrored'), [(90,False),(180,False),(270,False),(0,True),(90,True)])
def test_camera_turn_or_mirror_preserves_the_exact_upright_photo(degrees,mirrored):
    base=prepare(*worksheet())
    rotated=prepare(*worksheet(degrees,mirrored))
    assert base is not None and rotated is not None
    assert [(r['role'],r['line_index']) for r in rotated.rows]==[('printed',0),('work',1),('printed',2)]
    assert rotated.jpeg==base.jpeg


def test_local_inline_candidate_does_not_add_a_work_region_to_the_photo():
    _,result=worksheet()
    printed=[dict(question_text=b['text'],region=dict(zip(('x','y','width','height'),b['bbox_xywh'])))
             for b in result['question_blocks']]
    works=[dict(region=dict(x=173,y=147,width=165,height=31),inline_kind='after_question')]
    def targets(items):
        return worksheet_photo._targets(result['lines'],result['text_geometry'],items,printed,set())
    assert targets(works)==targets([])
    assert len(targets([dict(region=works[0]['region'])]))>len(targets([]))


def test_numbered_arithmetic_only_sheet_retains_its_located_questions():
    photo=prepare(*worksheet(numeric=True,side_note=True))
    assert photo and [r['question_number'] for r in photo.rows if r['role']=='printed']==[1,2]
    assert all('Friday' not in r['local_text'] for r in photo.rows)


def test_same_local_string_cannot_hide_changed_handwriting():
    fixed=prepare(*worksheet())
    changed=prepare(*worksheet(visible_answer='8 - 4 = 13'))
    assert fixed and changed and fixed.jpeg!=changed.jpeg
    assert fixed.material_key!=changed.material_key


def test_nearby_words_outside_verified_question_text_never_leave_the_page():
    photo=prepare(*worksheet(side_note=True))
    assert photo and any(r['role']=='work' for r in photo.rows)
    assert all('Friday' not in r['local_text'] for r in photo.rows)


def test_only_complete_numbered_print_admits_a_close_rival():
    raw,result=worksheet()
    photo=prepare(raw,result)
    first=photo.rows[0]
    assert (first['partial'], first['question_number']) == (False, 1)
    changed=first['local_text'].replace('8','9')
    def read(sheet,reading):
        body={'choices':[{'finish_reason':'stop','message':{'content':json.dumps({'rows':[
            dict(slot=1,reading=reading,visibility='readable')]})}}]}
        return worksheet_photo.regions.parse(body,sheet,())['region_review']['rows'][0]
    reviewed=read(photo,changed)
    assert (reviewed['status'],reviewed['reading'])==('conflicts',changed)

    from dataclasses import replace
    from home_study_agent.document_page_question_inventory import inventory_page_questions
    inventory=inventory_page_questions([dict(source_id='frame',source_kind='preview',
        frame_sha256=sha256(raw).hexdigest(),result=result)])
    printed=inventory['questions']
    fragment={**printed[0], 'observed_text':printed[0]['question_text'],'missing':['question_start_unconfirmed']}
    fragment.pop('question_text')
    rows=worksheet_photo._targets(result['lines'],result['text_geometry'],
                                   inventory['written_response_candidates'], [fragment,*printed[1:]],set())
    assert rows[0]['partial'] and rows[0]['question_number'] is None
    reviewed=read(replace(photo,rows=tuple(rows)),changed)
    assert (reviewed['status'],reviewed['reading'])==('unreadable','')


@pytest.mark.parametrize('damage',['changed_pixels','changed_rotation','out_of_bounds'])
def test_changed_or_out_of_frame_geometry_cannot_prepare_a_photo(damage):
    raw,result=worksheet()
    if damage=='changed_pixels':
        raw=worksheet(visible_answer='8 - 4 = 13')[0]
    elif damage=='changed_rotation':
        result['text_geometry']['orientation_degrees']=180
    else:
        result['lines'][0]['box'][0]=[-15,80]
    assert prepare(raw,result) is None


def test_untranscribed_ink_is_only_visible_in_the_single_line_blind_photo():
    from test_worksheet_photo_gaps import scene
    _,raw,result=scene('text')
    sheet=worksheet_photo.prepare(raw,result,(),'c'*64)
    gap,=sheet.isolated_gaps
    assert gap.slot==2 and sheet.rows[gap.slot-1]['role']=='unread'
    mixed=cv2.imdecode(np.frombuffer(sheet.jpeg,np.uint8),cv2.IMREAD_GRAYSCALE)
    blind=cv2.imdecode(np.frombuffer(gap.jpeg,np.uint8),cv2.IMREAD_GRAYSCALE)
    # The first and third slots still carry ink. The middle slot in the
    # worksheet montage contains only its printed system label on the left.
    rows_with_ink=(mixed[:,88:]<160).any(axis=1)
    assert rows_with_ink[:40].any() and rows_with_ink[-40:].any()
    assert not rows_with_ink[44:77].any()
    assert blind.shape[1] > 3*blind.shape[0] and blind.shape[0] < 200
    assert np.mean(blind[:4,:]) > 248 and np.count_nonzero(blind<128)>90
