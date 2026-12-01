"""Local print witnesses and spot-measured ink; no private household text or pixels."""
import math
import re
import cv2
import numpy as np
import pytest

from home_study_agent.document_answer_regions import locate_review_work, measure_local_ink


A='学校为四个班准备了十二盒彩笔，'
B='每盒有八支彩笔，可以分给学生多少支？'
C='图书馆本周购入六袋种子用于观察。'
NEXT=C+'可以分成多少组？'


def row(t,x,y,w,h=20,angle=0,profile=(.73,.93)):
    shift=math.tan(math.radians(angle))*w
    return dict(text=t,box=[[x,y],[x+w,y+shift],[x+w,y+shift+h],[x,y+h]],confidence=.98,paper_ink_contrast=list(profile))


def setup():
    ink=row('12×8=96',110,190,158,35,angle=3,profile=(.22,.51))
    points=np.asarray(ink['box'])
    x,y=points.min(axis=0).astype(int);u,v=points.max(axis=0).astype(int)
    work=dict(text=ink['text'],region=dict(x=x,y=y,width=u-x,height=v-y),binding='page_only',region_scope='ocr_line',
              confidence=.98,reading_conflict=False,review_required=True)
    return [row(A,40,100,375),row(B,40,128,390),ink,row(C,40,252,380)],work,[
        dict(number=1,section='',question_text=A+B,source_ids=['earlier']),
        dict(number=2,section='',question_text=NEXT,source_ids=['earlier'])]


def locate(lines,work,questions,confirmed=True):
    locate_review_work({'lines':lines},'now',[work],questions,confirmed_page=confirmed,
                       key=lambda t:re.sub(r'\s+','',t),strip_heading=lambda t:t)
    return work


def test_work_between_unique_printed_neighbours_is_a_reviewable_same_photo_location():
    rows,work,questions=setup()
    result=locate(rows,work,questions)
    assert result['binding']=='question' and result['number']==1 and result['authorship']=='unverified'
    assert result['prompt_line_indices']==[0,1] and result['next_prompt_line_index']==3


@pytest.mark.parametrize('reason',['no_confirmation','string_instead_of_confirmation','next_on_other_leaf','answer_on_right_leaf',
    'printed_worked_example','same_print','changed_condition','changed_prompt_number','stitched_columns','overlapping_exercises',
    'unreadable_unit','conflicting_transcript','mixed_line','missing_profile','same_page_repeated_prompt'])
def test_does_not_correlate_printed_nearby_conflicting_or_unconfirmed_work(reason):
    rows,work,questions=setup()
    confirm=True
    if reason=='no_confirmation': confirm=False
    if reason=='string_instead_of_confirmation':confirm='true'
    if reason=='next_on_other_leaf':rows[-1]=row(C,575,250,380)
    if reason=='answer_on_right_leaf':
        rows[2]=row(work['text'],610,190,158,35,angle=3,profile=(.22,.51))
        work['region']['x']=610
    if reason=='printed_worked_example':rows.append(row('参考解答',45,165,210))
    if reason=='same_print':rows[2]['paper_ink_contrast']=[.73,.93]
    if reason=='changed_condition':rows.append(row('25千克',140,106,38,17))
    if reason=='changed_prompt_number':rows[0]['text']='学校为五个班准备了十三盒彩笔，'
    if reason=='stitched_columns':rows[1]=row(B,570,128,390)
    if reason=='overlapping_exercises':rows.append(row('例8 求图中共有多少盆花？',98,172,300))
    if reason=='unreadable_unit':work['notation_uncertain']=True
    if reason=='conflicting_transcript':work['reading_conflict']=True
    if reason=='mixed_line':work['region_scope']='entire_ocr_line'
    if reason=='missing_profile':rows[2].pop('paper_ink_contrast')
    if reason=='same_page_repeated_prompt':rows.extend([row(A,560,102,375),row(B,560,129,390)])
    assert locate(rows,work,questions,confirm)['binding']=='page_only'


def test_actual_contrast_features_compare_each_stroke_to_local_paper_and_ignore_blank():
    tile=np.empty((150,400,3),np.uint8)
    tile[:]=np.arange(400)[None,:,None]*.14+124
    quad=[[10,10],[390,10],[390,62],[10,62]]
    assert measure_local_ink(tile,quad) is None
    for y,ink in ((51,(10,10,10)),(119,(89,93,98))):
        cv2.putText(tile,'234 + 56 = 290',(22,y),cv2.FONT_HERSHEY_SIMPLEX,1.05,ink,2,cv2.LINE_AA)
    printed=measure_local_ink(tile,quad)
    pencil=measure_local_ink(tile,[[x,y+68] for x,y in quad])
    assert printed[0]>pencil[0]+.22 and printed[1]>pencil[1]+.17


@pytest.mark.parametrize('change,number,disputed',[
    ('none',1,False),('one_frame',None,False),('reused_hash',None,False),
    ('other_page',None,False),('wrong_column',None,False),('nearby_conflict',None,True),
    ('unit_conflict',None,True), ('noisy_neighbour',1,False),('printed_setup',None,False),('unverified_notation',None,False),
    ('another_number',None,False),('historical_unlabelled',None,False),
])
def test_cross_frame_flat_writing_requires_independent_registered_print_and_readings(change,number,disputed):
    from copy import deepcopy
    from home_study_agent.document_page_question_inventory import _printed_number, _strip_head
    from home_study_agent.document_answer_regions import corroborate_answer_locations
    first='校园图书角收到一批同学们自己制作的书签，'
    last='这些书签每份装入四个，最后一共能装多少份？'
    next_question='活动小组明天要去校外观察花草，预计需要多少人？'
    study=[row(first[4:],80,100,310),row(last,40,132,350),
           row('84÷4=21',140,194,160,34,profile=(.22,.42)),row(next_question,40,266,385)]
    witnesses=[row('1.'+first,25,40,365),row(last,40,72,350),row('84÷4=21',140,134,160,34),row(next_question,40,206,385)]
    sources={n:dict(frame_sha256=str(i+1)*64,result=dict(lines=deepcopy(lines)))
             for i,(n,lines) in enumerate([('today',study),('a',witnesses),('b',witnesses),('c',witnesses)])}
    q=[dict(number=1,section='',source_ids=['a','b','c'],question_text=first+last),
       dict(number=2,section='',source_ids=['a','b','c'],question_text=next_question)]
    work=dict(text='84÷4=21',region=dict(x=140,y=194,width=160,height=34),binding='page_only',region_scope='ocr_line',
              confidence=.96,basis='response_layout',source_id='today',number=None,review_required=True)
    if change=='one_frame': sources.pop('b'); sources.pop('c')
    if change=='reused_hash':
        for name in ('b','c'):sources[name]['frame_sha256']=sources['a']['frame_sha256']
    if change=='other_page':sources['today']['result']['lines'][0]['text']='学校准备开展另外一项活动，'
    if change=='wrong_column':
        for name in ('a','b'):sources[name]['result']['lines'][2]=row('84÷4=21',650,134,160,34)
    if change=='unit_conflict':
        work['text'] += '(个)'
        for name in sources:
            sources[name]['result']['lines'][2]['text'] = work['text'] if name != 'c' else '84÷4=21(个1)'
    if change=='nearby_conflict':sources['c']['result']['lines'][2]['text']='84÷4=27'
    if change=='noisy_neighbour':sources['c']['result']['lines'].append(row('84÷4=27',650,134,160,34))
    if change=='printed_setup':sources['today']['result']['lines'].append(row('设这几份书签共有4组',120,160,170))
    if change=='unverified_notation':work['notation_uncertain']=True
    if change=='another_number':sources['today']['result']['lines'][0]['text']='3.'+first[4:]
    if change=='historical_unlabelled':
        for name in ('b','c'): sources[name]['result']['lines'][0]['text']=first
    corroborate_answer_locations([work],q,sources,key=lambda t:t,strip_heading=_strip_head,printed_number=_printed_number)
    assert work['number']==number and (work.get('reading_conflict') is True)==disputed
    if number:
        assert work['corroborating_source_ids']==['a','b','c'] and work['authorship']=='unverified'
    if disputed:
        assert work['region_question']['number']==1 and work['binding']=='page_only'
        expected = '84÷4=21(个1)' if change=='unit_conflict' else '84÷4=27'
        assert work['alternative_readings']==[dict(text=expected,source_ids=['c'])]
        if change=='unit_conflict':
            assert work['agreed_equation']=='84÷4=21' and work['disputed_component']=='unit'


@pytest.mark.parametrize('case,located',[('mixed',True),('competing_column',False),('wrong_row',False)])
def test_joined_arithmetic_text_retains_whole_line_witness_and_only_a_location_hint(case,located):
    rows,work,questions=setup()
    mixed=row('28÷4=7（组）14＋2=16',120,175,330,34,angle=2.5,profile=(.20,.49))
    rows[2]=mixed
    work.update(text='28÷4=7',reading_conflict=True,region_scope='entire_ocr_line',
                source_line_readings=[dict(text=mixed['text'],line_index=2)])
    if case=='competing_column':
        rows.append(row('第二栏的不同题目',425,170,280))
        # The joined line reaches into the other printed column.
        rows[2]=row(mixed['text'],120,174,411,34,angle=2.5,profile=(.20,.49))
    if case=='wrong_row': work['source_line_readings'][0]['line_index']=3
    locate(rows,work,questions)
    assert work['binding']=='page_only' and work.get('number') is None
    assert bool(work.get('region_question'))==located
    if located: assert work['region_question']==dict(number=1,section='')
