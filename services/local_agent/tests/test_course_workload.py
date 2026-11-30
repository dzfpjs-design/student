from collections import Counter

from home_study_agent.course_workload import LEVELS, answer_space, plan_worksheet
from home_study_agent.proactive_practice import ProactivePractice
from test_proactive_practice import classroom, run


def test_grade_subject_practice_fits_all_offered_lesson_lengths():
    coverage = [({'node_id':'unit'}, tier) for tier in LEVELS]
    for subject in ('数学', '英语', '语文', '物理', '化学'):
        previous = 0
        for minutes in range(5, 121):
            budget, slots = plan_worksheet({'subject':subject, 'minutes_per_lesson':minutes}, coverage)
            sizes = [s['estimated_minutes'] for s in slots]
            assert budget['teaching_minutes'] + budget['practice_minutes'] == minutes
            assert sum(sizes) == budget['planned_minutes'] <= budget['practice_minutes']
            assert len(slots) >= max(1, previous)
            previous = len(slots)
    _, slots = plan_worksheet({'subject':'数学','minutes_per_lesson':40}, coverage)
    assert Counter(s['level'] for s in slots) == dict(zip(LEVELS, (6,3,2)))
    assert answer_space(slots[0], {'prompt':'请列竖式计算。','expected_answer':{}}) >= 6
    assert answer_space(slots[-1], {'prompt':'请比较两种方案并说明理由。','expected_answer':{}}) > slots[-1]['answer_lines']


def test_published_time_and_question_identity_survive_course_edit_and_backend_restart(classroom):
    db, plans, model, practice, (scope, other) = classroom
    def reschedule(length):
        current = plans.get(child_id=scope['child_id'], plan_id=scope['plan_id'])
        return plans.update(child_id=scope['child_id'], plan_id=scope['plan_id'],
                            expected_version=current['version'], operation='edit', minutes_per_lesson=length,
                            client_action_id='change-length-'+str(length))
    reschedule(40)
    sheet = run(practice.generate(**scope, client_action_id='publish-long-sheet'))
    assert len(sheet['items']) == 11
    assert sheet['time_budget'] == dict(lesson_minutes=40, teaching_minutes=13, practice_minutes=27, planned_minutes=27)
    assert sum(q['estimated_minutes'] for q in sheet['items']) == 27
    assert all(q['answer_lines'] >= 2 for q in sheet['items'])
    assert len({q['worksheet_ref'] for q in sheet['items']}) == 11
    assert not practice.list_items(**other)['items']
    reschedule(20)
    active_day = next(r for r in plans.agenda(child_id=scope['child_id'])['scheduled'] if r['plan_id']==scope['plan_id'])
    assert active_day['minutes_per_lesson']==40
    reopened = ProactivePractice(db, model)
    assert run(reopened.generate(**scope, client_action_id='reopen-existing-paper')) == sheet
    for idx, q in enumerate(sheet['items']):
        answer = run(reopened.answer(**scope, item_id=q['item_id'], answer='999', client_action_id='ans-'+str(idx)))
    assert answer['day_completed'] is True
    actual = plans.get(child_id=scope['child_id'],plan_id=scope['plan_id'])
    assert actual['minutes_per_lesson'] == 20
    assert actual['days'][0]['completed_minutes_planned'] == 40
    assert reopened.list_items(**scope)['time_budget'] == sheet['time_budget']
