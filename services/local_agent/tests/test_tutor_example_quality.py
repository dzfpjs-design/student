import json

from home_study_agent.tutor_example_quality import assess


BOARD = {'segments': [
    {'segment_id': 'one', 'narration': '例如，一盒彩笔有三支。', 'blocks': [{'text': '一盒三支'}]},
    {'segment_id': 'two', 'narration': '两盒就是三加三等于六支。', 'blocks': [{'text': '3+3=6'}]},
]}


def test_quality_accepts_only_grounded_steps_in_distinct_segments():
    assessment = {'applicability': 'required', 'assessment': 'present', 'example_quote': '一盒彩笔',
                  'steps': [{'segment_id': 'one', 'narration_quote': '一盒彩笔', 'board_quote': '一盒三支'},
                            {'segment_id': 'two', 'narration_quote': '三加三', 'board_quote': '3+3=6'}]}
    assert assess(json.dumps(assessment, ensure_ascii=False), BOARD)['status'] == 'evidence_present'
    assessment['steps'][1]['board_quote'] = '3+3=7'
    assert assess(json.dumps(assessment, ensure_ascii=False), BOARD)['status'] == 'unavailable'
    assessment['steps'][1] = assessment['steps'][0]
    assert assess(json.dumps(assessment, ensure_ascii=False), BOARD)['status'] == 'unavailable'
    assessment['example_quote'] = '不存在的例子'
    assert assess(json.dumps(assessment, ensure_ascii=False), BOARD)['status'] == 'unavailable'


def test_quality_unknown_and_inapplicable_are_not_a_pass():
    assert assess('{', BOARD)['status'] == 'unavailable'
    assert assess('{"applicability":"uncertain"}', BOARD)['status'] == 'unavailable'
    assert assess('{"applicability":"not_needed","reason":"short_request"}', BOARD)['status'] == 'not_needed'
    assert assess('{"applicability":"required","assessment":"missing"}', BOARD)['status'] == 'missing'


def test_science_facts_review_requires_current_visible_evidence_and_precedes_example_credit():
    spoken = '用总质量除以相对原子质量，得到原子个数。'
    board = {'segments': [{'narration': spoken, 'blocks': [{'text': '质量比可以直接当成个数比'}]}]}
    report = {'applicability': 'not_needed', 'reason': 'independent_attempt'}
    def checked(science):
        return assess(json.dumps({**report, 'science': science}, ensure_ascii=False), board, require_science_check=True)
    for quote in (spoken, '质量比可以直接当成个数比'):
        assert checked({'status': 'incorrect', 'quote': quote})['reason'] == 'science_accuracy'
    assert checked({'status': 'incorrect', 'quote': '别的课程里的错误'})['status'] == 'unavailable'
    assert checked({'status': 'checked', 'quote': '正确但这里未讲'})['status'] == 'unavailable'
    assert checked({'status': 'uncertain'})['status'] == 'unavailable'
    assert assess(json.dumps(report), board, require_science_check=True)['status'] == 'unavailable'
    correct = '把两种元素的质量分别除以各自的相对原子质量，再比较两个结果，得到原子个数比。'
    valid = {**report, 'science': {'status': 'checked', 'quote': correct}}
    assert assess(json.dumps(valid, ensure_ascii=False), {'segments': [{'narration': correct}]},
                  require_science_check=True)['status'] == 'not_needed'


def test_repairable_teaching_mismatch_requires_a_quote_and_independent_attempt_needs_no_example():
    independent = {'applicability': 'not_needed', 'reason': 'independent_attempt'}
    def checked(fit):
        return assess(json.dumps({**independent, 'turn_fit': fit}, ensure_ascii=False), BOARD)
    assert checked({'status': 'aligned'})['reason'] == 'independent_attempt'
    assert checked({'status': 'mismatch', 'quote': '两盒就是三加三等于六支'})['reason'] == 'turn_scope'
    assert checked({'status': 'mismatch', 'quote': '凭空补的指令'})['status'] == 'unavailable'


def test_provider_wrapped_applicability_with_bound_board_reference():
    review = {'applicability': {'applicability': 'not_needed', 'reason': 'independent_attempt'},
              'turn_fit': {'status': 'aligned'}, 'science': {'status': 'checked', 'ref': 'B2.1'}}
    def result():
        return assess(json.dumps(review), BOARD, require_science_check=True, require_turn_check=True)
    assert result()['status'] == 'not_needed'
    review['science']['quote'] = '一盒三支'  # Real text, but on a different block.
    assert result()['status'] == 'unavailable'
    del review['science']['quote']
    review['reason'] = 'unsuitable'  # Conflicts with the nested reason.
    assert result()['status'] == 'unavailable'
    del review['reason']
    review['science']['ref'] = 'N9'
    assert result()['status'] == 'unavailable'


def test_independent_attempt_in_scope_field_and_irrelevant_example_shape_on_followup():
    row = {'science': {'status': 'checked', 'ref': 'B1.1'}, 'turn_fit': {'status': 'aligned'},
           'applicability': 'independent_attempt'}
    def checked(worked=True):
        return assess(json.dumps(row), BOARD, require_science_check=True, require_turn_check=True,
                      require_worked_example=worked)
    assert checked()['reason'] == 'independent_attempt'
    row['reason'] = 'missing_information'
    assert checked()['status'] == 'unavailable'
    assert checked(False)['reason'] == 'targeted_step'
    row['science']['ref'] = 'N99'
    assert checked(False)['status'] == 'unavailable'


def test_guided_check_needs_both_references_and_exactly_one_unanswered_task():
    board = {'title': '一起看这一步', 'segments': [{'narration': '三格都是一样长的。哪一格表示一分钟？',
             'blocks': [{'kind': 'text', 'text': '三格一样长。'}, {'kind': 'question', 'text': '哪一格表示一分钟？'}]}]}
    def check(**change):
        evidence = {'example_ref': 'B1.1', 'task_ref': 'B1.2', 'matches_skill': True,
                    'outputs': ['指认一格'], 'given': '', **change}
        return assess(json.dumps({'turn_fit': {'status': 'aligned'}, 'guided_check': evidence}),
                      board, require_turn_check=True, require_guided_check=True)['status']

    assert check() == 'not_needed'
    assert check(example_ref='N1') == check(task_ref='B1.1') == 'unavailable'
    assert check(outputs=['写算式', '说说含义']) == check(given='N1') == 'needs_refocus'
    assert check(matches_skill=False) == 'needs_refocus'
    assert check(given='不在现有板书中的片段') == check(matches_skill=1) == 'unavailable'


def test_targeted_independent_check_requires_a_visible_action_and_vetoes_already_solved_work():
    board = {'title': '独立试一试', 'segments': [{'narration': '再来看一题。', 'blocks': [
        {'kind': 'question', 'text': '每本三元，十二元能买几本？只列式。'}]}]}
    row = {'turn_fit': {'status': 'aligned'}, 'applicability': 'not_needed', 'reason': 'independent_attempt'}
    def check(*, wrapped=None, **change):
        info = {'outputs': ['第一行算式'], 'given': '', 'matches_skill': True, 'self_contained': True,
                'grade_appropriate': True, 'ref': 'B1.1'}
        task = {**info, **change}
        evidence = task if wrapped == "flat" else dict(row, task_check=task if wrapped is None else [task] * wrapped)
        return assess(json.dumps(evidence), board,
                      require_turn_check=True, require_worked_example=False, require_independent_check=True)
    assert check()['status'] == 'not_needed'
    assert check(ref=['B1.1', 'N1'])['status'] == 'not_needed'
    assert check(ref=['B1.1','B9.2'])['status'] == 'unavailable'
    assert check(wrapped='flat')['status'] == 'not_needed'
    assert check(wrapped='flat', given='N1')['status'] == 'needs_refocus'
    assert check(wrapped=1)['status'] == 'not_needed'
    assert check(wrapped=1, matches_skill=False)['status'] == 'needs_refocus'
    assert check(wrapped=2)['status'] == 'unavailable'
    for failed in ({'given': 'N1'}, {'outputs': []}, {'matches_skill': False}, {'outputs': ['边名', '列式']},
                   {'grade_appropriate': False}):
        assert check(**failed)['reason'] == 'independent_task'
    for bad_ref in (None, 'B2.1', 'T'):
        assert check(ref=bad_ref)['status'] == 'unavailable'
