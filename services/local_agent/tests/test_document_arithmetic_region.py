import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from home_study_agent.local_ocr.arithmetic_region import _target, reread_arithmetic_region
from home_study_agent.local_ocr.service import RapidOcrEngine, _line_bbox, _segment_questions


def row(text, x, y, w, h, confidence=.95):
    return {'text': text, 'confidence': confidence, 'box': [[x,y],[x+w,y],[x+w,y+h],[x,y+h]]}


def test_inline_math_is_only_a_review_of_the_original_line_not_a_fresh_answer():
    from home_study_agent.local_ocr.arithmetic_region import reread_inline_work
    from home_study_agent.document_page_question_inventory import inventory_page_questions
    color = np.full((600,800,3),245,np.uint8)
    words = ['一共要几份？72÷8=7份）','甲36×4=144c)','2110×3=330（元）']
    reads = iter(['一共要几份？72÷8=7（份）','甲：36×4=144元）','2:110×3=330（元）'])
    lines = [row(t,60,100+i*55,380,40) for i,t in enumerate(words)]
    reread_inline_work(color,lines,lambda _: (next(reads),.92,[],1))
    assert [l['text'] for l in lines] == words
    assert all(l['local_reread_conflict'] for l in lines)
    result = dict(lines=lines,question_blocks=[],quality={'transforms':{'prepared_size':[800,600]}},
        written_response_candidates=[dict(text=words[2],confidence=.95,review_required=True,
            basis='response_layout',binding='page_only',bbox=[60/800,210/600,440/800,250/600])])
    inv=inventory_page_questions([dict(source_id='scan',result=result)],parent_confirmed_physical_page=True)
    assert not inv['questions']
    work=inv['written_response_candidates']
    assert [w['text'] for w in work]==['72÷8=7份）',words[1],words[2]]
    assert [w['same_frame_reread']['text'] for w in work]==['72÷8=7(份)','甲:36×4=144元)','2:110×3=330(元)']
    assert all(w['binding']=='page_only' and w['review_required'] and w['reading_conflict']
               and w['region_scope']=='inline_review' and not w.get('number') for w in work)
    # Ambiguous label does not silently drop the first digit from the original.
    assert work[2]['inline_kind']=='possible_label'
    altered=lines[0]['inline_equation_review']
    altered['reread']='72÷8=9(份)'
    assert len(inventory_page_questions([dict(source_id='scan',result=result)])['written_response_candidates'])==2


def test_inline_math_rejects_examples_unrelated_answers_low_confidence_and_unmarked_digits():
    from home_study_agent.local_ocr.arithmetic_region import reread_inline_work
    color = np.full((600,800,3),245,np.uint8)
    for text,reading,confidence in [
        ('示例：还剩多少？25-5=20','示例：还剩多少？25-5=20',.98),
        ('还有几人？25-5=21','还有几人？25-5=20',.98),
        ('题号25-5=20','25-5=20',.98),
        ('乙：25-5=20','乙：25-5=20',.55),
        ('123×4=492','123×4=492',.99),
        ('25-5=20','2:5-5=20',.99),
    ]:
        line=row(text,50,60,400,50)
        reread_inline_work(color,[line],lambda _:(reading,confidence,[],1))
        assert 'inline_equation_review' not in line


def paper():
    original = row('15+320=335 682+2=341', 600, 500, 450, 80)
    color = np.full((1200,1600,3),245,np.uint8)
    return color,[original]


def test_crop_agreement_is_source_located_and_preserves_a_conflicting_operator_without_grading():
    color,base = paper()
    rect = _target(color.shape[:2],base,_line_bbox)
    x, y = 800-rect[0], 520-rect[1]
    # Use a deliberately incorrect result. Recognition must never prefer the
    # reading that makes the calculation true.
    reads = iter([[row('682÷2=340', x,y,210,36)],[row('682÷2=340', x+1,y,210,36,.87)]])
    info, disputed = reread_arithmetic_region(color,base,_line_bbox,lambda _:next(reads))
    assert disputed == {0} and info['passes'] == 2 and len(info['lines']) == 1
    recovered = info['lines'][0]
    assert _line_bbox(recovered) == (800,520,210,36)
    assert recovered['text'] == '682÷2=340' and recovered['confidence'] == .87
    assert recovered['review_only'] and recovered['local_reread_conflict']
    assert base[0]['text'] == '15+320=335 682+2=341'


def test_region_cannot_build_equation_from_separate_fragments_or_from_competing_views():
    color,base = paper()
    x1,y1,_,_ = _target(color.shape[:2],base,_line_bbox)
    def r(text, offset=0): return row(text,800-x1+offset,520-y1,210,36)
    for a,b in [
        ([r('5=440'),r('344=96')], []),
        ([r('682÷2=341')], [r('682+2=341')]),
        ([r('682÷2=341')], [r('682÷2=341',110)]),
        ([r('682÷2=341')], [r('682÷2=341'),r('682+2=341')]),
        ([r('682÷2=341')],[row('682÷2=341', 0,520-y1,210,36)]),
    ]:
        reads = iter([a,b])
        info, disputed = reread_arithmetic_region(color,base,_line_bbox,lambda _:next(reads))
        assert not disputed and not info['lines']


def test_complete_or_small_frame_avoids_a_reread_and_slow_raw_pass_skips_second():
    color,base = paper()
    for image,lines in ((color,[row('23+34+45+56=158',610,500,360,80)]),(color[:720], base)):
        assert not reread_arithmetic_region(image,lines,_line_bbox,lambda _:1/0)[0]['attempted']
    x1,y1,_,_ = _target(color.shape[:2],base,_line_bbox)
    reads = iter([[row('682÷2=341',800-x1,520-y1,210,36)]])
    ticks = iter([0,2.9])
    info,_ = reread_arithmetic_region(color,base,_line_bbox,lambda _:next(reads), clock=lambda:next(ticks))
    assert info['passes']==1 and info['budget_exhausted'] and not info['lines']


def test_loaded_service_completes_the_pair_and_retries_only_an_incomplete_receipt(tmp_path, monkeypatch):
    from home_study_agent.local_ocr import service as ocr
    color, base = paper()
    raw = cv2.imencode('.png', color)[1].tobytes()
    x, y, _, _ = _target(color.shape[:2], base, _line_bbox)
    path = tmp_path / 'reread.db'

    class Reader:
        name = RapidOcrEngine.name
        whole = crops = 0

        def health(self):
            return {'ready': True, 'route': 'cpu'}

        def recognize(self, image, route):
            if min(image.shape[:2]) >= 1000:
                self.whole += 1
                return base if self.whole == 1 else []
            self.crops += 1
            return [row('682÷2=340', 800-x, 520-y, 210, 36)]

        recognize_page_orientation = recognize

    # Repeat the same pixels with detector latency above the old 1.5s
    # cutoff. Both successful readings are required, even on a busy CPU.
    def delayed(*args, **kwargs):
        ticks = iter([0, 1.8])
        return reread_arithmetic_region(*args, **kwargs, clock=lambda: next(ticks))

    monkeypatch.setattr(ocr, 'reread_arithmetic_region', delayed)
    initial = Reader()
    original_read = initial.recognize_page_orientation

    def interrupted(image, route):
        data = original_read(image, route)
        if initial.crops == 2:
            raise RuntimeError('confirmation unavailable')
        return data

    initial.recognize_page_orientation = interrupted
    service = ocr.LocalOcrService(path, [initial])
    request = service.enqueue(raw, 'first')
    partial = service.run(request['job_id'], raw)
    assert partial['result']['local_arithmetic_reread']['unavailable']
    assert 'arithmetic_reread_incomplete' in partial['result']['manual_review']['reasons']
    assert initial.crops == 2

    reader = Reader()
    restarted = ocr.LocalOcrService(path, [reader])
    assert restarted.enqueue(raw, 'first')['result'] == partial['result']
    fresh = restarted.enqueue(raw, 'retry')
    assert fresh['status'] == 'queued'
    result = restarted.run(fresh['job_id'], raw)['result']
    assert reader.crops == 2
    reread = result['local_arithmetic_reread']
    assert reread['passes'] == 2 and reread['lines'][0]['text'] == '682÷2=340'
    assert reread['lines'][0]['review_only'] and not result['proven_wrong_questions']
    assert restarted.enqueue(raw, 'reuse')['result'] == result


def test_real_rapidocr_reads_two_native_views_of_same_pixels_and_maps_the_result_back():
    color,base = paper()
    canvas = Image.fromarray(color)
    font=ImageFont.load_default(size=40)
    ImageDraw.Draw(canvas).text((690,509), '248+6=253',font=font,fill=(40,40,40))
    image=cv2.cvtColor(np.asarray(canvas),cv2.COLOR_RGB2BGR)
    engine=RapidOcrEngine()
    assert engine.health()['ready']
    # Warm up the same native runtime as the preceding full-frame pass.
    engine.recognize_page_orientation(image[460:620,600:1050],'cpu')
    info, disputed=reread_arithmetic_region(image,base,_line_bbox,
        lambda crop:engine.recognize_page_orientation(crop,'cpu'),budget_seconds=15)
    assert disputed=={0}
    assert [r['text'].replace(' ','') for r in info['lines']]==['248+6=253']
    x,y,w,h=_line_bbox(info['lines'][0])
    left,top,right,bottom=ImageDraw.Draw(canvas).textbbox((690,509), '248+6=253',font=font)
    assert abs(x+w/2-(left+right)/2)<20 and abs(y+h/2-(top+bottom)/2)<12
    assert w >= .85*(right-left) and h >= .85*(bottom-top)


def test_printed_example_headings_segment_actual_rows_and_ignore_body_mentions():
    lines=[
        row('【例1】学校买了8袋苹果，每袋6个，一共多少个？',40,120,620,45),
        row('请举例2个生活中常见的数量关系。',55,190,450,38),
        row('例题 2',40,300,95,40),
        row('一辆车4小时行了240千米，每小时行多少千米？',55,355,630,45),
        row('例3在教室摆了4排花，每排有8盆，一共有多少盆？',40,500,665,42),
    ]
    blocks = _segment_questions(lines,800,1000)
    assert [b['block_kind'] for b in blocks] == ['question']*3
    assert [b['line_count'] for b in blocks] == [2,2,1]
    assert all(not b['needs_manual_boundary_check'] for b in blocks)
    assert _segment_questions([row('例如2种形状。',40,120,250,40)],800,1000)[0]['block_kind']=='fragment'


def test_wrapped_word_for_example_does_not_start_a_new_question():
    lines=[row('例1你能举',40,120,210,40),row('例2个事物吗？',45,174,215,40)]
    assert [b['line_count'] for b in _segment_questions(lines,800,1000)] == [2]


def test_disputed_characters_cannot_be_accepted_as_strict_marked_answer_facts():
    from home_study_agent.local_ocr.service import _marked_question_candidates
    lines=[row('1. 计算并检查你的得数。',60,110,300,45),
           dict(row('682+2=341',65,220,260,48), local_reread_conflict=True)]
    page=np.full((450,600,3),245,np.uint8)
    cv2.line(page,(345,226),(366,249),(0,0,240),4)
    cv2.line(page,(366,226),(345,249),(0,0,240),4)
    blocks=_segment_questions(lines,600,450)
    assert blocks[0]['needs_manual_boundary_check']
    marks=_marked_question_candidates(page,blocks,lines=lines)
    assert len(marks)==1 and marks[0]['needs_manual_boundary_check']
    assert not marks[0].get('strict_capture_facts')


def test_same_inline_prefix_requires_explicit_agreed_delimiter_and_retains_original_full_line_geometry():
    color,base = paper()
    x1,y1,_,_ = _target(color.shape[:2],base,_line_bbox)
    def source(text): return row(text,650-x1,510-y1,370,56)
    def read(first, second):
        passes=iter([[source(first)],[source(second)]])
        return reread_arithmetic_region(color,base,_line_bbox,lambda _:next(passes))
    a='526÷2=253（分）95>84>72'
    b='526÷2=253(分)95-84-72'
    info,disputed=read(a,b)
    assert disputed == {0} and len(info['lines'])==1
    candidate=info['lines'][0]
    assert candidate['text']==a and _line_bbox(candidate)==(650,510,370,56)
    prefix=candidate['observed_equation_prefix']
    assert prefix['text']==a[prefix['start']:prefix['end']]=='526÷2=253'
    assert prefix['region_scope']=='entire_ocr_line' and candidate['review_only']
    for other in (b.replace('÷','+'),b.replace('分','个'),b.replace('(分)',' '),b.replace('(分)','(4)')):
        assert not read(a,other)[0]['lines']
    assert not read('顺序 526÷2=253(分)',a)[0]['lines']


def test_three_short_calculations_in_one_column_can_recover_a_locally_observed_unit():
    color = np.full((1600,2000,3), 93, np.uint8)
    base = [row('20+60=80',670,545,182,52), row('2400÷80=300）',670,615,238,52),
            row('80×30=2400（米）',670,685,245,52)]
    left,top,_,_ = _target(color.shape[:2],base,_line_bbox)
    new = row('2400÷80=31（分）',670-left,615-top,238,52)
    reads = iter([[new], [dict(new, text='2400÷80=31(分)')]])
    info, disputed = reread_arithmetic_region(color,base,_line_bbox,lambda _:next(reads))
    assert disputed == {1}
    assert info['lines'][0]['text'] == '2400÷80=31（分）'
    assert 'observed_equation_prefix' not in info['lines'][0]
    assert info['lines'][0]['review_only'] and base[1]['text']=='2400÷80=300）'
    assert _target(color.shape[:2], [base[0],base[2]],_line_bbox) is None
    other_column = row(base[1]['text'],1450,615,238,52)
    assert _target(color.shape[:2], [base[0],other_column,base[2]],_line_bbox) is None


def test_dim_review_view_preserves_dark_pencil_intermediate_tones():
    from home_study_agent.local_ocr.arithmetic_region import _review_view
    # Shade, deep stroke and light stroke can coexist across the same band.
    # Neither ink color supplies a missing sign or a missing answer.
    gray=np.tile(np.linspace(75,118,300,dtype=np.uint8),(90,1))
    gray[22:31,92:146]-=28
    gray[47:56,92:146]-=11
    result = _review_view(cv2.cvtColor(gray,cv2.COLOR_GRAY2BGR))[:,:,0]
    assert int(result[12,115]) > int(result[50,115]) > int(result[24,115]) > 20
    assert result[12,115]-result[50,115] > 11


def test_confirmed_subline_requires_unit_and_complete_equation_in_both_crops():
    from home_study_agent.local_ocr.arithmetic_region import locate_equation_segments
    color,_ = paper()
    line = row('18+7=21（辆）56÷8=8',500,400,620,85)
    line.update(observed_equation_prefix={'text':'18+7=21'},review_only=True)
    def aligned(text):return text, .95, list(range(len(text))),len(text)
    for rival, accepted in [('18+7=21(辆)', True),('18+7=25(辆)',False),('18+7=21',False)]:
        rows=[line.copy()]
        sizes = []
        reads=iter([aligned(line['text']),aligned('18+7=21（辆）'),aligned(rival)])
        def reread(crop):
            sizes.append(crop.shape[1])
            return next(reads)
        locate_equation_segments(color, rows, reread)
        assert bool(rows[0].get('equation_crop')) is accepted
        assert sizes[1] < sizes[2] < sizes[0]
        if accepted:
            assert rows[0]['equation_crop']['text']=='18+7=21（辆）'
            assert rows[0]['equation_crop']['box'][1][0] < line['box'][1][0]


def test_notation_rereads_require_pixels_of_the_same_operands_and_keep_both_readings():
    from home_study_agent.local_ocr.arithmetic_region import reread_open_group, reread_compound_operator
    color,_ = paper()
    for method, raw, first, second, field, expected in [
        (reread_open_group,'25÷(4+22=7(组)','25÷(4+2)','(4+2)=','notation_reread',True),
        (reread_open_group,'25÷(4+22=7(组)','25÷(4+2)','(4+9)=','notation_reread',False),
        (reread_compound_operator,'21+6÷2=25(组)','6#2','6+2','operator_reread',True),
        (reread_compound_operator,'21+6÷2=25(组)','6#2','6÷2','operator_reread',False),
        (reread_compound_operator,'21+6÷2=25(组)','6#2','8+2','operator_reread',False),
    ]:
        record = row(raw,400,500,500,70)
        reads = iter((raw,first,second))
        def reread(_):
            text=next(reads)
            return text,.95,list(range(len(text))),len(text)
        method(color,[record],reread)
        assert record['text']==raw and bool(record.get(field)) is expected
        if expected:
            assert record[field]['review_required'] is True


def test_compound_operator_requires_trustworthy_character_positions_and_scores():
    from home_study_agent.local_ocr.arithmetic_region import reread_compound_operator
    color, _ = paper()
    raw = '21+6÷2=25(组)'

    def aligned(text):
        return text, .93, list(range(len(text))), len(text)

    def check(original, second):
        line = row(raw, 400, 500, 500, 70)
        reads = iter([original, aligned('6+2'), second])
        reread_compound_operator(color, [line], lambda _: next(reads))
        assert line['text'] == raw
        return line

    # The term boundaries can be in range even though the disputed slot
    # itself is not aligned. It must not produce a rival transcription.
    for bad_column in (float('nan'), -1, 3, 5, len(raw)):
        baseline = aligned(raw)
        baseline[2][raw.index('÷')] = bad_column
        assert 'operator_reread' not in check(baseline, aligned('6+2'))
    for bad_score in (float('nan'), float('inf'), 1.1, True):
        rival = ('6+2', bad_score, [0, 1, 2], 3)
        assert 'operator_reread' not in check(aligned(raw), rival)

    # Retain real layout spaces in the CTC geometry, but not as symbols.
    result = check(aligned('21 + 6 ÷ 2 = 25（组）'), aligned('6 + 2'))
    assert result['operator_reread']['index'] == raw.index('÷')
    assert result['operator_reread']['alternate_symbols'] == ['+']
    assert result['arithmetic_focus']['component'] == 'operator'


def test_operator_dispute_reaches_manual_review_and_survives_reload(tmp_path):
    from home_study_agent.local_ocr import service as ocr
    color, _ = paper()
    raw = cv2.imencode('.png', color)[1].tobytes()
    text = '21+6÷2=25(组)'

    class Reader:
        name = RapidOcrEngine.name
        reads = iter((text, '6#2', '6+2'))
        called = False

        def health(self):
            return {'ready': True, 'route': 'cpu'}

        def recognize(self, image, route):
            if self.called:
                return []
            self.called = True
            return [row(text, 400, 500, 500, 70)]

        recognize_page_orientation = recognize

        def read_rectified_line(self, crop):
            value = next(self.reads)
            return value, .93, list(range(len(value))), len(value)

    path = tmp_path / 'review.db'
    service = ocr.LocalOcrService(path, [Reader()])
    result = service.run(service.enqueue(raw, 'first')['job_id'], raw)['result']
    assert result['lines'][0]['text'] == text
    assert result['lines'][0]['operator_reread']['review_required'] is True
    assert result['manual_review']['required'] is True
    assert 'disputed_arithmetic_operator' in result['manual_review']['reasons']
    assert ocr.LocalOcrService(path, [Reader()]).enqueue(raw, 'first')['result'] == result
