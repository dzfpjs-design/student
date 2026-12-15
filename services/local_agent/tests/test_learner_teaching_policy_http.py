"""A child who reported help gets a scaffold when the same lesson resumes."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.model_gateway import ModelGateway
from test_tutor_teaching_notes_http import ask, switch
from test_realtime_native_curriculum import KEY


def follow(client,sid,previous,words,key):
    from test_realtime_native_curriculum import native_voice,propose,signed_post
    root='/v1/sessions/'+sid
    identity=native_voice(client,root,key,words,child='child-primary-4')
    dispatch=propose(client,root,identity,'learning.explain',{
        'subject':'数学','question_source':'spoken_request','question_relation':'followup','support_level':6})['client_dispatch']
    assert signed_post(client,root,'client',{**identity,'phase':'claim','dispatch_id':dispatch['dispatch_id']})['status']=='claimed'
    payload={'source_turn_id':previous['turn_id'],'question':words,'client_action_id':dispatch['turn']['action']['tutor_request_action_id']}
    return client.post(root+'/tutor-followup',json=payload)


@pytest.mark.parametrize("case", ['normal', 'retry_demo', 'double_prompt', 'guided_leak', 'reject_task', 'uncertain',
                                  'inline', 'repair_transfer', 'reject_transfer', 'invalid_transfer',
                                  'switch_transfer'])
def test_childs_assisted_step_changes_real_ordinary_lesson_after_restart(tmp_path, case):
    invalid_first_demo, rejected_task = case == 'retry_demo', case in ('reject_task', 'reject_transfer')
    generators = []
    guided_attempts = []
    guided_reviews = []
    wires = []
    words = '这道题是妈妈教了我才写的。'
    note = dict(topic='路程如何平均分', observed=words, move='先看一份是哪段路',
                uncertainty='还要核对独立列式', next_check='请孩子独立列式，并解释为什么选择这个除数')
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'state.db', session_token='synthetic',
        model_provider='deepseek', model_base_url='https://school.example/v1', model_api_key='synthetic-household-token',
        model_name='deepseek-v4.1-flash', unified_deepseek=True, maintenance_enabled=False,
        native_launch_attestation_key=KEY, agent_runtime_enabled=True)

    async def respond(req):
        messages = json.loads(req.content)['messages']
        wires.append(req.content.decode())
        if '你核对的是示范' in messages[0]['content'] or '你核对一次未揭晓' in messages[0]['content']:
            result = {'verdict':'correct','confidence':'medium' if case == 'uncertain' else 'high',
                      'task':'1','answer':'1'}
            if '你核对的是示范' in messages[0]['content'] and case in (
                    'inline', 'uncertain', 'repair_transfer', 'reject_transfer', 'invalid_transfer', 'switch_transfer'):
                goal = json.loads(messages[1]['content'])['新题参考资料']
                assert '路程如何平均分' in goal['待核目标'] and goal['年级']
                result['independent_check'] = {
                    'given': '小月走了800米，用了4分钟。' if case == 'inline' else '小月走了920米，用了4分钟。',
                    'task': '求每分钟走多少米，只列式。' if case != 'invalid_transfer' else '请先列式，再解释为什么。'}
        elif '独立练习审题员' in messages[0]['content']:
            if case == 'switch_transfer':
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                             base_url='http://testserver', headers={'X-HSC-Session':'synthetic'}) as c:
                    changed = await c.post('/v1/sessions/' + current + '/switch-child', json={
                        'target_child_id': 'child-junior-3', 'client_action_id': 'during-transfer-review'})
                    assert changed.status_code == 200
            goal = json.loads(messages[1]['content'])['本次独立检查的目标']
            assert '路程如何平均分' in goal and '刚才在提示下完成的任务' in goal
            assert '三格加起来' not in json.loads(messages[1]['content'])['问题']
            assert '数学核验器' in messages[0]['content']
            result = {'math': {'kind': 'guidance', 'source': 'N1'},
                      'task_check': {'outputs':['一个算式'], 'given':'', 'matches_skill':(
                          not rejected_task and '920' not in req.content.decode()),
                                     'self_contained':True, 'grade_appropriate':True, 'ref':'N1'}}
        elif '撤掉提示' in messages[0]['content']:
            result = {'teaching_move':'independent_attempt','independent_check':{
                'given':'小月走了800米，用了4分钟。','task':'求每分钟走多少米，只列式。'}}
        elif '教学呈现核查员' in messages[0]['content']:
            assert '数学核验器' in messages[0]['content']
            result = {'math': {'kind': 'guidance', 'source': 'N1'},
                      'turn_fit':{'status':'aligned'}, 'applicability':'not_needed', 'reason':'unsuitable'}
            if 'guided_check' in messages[0]['content']:
                evidence = json.loads(messages[1]['content'])
                guided_reviews.append(evidence)
                assert '路程如何平均分' in evidence['本次跟练要解决的困难']
                assert '并解释' not in evidence['本次跟练要解决的困难']
                result['guided_check'] = {
                    'example_ref': 'B1.1', 'task_ref': 'B1.2', 'outputs': ['指认总路程'], 'matches_skill': True,
                    'given': 'B1.1' if '三格合起来就是全部路程' in evidence['passages']['B1.1'] else ''}
        elif '数学核验器' in messages[0]['content']:
            result = {'kind':'guidance', 'source':'1'}
        elif '只追问一个有助澄清意思的问题' in messages[0]['content']:
            result = {'teaching_move':'probe', 'teaching_note':dict(note, topic='三格与总路程',
                      observed='三格加起来才是全部路程。'), 'blackboard': {'title':'再看一下',
                      'segments':[{'narration':'你指哪三格？','blocks':[{'kind':'question','text':'你指哪三格？'}]}]}}
        elif 'guided_step' in messages[0]['content']:
            generators.append(messages)
            guided_attempts.append(True)
            demo = ('每一格代表什么？' if invalid_first_demo and len(guided_attempts) == 1 else
                    '三分钟对应三格一样长的路，每格是一分钟的路程。')
            task = '哪一部分代表全部路程？'
            if case == 'double_prompt' and len(guided_attempts) == 1:
                task = '请你写这一步：1000÷5，然后跟我说说，这里的5表示什么？'
            if case == 'guided_leak' and len(guided_attempts) == 1:
                demo = '三格合起来就是全部路程。'
            if len(guided_attempts) == 2:
                assert '不让孩子先照写' in messages[-1]['content']
            result = {'guided_step': {'demonstration': demo, 'task': task}}
        else:
            generators.append(messages)
            speech = '我们先画三个一样大的格子。每一格代表几分钟？'
            result = {'teaching_move':'explain_step', 'teaching_note': note, 'blackboard': {'title':'时间格',
                'segments':[{'narration': speech, 'blocks':[{'kind':'question','text':'每格代表什么？'}]}]}}
        return httpx.Response(200, json={'choices':[{'message': {'content': json.dumps(result, ensure_ascii=False)},
                                                    'finish_reason':'stop'}]})

    def launch():
        gateway = ModelGateway(settings, transport=httpx.MockTransport(respond))
        return TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1',35210),
                          headers={'X-HSC-Session':'synthetic'})

    with launch() as client:
        parent = client.post('/v1/parent/setup', json={'pin':'3297'}).json()['parent_token']
        client.put('/v1/parent/privacy', headers={'X-HSC-Parent':parent}, json={'cloud_model_text_allowed':True,
                   'cloud_audio_allowed':True}).raise_for_status()
        sid = client.post('/v1/sessions', json={'child_id':'child-primary-4','client_action_id':'start-pacing'}).json()['session_id']
        first = ask(client, sid, '数学', '路程怎么平均分？'+words, 'state-policy-first')
        assert 'learner_teaching_policy' not in first['output_envelope']
        other = switch(client, sid, 'child-junior-3', 'state-policy-away')
    with launch() as client:
        unrelated = ask(client, other, '数学', '开始上数学课', 'state-policy-other')
        assert 'learner_teaching_policy' not in unrelated['output_envelope']
        current = switch(client, other, 'child-primary-4', 'state-policy-back')
        if case == 'normal':
            repo = client.app.state.repository
            repo.transition(current,'check_in','classroom_recall','开始学习','reopened-check-in')
            repo.add_recall(current,'数学','课堂讲过四边形面积。','reopened-class-recall')
        resumed = ask(client, current, '数学', '开始上数学课', 'state-policy-reopened')
        applied = resumed['output_envelope']['learner_teaching_policy']
        assert applied['action'] == 'scaffold' and len(applied['basis']) == 64
        assert '三分钟对应三格' in resumed['answer']
        assert len(guided_attempts) == (2 if case in {'retry_demo', 'double_prompt', 'guided_leak'} else 1)
        assert len(guided_reviews) == (2 if case == 'guided_leak' else 1)
        assert '1000÷5' not in resumed['answer'] and '三格合起来就是全部路程' not in resumed['answer']
        assert applied['basis'] not in json.dumps(generators[-1])
        assert ask(client,current,'数学','开始上数学课','state-policy-reopened')['turn_id'] == resumed['turn_id']
        assert resumed['output_envelope']['teaching_move'] == 'guided_attempt'
        assert '先用一个图示' in generators[-1][0]['content']
        assert '四边形面积' not in json.dumps(generators[-1],ensure_ascii=False)
        before = len(wires)
        practice = follow(client, current, resumed, '三格加起来才是全部路程。', 'guided-correct')
        if case == 'switch_transfer':
            assert practice.status_code == 409 and len(wires) - before == 2
            with client.app.state.repository.database.connect() as c:
                assert not c.execute("SELECT 1 FROM tutor_turn WHERE answer LIKE '%920米%' OR question LIKE '%三格加起来%'").fetchone()
                assert not c.execute("SELECT 1 FROM model_call WHERE status NOT IN ('failed', 'completed')").fetchone()
            return
        assert practice.status_code == 200, practice.text
        practice = practice.json()
        env = practice['output_envelope']
        assert '920米' not in json.dumps(practice, ensure_ascii=False)
        if case in ('inline', 'repair_transfer', 'reject_transfer', 'invalid_transfer', 'normal'):
            assert len(wires) - before == dict(inline=2, repair_transfer=4, reject_transfer=4,
                                                invalid_transfer=3, normal=3)[case]
        assert 'independent_practice_result' not in env
        if case == 'uncertain':
            assert env['guided_practice_result']['status'] == 'uncertain'
            assert 'practice_target_note' not in env
            with client.app.state.repository.database.connect() as c:
                pending = list(c.execute("""SELECT note_id FROM lesson_teaching_note
                    WHERE child_id=? AND is_pending=1 AND superseded_by IS NULL""", ('child-primary-4',)))
                assert [r[0] for r in pending] == [resumed['output_envelope']['guided_target_note']]
            return
        assert env['guided_practice_result']['status'] == 'correct'
        assert 'next_review_at' not in env['guided_practice_result']
        if rejected_task:
            assert '800' not in practice['answer'] and '跟着示范' in practice['answer']
            assert env['presentation_origin'] == 'checked_guided_feedback'
            assert 'teaching_move' not in env and 'practice_target_note' not in env
        else:
            assert '800' in practice['answer'] and env['teaching_move'] == 'independent_attempt'
            assert env['practice_target_note'] == resumed['output_envelope']['guided_target_note']
    with launch() as client:
        from home_study_agent.learner_state import project_learner_state
        def skill():
            with client.app.state.repository.database.connect() as c:
                return project_learner_state(c, child_id='child-primary-4', subject='数学')['skills'][0]
        assert skill()['counts']['independent_correct'] == 0
        guided = skill()
        assert guided['counts']['guided_correct'] == 1
        assert guided['next_action'] == 'vary' and not guided['next_review_at']
        assert guided['method_observations'][-1]['ref'] == 'tutor:'+practice['turn_id']
        assert guided['independence'] == 'not_demonstrated'
        if rejected_task:
            from home_study_agent.tutor_followup_source import snapshot
            with client.app.state.repository.database.connect() as c:
                source = snapshot(c, session_id=current, child_id='child-primary-4', turn_id=practice['turn_id'])
                assert 'independent_task' not in source and 'guided_task' not in source
                assert source['answer'] == practice['answer']
            return
        reply = follow(client, current, practice, '800÷4。', 'guided-independent')
        assert reply.status_code == 200, reply.text
        assert reply.json()['output_envelope']['independent_practice_result']['next_review_at']
        assert skill()['counts']['independent_correct'] == 1
    with launch() as client:
        from home_study_agent.teaching_notes import check_goal, source_current
        with client.app.state.repository.database.connect() as c:
            saved, = c.execute("""SELECT content_json,note_id FROM lesson_teaching_note
                                  WHERE child_id=? AND is_pending=1 AND superseded_by IS NULL""",
                               ('child-primary-4',)).fetchall()
        goal = check_goal(json.loads(saved[0]))
        assert '只列式' in goal and '解释为什么选择这个除数' in goal and '尚未核对' in goal
        if case in ('normal', 'inline', 'repair_transfer'):
            opening = resumed['output_envelope']
            followup = reply.json()['output_envelope']
            assessment_id = env['guided_practice_result']['assessment_request_id']
            assert (assessment_id == env['request_id']) == (case == 'inline')
            assert followup['independent_practice_result']['assessment_request_id'] == followup['request_id']
            ids = [first['output_envelope']['request_id'],
                   opening['request_id'], opening['example_quality']['review_request_id'], assessment_id,
                   env['request_id'], env['example_quality']['review_request_id'], followup['request_id']]
            if case == 'inline':
                ids.pop(3)
            assert len(set(ids)) == len(ids) and not any(i in payload for payload in wires for i in ids)
            with client.app.state.repository.database.connect() as c:
                def positives():
                    projected = project_learner_state(c, child_id='child-primary-4', subject='数学')
                    return sum(s['counts']['independent_correct'] for s in projected['skills'])

                def resumable():
                    return source_current(c, child_id='child-primary-4', note_id=saved[1])

                assert positives() == 1
                assert resumable()
                for key in ids:
                    c.execute('SAVEPOINT retract_one')
                    c.execute("UPDATE model_call SET status='failed' WHERE call_id=?", (key,))
                    assert positives() == 0
                    assert not resumable()
                    c.execute('ROLLBACK TO retract_one')
                    c.execute('RELEASE retract_one')
                assert positives() == 1
                assert resumable()
                c.execute("""UPDATE model_call SET context_manifest_json=json_set(context_manifest_json,
                          '$.candidate_request_id',?) WHERE call_id=?""",
                          (opening['request_id'], env['example_quality']['review_request_id']))
                assert positives() == 0
                assert not resumable()
