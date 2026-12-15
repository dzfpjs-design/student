"""No original photographs or child text in these synthetic two-column cases."""
import json
from hashlib import sha256

import pytest

from home_study_agent.local_ocr.text_geometry import build
from home_study_agent.worksheet_review_sections import flag_numeric_differences, review_sections


def synthetic(extra=(), *, caption_x=950, caption_y=209, second_part=2, digest=None):
    digest = digest or sha256(b'synthetic rotated double-page spread').hexdigest()
    # Row order alternates columns. The end of each subquestion is identical.
    tokens = [
        ('2 ★ 如图 3-2，比较两个正方形的面积，', 50, 100, 390),
        ('4 ★★ 如图3–5，长方形中有两个三角形，', 620, 100, 400),
        ('注意图中的虚线。', 50, 127, 210),
        ('请根据标记回答：', 620, 127, 190),
        ('（1）左边这个三角形的面积是', 640, 154, 275),
        ('图3-2', 200, 188, 70),
        ('多少？', 620, 181, 78),
        (f'({second_part})右边这个三角形的面积是', 640, 208, 275),
        ('图 3－5', caption_x, caption_y, 74),
        ('多少？', 620, 235, 78),
        ('答：这行不是题干', 620, 264, 210),
        *extra,
    ]
    def box(x,y,w):
        return [[u,round(v+.09*u)] for u,v in ((x,y),(x+w,y),(x+w,y+26),(x,y+26))]
    lines = [dict(text=t, confidence=.97, kind='printed', box=box(x,y,w)) for t,x,y,w in tokens]
    geo = build(lines, frame_sha256=digest, frame_size=(1200,800), prepared_size=(1200,800),
                frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]], degrees=180)
    return dict(monitor_capture_kind='single_frame', monitor_frame_sha256=digest, lines=lines,
                local_pipeline=dict(text_geometry=geo, image_sha256=digest,
                                    quality={'orientation_evidence':{'ambiguous':False}})), '\n'.join(r['text'] for r in lines)


def test_recover_printed_fragments_and_both_wrapped_questions_without_guessing_question_number():
    d,t=synthetic()
    result=review_sections(d,t)
    assert [s['figure'] for s in result]==['图3-2','图3-5']
    left,right=result
    assert left['lines']==t.splitlines()[0:3:2] and not left['parts']
    assert right==dict(figure='图3-5', lines=t.splitlines()[1:4:2], parts=[
        dict(number=1,lines=[t.splitlines()[4],'多少？']),
        dict(number=2,lines=[t.splitlines()[7],'多少？'])])
    assert t.splitlines()[10] not in json.dumps(result,ensure_ascii=False)


def test_duplicate_label_or_competing_prompt_does_not_splice_columns():
    for row in [('图3-5',120,350,90),('如图3-5，三角形边长相同吗？',120,340,350)]:
        assert [s['figure'] for s in review_sections(*synthetic([row]))]==['图3-2']
    assert not any(s['parts'] for s in review_sections(*synthetic([('（1）再问一个问题？',630,155,200)])))


def test_side_caption_requires_adjacent_anchored_sequence_without_neighboring_stem():
    def side(*extra, **kwargs):
        return review_sections(*synthetic(extra, caption_y=172, **kwargs))
    assert [p['number'] for p in side(caption_x=1050)[1]['parts']] == [1, 2]
    for result in (side(caption_x=1115), side(caption_x=1050, second_part=3),
                   side(('第9题',1035,120,80), caption_x=1050)):
        assert [s['figure'] for s in result] == ['图3-2']
    assert [p['number'] for p in side(second_part=3)[1]['parts']] == [1]


@pytest.mark.parametrize('change', ['orientation','geometry','source','digest','composite','malformed'])
def test_no_projection_if_receipt_changed(change):
    d,t=synthetic()
    if change=='orientation': d['local_pipeline']['quality']['orientation_evidence']['ambiguous']=True
    if change=='geometry': d['lines'][2]['box'][0][0]+=1
    if change=='source': t=t.replace('左边','右边')
    if change=='digest': d['monitor_frame_sha256']='3'*64
    if change=='composite': d['monitor_capture_kind']='multiframe_candidate'
    if change=='malformed': d['lines']=[None]
    assert review_sections(d,t)==[]


def test_uncertain_handwriting_cannot_become_part_of_printed_problem():
    d,t=synthetic()
    d['lines'][6]['kind']='handwritten'
    d['lines'][9]['local_reread_conflict']=True
    assert '多少？' not in str(review_sections(d,t))
    d['lines'][1]['confidence']=.49
    assert [s['figure'] for s in review_sections(d,t)]==['图3-2']


def reading(key, number, generation=5, phase='study', frame=None, label='图2-1', prefix='已知'):
    lines = [f'2 ★ 如{label}，{prefix}长方形的长为{number}厘米，求这个长方形的周长。']
    section = dict(figure=label, lines=lines, parts=[])
    return (dict(artifact_id=key, paper_sections=[section]),
            dict(monitor_generation=generation, monitor_capture_phase=phase, monitor_frame_sha256=frame or key))


@pytest.mark.parametrize('number', ['13', '！', '1.3', '1+3', ''])
def test_alternate_printed_number_is_flagged_but_never_voted_or_overwritten(number):
    pairs = [reading('first', '18'), reading('repeat', '18'), reading('other', number)]
    before = [row['paper_sections'][0]['lines'][:] for row, _ in pairs]
    flag_numeric_differences(pairs)
    sections = [row['paper_sections'][0] for row, _ in pairs]
    assert [s['numeric_conflict_with'] for s in sections] == ['other', 'other', 'first']
    assert [s['lines'] for s in sections] == before


@pytest.mark.parametrize('change', [dict(frame='a'), dict(generation=8), dict(generation=None),
                                    dict(phase='review'), dict(label='图2-2'), dict(prefix='测得')])
def test_no_numeric_comparison_without_separate_frames_and_matching_run_text_and_figure(change):
    pairs = [reading('a', '81'), reading('b', '18', **change)]
    flag_numeric_differences(pairs)
    assert all('numeric_conflict_with' not in row['paper_sections'][0] for row, _ in pairs)
