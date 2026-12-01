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
    ('unit_conflict',None,True), ('short_unit_mark',1,True), ('unrelated_unit',None,True), ('noisy_neighbour',1,False),('printed_setup',None,False),('unverified_notation',None,False),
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
    if change in ('short_unit_mark', 'unrelated_unit'):
        work['text'] += '(个1)'
        work['_review_focus'] = dict(component='unit', stroke_observation='shorter_than_same_line_digit')
        alternate = '84÷4=21(个)' if change=='short_unit_mark' else '84÷4=21(份)'
        for name in sources:
            sources[name]['result']['lines'][2]['text'] = work['text'] if name != 'c' else alternate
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
        assert work['corroborating_source_ids']==(['a','b'] if disputed else ['a','b','c']) and work['authorship']=='unverified'
    if disputed:
        assert work['region_question']['number']==1 and work['binding']==('question' if number else 'page_only')
        expected = '84÷4=21(个1)' if change=='unit_conflict' else '84÷4=27'
        if change in ('short_unit_mark', 'unrelated_unit'):
            expected = alternate
            assert work['_review_focus'].get('supported_unit') == ('个' if change=='short_unit_mark' else None)
            assert work['text'].endswith('(个1)')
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


@pytest.mark.parametrize('change,expected', [
    ('none',True), ('duplicate_frame',False), ('wrong_number',False), ('beside_not_across',False),
    ('other_equation',False), ('no_character_provenance',False), ('finished_before_boundary',False),
])
def test_bordering_equation_is_only_a_recapture_hint_and_needs_two_registered_photos(change, expected):
    from home_study_agent.document_page_question_inventory import _printed_number, _strip_head
    from home_study_agent.document_answer_regions import corroborate_answer_locations
    first='校园图书角收到一批同学们自己制作的书签，'
    last='这些书签每份装入四个，最后一共能装多少份？'
    following='活动小组明天要去校外观察花草，预计需要多少人？'
    raw='22÷(4+12=9(份)'; alternate='22÷(4+1)=9(份)'
    def lines(first_text):
        return [row(first_text,40,40,370),row(last,40,72,350),row(raw,140,180,160,34),row(following,40,205,375)]
    sources={n:dict(frame_sha256=str(i+1)*64,result=dict(lines=lines(first[4:] if n=='today' else '1.'+first)))
             for i,n in enumerate(('today','a','b'))}
    questions=[dict(number=1,section='',source_ids=['a','b'],question_text=first+last),
               dict(number=2,section='',source_ids=['a','b'],question_text=following)]
    work=dict(text=raw,region=dict(x=140,y=180,width=160,height=34),binding='page_only',region_scope='ocr_line',
              confidence=.94,number=None,source_id='today',notation_uncertain=True,notation_reread=dict(text=alternate),
              _review_focus=dict(component='closing_parenthesis'))
    if change=='duplicate_frame':
        sources['b']['frame_sha256']=sources['a']['frame_sha256']
    if change=='wrong_number':
        sources['b']['result']['lines'][0]['text']='3.'+first
    if change=='beside_not_across':
        sources['today']['result']['lines'][-1]=row(following,280,205,375)
    if change=='other_equation':
        sources['a']['result']['lines'][2]['text']='31÷(4+12=1(份)'
    if change=='no_character_provenance':
        del work['_review_focus']
    if change=='finished_before_boundary':
        for source in sources.values():
            source['result']['lines'][-1]=row(following,40,230,375)
    corroborate_answer_locations([work],questions,sources,key=lambda t:t,strip_heading=_strip_head,printed_number=_printed_number)
    assert work['text']==raw and work['binding']=='page_only' and work['number'] is None
    assert bool(work.get('boundary_review')) is expected
    if expected:
        assert work['boundary_review']==dict(preceding_number=1,following_number=2,section='',
            basis='overlapping_printed_boundary',corroborating_source_ids=['a','b'])


@pytest.mark.parametrize('case', ['aligned', 'same_unit', 'hidden_following_unit', 'changed_first_result', 'different_column',
                                   'intervening_work', 'multiple_endings', 'uneven_spacing', 'last_only_one_witness',
                                   'ambiguous_anchor','missing_anchor','past_printed_center','short_coincidence','unrelated_terminal',
                                   'competing_unit_on_another_photo'])
def test_bordering_line_can_complete_a_spatially_corroborated_written_sequence(case):
    from home_study_agent.document_page_question_inventory import _printed_number, _strip_head
    from home_study_agent.document_answer_regions import corroborate_answer_locations
    previous=A+B
    following='活动室新添一架玩具模型，工作台重新整理，'+'用来缠绕的线一共需要多少米？'
    first, second, last = '14×3=42(支)', '42+18=60(支)', '60÷(4+12=12(支)'
    first_words, last_words=following.rsplit('，',1)
    if case=='same_unit':
        last_words=last_words.replace('米','支')
        following=first_words+'，'+last_words
    if case=='short_coincidence':
        first,second='4×2=8(支)','8+52=60(支)'
    def make(sid):
        prefix = A[4:] if sid=='fresh' else '1.'+A
        equations = [row(first,124,112,170,30,profile=(.18,.48)),row(second,127,140,180,30,profile=(.18,.48)),
                     row(last,130,168,200,30,profile=(.18,.48))]
        lines = [row(prefix,40,48,370),row(B,40,76,370),*equations,row(first_words,40,191,390),row(last_words,40,217,380)]
        if case=='hidden_following_unit' and sid=='b':lines.pop()
        if case=='unrelated_terminal' and sid=='b':lines[-1]['text']='另一条路全长多少米？'
        if case=='changed_first_result' and sid=='b':lines[2]['text']='14×3=48(支)'
        if case=='ambiguous_anchor':lines[2]['text']=first.replace('支','元')
        if case=='different_column':lines[2]=row(first,45,112,140,30,profile=(.18,.48))
        if case=='intervening_work':lines.append(row('22+11=33(支)',118,149,165,29,profile=(.18,.48)))
        if case=='multiple_endings':lines.append(row(last_words,42,230,380))
        if case=='uneven_spacing':lines[2]=row(first,124,99,170,30,profile=(.18,.48))
        if case=='past_printed_center':lines[4]=row(last,130,189,200,30,profile=(.18,.48))
        return lines
    sources={sid:dict(frame_sha256=str(i+1)*64,result=dict(lines=make(sid))) for i,sid in enumerate(('fresh','a','b'))}
    q=[dict(number=1,section='',source_ids=['a','b'],question_text=previous),dict(number=2,section='',source_ids=['a','b'],question_text=following)]
    works=[]
    for r in sources['fresh']['result']['lines'][2:5]:
        (x,y),(rgt,_),(_,btm),_=r['box']
        works.append(dict(text=r['text'],region=dict(x=int(x),y=int(y),width=int(rgt-x),height=int(btm-y)),
                          binding='page_only', region_scope='ocr_line',confidence=.96,source_id='fresh',number=None,section=''))
    target=works[-1]
    target.update(notation_uncertain=True,notation_reread={'text':'60÷(4+1)=12(支)'},_review_focus={'component':'closing_parenthesis'})
    if case=='last_only_one_witness':sources['b']['result']['lines'][4]['text']='31+29=60(支)'
    if case=='competing_unit_on_another_photo':
        third=make('c')
        third[4]['text']=last.replace('支','米')
        sources['c']=dict(frame_sha256='4'*64,result=dict(lines=third))
    if case=='missing_anchor':works.pop(0)
    corroborate_answer_locations(works,q,sources,key=lambda t:t,strip_heading=_strip_head,printed_number=_printed_number)
    assert target['notation_uncertain'] and target['text']==last
    if case=='aligned':
        assert target['binding_basis']=='corroborated_work_sequence' and target['number']==1
        assert target['preceding_work_line_indices']==[2,3] and target['corroborating_source_ids']==['a','b']
        assert target['authorship']=='unverified' and 'boundary_review' not in target
    else:
        assert target['binding']=='page_only' and target['number'] is None
