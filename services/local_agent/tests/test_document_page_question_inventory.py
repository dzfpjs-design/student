from copy import deepcopy
from hashlib import sha256

from home_study_agent.document_page_question_inventory import inventory_page_questions


def source(tag, entries):
    lines, blocks = [], []
    for i, (kind, text, review) in enumerate(entries):
        words = text.splitlines()
        y = 55 + i * 140
        for j, word in enumerate(words):
            t = y + j * 25
            lines.append(dict(text=word, confidence=.97,
                              box=[[40,t],[760,t],[760,t+20],[40,t+20]]))
        blocks.append(dict(block_kind=kind, text=text, confidence=.97, page_index=0,
                           bbox_xywh=[40,y,720,len(words)*25], needs_manual_boundary_check=review,
                           boundary_review_reasons=['missing_question_start'] if kind=='fragment'
                           else ['text_clipped_at_frame_edge'] if review else []))
    return dict(source_id=tag, frame_sha256=sha256(tag.encode()).hexdigest(),
                result=dict(lines=lines, question_blocks=blocks,quality={'transforms':{'prepared_size':[800,1200]}}))


A='仓库里有24箱苹果，每箱有12个，一共有多少个苹果？'
B='一辆客车每小时行驶60千米，3小时能行驶多少千米？'


def test_short_numbered_structured_source_dedup_and_readback():
    inputs = [('question','1. '+A,False),('question','2. '+B,False)]
    result=inventory_page_questions([source('a',inputs),source('b',inputs)], expected_question_numbers=[1,2])
    assert result['complete']
    assert [(q['number'],q['question_text'],q['source_ids']) for q in result['questions']]==[
        (1,'1. '+A,['a','b']), (2,'2. '+B,['a','b'])]
    assert not inventory_page_questions([source('a',inputs)])['complete']


def test_only_two_independent_frames_of_a_complete_fragment_work_without_number():
    paper=[('fragment','练习本\n'+A+'\n'+B,True)]
    s1, s2=source('one',paper),source('two',paper)
    result=inventory_page_questions([s1,s2],expected_count=2)
    assert result['complete'] and [q['question_text'] for q in result['questions']]==[A,B]
    assert all(q['number'] is None for q in result['questions'])
    assert result['questions'][0]['region'] != result['questions'][1]['region']
    assert not inventory_page_questions([s1,dict(s2,frame_sha256=s1['frame_sha256'])])['questions']


def test_no_reconstruction_from_separate_partial_frames_or_dependent_questions():
    first=source('a',[('fragment','学校买了24个球，每组6个，',True)])
    second=source('b',[('fragment','这些球一共可以分给几组？',True)])
    duplicate=deepcopy(second); duplicate.update(source_id='c',frame_sha256='a'*64)
    assert not inventory_page_questions([first,second,duplicate],expected_count=1)['questions']


def test_disputed_number_separate_sections_and_missing_number_report():
    blocks=[('section','一、基础',True),('question','1. '+A,False),('section','二、应用',True),('question','1. '+B,False)]
    assert len(inventory_page_questions([source('a',blocks)])['questions'])==2
    x=source('x',[('question','4. '+A,False)])
    y=source('y',[('question','4. '+A.replace('24','28'),False)])
    result=inventory_page_questions([x,y],expected_question_numbers=[4,5])
    assert not result['questions'] and not result['complete']
    assert {p['reason'] for p in result['pending']} >= {'conflicting_readings','expected_question_unresolved'}


def test_numbered_parts_belong_to_parent_and_clipped_or_orphan_do_not_publish():
    figure=[('question','3. 学校买来24个足球和16个排球。', False),
            ('question','（1）一共有多少个球？', False),('question','（2）足球比排球多多少个？',False)]
    qs=inventory_page_questions([source('a',figure)],expected_count=1)['questions']
    assert len(qs)==1 and qs[0]['number']==3 and '（2）' in qs[0]['question_text']
    for bad in [figure[1:], [figure[0],figure[2]], [('question','4. '+A,True)]]:
        assert not inventory_page_questions([source('a',bad)])['questions']


def test_orphan_subquestions_keep_only_visible_prompt_and_require_a_real_parent_in_one_view():
    intro = '3. 学校买来24个足球和16个排球。'
    part = '（1）一共有多少个球？'
    clipped = source('a',[('question',part+'答：40个。\n24+16=40',False)])
    out = inventory_page_questions([clipped], expected_count=1)
    partial, = out['partial_questions']
    assert not out['questions'] and not out['complete']
    assert partial['observed_text'] == part and partial['region'] is None
    assert partial['missing']==['orphan_subquestion'] and partial['number'] is None
    orphan = source('cropped',[('fragment','作业本',True),('question',part,False)])
    standalone = source('other',[('question',intro,False)])
    assert not inventory_page_questions([standalone,orphan],parent_confirmed_physical_page=True)['questions']
    whole = source('full',[('question',intro,False),('question',part,False)])
    assert not inventory_page_questions([orphan,whole],expected_count=1)['complete']
    restored = inventory_page_questions([orphan,whole],expected_count=1,parent_confirmed_physical_page=True)
    assert restored['complete'] and not restored['partial_questions']
    assert restored['questions'][0]['source_ids']==['full']


def test_unnumbered_question_blocks_require_two_independent_views_just_like_fragments():
    one = source('a',[('question',A,False)])
    two = source('b',[('question',A,False)])
    item, = inventory_page_questions([one])['partial_questions']
    assert item['observed_text']==A and item['missing']==['independent_frame_needed']
    assert not inventory_page_questions([one,dict(two,frame_sha256=one['frame_sha256'])])['questions']
    assert inventory_page_questions([one,two],expected_count=1)['complete']
    for frame in one,two:
        frame['result']['question_blocks'][0]['needs_manual_boundary_check']=True
    assert not inventory_page_questions([one,two])['questions']


def test_course_ref_must_bind_to_its_actual_printed_prompt_and_owned_item():
    ref='XZ-13AF43C0'
    rows=[('fragment','第 5 题 基础题 '+ref+'\n'+A,True)]
    course={ref:{'position':5,'question':A}}
    v=inventory_page_questions([source('a',rows)],course_items=course)
    assert [(q['number'],q['question_text'],q['worksheet_ref']) for q in v['questions']]==[(5,A,ref)]
    assert not inventory_page_questions([source('a',rows)],course_items={})['questions']
    assert not inventory_page_questions([source('a',rows)],course_items={ref:{'position':5,'question':B}})['questions']


def test_bare_written_arithmetic_not_an_independent_problem_and_changed_operand_is_pending():
    one=source('a',[('fragment','12×4＝48\n答：48元。',True)])
    two=source('b',[('fragment','12×4＝48\n答：48元。',True)])
    assert not inventory_page_questions([one,two])['questions']
    original=[('fragment',A,True)]
    changed=[('fragment',A.replace('24','25'),True)]
    result=inventory_page_questions([source('a',original),source('b',original),source('c',changed)],expected_count=1)
    assert not result['questions'] and not result['complete']
    assert any(p['reason']=='conflicting_readings' for p in result['pending'])
    assert A not in str(result['pending'])


def test_numbered_intro_alone_and_parent_count_do_not_establish_completeness():
    only_stem=source('a',[('question','3. 学校买来24个足球和16个排球。',False)])
    assert not inventory_page_questions([only_stem],expected_count=1)['questions']
    partial_extra=source('b',[('question','3. '+B,False),('fragment','这些人一共需要多少杯？',True)])
    result=inventory_page_questions([partial_extra],expected_question_numbers=[3])
    assert len(result['questions'])==1 and not result['complete']


def test_cropped_text_is_not_counted_as_a_question_or_absorbed_by_a_neighbour():
    clipped=source('a',[('question','6. 学校还有24个足球，',True),
                        ('question','7. '+B,False)])
    result=inventory_page_questions([clipped],expected_count=2)
    assert [q['number'] for q in result['questions']]==[7]
    assert not result['complete']
    frame=[('fragment','请认真完成作业。\n上周我们学习了乘法。\n'+A,True)]
    result=inventory_page_questions([source('a',frame),source('b',frame)])
    assert [q['question_text'] for q in result['questions']]==[A]


def test_verified_course_header_and_body_may_be_in_separate_blocks():
    ref='XZ-1234ABCD'
    rows=[('fragment','第 3 题 变式题 '+ref,True),('fragment',A,True)]
    valid={ref:{'position':3,'question':A}}
    assert inventory_page_questions([source('a',rows)],course_items=valid)['recognized_count']==1
    wrong={ref:{'position':8,'question':A}}
    assert inventory_page_questions([source('a',rows)],course_items=wrong)['recognized_count']==0


def test_uncertain_possible_extra_item_is_not_hidden_by_recognized_fragment_in_same_block():
    paper=[('fragment',A+'\n这些人一共需要多少杯？',True)]
    inv=inventory_page_questions([source('1',paper),source('2',paper)],expected_count=1)
    assert [q['question_text'] for q in inv['questions']]==[A]
    assert not inv['complete']


def test_same_item_loses_its_number_in_later_frames_without_becoming_two_questions():
    all_frames=[source('n',[('question','8. '+A,False)]),
                source('a',[('fragment',A,True)]),source('b',[('fragment',A,True)])]
    result=inventory_page_questions(all_frames,expected_count=1)
    assert [(q['number'],q['question_text'],set(q['source_ids'])) for q in result['questions']]==[(8,'8. '+A,{'n','a','b'})]
    assert result['complete']


def test_partial_view_cannot_silently_contradict_a_stable_numbered_reading():
    stable=source('n',[('question','8. '+A,False)])
    clipped=source('p',[('question','8. 仓库里有28箱苹果，每箱有',True)])
    mixed=inventory_page_questions([stable,clipped],expected_count=1)
    assert not mixed['questions'] and any(p['reason']=='conflicting_readings' for p in mixed['pending'])
    corroborating=source('p',[('question','8. 仓库里有24箱苹果，每箱有',True)])
    matched=inventory_page_questions([stable,corroborating],expected_count=1)
    assert matched['recognized_count']==1 and matched['complete']


def test_contradictory_unnumbered_reading_can_dispute_a_numbered_question():
    numbered=source('a',[('question','4. '+B,False)])
    questionable=source('b',[('fragment',B.replace('60','80'),True)])
    result=inventory_page_questions([numbered,questionable],expected_count=1)
    assert not result['questions'] and not result['complete']


def test_non_math_comment_and_obvious_missing_givens_are_not_added():
    statements=['每天读2本故事书又画3张画，今天开心吗？','仓库有……箱苹果，每箱12个，又送来5个，一共有多少个？']
    for text in statements:
        blocks=[('fragment',text,True)]
        assert not inventory_page_questions([source('1',blocks),source('2',blocks)])['questions']


def test_explicit_independent_arithmetic_prompt_is_saved_verbatim_after_repeat():
    block=[('fragment','计算：670÷67＝',True)]
    q=inventory_page_questions([source('1',block),source('2',block)])['questions']
    assert [x['question_text'] for x in q]==['计算：670÷67＝']


def test_subquestion_cannot_jump_to_a_root_in_another_page_column():
    cols=source('one',[('question','2. 学校买来24个足球和16个排球。',False),
                       ('question','（1）这些球一共有几个？',False)])
    cols['result']['question_blocks'][1]['page_index']=1
    assert not inventory_page_questions([cols])['questions']


def test_missing_choice_options_are_pending_but_complete_set_can_end_without_punctuation():
    stem='2. 下列四个选项中，哪一个表示长度？'
    missing=source('a',[('question',stem+'\nA. 3米\nC. 5升',False)])
    full=source('b',[('question',stem+'\nA. 3米\nB. 2千克\nC. 5升\nD. 4秒',False)])
    assert not inventory_page_questions([missing])['questions']
    assert inventory_page_questions([full])['recognized_count']==1


def test_simple_numbered_unsolved_arithmetic_and_lost_question_mark():
    known=source('n',[('question','9. 670÷67＝',False)])
    assert inventory_page_questions([known])['recognized_count']==1
    text='一辆客车每小时行驶60千米，3小时能行驶多少千米'
    blocks=[('fragment',text,True)]
    assert [r['question_text'] for r in inventory_page_questions([source('a',blocks),source('b',blocks)])['questions']]==[text]


def test_completed_problem_is_not_padded_with_a_different_quantitative_sentence():
    text='昨天广场上有45只鸽子。\n'+A
    blocks=[('fragment',text,True)]
    result=inventory_page_questions([source('a',blocks),source('b',blocks)])
    assert all('鸽子' not in q['question_text'] for q in result['questions'])


def test_both_quantitative_sentences_are_preserved_when_the_last_one_depends_on_the_first():
    text='仓库一共运来了24箱苹果。\n每箱装12个，一共有多少个苹果？'
    blocks=[('fragment',text,True)]
    result=inventory_page_questions([source('a',blocks),source('b',blocks)])
    assert [q['question_text'] for q in result['questions']]==[text]


def test_separate_sighted_residuals_with_source_and_precise_missing_information():
    rows = [('fragment', '根据上表，还要走多少米？\n剩下的这些书，每箱装几本？\n橙子每袋6个，学校买了8袋，', True)]
    item = source('one', rows)
    result = inventory_page_questions([item], expected_count=5)
    assert result['recognized_count'] == 0
    partials = result['partial_questions']
    assert len(partials) == 3
    assert len({p['partial_id'] for p in partials}) == 3
    assert all(p['source_ids'] == ['one'] for p in partials)
    assert partials[0]['observed_text'] == '根据上表，还要走多少米？'
    assert 'missing_givens' in partials[0]['missing']
    assert 'question_end_not_seen' in partials[-1]['missing']
    assert len({str(p['region']) for p in partials}) == 3


def test_question_and_next_opening_share_an_ocr_line_without_claiming_a_false_crop():
    # Printed characters are separable at an explicit question mark; the OCR
    # engine supplied one enclosing row box, not individual glyph boxes.
    pages = [('fragment', A + B, True)]
    result = inventory_page_questions([source('a',pages),source('b',pages)],expected_count=2)
    assert [q['question_text'] for q in result['questions']] == [A, B]
    assert all(q['region'] is None for q in result['questions'])
    assert not result['partial_questions']


def test_same_long_question_wrapped_across_eight_rows_is_verified_only_on_second_image():
    text = '学校的阅读小组打算整理图书角的藏书，先将上午收到的24箱故事书统一登记，每箱有12本，所有故事书都放在同一个书架上，一共有多少本故事书？'
    chunks = [text[i:i+8] for i in range(0, len(text), 8)]
    first = source('one', [('fragment', '\n'.join(chunks), True)])
    second = source('two', [('fragment', '\n'.join(chunks), True)])
    partials = inventory_page_questions([first])['partial_questions']
    assert len(partials) == 1 and 'independent_frame_needed' in partials[0]['missing']
    assert inventory_page_questions([first,second])['recognized_count'] == 1
    # A page layout error that swaps two physical rows must not pass on replay.
    second['result']['lines'][2]['box'], second['result']['lines'][3]['box'] = second['result']['lines'][3]['box'],second['result']['lines'][2]['box']
    result = inventory_page_questions([first,second])
    assert not result['questions']
    assert any('layout_unresolved' in p['missing'] for p in result['partial_questions'])


def test_diagnostic_has_only_counts_and_separates_missing_layout_from_missing_premises():
    from home_study_agent.document_page_question_inventory import diagnose_page_question_inventory
    item=source('id',[('fragment','这些书一共有多少本？\n'+A,True)])
    item['result']['lines'][1].pop('box')
    counts=diagnose_page_question_inventory([item])
    assert counts['partial_missing_givens'] >= 1 and counts['partial_layout_unresolved'] >= 1
    assert counts['accepted_questions'] == 0 and counts['readable_partial_entries'] == 2
    assert all(type(x) is int for x in counts.values())


def add_work(src, binding='question'):
    block=src['result']['question_blocks'][0]
    first, second=src['result']['lines'][:2]
    box=second['box']
    candidate=dict(text=second['text'],confidence=.97,review_required=True,basis='response_layout',binding=binding,
                   bbox=[box[0][0]/800,box[0][1]/1200,box[2][0]/800,box[2][1]/1200])
    src['result']['written_response_candidates']=[candidate]
    if binding=='question':
        block.update(printed_question_text=first['text'],written_response_candidates=[candidate.copy()])
    return src


def test_verified_written_work_stays_out_of_prompt_and_is_reported_once():
    s=add_work(source('fr',[('question','4. '+A+'\n24×12=288',False)]))
    result=inventory_page_questions([s])
    assert [q['question_text'] for q in result['questions']]==['4. '+A]
    work=result['written_response_candidates']
    assert len(work)==1 and work[0]['text']=='24×12=288' and work[0]['number']==4
    assert work[0]['binding']=='question' and work[0]['source_ids']==['fr']
    assert work[0]['basis']=='response_layout' and work[0]['review_required'] is True


def test_changed_answer_at_one_question_is_held_without_poisoning_the_printed_prompt():
    def seen(frame, question, answer):
        return add_work(source(frame,[('question',question+'\n'+answer,False)]))
    first = seen('fr1','4. '+A,'24×12=288')
    second = seen('fr2','4. '+A,'24×12=283')
    third = seen('fr3','4. '+A,'24×12=288')
    out = inventory_page_questions([first,second,third], parent_confirmed_physical_page=True)
    assert [q['question_text'] for q in out['questions']] == ['4. '+A]
    candidates = out['written_response_candidates']
    assert {w['text'] for w in candidates} == {'24×12=288','24×12=283'}
    assert len(candidates) == 2
    assert all(w['binding']=='page_only' and w['number'] is None and w['region_question']['number']==4
               and w['reading_review_reason']=='changed_between_frames' for w in candidates)
    # A second exercise can occupy similar camera coordinates after a sheet moves.
    other = seen('fr4','5. '+B,'60×3=180')
    distinct = inventory_page_questions([first,other])['written_response_candidates']
    assert sorted(w['number'] for w in distinct) == [4,5]
    assert all(not w['reading_conflict'] for w in distinct)


def test_only_page_bound_work_never_acquires_question_of_same_fragment():
    s=add_work(source('fr',[('fragment',A+'\n24×12=288\n'+B,True)]),'page_only')
    result=inventory_page_questions([s])
    work=result['written_response_candidates']
    assert len(work)==1 and work[0]['number'] is None and work[0]['binding']=='page_only'
    assert {p['observed_text'] for p in result['partial_questions']}=={A,B}


def test_wrong_position_and_replacement_prefix_do_not_attach_work():
    s=add_work(source('fr',[('question','4. '+A+'\n24×12=288',False)]))
    s['result']['question_blocks'][0]['printed_question_text']='4. '+B
    s['result']['written_response_candidates'][0]['bbox']=[.2,.75,.4,.8]
    assert not inventory_page_questions([s])['written_response_candidates']
    assert all(q['question_text']!='4. '+B for q in inventory_page_questions([s])['questions'])


def test_identical_residuals_and_answers_share_receipts_only_at_same_region():
    entries=[('fragment','这些书平均每人能分多少本？\n24×12=288',True)]
    a,b=add_work(source('one',entries),'page_only'),add_work(source('two',entries),'page_only')
    out=inventory_page_questions([a,b])
    assert len(out['partial_questions'])==1 and set(out['partial_questions'][0]['source_ids'])=={'one','two'}
    assert len(out['written_response_candidates'])==1 and set(out['written_response_candidates'][0]['source_ids'])=={'one','two'}
    assert out['written_response_candidates'][0]['number'] is None


def test_weakly_numbered_ocr_block_does_not_absorb_every_other_exercise():
    block=[('fragment','第 4 题 '+A+'\n'+B,True)]
    single=inventory_page_questions([source('one',block)])
    assert not single['questions']
    assert [(r['number'],r['observed_text']) for r in single['partial_questions']]==[(4,'第 4 题 '+A),(None,B)]
    verified=inventory_page_questions([source('one',block),source('two',block)])
    assert [(q['number'],q['question_text']) for q in verified['questions']]==[(4,'第 4 题 '+A),(None,B)]


def spaced_page(interposed=False, large=True):
    texts=['花园的池塘边摆了18盆花，', '园丁正拿着卷尺丈量四周，',
           '三年级每组准备12张卡片，', '这些卡片一共需要多少钱？']
    page=source('gap',[('fragment','\n'.join(texts),True)])
    for index,row in enumerate(page['result']['lines']):
        if large and index>=2:
            row['box']=[[x,y+105] for x,y in row['box']]
    if interposed:
        page['result']['lines'].append(dict(text='已定位的另一行',confidence=.95,
                                       box=[[60,145],[696,145],[696,167],[60,167]]))
    page['result']['question_blocks'][0]['bbox_xywh']=[40,55,720,220]
    return page


def test_geometric_gap_subdivides_local_evidence_without_inventing_an_extra_exercise():
    source_page=spaced_page()
    result=inventory_page_questions([source_page],expected_count=5)
    assert result['recognized_count']==0 and not result['complete']
    pieces=result['partial_questions']
    assert len(pieces)==2 and all('layout_gap_unconfirmed' in p['missing'] for p in pieces)
    assert len({p['layout_group_id'] for p in pieces})==1
    assert [p['layout_part'] for p in pieces]==[1,2]
    assert all(p['number'] is None for p in pieces)
    assert all('池塘' not in p['observed_text'] or '卡片' not in p['observed_text'] for p in pieces)


def test_ordinary_spacing_and_gutter_containing_source_rows_are_not_blank_boundaries():
    for paper in [spaced_page(large=False),spaced_page(interposed=True)]:
        results=inventory_page_questions([paper],expected_count=5)
        assert not any(p.get('layout_group_id') for p in results['partial_questions'])
        assert not results['complete']


def test_layout_diagnostic_reports_only_numeric_counts_and_distances():
    from home_study_agent.document_page_question_inventory import diagnose_page_question_layout
    diagnostics=diagnose_page_question_layout([spaced_page()])
    assert len(diagnostics)==1 and diagnostics[0]['applied_breaks']==1
    assert all(type(v) is int for row in diagnostics for v in row.values())


def test_local_digit_reread_conflicts_remain_page_only_and_do_not_certify_the_prompt():
    s=add_work(source('fr',[('question','4. '+A+'\n24×12=288',False)]))
    s['result']['lines'][1]['local_reread_conflict']=True
    for candidate in [s['result']['written_response_candidates'][0],s['result']['question_blocks'][0]['written_response_candidates'][0]]:
        candidate['reading_conflict']=True
    row=inventory_page_questions([s])['written_response_candidates'][0]
    assert row['binding']=='page_only' and row['number'] is None and row['reading_conflict']
    t=source('other',[('question','4. '+A,False)])
    t['result']['lines'][0]['local_reread_conflict']=True
    assert not inventory_page_questions([t])['questions']


def test_orphan_arithmetic_reread_is_review_only_and_never_becomes_a_question():
    src=source('p',[('fragment','这些书共有多少本？',True)])
    extra={'text':'48÷6=8','confidence':.98,'box':[[80,225],[440,225],[440,246],[80,246]],
           'local_reread_conflict':True,'review_only':True}
    src['result']['local_arithmetic_reread']={'lines':[extra]}
    src['result']['written_response_candidates']=[{'text':extra['text'],'confidence':.98,'bbox':[.1,.1875,.55,.205],
                           'basis':'response_layout','binding':'page_only','review_required':True,'reading_conflict':True}]
    output=inventory_page_questions([src])
    assert not output['questions']
    assert len(output['written_response_candidates'])==1
    work=output['written_response_candidates'][0]
    assert work['binding']=='page_only' and work['reading_conflict'] and work['number'] is None
    assert all('48÷6=8' not in p['observed_text'] for p in output['partial_questions'])
    extra['review_only']=False
    assert not inventory_page_questions([src])['written_response_candidates']


def _conflicting_strokes(offset=1):
    s = source('stroke', [])
    r = s['result']
    r['written_response_candidates'] = []
    r['local_arithmetic_reread'] = dict(lines=[])
    for text, top, local in [('36÷6=60）', 225, False), ('36÷6=6（个）', 225+offset, True)]:
        line = dict(text=text, confidence=.95, local_reread_conflict=True,
                    box=[[80,top],[440,top],[440,top+24],[80,top+24]])
        if local:
            line['review_only'] = True
            r['local_arithmetic_reread']['lines'].append(line)
        else:
            r['lines'].append(line)
        r['written_response_candidates'].append(dict(text=text,confidence=.95,basis='response_layout',
            bbox=[.1,top/1200,.55,(top+24)/1200],binding='page_only',review_required=True,reading_conflict=True))
    return s


def test_two_readings_of_the_same_stroke_are_one_review_not_two_solutions():
    s = _conflicting_strokes()
    s['result']['written_response_candidates'].reverse()
    result = inventory_page_questions([s],parent_confirmed_physical_page=True)
    assert not result['questions']
    work, = result['written_response_candidates']
    assert work['reading_conflict'] and work['review_required'] and work['binding']=='page_only'
    assert work['number'] is None and work['text']=='36÷6=60）'
    assert work['same_frame_reread']['text']=='36÷6=6（个）'
    assert work['same_frame_reread']['region']['y']==226
    assert len(s['result']['written_response_candidates'])==2
    assert len(inventory_page_questions([_conflicting_strokes(15)])['written_response_candidates'])==2


def test_never_merge_a_reread_with_multiple_possible_originals():
    s = _conflicting_strokes()
    r = s['result']
    r['lines'].append(dict(r['lines'][0],text='36÷6=66'))
    r['written_response_candidates'].append(dict(r['written_response_candidates'][0],text='36÷6=66'))
    rows = inventory_page_questions([s])['written_response_candidates']
    assert len(rows)==3 and all('same_frame_reread' not in row for row in rows)


def test_identical_ocr_words_are_located_only_by_unique_neighbours_in_the_same_column():
    from home_study_agent.document_page_question_inventory import _fragment_rows
    from collections import defaultdict
    paper=source('p',[('fragment','车队从学校出发，\n继续行驶\n六分钟后来到山脚。\n同学们上车后，\n继续行驶\n一共走了多少千米？',True)])
    block=paper['result']['question_blocks'][0]
    lookup=defaultdict(list)
    for row in paper['result']['lines']:
        lookup[row['text']].append(row)
    located=_fragment_rows(block['text'],lookup,block)
    assert all(box is not None for _,_,box,_ in located)
    assert located[1][2][1]<located[4][2][1]
    # A competing same-text OCR box that also fits between the references
    # leaves that occurrence unresolved, rather than choosing a nearest row.
    extra=deepcopy(lookup['继续行驶'][0]);extra['box']=[[x+3,y+2] for x,y in extra['box']]
    lookup['继续行驶'].append(extra)
    located=_fragment_rows(block['text'],lookup,block)
    assert located[1][2] is None


def test_publisher_example_headings_without_punctuation_are_true_structural_boundaries():
    from home_study_agent.document_page_question_inventory import printed_example_heading
    for text,n in [('例2在运动场上，',2),('【例题 3】一条小河',3),('例四有三种商品',4)]:
        count,end=printed_example_heading(text)
        assert count==n and text[end:].startswith(('在','一','有'))
    assert not printed_example_heading('我们举例2个苹果')
    assert not printed_example_heading('例如2人')
    assert not printed_example_heading('例2个符合条件的项目')


def test_decimal_example_number_touches_a_quantified_start_without_consuming_it():
    from home_study_agent.document_page_question_inventory import printed_example_heading
    for title,body,number in [('例７','一盒粉笔',7),('例题12','十二支彩笔',12)]:
        assert printed_example_heading(title+body)==(number,len(title))
    for ambiguous in ('例1001一盒粉笔','例3十二、练习','例三2个盒子','请举例7一件物品'):
        assert printed_example_heading(ambiguous) is None
    prompt='例7一盒粉笔有24支，分给每组4支。\n能分给多少组？'
    data=inventory_page_questions([source('full',[('fragment',prompt,True)])])
    assert [(q['number'],q['question_text']) for q in data['questions']]==[(7,prompt)]
    partial=source('tail',[('fragment','能分给多少组？',True)])
    assert not inventory_page_questions([partial],expected_question_numbers=[7])['questions']


def test_single_receipt_geometric_resegmentation_of_two_publisher_examples_with_soft_wraps():
    # Invented examples share only the structure, never content from a household.
    q3='例3小林与4名同学比赛，四位同学的成绩是71分、76\n分、83分、89分。小林比五人的平均成绩高6分，他排第几名？'
    q4='例题4有3个数，第一和第二个数的平均数是54，第一和第三个数的平均数是42，第二和第三个数的平均数是48。\n这3个数各是多少？'
    src=source('camera',[('fragment',q3+'\n'+q4,True)])
    # Lines may also arrive in detector order instead of physical order. Even
    # the block text below is not trusted as a layout transaction.
    block=src['result']['question_blocks'][0]
    block['text']='\n'.join([q3.splitlines()[1],q3.splitlines()[0],*q4.splitlines()])
    src['result']['lines'].reverse()
    inv=inventory_page_questions([src])
    assert [(q['number'],q['question_text']) for q in inv['questions']]==[(3,q3),(4,q4)]


def test_moved_column_tiny_detached_numbers_and_missing_example_data_stay_open():
    first='例2在跑步测试中，小林的几次成绩是\n80\n最后一次是多少分？'
    second='例3有三条绳子，其中两条长14米、17米。\n这两条绳子一共长多少米？'
    src=source('c',[('fragment',first+'\n'+second,True)])
    src['result']['lines'][1]['box']=[[770,80],[790,80],[790,99],[770,99]]
    inv=inventory_page_questions([src])
    assert [q['number'] for q in inv['questions']]==[3]
    assert any(p['number']==2 for p in inv['partial_questions'])


def test_new_local_ocr_numbered_example_goes_through_same_inventory_as_historical_fragment():
    body='例题6有三个数，首尾的平均数是42，首项比末项多14。\n这两个数各是多少？'
    for kind in ['question','fragment']:
        src=source('cam',[(kind,body,kind=='fragment')])
        assert [(q['number'],q['question_text']) for q in inventory_page_questions([src])['questions']]==[(6,body)]


def test_separate_printed_example_badge_and_body_use_measured_same_baseline_placement():
    text='例1\n校车第一次行驶35千米，第二次行驶27千米。\n两次共行驶多少千米？'
    src=source('p',[('fragment',text,True)])
    label,body,ask=src['result']['lines']
    label['box']=[[20,64],[64,64],[64,83],[20,83]]
    body['box']=[[75,60],[680,60],[680,80],[75,80]]
    ask['box']=[[75,88],[600,88],[600,108],[75,108]]
    block=src['result']['question_blocks'][0]
    block['bbox_xywh']=[20,60,660,48]
    block['text']='\n'.join([body['text'],label['text'],ask['text']])
    assert [q['number'] for q in inventory_page_questions([src])['questions']]==[1]
    # A label on the far side of the gutter cannot take ownership of that reading.
    label['box']=[[725,64],[775,64],[775,83],[725,83]]
    assert not inventory_page_questions([src])['questions']


def test_sloped_publisher_question_includes_every_printed_span_before_closing_question():
    # Synthetic content; measured shapes reproduce the two segments on a
    # single slanted baseline without importing private source words.
    title='例1山上的小船数是岸边小船数的2倍，'
    continuation='山上小船的平均长度是23米，两处小船的平'
    question='均长度是35米。请问岸边小船的平均长度是多少米？'
    work='设山上的船有x条'
    rows=[continuation,title,question,work]
    src=source('geometry',[('fragment','\n'.join(rows),True)])
    shapes=[[[2160,1587],[2858,1525],[2864,1587],[2166,1649]],
            [[1394,1655],[2176,1585],[2183,1647],[1401,1718]],
            [[1394,1722],[2455,1633],[2462,1707],[1401,1796]],
            [[2153,1720],[2824,1658],[2833,1759],[2162,1821]]]
    src['result']['quality']['transforms']['prepared_size']=[4160,3120]
    for row,box in zip(src['result']['lines'],shapes):
        row['box']=box
    src['result']['question_blocks'][0]['bbox_xywh']=[1350,1500,1600,400]
    result=inventory_page_questions([src])
    assert [q['question_text'] for q in result['questions']]==['\n'.join([title,continuation,question])]
    # If an ambiguity prevents placing the physical continuation, the cut-down
    # wording must never be silently accepted.
    duplicate={**src['result']['lines'][0],'text':'还有一次测量的数据尚未读清'}
    src['result']['lines'].append(duplicate)
    result=inventory_page_questions([src])
    assert not result['questions']


def test_disputed_equation_prefix_uses_literal_offsets_and_only_shows_whole_line_region():
    s=source('r',[('fragment','现在一共需要多少本？',True)])
    raw='48÷6=8  小青排第3名'
    equation='48÷6=8'
    extra=dict(text=raw,box=[[80,225],[440,225],[440,246],[80,246]],confidence=.98,
               review_only=True,local_reread_conflict=True,observed_equation_prefix={
                   'start':0,'end':len(equation),'text':equation,'region_scope':'entire_ocr_line'})
    s['result']['local_arithmetic_reread']={'lines':[extra]}
    s['result']['written_response_candidates']=[dict(text=equation,confidence=.98,bbox=[.1,.1875,.55,.205],
                   basis='response_layout',binding='page_only',reading_conflict=True,review_required=True)]
    out=inventory_page_questions([s])['written_response_candidates']
    assert [(w['text'],w['region_scope'],w['binding'],w['number']) for w in out]==[(equation,'entire_ocr_line','page_only',None)]
    extra['observed_equation_prefix']['end']-=1
    assert not inventory_page_questions([s])['written_response_candidates']


def test_overlapping_long_boxes_on_a_sloped_baseline_keep_middle_fact_in_the_fourth_view():
    heading='例1山上的小船数是岸边小船数的2倍，'
    middle='山上小船平均长度23米，'
    end='两处小船的平'
    question='均长度是35米。岸边小船的平均长度是多少米？'
    notes='设山上的船有x条'
    title='阶段练习回顾'
    original=[end,title,middle,heading,notes,question]
    src=source('four',[('fragment','\n'.join(original),True)])
    raw=[[(3024,1763),(3244,1736),(3252,1801),(3032,1828)],
         [(2065,1790),(2755,1695),(2768,1780),(2078,1875)],
         [(2522,1823),(3009,1767),(3015,1830),(2529,1886)],
         [(1763,1915),(2556,1819),(2564,1884),(1772,1979)],
         [(2522,1958),(3210,1873),(3223,1977),(2535,2062)],
         [(1755,1981),(2833,1857),(2841,1940),(1763,2064)]]
    src['result']['quality']['transforms']['prepared_size']=[4160,3120]
    src['result']['question_blocks'][0]['bbox_xywh']=[1650,1650,1750,450]
    for row,quad in zip(src['result']['lines'],raw):
        row['box']=quad
    inv=inventory_page_questions([src])
    assert [q['question_text'] for q in inv['questions']]==['\n'.join([heading,middle,end,question])]
    # Overlapping and ambiguous second OCR spellings at that very location
    # cannot be dropped while the other rows masquerade as a complete problem.
    extra={**src['result']['lines'][2], 'text':'另一次记录为29米，'}
    src['result']['lines'].append(extra)
    assert not inventory_page_questions([src])['questions']
    from home_study_agent.document_page_question_inventory import diagnose_example_layout_rejections
    [trace]=diagnose_example_layout_rejections(src, 1)
    assert any(('external_overlap',6) in row['reasons'] for row in trace['rows'] if row['lines']==[2])
    assert heading not in str(trace)


def test_multiple_measured_segments_on_each_of_two_baselines_preserve_all_scores():
    head='例2在一次训练中，前4轮测试的平均分是76分，'
    middle='前5轮测'
    second='试的平均分比前4轮提高了3分，'
    ask='第5轮测试的得分是多少分？'
    texts=[middle,head,ask,second,'例3课外活动']
    src=source('s',[('fragment','\n'.join(texts),True)])
    qs=[[[2703,2070],[2883,2064],[2885,2122],[2705,2128]],
        [[1440,2130],[2709,2068],[2713,2135],[1445,2197]],
        [[2061,2162],[2569,2143],[2571,2211],[2063,2230]],
        [[1447,2201],[2034,2164],[2038,2226],[1451,2263]],
        [[1425,2500],[1770,2482],[1773,2542],[1428,2557]]]
    for row,box in zip(src['result']['lines'],qs):
        row['box']=box
    src['result']['quality']['transforms']['prepared_size']=[4160,3120]
    src['result']['question_blocks'][0]['bbox_xywh']=[1400,2000,1500,600]
    result=inventory_page_questions([src])
    assert [q['question_text'] for q in result['questions']]==['\n'.join([head,middle,second,ask])]


def lane_page(tag, texts, rectangles, *, historic=True, extra=()):
    page=source(tag,[('fragment','\n'.join(texts),True)])
    page['result']['quality']['transforms']['prepared_size']=[1500,1250]
    block=page['result']['question_blocks'][0]
    block['bbox_xywh']=[30,20,1400,1160]
    if historic:
        block['boundary_review_reasons'].append('page_layout_unresolved')
    for row,(x,y,w,h) in zip(page['result']['lines'],rectangles):
        row['box']=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]
    for text,(x,y,w,h) in extra:
        page['result']['lines'].append(dict(text=text,confidence=.98,
                                            box=[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]))
    return page


LANE_WORDS=['例6运动会采购了26盒粉笔，','每盒的价格比上次便宜，',
            '原价每盒18元，现在每盒少收3元。','这些粉笔一共花了多少元？']
LANE_GEOMETRY=[(100,300,330,30),(435,300,200,30),
               (100,340,375,30),(488,340,175,30)]


def test_local_measured_paragraph_in_multicolumn_receipt_preserves_all_original_words():
    paper=lane_page('positive',LANE_WORDS,LANE_GEOMETRY,
                    extra=[('邻栏也有数学作业。',(960,326,222,30))])
    out=inventory_page_questions([paper])
    assert [(q['number'],q['question_text']) for q in out['questions']]==[(6,'\n'.join(LANE_WORDS))]


def test_measured_lane_rejects_omitted_line_even_when_it_is_absent_from_ocr_results():
    # A missing physical baseline can otherwise make two surviving lines seem coherent.
    geom=[*LANE_GEOMETRY[:2],(100,371,375,30),(488,371,175,30)]
    paper=lane_page('missing',LANE_WORDS,geom)
    assert not inventory_page_questions([paper])['questions']


def test_measured_lane_does_not_discard_interposed_disputed_or_unlocated_text():
    for title,rect in [('另一项仍未计入的费用。',(250,318,220,30)),
                       ('旁页有另一项测量。',(160,337,350,34))]:
        paper=lane_page('competing',LANE_WORDS,LANE_GEOMETRY,extra=[(title,rect)])
        assert not inventory_page_questions([paper])['questions']
    paper=lane_page('unlocated',LANE_WORDS,LANE_GEOMETRY)
    paper['result']['lines'].append(dict(text='另一项条件未能定位。',confidence=.99,box=[]))
    assert not inventory_page_questions([paper])['questions']


def test_two_narrow_parallel_columns_cannot_be_joined_as_a_single_plausible_word_problem():
    # Both rows have a small aligned gutter. Read in simple OCR order the
    # left and right column accidentally form a plausible question.
    geom=[(100,300,330,30),(449,300,200,30),(100,340,330,30),(449,340,200,30)]
    paper=lane_page('narrow',LANE_WORDS,geom)
    assert not inventory_page_questions([paper])['questions']


def test_unnumbered_isolated_paragraph_keeps_givens_and_separates_distant_unrelated_column():
    lines=['上一次活动的记录','附表',
           '学校为24个小组准备故事书，每组12本。','如果再买16本，','一共有多少本？']
    rects=[(130,130,460,30),(1240,450,160,30),(105,760,540,30),(100,801,380,30),(100,842,290,30)]
    a=lane_page('one',lines,rects)
    b=lane_page('two',lines,rects)
    one=inventory_page_questions([a])
    assert not one['questions']
    observed='\n'.join(lines[2:])
    assert any(p['observed_text']==observed and p['number'] is None for p in one['partial_questions'])
    both=inventory_page_questions([a,b])
    assert [(q['number'],q['question_text']) for q in both['questions']]==[(None,observed)]
    # Cropping off a long prefix in the very same place can recur. Retain
    # the givens and ask without authenticating the unseen start.
    for page in (a,b):
        for point in page['result']['lines'][2]['box']:
            point[0]+=100
    out=inventory_page_questions([a,b],expected_count=1)
    assert not out['questions']
    assert any(p['observed_text']==observed and 'question_start_unconfirmed' in p['missing']
               for p in out['partial_questions'])


def _unnumbered_parts(tag, *, problem=None):
    from home_study_agent.local_ocr.service import _segment_questions
    texts = ['一辆客车从车站出发，每小时行驶60千米，', '一辆货车每小时行驶40千米。问：',
             '（1）两辆车一小时相差多少千米？', '（2）三小时后相差多少千米？',
             '某商店每箱有24个水杯，共有3箱，一共多少个水杯？']
    if problem == 'missing':
        texts[3] = '（3）第二天一共跑了多少千米？'
    if problem == 'answer':
        texts[2] += '60-40=20'
    if problem == 'dependency':
        texts[0] = '根据上图，每小时行驶60千米，'
    rows = []
    for j, text in enumerate(texts):
        left = 48 if j not in (2,3) else 71
        if j==3 and problem=='other_column':
            left=488
        y=80+j*28+(140 if j==4 or (problem=='gap' and j>=2) else 0)
        rows.append(dict(text=text,confidence=.98,box=[[left,y],[left+288,y],[left+288,y+25],[left,y+25]]))
    if problem == 'conflict':
        rows[1]['local_reread_conflict'] = True
    if problem == 'intruder':
        rows.append(dict(text='单位：米', confidence=.95,box=[[90,116],[142,116],[142,126],[90,126]]))
    return dict(source_id=tag,frame_sha256=sha256(tag.encode()).hexdigest(),result=dict(
        lines=rows,question_blocks=_segment_questions(rows,800,1200),
        quality={'transforms':{'prepared_size':[800,1200]}}))


def test_measured_word_problem_retains_shared_stem_and_subquestions_without_inventing_a_number():
    a,b=_unnumbered_parts('a'),_unnumbered_parts('b')
    complete='\n'.join(row['text'] for row in a['result']['lines'][:4])
    for sources in ([a], [a,dict(b,frame_sha256=a['frame_sha256'])]):
        one=inventory_page_questions(sources)
        assert not one['questions']
        assert any(p['observed_text']==complete and p['missing']==['independent_frame_needed']
                   for p in one['partial_questions'])
    two=inventory_page_questions([a,b])
    matches=[q for q in two['questions'] if '客车' in q['question_text']]
    assert len(matches)==1 and matches[0]['number'] is None
    assert matches[0]['question_text']==complete and matches[0]['region']['height']==109
    assert matches[0]['source_ids']==['a','b']
    assert not any('水杯' in q['question_text'] and '客车' in q['question_text'] for q in two['questions'])


def test_shared_stem_rejects_ambiguous_subquestions_even_with_two_views():
    for problem in ('other_column','gap','conflict','dependency','answer','intruder','missing'):
        inv=inventory_page_questions([_unnumbered_parts(t,problem=problem) for t in ('a','b')])
        assert not any('客车' in q['question_text'] for q in inv['questions']), problem
        assert not inv['complete']
