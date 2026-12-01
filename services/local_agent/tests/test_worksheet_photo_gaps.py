"""Unassigned ink rows must be grounded in the photographed question column."""
from hashlib import sha256

import cv2
import numpy as np
import pytest

from home_study_agent.local_ocr.text_geometry import build
from home_study_agent import worksheet_photo
from home_study_agent.worksheet_photo_gaps import find_missing_rows


def scene(kind, *, turns=0, mirror=False):
    image = np.full((360, 620), 231, np.uint8)
    lines, blocks = [], []
    def line(text, x, y, width, *, selected=True):
        h=28
        cv2.putText(image,text,(x+4,y+22),cv2.FONT_HERSHEY_SIMPLEX,.66,53,2,cv2.LINE_AA)
        lines.append(dict(text=text, confidence=.96, box=[[x,y],[x+width,y],[x+width,y+h],[x,y+h]]))
        if selected:
            blocks.append(dict(block_kind='question',text=text,confidence=.97,page_index=0,
                               bbox_xywh=[x,y,width,h],needs_manual_boundary_check=False,boundary_review_reasons=[]))
    line('1. How many apples in the box?',100,52,390)
    line('2. How many pears are left?',255 if kind=='column' else 100,230,332)
    if kind in ('text','identity','known','column','dim','ruled_text','palm_text','several','facing_page'):
        if kind=='known':
            line('Paper number 2478',125,141,250,selected=False)
        else:
            cv2.putText(image,'2478 / 3 = 826',(128,158),cv2.FONT_HERSHEY_SIMPLEX,.82,92,2,cv2.LINE_AA)
        if kind=='identity':
            line('Name Student',130,181,175,selected=False)
        if kind=='dim':
            image[:]=np.uint8(image.astype(float)*np.linspace(.47,.92,len(image))[...,None])
        if kind=='ruled_text':
            cv2.line(image,(100,151),(520,151),65,2)
        if kind=='palm_text':
            cv2.ellipse(image,(210,164),(122,20),0,0,360,75,-1)
        if kind=='several':
            for y in (111,207):
                cv2.putText(image,'Sample 447',(140,y),cv2.FONT_HERSHEY_SIMPLEX,.76,89,2,cv2.LINE_AA)
        if kind=='facing_page':
            line('Note',6,142,65,selected=False)
    elif kind=='rules':
        for y in range(100,210,21):
            cv2.line(image,(80,y),(490,y),93,1)
    elif kind=='hand':
        cv2.ellipse(image,(212,161),(73,38),11,0,360,105,-1)
        for shift in range(6,64,15):
            cv2.line(image,(212+shift,150),(234+shift,106),110,10)
    elif kind=='gradient':
        image[:]=np.uint8(image.astype(float)*np.linspace(.45,.99,len(image))[...,None])
        image[106:174] = np.uint8(image[106:174].astype(float)*.63)
    elif kind=='picture':
        rng = np.random.default_rng(12)
        image[112:188,132:354] = rng.integers(70,190,(76,222),dtype=np.uint8)
    elif kind in ('edge','other_page'):
        cv2.putText(image,'047 / 3 = 13',(43 if kind=='edge' else 1,158),
                    cv2.FONT_HERSHEY_SIMPLEX,.82,92,2,cv2.LINE_AA)
    if turns:
        image=cv2.rotate(image,cv2.ROTATE_90_COUNTERCLOCKWISE)
    if mirror:
        image=cv2.flip(image,1)
    raw=cv2.imencode('.png',image)[1].tobytes()
    size=[image.shape[1],image.shape[0]]
    geo=build(lines,frame_sha256=sha256(raw).hexdigest(),frame_size=size,prepared_size=size,
              frame_to_prepared=np.eye(3).tolist(),degrees=turns,mirror_horizontal=mirror)
    result=dict(lines=lines,text_geometry=geo,question_blocks=blocks,written_response_candidates=[],
                quality={'orientation_evidence':{'ambiguous':False},'transforms':{'prepared_size':[620,360]}})
    return image,raw,result


@pytest.mark.parametrize(('turns','mirror','kind'),[(0,False,'text'),(90,False,'text'),(90,True,'text'),(0,False,'dim')])
def test_missing_row_reaches_photograph_with_source_coordinates_and_no_local_transcription(turns,mirror,kind):
    frame,raw,result=scene(kind,turns=turns,mirror=mirror)
    sheet=worksheet_photo.prepare(raw,result,(),'b'*64)
    assert [r['role'] for r in sheet.rows]==['printed','unread','printed']
    row=sheet.rows[1]
    assert row['line_index']>=len(result['lines'])
    assert row['local_text']=='' and row['question_number'] is None and row['local_disputed'] and row['partial']
    assert 0 < row['glyph_count_min'] <= 10 <= row['glyph_count_max']
    q=np.asarray(row['frame_polygon'],np.float32)
    assert cv2.isContourConvex(q)
    mask=np.zeros(frame.shape,np.uint8)
    cv2.fillConvexPoly(mask,q.astype(np.int32),1)
    assert np.mean(frame[mask>0]<105)>.10
    box=row['prepared_region']
    assert 120<box['x']<135 and 130<box['y']<150 and box['width']>135 and box['height']>17


@pytest.mark.parametrize('kind',['blank','rules','hand','picture','gradient','known','identity','column','edge','other_page','ruled_text','palm_text'])
def test_rejects_unrelated_or_unsafe_marks(kind):
    image,_,result=scene(kind)
    rows=[dict(line_index=i,role='printed') for i in (0,1)]
    private={2} if kind=='identity' else set()
    assert not find_missing_rows(image,result['text_geometry'],result['lines'],rows,private)


def test_nearby_page_does_not_block_an_independent_mark_in_the_confirmed_lane():
    image,_,result=scene('facing_page')
    rows=[dict(line_index=i,role='printed') for i in (0,1)]
    candidates=find_missing_rows(image,result['text_geometry'],result['lines'],rows,set())
    assert len(candidates)==1 and candidates[0]['prepared_region']['x']>120


def test_cap_preserves_existing_rows_and_returns_two_distinct_slots_in_page_order():
    _,raw,result=scene('several')
    sheet=worksheet_photo.prepare(raw,result,(),'b'*64)
    assert [row['role'] for row in sheet.rows]==['printed','unread','unread','printed']
    assert [row['line_index'] for row in sheet.rows]==[0,2,3,1]
    upper,lower=sheet.rows[1:3]
    assert upper['prepared_region']['y']+upper['prepared_region']['height'] < lower['prepared_region']['y']


def suggested_quad(kind, left=126, top=134, right=354, bottom=169):
    """A test detector returning positions only. Recognition text is never supplied."""
    image, raw, result=scene(kind)
    font=28
    origin=np.float32([100-1.7*font,52-.7*font])
    box=np.float32([[left,top],[right,top],[right,bottom],[left,bottom]])-origin
    return image,raw,result,lambda _tile:[box]


@pytest.mark.parametrize('kind',['blank','rules','gradient','hand','picture','palm_text','known','identity'])
def test_model_rectangle_still_needs_safe_pixels_and_a_previously_unread_span(kind):
    from home_study_agent.worksheet_photo_gaps import _detected_gaps
    image,_,result,detect=suggested_quad(kind)
    current=[dict(line_index=i,role='printed') for i in (0,1)]
    protected={2} if kind=='identity' else set()
    assert not _detected_gaps(image,result['text_geometry'],result['lines'],current,protected,detect)


@pytest.mark.parametrize('kind',['text','dim'])
def test_detector_and_optical_detector_agree_on_one_slot_without_duplicating_it(kind):
    _,raw,result,detect=suggested_quad(kind)
    sheet=worksheet_photo.prepare(raw,result,(),'a'*64,detect=detect)
    unknown=[r for r in sheet.rows if r['role']=='unread']
    assert len(unknown)==1 and unknown[0]['local_text']=='' and unknown[0]['question_number'] is None
    assert len(sheet.isolated_gaps)==1


def test_recognised_half_of_joined_detector_line_is_removed_without_guessing_the_rest():
    from home_study_agent.worksheet_photo_gaps import _uncovered
    left_half=[[80,60],[185,60],[185,93],[80,93]]
    record={'lines':[{'ocr_polygon':left_half}]}
    out=list(_uncovered([[[80,60],[330,60],[330,93],[80,93]]],1.,0.,0.,record,set(),28))
    assert len(out)==1 and np.min(out[0][:,0])>185 and np.max(out[0][:,0])==330
    assert not list(_uncovered([left_half],1.,0.,0.,record,set(),28))
    assert not list(_uncovered([[[80,60],[330,60],[330,93],[80,93]]],1.,0.,0.,record,{0},28))


def test_low_light_neighbour_mask_leaves_actual_paper_brightness_during_validation():
    from home_study_agent.worksheet_photo_gaps import mask_known_ink
    strip=np.full((35,96),94,np.uint8)
    points=[[3,2],[54,2],[54,15],[3,15]]
    mask_known_ink(strip,np.eye(3),[points],fill=94)
    assert strip.max()==94
    mask_known_ink(strip,np.eye(3),[points])
    assert strip[9,22]==255 and strip[-1,-1]==94
