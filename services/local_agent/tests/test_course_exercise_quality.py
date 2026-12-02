"""Curriculum difficulty is verified against what pupils must do on paper."""
import asyncio
from dataclasses import replace
import json

import pytest

from home_study_agent.course_exercise_quality import ExerciseQualityError, prepare_candidates, read_review
from home_study_agent.proactive_practice import ProactivePracticeError
from test_proactive_practice import classroom


def test_subject_specific_transfer_and_dependent_reasoning_require_evidence():
    english = {'stage':'q2','层次':'变式题'}
    q = {'prompt':'You are asking one friend. Change “Are they happy?” to address your friend directly.'}
    row = dict(stage='q2',sound=True,on_target=True,grade_fit=True,workload_fit=True,distinct=True,depth='transfer',pupil_decides=True,
               steps=[dict(quote='address your friend directly',decision='把第三人称复数改为直接称呼对方。',uses=0)],
               transfer=dict(kind='context_choice',cue='one friend',baseline='询问其他人的感受',new_decision='改用第二人称询问谈话对象'))
    assert read_review(json.dumps({'checks':[row]}),[english],[q],[])[0]['transfer']['cue']=='one friend'
    focus = {**english, '本课安排':'换语境，独立选择向谁发问。'}
    for finding in ({}, {'focus_fit':False, 'focus_quote':'one friend'}, {'focus_fit':True, 'focus_quote':'your mother'}):
        with pytest.raises(ExerciseQualityError, match='本课安排'):
            read_review(json.dumps({'checks':[row | finding]}), [focus], [q], [])
    aligned = read_review(json.dumps({'checks':[row | {'focus_fit':True, 'focus_quote':'one friend'}]}), [focus], [q], [])
    assert aligned[0]['teaching_focus']['quote'] == 'one friend'
    for bad in [dict(depth='direct'),dict(workload_fit=False),dict(grade_fit=False),dict(distinct=False),dict(pupil_decides=False),
                dict(transfer={**row['transfer'],'kind':'replace_name'}),dict(transfer={**row['transfer'],'cue':'classroom'}),
                dict(transfer={**row['transfer'],'baseline':row['transfer']['new_decision']})]:
        with pytest.raises(ExerciseQualityError):
            read_review(json.dumps({'checks':[row|bad]}),[english],[q],[])
    chemistry = {'stage':'q3','层次':'提高题'}
    chem = {'prompt':'一块样品受热后质量减小；冷却后再称量质量不变。用这两次观察判断反应是否充分。'}
    first=dict(quote='受热后质量减小',decision='先判断有气体逸出引起质量变化。',uses=0)
    second=dict(quote='再称量质量不变',decision='用后续恒重核对刚才推断的变化是否结束。',uses=1)
    result={**row,'stage':'q3','depth':'linked','steps':[first,second]}
    assert read_review(json.dumps({'checks':[result]}),[chemistry],[chem],[])[0]['steps'][1]['uses']==1
    for changes in [dict(uses=0),dict(quote='无法从纸面找到的字'),dict(quote=first['quote']),dict(decision=first['decision'])]:
        with pytest.raises(ExerciseQualityError):
            read_review(json.dumps({'checks':[{**result,'steps':[first,second|changes]}]}),[chemistry],[chem],[])


def test_course_accepts_open_challenge_with_multiple_scoring_points():
    from home_study_agent.course_exercise_quality import GENERATION_PROMPT
    assert 'original_answer_verified' not in GENERATION_PROMPT and '优先设计' not in GENERATION_PROMPT
    draft={'stage':'q3','prompt':'两辆车分别按每趟和每箱收费，前者每趟 20 元可装 8 箱，后者每箱 3 元。送 15 箱应选谁？写出比较依据。',
           'explanation':'每趟收费需要两趟，共四十元；按箱则是四十五元，因此选前者。',
           'answer_type':'text','expected_answer':{'keywords':['不满一车仍计一趟','比较两种总运费并给出选择']},'difficulty':4}
    [candidate] = prepare_candidates(json.dumps({'candidates':[draft]},ensure_ascii=False),[{'stage':'q3'}],[],[])
    assert candidate['expected_answer']['keywords']==draft['expected_answer']['keywords']
    assert 'exact_answers' not in candidate['expected_answer']


def test_numeric_clones_cannot_pass_with_inflated_difficulty():
    draft={'stage':'q1','prompt':'有 96 支笔，每盒装 12 支，求可以装几盒。','explanation':'用总数除以每盒数量。',
           'answer_type':'text','expected_answer':{'exact_answers':['8'],'answer_format':'rational'},'difficulty':5}
    prior=['有 48 支笔，每盒装 6 支，求可以装几盒。']
    with pytest.raises(ExerciseQualityError,match='只有数值或标点不同'):
        prepare_candidates(json.dumps({'candidates':[draft]},ensure_ascii=False),[{'stage':'q1'}],prior,[])


def test_background_revision_receives_failure_and_publishes_only_reviewed_paper(classroom):
    db,_,teacher,svc,(scope,_) = classroom
    complete = teacher.complete
    reviewed = 0
    corrections = []
    async def one_bad_review(request):
        nonlocal reviewed
        material=json.loads(request.messages[-1]['content'])
        if request.request_type=='mistake_learning_practice' and 'revision_required' in material:
            assert [q['stage'] for q in material['previous_attempt']]==['q1','q2','q3']
            corrections.append(material['revision_required'])
        result = await complete(request)
        if request.request_type=='mistake_learning_verify':
            reviewed += 1
            if reviewed == 1:
                body=json.loads(result.content)
                body['checks'][1]['depth']='direct'
                result=replace(result,content=json.dumps(body))
        return result
    teacher.complete=one_bad_review
    result=asyncio.run(svc.generate(**scope,client_action_id='correct-in-background'))
    assert len(result['items'])==3 and reviewed==2 and len(corrections)==1 and '变式题' in corrections[0]
    with db.connect() as c:
        stored=json.loads(c.execute('SELECT validation_json FROM proactive_practice_item WHERE position=2').fetchone()[0])
    assert stored['validation']['transfer']['cue'] and len(stored['check']['attempts'])==2


def test_repeatedly_overbudget_questions_never_become_available(classroom):
    _,_,teacher,svc,(scope,_) = classroom
    complete=teacher.complete
    async def oversized(request):
        result=await complete(request)
        if request.request_type=='mistake_learning_verify':
            body=json.loads(result.content)
            body['checks'][-1]['workload_fit']=False
            result=replace(result,content=json.dumps(body))
        return result
    teacher.complete=oversized
    with pytest.raises(ProactivePracticeError,match='PRACTICE_QUESTIONS_UNVERIFIED'):
        asyncio.run(svc.generate(**scope,client_action_id='impossible-for-time-and-paper'))
    assert not svc.list_items(**scope)['items']
    assert len([call for call in teacher.calls if call[0]=='mistake_learning_verify'])==2


def test_adaptive_paper_rejects_a_bare_answer_to_a_process_task_and_a_solved_story_to_copy():
    goal = {'stage':'q1', '知识点':'除数是两位数的除法', '层次':'基础题', '本课安排':'独立列出第一步'}
    base = dict(stage='q1', difficulty=2, explanation='把橡皮按每二十四块分为一盒。',
                prompt='有72块橡皮，每24块装一盒。请写出得数和关键一步算式。',
                answer_type='text', expected_answer={'exact_answers':['3','72÷24=3'],'answer_format':'text'})
    with pytest.raises(ExerciseQualityError, match='裸数值'):
        prepare_candidates(json.dumps({'candidates':[base]}), [goal], [], [])
    rubric = {'keywords':['把总数72除以每盒数24','得到3盒']}
    assert prepare_candidates(json.dumps({'candidates':[dict(base, expected_answer=rubric)]}), [goal], [], [])
    supplied = dict(base, prompt='用96÷32=3编一道也用这个算式解决的数学题，并写出题目和答案。', expected_answer=rubric)
    with pytest.raises(ExerciseQualityError, match='编题'):
        prepare_candidates(json.dumps({'candidates':[supplied]}), [dict(goal, 独立应用=True)], [], [])
    # A misplaced but unambiguous response-format object still has to pass all ordinary checks.
    sample = dict(base, answer_type=rubric)
    del sample['expected_answer']
    assert prepare_candidates(json.dumps({'candidates':[sample]}), [goal], [], [])[0]['expected_answer']['keywords'] == rubric['keywords']
