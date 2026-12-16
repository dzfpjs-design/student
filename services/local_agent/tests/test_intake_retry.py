"""A child's new request to retry, not a manual replay of the old HTTP request."""
from time import time_ns

import pytest
from home_study_agent.voice_capture_binding import VoiceCaptureBindingService
from test_app import client_for
from test_cloud_first_agent import Planner


CHILD = 'child-primary-4'


def setup_intake(kind, batch=True):
    if kind=='homework':
        items=[dict(subject='语文',title='读第三课',expected_minutes=10),
               dict(subject='数学',title='做练习册第二页',expected_minutes=20)]
        phrase = ('语文读第三课十分钟，' if batch else '')+'数学做练习册第二页二十分钟'
    else:
        items=[dict(subject='语文',summary='讲了写景'),dict(subject='数学',summary='学了长方形面积')]
        phrase = '今天'+('语文讲了写景，' if batch else '')+'数学学了长方形面积'
    return Planner(kind+('.add_batch' if batch else '.add'), {'items':items} if batch else items[-1], phrase), phrase


def start(client, child=CHILD):
    return client.post('/v1/sessions',json={'child_id':child,'client_action_id':'session-'+child}).json()['session_id']


def request(client,sid,key,words,voice=False):
    key='intake-test-'+key
    payload=dict(transcript=words,client_action_id=key,cloud_text_allowed=True)
    if voice:
        service=VoiceCaptureBindingService(client.app.state.repository.database)
        service.begin_realtime(sid,key,'agent_command',{'child_id':CHILD},model_version='synthetic-asr')
        spoken=service.complete_realtime(sid,key,words)
        payload.update(voice_input_id=spoken['voice_input_id'],client_action_id='realtime-'+spoken['voice_input_id'])
    result=client.post(f'/v1/sessions/{sid}/agent-turn',json=payload)
    assert result.status_code==200,result.text
    return result.json()


def execute(client, turn):
    return client.post('/v1/agent-turns/'+turn['agent_turn_id']+'/execute')


def fail(client,turn):
    db=client.app.state.repository.database
    with db.connect() as c:
        c.execute("""CREATE TRIGGER interrupt_intake BEFORE UPDATE OF result_json ON agent_step
            WHEN NEW.status='completed' BEGIN SELECT RAISE(ABORT,'failed to save the receipt'); END""")
        c.commit()
    assert execute(client,turn).status_code==500
    with db.connect() as c:
        c.execute('DROP TRIGGER interrupt_intake')
        c.commit()


@pytest.mark.parametrize('kind', ['homework','recall'])
@pytest.mark.parametrize('batch', [True,False])
def test_spoken_retry_restores_exact_payload_and_durable_receipts(tmp_path, kind, batch):
    gateway,phrase=setup_intake(kind,batch)
    def launch():
        return client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True,raise_server_exceptions=False)
    with launch() as client:
        sid=start(client)
        turn=request(client,sid,'first',phrase,voice=True)
        assert turn['runtime_capability']==kind+('.add_batch' if batch else '.add')
        fail(client,turn)
    with launch() as client:
        retry=request(client,sid,'again','重试',voice=True)
        assert retry['runtime_capability']==turn['runtime_capability']
        assert retry['action']['local_only'] and not retry['action']['cloud_transmission_allowed']
        result=execute(client,retry)
        assert result.status_code==200,result.text
        saved=result.json()['execution']
        assert '已' in saved['response_text'] and '保存' in saved['response_text']
        for item in (turn, retry):
            replay=execute(client,item).json()['execution']
            assert replay['result']==saved['result']
        after=request(client,sid,'done','请再试一次')
        assert after['runtime_capability']=='conversation.respond'
        assert '已经保存' in execute(client,after).json()['execution']['response_text']
        table='homework_item' if kind=='homework' else 'classroom_recall'
        with client.app.state.repository.database.connect() as c:
            rows=list(c.execute(f'SELECT subject FROM {table} WHERE session_id=?',(sid,)))
            assert len(rows)==(2 if batch else 1)*(1 if kind=='homework' else 2)
        assert len(gateway.requests)==1


def test_retry_after_second_rollback_preserves_one_request(tmp_path):
    gateway, phrase=setup_intake('homework')
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True,raise_server_exceptions=False) as client:
        sid=start(client)
        original=request(client,sid,'first',phrase)
        fail(client,original)
        retry=request(client,sid,'second','请重试刚才的作业')
        fail(client,retry)
        third=request(client,sid,'third','再试一次')
        assert execute(client,third).json()['execution']['result']['count']==2
        assert execute(client,original).json()['execution']['result']['count']==2
        with client.app.state.repository.database.connect() as c:
            assert c.execute('SELECT count(*) FROM homework_item WHERE session_id=?',(sid,)).fetchone()[0]==2
        assert len(gateway.requests)==1


@pytest.mark.parametrize('change',['changed_subject','stage','other_child','no_receipt','forged_failure','new_homework','new_request'])
def test_spoken_retry_does_not_apply_an_unknown_stale_or_other_child_request(tmp_path,change):
    gateway, phrase=setup_intake('homework')
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True,raise_server_exceptions=False) as client:
        sid=start(client)
        turn=request(client,sid,'first',phrase)
        repo=client.app.state.repository
        if change=='forged_failure':
            assert client.put('/v1/agent-turns/'+turn['agent_turn_id']+'/outcome',
                json={'tool_status':'failed','final_response':'失败','tool_error_code':'IntegrityError'}).status_code==200
        elif change!='no_receipt':
            fail(client,turn)
        if change=='new_homework':
            repo.add_homework(sid,'英语','读单词',10,'written',None,None,None,None,None,'separate')
        with repo.database.connect() as c:
            if change=='stage':
                c.execute("UPDATE daily_session SET state='classroom_recall' WHERE session_id=?",(sid,))
            elif change=='changed_subject':
                c.execute("""UPDATE agent_step SET arguments_json=json_set(arguments_json,'$.items[0].subject','英语')
                           WHERE capability_name='homework.add_batch'""")
            elif change=='other_child':
                c.execute("UPDATE daily_session SET status='completed' WHERE session_id=?",(sid,))
            c.commit()
        if change=='other_child':
            sid=start(client,'child-junior-3')
        if change=='new_request':
            request(client,sid,'wrong-kind','重试刚才的课堂回顾')
        retry=request(client,sid,'retry','重试刚才的作业')
        assert retry['runtime_capability']=='conversation.respond'
        assert '没有再写入' in execute(client,retry).json()['execution']['response_text']
        assert len(gateway.requests)==1
        with repo.database.connect() as c:
            assert c.execute('SELECT count(*) FROM homework_item').fetchone()[0]==int(change=='new_homework')


def test_late_dispatch_cannot_supersede_an_intervening_voice_or_save_again(tmp_path):
    gateway, phrase=setup_intake('homework')
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True,raise_server_exceptions=False) as client:
        sid=start(client)
        original=request(client,sid,'first',phrase)
        fail(client,original)
        retry=request(client,sid,'accepted','重试')
        assert retry['runtime_capability']=='homework.add_batch'
        newer=request(client,sid,'newer','重试')
        assert newer['runtime_capability']=='conversation.respond'
        for old in (original,retry):
            assert execute(client,old).status_code==409
        assert len(gateway.requests)==1
        with client.app.state.repository.database.connect() as c:
            assert c.execute('SELECT count(*) FROM homework_item').fetchone()[0]==0


@pytest.mark.parametrize('when', ['before_request','after_request'])
def test_retry_rechecks_the_original_voice_before_writing(tmp_path, when):
    gateway, phrase=setup_intake('homework')
    with client_for(tmp_path,model_gateway=gateway,agent_runtime_enabled=True,raise_server_exceptions=False) as client:
        sid=start(client)
        original=request(client,sid,'first',phrase,voice=True)
        fail(client,original)
        if when=='after_request':
            retry=request(client,sid,'second','重试',voice=True)
            assert retry['runtime_capability']=='homework.add_batch'
        db=client.app.state.repository.database
        with db.connect() as c:
            c.execute("UPDATE voice_input SET transcript='改过的原话' WHERE voice_input_id=?",
                      (original['action']['voice_input_id'],))
            c.commit()
        if when=='after_request':
            assert execute(client,retry).status_code==409
        else:
            retry=request(client,sid,'second','重试',voice=True)
            assert retry['runtime_capability']=='conversation.respond'
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM homework_item').fetchone()[0]==0
        assert len(gateway.requests)==1


def test_spoken_retry_does_not_replay_or_undo_a_saved_homework_edit(tmp_path):
    gateway, phrase = setup_intake('homework')
    def launch():
        return client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True, raise_server_exceptions=False)
    with launch() as client:
        sid = start(client)
        uri = f'/v1/sessions/{sid}'
        for prev, new in [('check_in', 'classroom_recall'), ('classroom_recall', 'homework_capture')]:
            if prev == 'classroom_recall':
                assert client.post(uri + '/recalls/none', json={'client_action_id': 'no-recalls'}).status_code == 200
            assert client.post(uri + '/transition', json=dict(expected_state=prev, target_state=new,
                reason='ready', client_action_id='move-' + new)).status_code == 200
        first = request(client, sid, 'first', phrase, voice=True)
        fail(client, first)
        retry = request(client, sid, 'second', '重试', voice=True)
        response = execute(client, retry).json()['execution']
        assert '数学20分钟' in response['response_text']
        item_id = response['result']['items'][1]['homework_id']
        edited = client.put(uri + '/homework/' + item_id, json=dict(subject='数学', title='改成第三页',
            expected_minutes=40, client_action_id='correct-homework'))
        assert edited.status_code == 200
    with launch() as client:
        for old in [first, retry]:
            assert execute(client, old).status_code == 409
            for status in ['completed', 'failed']:
                late = client.put('/v1/agent-turns/' + old['agent_turn_id'] + '/outcome', json={
                    'final_response': '已保存数学20分钟。', 'tool_status': status})
                assert late.status_code == 422
        repeated = request(client, sid, 'third', '再试一次', voice=True)
        assert repeated['runtime_capability'] == 'conversation.respond'
        assert '不一致' in execute(client, repeated).json()['execution']['response_text']
        with client.app.state.repository.database.connect() as c:
            assert c.execute("SELECT count(*) FROM homework_item").fetchone()[0] == 2
            item = c.execute("SELECT title, expected_minutes FROM homework_item WHERE homework_id=?", (item_id,)).fetchone()
            assert tuple(item) == ('改成第三页', 40)
        assert len(gateway.requests) == 1


@pytest.mark.parametrize('kind,fault', [
    ('homework','missing'), ('recall','missing'), ('homework','cancelled'), ('recall','cancelled'),
    ('homework','other_child'), ('recall','receipt_swapped'), ('homework','corrupt_receipt')])
def test_stale_intake_receipt_cannot_claim_success_or_recreate_lost_items(tmp_path, kind, fault):
    gateway, phrase = setup_intake(kind)
    with client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True, raise_server_exceptions=False) as client:
        sid = start(client)
        first = request(client, sid, 'first', phrase, voice=True)
        assert execute(client, first).status_code == 200
        db = client.app.state.repository.database
        table = 'homework_item' if kind == 'homework' else 'classroom_recall'
        with db.connect() as c:
            if fault == 'missing':
                c.execute(f"DELETE FROM {table} WHERE subject='数学'")
            elif fault == 'cancelled':
                if kind == 'homework':
                    c.execute("UPDATE homework_item SET status='cancelled' WHERE subject='数学'")
                else:
                    c.execute("UPDATE classroom_recall SET confirmation_status='rejected' WHERE subject='语文'")
            elif fault == 'other_child':
                c.execute("UPDATE homework_item SET child_id=(SELECT child_id FROM child_profile WHERE child_id!=? LIMIT 1)",
                          (CHILD,))
            elif fault == 'corrupt_receipt':
                c.execute("UPDATE agent_step SET result_json='{}'")
            else:
                c.execute("""UPDATE agent_step SET result_json=json_set(result_json, '$.result.items[1]',
                    json_extract(result_json,'$.result.items[0]'))""")
            before = list(c.execute(f'SELECT * FROM {table} ORDER BY rowid'))
            c.commit()
        assert execute(client, first).status_code == 409
        repeated = request(client, sid, 'second', '再试一次', voice=True)
        assert repeated['runtime_capability'] == 'conversation.respond'
        assert '不一致' in execute(client, repeated).json()['execution']['response_text']
        with db.connect() as c:
            assert list(c.execute(f'SELECT * FROM {table} ORDER BY rowid')) == before
        assert len(gateway.requests) == 1


@pytest.mark.parametrize('when',['before_request','after_request'])
def test_completed_newer_command_supersedes_retry_before_its_agent_turn_exists(tmp_path, when):
    gateway, phrase = setup_intake('homework')
    with client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True, raise_server_exceptions=False) as client:
        sid = start(client)
        original = request(client, sid, 'first', phrase, voice=True)
        fail(client, original)
        if when == 'after_request':
            retry = request(client, sid, 'second', '重试', voice=True)
            assert retry['runtime_capability'] == 'homework.add_batch'
        db = client.app.state.repository.database
        path = f'/v1/sessions/{sid}/voice/realtime'
        assert client.post(path + '/begin', json={
            'client_action_id': 'cancel-intake', 'capture_reference': {'child_id': CHILD, 'question_reference': None},
            'model_label': 'synthetic-asr', 'captured_at_ms': time_ns() // 1_000_000}).status_code == 200
        assert client.post(path + '/complete', json={
            'client_action_id': 'cancel-intake', 'transcript': '不要录了'}).status_code == 200
        if when == 'after_request':
            assert execute(client, retry).status_code == 409
        else:
            retry = request(client, sid, 'second', '重试', voice=True)
            assert retry['runtime_capability'] == 'conversation.respond'
        assert execute(client, original).status_code == 409
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM homework_item').fetchone()[0] == 0
        assert len(gateway.requests) == 1


@pytest.mark.parametrize('delayed', [True, False])
def test_confirmation_of_already_saved_records_is_stale_if_the_record_changes(tmp_path, delayed):
    gateway, phrase = setup_intake('recall', batch=False)
    with client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True, raise_server_exceptions=False) as client:
        sid = start(client)
        first = request(client, sid, 'first', phrase)
        assert execute(client, first).status_code == 200
        ack = request(client, sid, 'again', '请重试刚才的课堂回顾')
        assert '已经保存' in ack['response_text']
        if not delayed:
            assert execute(client, ack).status_code == 200
        with client.app.state.repository.database.connect() as c:
            c.execute("UPDATE classroom_recall SET summary='改为正方形面积' WHERE record_kind='child_statement'")
            c.commit()
        for old, key, words in [(first, 'first', phrase), (ack, 'again', '请重试刚才的课堂回顾')]:
            assert execute(client, old).status_code == 409
            reread = request(client, sid, key, words)
            assert '不一致' in reread['response_text']
            assert reread['action']['type'] == 'none'
            late = client.put('/v1/agent-turns/' + old['agent_turn_id'] + '/outcome', json={
                'final_response': '刚才已保存。', 'tool_status': 'completed'})
            assert late.status_code == 422
        assert len(gateway.requests) == 1
