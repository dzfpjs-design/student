import cv2
import numpy as np

from home_study_agent.local_ocr.written_responses import attach_written_responses


def sample(texts, *, kind='question', dim=False, colored=(), blank=(), low=()):
    image = np.full((max(150, 36*len(texts)+40), 560, 3), 205, np.uint8)
    lines=[]
    for i,t in enumerate(texts):
        left,top=40,16+i*36
        w=max(72,min(440,15*len(t)))
        if i not in blank:
            ink=(140,47,22) if i in colored else (40,40,40)
            # Synthetic OCR transcript, known ink/geometry; OCR accuracy is tested separately on Windows.
            cv2.putText(image,'3x2=06',(left+2,top+19),cv2.FONT_HERSHEY_SIMPLEX,.56,ink,1,cv2.LINE_AA)
        lines.append({'text':t,'box':[[left,top],[left+w,top],[left+w,top+24],[left,top+24]],
                      'confidence': .45 if i in low else .94})
    if dim:
        factor=np.linspace(.38,.75,image.shape[1],dtype=float).reshape(1,-1,1)
        image=np.uint8(image*factor)
    blocks=[{'block_kind':kind,'text':'\n'.join(texts),'bbox_xywh':[18,7,510,image.shape[0]-12],
             'needs_manual_boundary_check':kind!='question'}]
    return image,blocks,lines


def test_dim_worksheet_reads_actual_equations_and_chinese_response_without_assigning_authorship():
    prompt='3. 三盘各有23枚徽章，旁边还有17枚，共有多少枚？'
    texts=[prompt,'23×3=69','69+17=86','答：一共有86枚。']
    img,blocks,lines=sample(texts,dim=True,colored=(2,3))
    rows=attach_written_responses(img,blocks,lines)
    assert [r['text'] for r in rows]==texts[1:]
    assert blocks[0]['printed_question_text']==prompt
    assert blocks[0]['text']=='\n'.join(texts)
    assert [r['basis'] for r in rows]==['response_layout','separate_ink','separate_ink']
    assert all(r['review_required'] and r['binding']=='question' and 0<r['bbox'][0]<r['bbox'][2]<1 for r in rows)
    assert all('correctness' not in r and 'independent' not in r and 'source' not in r for r in rows)


def test_multiple_questions_in_large_fragment_keep_formula_readings_separately_without_ownership():
    texts=['三盒彩球每盒16个，再添15个共有多少个？','16×3=48','48+15=63','四次分别收集11、15、19、23个，平均每次几个？','11+15+19+23=68','68÷4=17','答：平均17个。']
    img,blocks,lines=sample(texts,dim=True,kind='fragment')
    rows=attach_written_responses(img,blocks,lines)
    assert [r['text'] for r in rows]==[texts[i] for i in (1,2,4,5,6)]
    assert all(r['binding']=='page_only' for r in rows) and 'printed_question_text' not in blocks[0]


def test_vertical_work_requires_operator_original_order_and_aligned_rows():
    texts=['2. 这些铅笔一共有多少支？','125','×4','500']
    img,blocks,lines=sample(texts)
    assert [r['text'] for r in attach_written_responses(img,blocks,lines)]==texts[1:]
    img,blocks,lines=sample(texts)
    for p in lines[2]['box']:p[0]+=220
    assert not attach_written_responses(img,blocks,lines)
    assert 'printed_question_text' not in blocks[0]


def test_answer_cannot_be_invented_from_a_blank_box_low_confidence_or_an_incomplete_equation():
    texts=['1. 共多少米？','答：40米。','120÷3=40','8×5=']
    img,blocks,lines=sample(texts,dim=True,blank=(1,),low=(2,))
    assert not attach_written_responses(img,blocks,lines)
    assert 'printed_question_text' not in blocks[0]


def test_visible_reference_solution_and_overlapping_problem_blocks_never_acquire_child_ownership():
    img,blocks,lines=sample(['2. 共多少棵？','例如：20÷4=5','答：5棵。'])
    assert attach_written_responses(img,blocks,lines)==[]
    assert 'printed_question_text' not in blocks[0]
    img,blocks,lines=sample(['4. 一共多少辆？','12+3=15'])
    blocks.append(dict(blocks[0]))
    assert [r['binding'] for r in attach_written_responses(img,blocks,lines)]==['page_only']
    assert not any('printed_question_text' in b for b in blocks)


def test_cloud_source_roles_and_columns_keep_two_children_answers_separate_from_printed_text():
    from home_study_agent.document_answer_regions import grouped_answer_regions
    from home_study_agent.document_monitoring import DocumentMonitoringService
    from home_study_agent.mistake_capture import QUESTION_MARKER
    def block(text,box,role,score=.81):
        return dict(kind='text',text=text,bbox=box,source=role,confidence=score)
    left=block('1. 五排书每排14本，共有多少本？',[.05,.10,.45,.38],'printed')
    right=block('2. 96人平均分成8组，每组几人？',[.54,.10,.95,.37],'printed')
    right_work=block('96÷8=12',[.59,.18,.75,.22],'handwritten')
    left_work=block('14×5=70',[.08,.16,.30,.20],'handwritten',.51)
    left_reply=block('答：有70本。',[.08,.22,.40,.25],'handwritten')
    unbound=block('56÷7=8',[.42,.19,.60,.23],'handwritten')
    unknown=block('不可确定的读值',[.06,.29,.35,.32],'uncertain')
    blocks=[right_work,right,left_reply,unbound,unknown,left,left_work]
    grouped=grouped_answer_regions(blocks,QUESTION_MARKER)
    assert [[r['text'] for r in reg] for _,reg in grouped]==[[left['text'],left_work['text'],left_reply['text']],[right['text'],right_work['text']]]
    observed=DocumentMonitoringService._cloud_question_blocks({'cloud_vision_fallback':{
        'status':'needs_review','privacy':{'original_frame_uploaded':False},'blocks':blocks}})
    assert [r['text'] for r in observed]==[left['text'],right['text']]
    assert [[a['text'] for a in r['answer_evidence']] for r in observed]==[['14×5=70','答：有70本。'],['96÷8=12']]
    assert observed[0]['confidence']==.51 and observed[0]['needs_manual_boundary_check']


def test_an_uncertain_numbered_prompt_blocks_the_previous_question_from_claiming_its_work():
    from home_study_agent.document_answer_regions import grouped_answer_regions
    from home_study_agent.mistake_capture import QUESTION_MARKER
    def row(text, y, source):
        return {'kind':'text','source':source,'text':text,'bbox':[.1,y,.8,y+.04],'confidence':.85}
    blocks=[row('1. 共多少吨？',.1,'printed'),row('2. 共多少钱？',.4,'uncertain'),row('24×5=120',.6,'handwritten')]
    groups=grouped_answer_regions(blocks,QUESTION_MARKER)
    assert [[b['text'] for b in region] for _,region in groups]==[['1. 共多少吨？']]


def test_inline_answer_lanes_need_unique_slots_on_the_same_page():
    from home_study_agent.document_answer_regions import grouped_answer_regions
    from home_study_agent.mistake_capture import QUESTION_MARKER
    def row(text, x, y, width, source):
        return dict(kind='text', source=source, text=text, bbox=[x,y,x+width,y+.045], confidence=.85)
    h1, h2 = row('1. 36 + 42 =',.10,.25,.29,'printed'), row('2. 68 - 25 =',.10,.51,.29,'printed')
    a1, a2 = row('79',.55,.253,.063,'handwritten'), row('46',.55,.511,.064,'handwritten')
    def readings(blocks):
        return [[item['text'] for item in region if item['source']=='handwritten']
                for _,region in grouped_answer_regions(blocks,QUESTION_MARKER)]
    assert readings([h2,a1,h1,a2]) == [['79'],['46']]
    assert readings([h1,a1]) == [[]] and readings([h2,a2]) == [[]]
    assert readings([h1,a1,h2,{**a2,'bbox':[.55,.61,.61,.65]}]) == [[],[]]
    ambiguous = row('3. 9 + 23 =',.5,.255,.16,'uncertain')
    assert readings([h1,a1,h2,a2,ambiguous]) == [[],[]]
    other_column = row('3. 2 + 8 =',.52,.69,.2,'printed')
    assert readings([h1,a1,h2,a2,other_column]) == [[],[],[]]
    assert readings([h1,a1,{**h2, 'text':'2. A new topic'},a2]) == [[],[]]


def test_a_second_ocr_pass_that_disagrees_about_the_arithmetic_never_binds_that_reading():
    img,blocks,lines=sample(['4. 每盒彩砖13块，五盒共有多少块？','13×5=65'])
    lines[1]['local_reread_conflict']=True
    rows=attach_written_responses(img,blocks,lines)
    assert len(rows)==1 and rows[0]['text']=='13×5=65' and rows[0]['reading_conflict']
    assert rows[0]['binding']=='page_only' and 'printed_question_text' not in blocks[0]


def test_equation_prefix_keeps_the_full_line_region_and_cannot_become_a_question_answer():
    expression = '72+83+89=244'
    raw_line = expression + '（分）排序第三'
    image, blocks, lines = sample(['4. 三场比赛的总分是多少？', raw_line])
    prefix = dict(text=expression, start=0, end=len(expression), region_scope='entire_ocr_line')
    lines[1].update(review_only=True, local_reread_conflict=True, observed_equation_prefix=prefix)
    rows = attach_written_responses(image, blocks, lines)
    assert len(rows) == 1
    row = rows[0]
    xmin, ymin = lines[1]['box'][0]
    xmax, ymax = lines[1]['box'][2]
    height, width = image.shape[:2]
    assert row['bbox'] == [round(xmin/width,6), round(ymin/height,6), round(xmax/width,6), round(ymax/height,6)]
    assert row['text'] == expression and row['region_scope'] == 'entire_ocr_line'
    assert row['binding'] == 'page_only' and row['review_required'] and row['reading_conflict']
    assert lines[1]['text'] == raw_line and 'printed_question_text' not in blocks[0]
    for change in [dict(text='72+83+89=245'), dict(start=1), dict(end=len(expression)-1), dict(region_scope='tight')]:
        lines[1]['observed_equation_prefix'] = {**prefix, **change}
        assert attach_written_responses(image, blocks, lines) == []
    lines[1].update(observed_equation_prefix=prefix, review_only=False)
    assert attach_written_responses(image, blocks, lines) == []
    lines[1].update(review_only=True, local_reread_conflict=False)
    assert attach_written_responses(image, blocks, lines) == []


def test_only_units_supported_by_the_raw_prefix_suffix_are_exposed():
    expr='324÷4=82'
    image,blocks,lines=sample(['这次得了多少分？',expr+'（分）93>91>85'])
    prefix=dict(text=expr,start=0,end=len(expr),unit='分',region_scope='entire_ocr_line')
    lines[1].update(review_only=True,local_reread_conflict=True,observed_equation_prefix=prefix)
    work,=attach_written_responses(image,blocks,lines)
    assert (work['text'],work['observed_unit'],work['binding'])==(expr,'分','page_only')
    prefix['unit']='米'
    assert 'observed_unit' not in attach_written_responses(image,blocks,lines)[0]


def test_damaged_grouping_and_a_pair_of_joined_answers_never_bind_to_a_childs_question():
    image,blocks,lines=sample(['5. 一共多少分？','80÷(2+2=20()','60+27=87(分)87+3=90(分)'])
    work=attach_written_responses(image,blocks,lines)
    assert len(work)==1 and work[0]['notation_uncertain'] and work[0]['binding']=='page_only'
    assert 'written_response_candidates' not in blocks[0]
    assert blocks[0]['text'].endswith('87+3=90(分)')


def test_rereading_the_ink_of_a_printed_worked_example_does_not_create_student_work():
    image,blocks,lines=sample(['参考答案：例题讲解','24÷3=8'])
    alternative=dict(lines[1],text='24+3=8',review_only=True,local_reread_conflict=True)
    assert attach_written_responses(image,blocks,[*lines,alternative])==[]


def test_shadowed_mixed_operator_remains_visible_literal_and_unassigned():
    img,blocks,lines=sample(['6. 今天还要写多少个字？','82+9＃3=77（个）','标签#5','12#45=9','20+7=8#9'],dim=True)
    work=attach_written_responses(img,blocks,lines)
    assert [(r['text'],r['binding'],r['notation_uncertain']) for r in work]==[('82+9＃3=77（个）','page_only',True)]
    assert 'written_response_candidates' not in blocks[0]


def test_a_solution_block_vetoes_a_second_overlapping_question_even_when_detected_last():
    image, blocks, lines = sample(['怎样算出每组的人数？', '96÷8=12'])
    blocks.append({**blocks[0], 'block_kind': 'fragment', 'text': '参考答案\n96÷8=12'})
    assert attach_written_responses(image, blocks, lines) == []
    assert 'written_response_candidates' not in blocks[0]
    assert 'printed_question_text' not in blocks[0]


def test_wide_question_box_does_not_steal_a_handwritten_line_from_an_adjacent_column():
    image, blocks, lines = sample(['4. 一共多少辆？', '12+3=15'], dim=True)
    image[:, 350:500] = image[:, 40:190].copy()
    lines[1]['box'] = [[x+310, y] for x, y in lines[1]['box']]
    work = attach_written_responses(image, blocks, lines)
    assert [(w['text'], w['binding']) for w in work] == [('12+3=15', 'page_only')]
    assert 'written_response_candidates' not in blocks[0]


def test_same_ink_reread_disagreement_vetoes_original_binding_without_hiding_either_reading():
    image, blocks, lines = sample(['4. 一共多少辆？', '12+3=15'], dim=True)
    lines.append(dict(lines[1], text='12÷3=15', review_only=True, local_reread_conflict=True))
    work = attach_written_responses(image, blocks, lines)
    assert {w['text'] for w in work} == {'12+3=15', '12÷3=15'}
    assert all(w.get('reading_conflict') and w['binding']=='page_only' for w in work)
    assert 'written_response_candidates' not in blocks[0]


def test_unreadable_internal_gap_never_silently_joins_two_digits_or_supplies_missing_operand():
    for answer in ['12+3=1 5', '12+=15', '96÷=12', '80－=60', '35×=70']:
        image, blocks, lines = sample(['4. 一共多少辆？', answer], dim=True)
        work = attach_written_responses(image, blocks, lines)
        assert [w['text'] for w in work] == [answer]
        assert work[0]['binding']=='page_only' and work[0].get('notation_uncertain')
        assert 'written_response_candidates' not in blocks[0]
