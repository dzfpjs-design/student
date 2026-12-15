"""Historical, separately reviewed turns must retain only still-supported delayed results."""
from datetime import datetime, timedelta, timezone

from home_study_agent.learner_state import project_learner_state
from home_study_agent import teaching_notes
from test_learner_state import seal_turn
from test_shared_teaching_note_store import lesson_db, connect, put, turn, get


def test_reopening_and_related_followup_share_the_same_revocation_guard(lesson_db):
    at = datetime.now(timezone.utc) - timedelta(days=1)
    with connect(lesson_db) as c:
        turn(c, 'circle', 'old', '圆的证明我会，计算不知道从哪里开始。')
        seal_turn(c, 'circle', at, '你打算先算哪条线段？', {})
        base = put(c, 'circle', 'old', '圆的半径计算', '能证明，卡在计算的哪一步还要核对。')
        turn(c, 'reply', 'old', '我会找等腰三角形，但不知道怎么列式。', parent='circle', consulted=[base])
        seal_turn(c, 'reply', at + timedelta(minutes=1), '请把第一行算式写出来。', {})
        latest = teaching_notes.save_note(c, child_id='student-a', session_id='old', subject='数学',
            source_kind='tutor', source_id='reply', prior_id=base, consulted_ids=[base],
            note={'topic':'圆的半径计算', 'observed':'知道找等腰三角形，尚未列式。', 'move':'请孩子尝试列式。',
                  'uncertainty':'缺少哪一条长度尚待核对。', 'next_check':'请孩子先写出第一行算式。'})
        assert latest
        c.execute("UPDATE daily_session SET status='completed' WHERE session_id='old'")
        c.execute("UPDATE daily_session SET status='active' WHERE session_id='new'")
    with connect(lesson_db) as c:
        offered = get(c, '接着上次数学课讲')
        assert [n['note_id'] for n in offered] == [latest]
        assert offered[0]['next_check'] == '请孩子先写出第一行算式。'
        assert get(c, '讲圆的半径计算') == offered
        for name in ('circle', 'reply'):
            c.execute('SAVEPOINT withdraw')
            c.execute('DELETE FROM model_call WHERE call_id=?', ('call-' + name,))
            assert not project_learner_state(c, child_id='student-a', subject='数学')['skills']
            assert not get(c, '接着上次数学课讲')
            assert not get(c, '讲圆的半径计算')
            assert not teaching_notes.assert_current(c, child_id='student-a', session_id='new', notes=offered)
            assert not teaching_notes.source_current(c, child_id='student-a', note_id=latest)
            c.execute('ROLLBACK TO withdraw')
            c.execute('RELEASE withdraw')
            assert get(c, '接着上次数学课讲') == offered


def test_withdrawal_at_either_end_of_legacy_retest_removes_retention(lesson_db):
    earlier = datetime.now(timezone.utc) - timedelta(days=5)
    with connect(lesson_db) as c:
        def attempt(session, at, task, answer, target=None):
            task_id, reply_id = session + '-task', session + '-reply'
            notes = [target] if target else []
            turn(c, task_id, session, '我想自己试。', consulted=notes)
            seal_turn(c, task_id, at, task, {'teaching_move': 'independent_attempt', 'practice_target_note': target})
            turn(c, reply_id, session, answer, parent=task_id, consulted=notes)
            receipt = {'source_turn_id': task_id, 'status': 'correct', 'confidence': 'high',
                       'mastery_update_allowed': False, 'next_review_at': (at + timedelta(days=1)).isoformat()}
            seal_turn(c, reply_id, at + timedelta(minutes=1), '这一步答对了。', {'independent_practice_result': receipt})

        attempt('old', earlier, '行走600米用了3分钟，怎样求每分钟走多少米？', '600米除以3分钟。')
        note = put(c, 'old-reply', 'old', '求速度的列式', '600米除以3分钟。')
        assert note
        attempt('new', earlier + timedelta(days=3), '行走800米用了4分钟，怎样求每分钟走多少米？', '800米除以4分钟。', note)

    with connect(lesson_db) as c:
        def retained():
            state = project_learner_state(c, child_id='student-a', subject='数学', session_id='new')
            return any(s['retention'] == 'observed_on_due_new_task' for s in state['skills'])

        assert retained()
        for item in ('old-task', 'old-reply', 'new-task', 'new-reply'):
            c.execute('SAVEPOINT source_withdrawn')
            c.execute("DELETE FROM model_call WHERE call_id=?", ('call-' + item,))
            assert not retained()
            c.execute('ROLLBACK TO source_withdrawn')
            c.execute('RELEASE source_withdrawn')
        assert retained()
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
        assert not retained()


def test_review_deadline_survives_early_repetition_until_an_authorized_new_task(lesson_db):
    at = datetime.now(timezone.utc).replace(hour=3, minute=0) - timedelta(days=4)
    due = at + timedelta(days=1)
    old_task = '行走600米用了3分钟，平均每分钟走多少米？'
    next_task = '行走800米用了4分钟，平均每分钟走多少米？'
    schedule = {'interval_index': 0, 'next_review_at': due.isoformat()}
    with connect(lesson_db) as c:
        turn(c, 'task', 'old', '我想自己试试。')
        seal_turn(c, 'task', at, old_task, {'teaching_move': 'independent_attempt'})
        turn(c, 'reply', 'old', '600米除以3分钟。', parent='task')
        seal_turn(c, 'reply', at + timedelta(minutes=1), '这一步答对了。', {
            'independent_practice_result': {'source_turn_id': 'task', 'status': 'correct',
                'confidence': 'high', 'mastery_update_allowed': False, **schedule}})
        key = put(c, 'reply', 'old', '求速度的列式', '600米除以3分钟。')
        assert key
        c.execute("UPDATE daily_session SET status='completed' WHERE session_id='old'")
        c.execute("UPDATE daily_session SET status='active' WHERE session_id='new'")
    with connect(lesson_db) as c:
        offered = get(c, '开始上数学课')
        assert [n['note_id'] for n in offered] == [key]

        def review(when, task, child='student-a'):
            return teaching_notes.independent_review_schedule(c, child_id=child, subject='数学',
                consulted=offered, now=when, task=task)

        assert review(due - timedelta(seconds=1), next_task) == schedule
        assert review(due, old_task) == review(due, '请你独立试一试：' + old_task) == schedule
        assert review(due, next_task, 'student-b')['interval_index'] == 0
        assert review(due, next_task) == {'interval_index': 1, 'next_review_at': (due + timedelta(days=3)).isoformat()}
        # Repeating the old task after its due date leaves the original check
        # overdue. An immediate second exercise is still same-lesson practice.
        turn(c, 'retry-task', 'new', '再来一次。', consulted=[key])
        seal_turn(c, 'retry-task', due, old_task, {'teaching_move':'independent_attempt', 'practice_target_note':key})
        turn(c, 'retry-reply', 'new', '600米除以3分钟。', parent='retry-task', consulted=[key])
        seal_turn(c, 'retry-reply', due + timedelta(minutes=1), '这一步答对了。', {
            'independent_practice_result': {'source_turn_id':'retry-task', 'status':'correct',
                'confidence':'high', 'mastery_update_allowed':False, **schedule}})
        retry = put(c, 'retry-reply', 'new', '求速度的列式', '600米除以3分钟。', prior_id=key, consulted_ids=[key])
        offered = get(c, '继续讲求速度的列式')
        assert retry and [n['note_id'] for n in offered] == [retry]
        assert review(due + timedelta(minutes=3), next_task) == schedule
        assert review(due + timedelta(days=1), next_task)['interval_index'] == 1
        c.execute("DELETE FROM model_call WHERE call_id='call-task'")
        assert not get(c, '继续讲求速度的列式')
