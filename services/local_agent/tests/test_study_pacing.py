"""The reminder loop must leave room for an independent attempt and respect individual pace."""
from datetime import datetime, timedelta, timezone
import json

from home_study_agent.agent_runtime import AgentRuntimeStore
from home_study_agent.database import Database
from home_study_agent.repository import StudyRepository
from home_study_agent.study_pacing import active_item, check_in_after
from home_study_agent.tutor_blackboard import interactive_presentation
from test_tutor_playback import CHILD, OTHER, begin, control, playback_flow, segment


def add_item(c, child, sid, key, now, *, live=False, subject='数学'):
    if not live:
        c.execute("""INSERT OR IGNORE INTO daily_session(session_id,child_id,status,state,started_at,
            last_checkpoint_at,client_action_id) VALUES(?,?,'completed','completed',?,?,?)""",
            (sid, child, now.isoformat(), now.isoformat(), sid))
    c.execute("""INSERT OR IGNORE INTO daily_plan(plan_id,child_id,session_id,plan_date,status,total_minutes,
        generator,version,created_at,client_action_id) VALUES(?,?,?,?,'active',10,'fixture',1,?,?)""",
        (sid, child, sid, now.date().isoformat(), now.isoformat(), 'plan-'+sid))
    c.execute("""INSERT INTO plan_item(plan_item_id,plan_id,subject,title,expected_minutes,priority,status,
        position,active_seconds,active_segment_started_at,completed_at) VALUES(?,?,?,'独立解题',10,1,?,1,?,?,?)""",
        (key, sid, subject, 'active' if live else 'completed', 0 if live else 1200,
         (now-timedelta(minutes=15)).isoformat() if live else None, None if live else now.isoformat()))


def test_check_in_uses_comparable_work_across_distinct_sessions_and_rechecks_source(tmp_path):
    db, _, sid, _, _ = playback_flow(tmp_path)
    now = datetime.now(timezone.utc)
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='study' WHERE session_id=?", (sid,))
        add_item(c, CHILD, sid, 'today', now, live=True)
        for n in range(3):
            add_item(c, CHILD, 'earlier', 'same-day-'+str(n), now-timedelta(days=1))
            add_item(c, OTHER, 'other-'+str(n), 'other-work-'+str(n), now-timedelta(days=n+1))
            add_item(c, CHILD, 'english-'+str(n), 'english-work-'+str(n), now-timedelta(days=n+1), subject='英语')
        assert check_in_after(c, CHILD, sid, active_item(c, CHILD, sid), now) == 13*60
        c.commit()
    store = AgentRuntimeStore(db)
    first = store.next_proactive_prompt(sid)['prompt']
    assert first and first['source_type'] == 'task_overtime'
    with db.connect() as c:
        for n in (2, 3):
            add_item(c, CHILD, 'distinct-'+str(n), 'math-'+str(n), now-timedelta(days=n))
        assert check_in_after(c, CHILD, sid, active_item(c, CHILD, sid), now) == 23*60
        c.commit()
    reopened = AgentRuntimeStore(Database(db.path))
    assert not reopened.proactive_prompt_current(sid, first['prompt_id'])['current']
    assert reopened.next_proactive_prompt(sid)['prompt'] is None


def test_delivered_unsolved_task_defers_a_queued_prompt_across_restart_until_answer(tmp_path):
    db, playback, sid, _, _ = playback_flow(tmp_path)
    repo = StudyRepository(db)
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='study' WHERE session_id=?", (sid,))
        add_item(c, CHILD, sid, 'today', datetime.now(timezone.utc), live=True)
        c.commit()
    store = AgentRuntimeStore(db)
    prior_prompt = store.next_proactive_prompt(sid)['prompt']['prompt_id']
    speech, board, _, _ = interactive_presentation(json.dumps({'teaching_move':'independent_attempt',
        'independent_check': {'given':'600米走了8分钟。','task':'写出求每分钟路程的算式。'}}), '数学', 4)
    turn = repo.save_tutor_turn(sid, 'today', '数学', '我想自己试试。', speech, 'test', 'test',
        'own-attempt', output_envelope={'result': {'blackboard': board}, 'teaching_move':'independent_attempt'})
    flow = db, playback, sid, turn, board
    view = control(flow, begin(flow), 'resume')
    view = segment(flow, view, 'started')
    view = segment(flow, view, 'ended')
    assert view['status'] == 'playback_finished'
    reopened = AgentRuntimeStore(Database(db.path))
    assert reopened.next_proactive_prompt(sid) == {'status':'independent_work', 'prompt':None}
    assert not reopened.proactive_prompt_current(sid, prior_prompt)['current']
    repo.save_tutor_turn(sid, 'today', '数学', '我想知道该怎么列。', '我们一起看。', 'test', 'test',
                         'pupil-asks-for-help', output_envelope={'result': {'blackboard': board}})
    assert reopened.next_proactive_prompt(sid)['status'] != 'independent_work'
