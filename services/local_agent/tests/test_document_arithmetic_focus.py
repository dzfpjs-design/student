from copy import deepcopy

import cv2
import numpy as np
import pytest

from home_study_agent.document_answer_regions import registered_review_focus, verified_focus_geometry
from home_study_agent.local_ocr.arithmetic_focus import character_focus, reread_focal_transcripts, validated_pixel_reading
from home_study_agent.local_ocr.text_geometry import build


def line_image(text):
    height, width = 72, 32 * len(text)
    crop = np.full((height, width, 3), 230, np.uint8)
    cols = [16 + i * 32 for i in range(len(text))]
    box = np.float32([[0,0], [width-1,0], [width-1,height-1], [0,height-1]])
    return (crop, box, box), (text, .96, cols, width)


def stroke(crop, x, points):
    cv2.polylines(crop, [np.int32([(x+dx, y) for dx, y in points])], False, (35,35,35), 3, cv2.LINE_AA)


@pytest.mark.parametrize('case,has_support', [('bracket',True),('same_digit',False),('no_comparator',False)])
def test_same_line_numerals_and_terminal_bracket_discriminate_the_disputed_foot(case, has_support):
    text = ('22' if case != 'no_comparator' else '32') + '(1+22=5(u)'
    located, reading = line_image(text)
    centers = reading[2]
    target = text.index('=')-1
    bracket = [(-4,14),(3,20),(7,29),(6,39),(2,48),(-6,57)]
    numeral = [(-7,21),(-2,15),(5,16),(8,23),(5,31),(-7,54),(8,54)]
    for i in (0,1,target-1):
        if text[i] == '2' and case != 'no_comparator':
            stroke(located[0], centers[i], numeral)
    stroke(located[0], centers[-1], bracket)
    stroke(located[0], centers[target], numeral if case == 'same_digit' else bracket)
    focus = character_focus(located, reading, target, target+1, 'closing_parenthesis')
    assert (focus.get('stroke_observation') == 'same_line_closing_parenthesis') is has_support


@pytest.mark.parametrize('component,detached,expected', [
    ('unit',True,'shorter_than_same_line_digit'), ('unit',False,None),
    ('operator',True,'separate_lower_mark'), ('operator',False,None)
])
def test_physical_observations_require_the_measured_strokes(component, detached, expected):
    if component == 'unit':
        text = '1+2=3(张1)'
        located, reading = line_image(text)
        stroke(located[0], reading[2][0], [(0,9),(0,62)])
        stroke(located[0], reading[2][-2], [(0,23),(0,45 if detached else 61)])
        start,end = text.index('('),len(text)
    else:
        text = '12+3÷4=5'
        located, reading = line_image(text)
        start,end = text.index('÷'),text.index('÷')+1
        x = reading[2][start]
        stroke(located[0], x, [(0,13),(0,35),(-10,35),(12,35)])
        stroke(located[0], x, [(0,48 if detached else 34),(0,55)])
    focus = character_focus(located, reading, start, end, component)
    assert focus.get('stroke_observation') == expected


@pytest.mark.parametrize('invalid', [None,'other_frame','renamed_reading','other_orientation','outside_row','full_line'])
def test_focus_uses_verified_same_frame_transform_and_stays_inside_its_line(invalid):
    # A clockwise 90-degree OCR turn and a mirror are both in the saved matrix.
    box = [[50,90],[180,90],[180,122],[50,122]]
    focus = dict(component='operator', basis='bounded_character_alignment', box=[[100,90],[138,90],[138,122],[100,122]],
                 stroke_observation='separate_lower_mark')
    row = dict(text='8+2÷5=10', box=box, arithmetic_focus=focus)
    digest='d'*64
    geo=build([row],frame_sha256=digest,frame_size=[320,240],prepared_size=[320,240],
              frame_to_prepared=np.eye(3).tolist(),degrees=90,mirror_horizontal=True)
    source=dict(frame_sha256=digest,result=dict(text_geometry=geo,lines=[row]))
    if invalid == 'other_frame':
        source['frame_sha256']='a'*64
    if invalid == 'renamed_reading':
        row['text']='8+2+5=10'
    if invalid == 'other_orientation':
        geo['orientation_degrees']=0
    if invalid == 'outside_row':
        focus['box']=[[99,70],[137,70],[137,122],[99,122]]
    if invalid == 'full_line':
        focus['box']=deepcopy(box)
    result=registered_review_focus(row,'operator',verified_focus_geometry(source))
    if invalid:
        assert result is None
    else:
        assert result['region'] == dict(x=100,y=90,width=38,height=32)
        assert result['frame_region'] == pytest.approx(dict(x=(319-122)/320,y=(239-138)/240,width=32/320,height=38/240))


@pytest.mark.parametrize('case', ['literal_wrong_sum', 'other_unit', 'different_sum', 'low_confidence', 'real_unit_digit'])
def test_unit_secondary_reading_requires_both_optical_views_and_preserves_wrong_sum(case):
    original = '1+7=3(张1)'
    alternative = '1+7=3(张)'
    located, aligned = line_image(original)
    crop, _, box = located
    stroke(crop, aligned[2][0], [(0,9),(0,62)])
    stroke(crop, aligned[2][-2], [(0,23),(0,62 if case=='real_unit_digit' else 45)])
    focus = character_focus(located, aligned, original.index('('), len(original), 'unit')
    row = dict(text=original, box=box.tolist(), arithmetic_focus=focus)
    def read(view):
        full = view.shape[1] > crop.shape[1] * .75
        text = ('1+7=8(张)' if case=='different_sum' else alternative) if full else ('(人)' if case=='other_unit' else '(张)')
        return text, .71 if case=='low_confidence' else .92, [], 1
    reread_focal_transcripts(crop, [row], read)
    assert row['text']==original
    proof=validated_pixel_reading(original,focus)
    if case=='literal_wrong_sum':
        assert proof == dict(text=alternative, basis='normalized_line_and_unit_ink', confidence=.92)
        assert validated_pixel_reading('1+7=8(张1)',focus) is None
    else:
        assert proof is None


@pytest.mark.parametrize('whole,local,expected', [('22÷(3+1)=8(米)',True,True), ('22÷(3+12=8(米)',True,False), ('22÷(3+1)=8(米)',False,False)])
def test_closing_mark_requires_complete_observed_reading_and_two_cropped_contexts(whole,local,expected):
    original='22÷(3+12=8(米)'
    located,reading=line_image(original)
    _,_,box=located
    row=dict(text=original,box=box.tolist(),arithmetic_focus={
        'component':'closing_parenthesis','stroke_observation':'same_line_closing_parenthesis'})
    if local:
        row['notation_reread']=dict(text='22÷(3+1)=8(米)',basis='two_same_frame_group_crops')
    reread_focal_transcripts(located[0],[row],lambda view:(whole,.92,[],1))
    assert bool(validated_pixel_reading(original,row['arithmetic_focus']))==expected
