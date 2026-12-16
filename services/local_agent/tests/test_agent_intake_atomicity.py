"""A failed multi-subject utterance must not leave part of a school day saved."""
import sqlite3

import pytest

from home_study_agent.database import Database
from home_study_agent.repository import PlanInputError, StudyRepository
from test_app import client_for
from test_cloud_first_agent import Planner


@pytest.mark.parametrize('kind', ['homework','recall'])
@pytest.mark.parametrize('fault', ['second_item','receipt'])
def test_intake_rolls_back_with_receipt_and_retries_once_after_restart(tmp_path,kind,fault):
    utterance='语文读第三课十分钟，数学做练习册第二页二十分钟'
    items=[dict(subject='语文',title='读第三课',expected_minutes=10),
           dict(subject='数学',title='做练习册第二页',expected_minutes=20)]
    if kind=='recall':
        utterance='今天语文讲了写景，数学学了长方形面积'
        items=[dict(subject='语文',summary='讲了写景'),dict(subject='数学',summary='学了长方形面积')]
    gateway=Planner(kind+'.add_batch',{'items':items},utterance)
    table='homework_item' if kind=='homework' else 'classroom_recall'
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True) as client:
        sid=client.post('/v1/sessions',json=dict(child_id='child-primary-4',client_action_id='intake-session')).json()['session_id']
        turn=client.post(f'/v1/sessions/{sid}/agent-turn',json=dict(transcript=utterance,
            cloud_text_allowed=True,client_action_id='intake-utterance')).json()
        assert turn['action']['type']=='add_'+kind+'_batch'
        turn_id=turn['agent_turn_id']
        repo=client.app.state.repository
        db=repo.database
        trigger=("UPDATE OF result_json ON agent_step WHEN NEW.status='completed'" if fault=='receipt'
                 else f"INSERT ON {table} WHEN NEW.subject='数学'")
        with db.connect() as c:
            c.execute(f"CREATE TRIGGER fail_intake BEFORE {trigger} BEGIN SELECT RAISE(ABORT,'intake interruption'); END")
            c.commit()
        with pytest.raises(sqlite3.IntegrityError,match='intake interruption'):
            client.post(f"/v1/agent-turns/{turn_id}/execute")
        with db.connect() as c:
            assert c.execute(f'SELECT count(*) FROM {table} WHERE session_id=?',(sid,)).fetchone()[0]==0
            assert c.execute('SELECT agent_step.status FROM agent_step JOIN agent_plan USING (plan_id) WHERE agent_turn_id=?',(turn_id,)).fetchone()[0] in ('planned','failed')
            c.execute('DROP TRIGGER fail_intake')
            c.commit()
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True) as client:
        path=f'/v1/agent-turns/{turn_id}/execute'
        first=client.post(path)
        assert first.status_code==200 and first.json()['execution']['result']['count']==2
        assert client.post(path).json()==first.json()
        with client.app.state.repository.database.connect() as c:
            rows=c.execute(f'SELECT subject FROM {table} WHERE session_id=?',(sid,)).fetchall()
            assert sorted(r[0] for r in rows)==sorted(['语文','数学']*(2 if kind=='recall' else 1))
        assert len(gateway.requests)==1


def test_recall_and_review_retries_cannot_echo_another_childs_record(tmp_path):
    db=Database(tmp_path/'isolation.db')
    db.initialize()
    repo=StudyRepository(db)
    repo.seed_family()
    first=repo.start_session('child-primary-4','first-session')['session_id']
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='classroom_recall' WHERE session_id=?",(first,))
        c.commit()
    repo.add_recall(first,'数学','今天复习了小数','same-recall-key')
    with db.connect() as c:
        inferred=c.execute("SELECT recall_id FROM classroom_recall WHERE record_kind!='child_statement'").fetchone()[0]
    repo.review_recall(first,inferred,'reject','same-review-key')
    with db.connect() as c:
        c.execute("UPDATE daily_session SET status='completed',state='completed' WHERE session_id=?",(first,))
        c.commit()
    second=repo.start_session('child-junior-3','second-session')['session_id']
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='classroom_recall' WHERE session_id=?",(second,))
        c.commit()
    with pytest.raises(PlanInputError):
        repo.add_recall(second,'物理','今天学习了电路','same-recall-key')
    with pytest.raises(PlanInputError):
        repo.review_recall(second,inferred,'reject','same-review-key')


@pytest.mark.parametrize('kind', ['homework', 'recall'])
def test_client_cannot_report_saved_without_the_original_intake_receipt(tmp_path, kind):
    utterance = '数学做练习册第二页二十分钟' if kind == 'homework' else '今天数学学了长方形面积'
    task = (dict(subject='数学', title='做练习册第二页', expected_minutes=20) if kind == 'homework'
            else dict(subject='数学', summary='学了长方形面积'))
    gateway = Planner(kind + '.add', task, utterance)
    with client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True) as client:
        sid = client.post('/v1/sessions', json=dict(
            child_id='child-primary-4', client_action_id='single-session')).json()['session_id']
        turn = client.post(f'/v1/sessions/{sid}/agent-turn', json=dict(
            transcript=utterance, cloud_text_allowed=True, client_action_id='single-utterance')).json()
        assert turn['runtime_capability'] == kind + '.add'
        uri = f"/v1/agent-turns/{turn['agent_turn_id']}"
        premature = client.put(uri + '/outcome', json={
            'final_response': '两项都保存了。', 'tool_status': 'completed'})
        assert premature.status_code == 422
        saved = client.post(uri + '/execute').json()['execution']
        assert saved['result']['subject'] == '数学'
        late = client.put(uri + '/outcome', json={
            'final_response': '还没有保存。', 'tool_status': 'failed'})
        assert late.status_code == 200
        assert late.json()['tool_status'] == 'completed'
        assert late.json()['response_text'] == saved['response_text']
        assert client.post(uri + '/execute').json()['execution'] == saved
