"""Historical, separately reviewed turns must retain only still-supported delayed results."""
from datetime import datetime, timedelta, timezone

from home_study_agent.learner_state import project_learner_state
from test_learner_state import seal_turn
from test_shared_teaching_note_store import lesson_db, connect, put, turn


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
