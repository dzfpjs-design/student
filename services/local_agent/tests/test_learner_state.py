import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from home_study_agent.learner_state import project_learner_state
from home_study_agent.mistake_book import MistakeBookService
from test_mastery_evidence_replay import CHILD, OTHER, ITEM, SECOND, flow
from test_proactive_practice import classroom, normal_provider_owner, run
from test_mistake_cloud_learning import world
from test_shared_teaching_note_store import lesson_db, connect, turn, put


def test_real_independent_task_cross_child_window_and_withdrawal(flow):
    db, learning, sid, clock = flow
    wrong = learning.submit_diagnostic(sid, ITEM, '0', 'wrong')
    learning.submit_diagnostic(sid, SECOND, '42', 'correct')
    with db.connect() as c:
        c.row_factory = None
        cursor = c.execute('SELECT 1 UNION ALL SELECT 2')
        assert cursor.fetchone() == (1,)
        state = project_learner_state(c, child_id=CHILD, session_id=sid, subject='数学')
        assert cursor.fetchone() == (2,) and c.row_factory is None and not c.in_transaction
        skill, = state['skills']
        assert skill['state'] == 'mixed' and skill['counts']['distinct_tasks'] == 2
        assert skill['counts']['independent_correct'] == skill['counts']['incorrect'] == 1
        assert skill['transfer'] == skill['retention'] == 'unverified'
        assert not project_learner_state(c, child_id=OTHER, session_id=sid)['skills']
        assert not project_learner_state(c, child_id=CHILD, subject='英语')['skills']
        assert not project_learner_state(c, child_id=CHILD, since=clock[0]+timedelta(days=1))['skills']
        assert not project_learner_state(c, child_id=CHILD, as_of=clock[0]-timedelta(seconds=1))['skills']
    book = MistakeBookService(db)
    mid = book.capture_from_attempt(wrong)['mistake_id']
    book.confirm(mid, CHILD, 'exclude', 'exclude')
    with db.connect() as c:
        after = project_learner_state(c, child_id=CHILD, session_id=sid, subject='数学')
        assert after['source_version'] != state['source_version']
        assert after['skills'][0]['state'] == 'independent_once'
        assert after['skills'][0]['counts']['incorrect'] == 0


@pytest.mark.parametrize('last_assisted',[False,True])
def test_solved_and_assisted_answers_on_same_course_are_distinguished_after_reopen(classroom,last_assisted):
    db, _, _, service, (scope, _) = classroom
    items = run(service.generate(**scope, client_action_id='generate'))['items']
    for i,(item, answer) in enumerate(zip(items, ['3','6','17'])):
        run(service.answer(**scope, item_id=item['item_id'], answer=answer, assisted=(i==1 or i==2 and last_assisted), client_action_id=f'ans{i}'))
    with sqlite3.connect(db.path) as c:
        skills = project_learner_state(c, child_id='student', session_id='a', subject='数学')['skills']
        assert sum(s['counts']['assisted'] for s in skills) == 1 + int(last_assisted)
        assert sum(s['counts']['independent_correct'] for s in skills) == 1
        assert sum(s['counts']['graded_incorrect'] for s in skills) == 1
        assert sum(s['counts']['assisted_correct'] for s in skills) == 1
        assert sum(s['counts']['assisted_incorrect'] for s in skills) == int(last_assisted)
        assert sum(s['counts']['graded_correct'] for s in skills) == 2
        assert all(s['node_id'] and not s['mastery_claim_allowed'] for s in skills)
        before = {ref for s in skills for ref in s['evidence_refs']}
        assert len(before) == 3
        c.execute("UPDATE proactive_practice_item SET answer='tampered' WHERE item_id=?", (items[0]['item_id'],))
        changed = project_learner_state(c,child_id='student')['skills']
        assert 'course:'+items[0]['item_id'] not in {r for s in changed for r in s['evidence_refs']}
        assert c.in_transaction
        c.rollback()


def test_note_only_self_correction_is_observed_not_scored_and_consent_is_rechecked(lesson_db):
    at = datetime.now(timezone.utc) - timedelta(days=1)
    with connect(lesson_db) as c:
        turn(c,'earlier','old','我自己发现把除数写反了，改成了路程除以时间。')
        c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id='earlier'",(at.isoformat(),))
        note = put(c,'earlier','old','单位量的列式','我自己发现把除数写反了，改成了路程除以时间')
        assert note
        c.execute("UPDATE daily_session SET status='completed' WHERE session_id='old'")
    with connect(lesson_db) as c:
        state = project_learner_state(c,child_id='student-a',session_id='old')
        skill, = state['skills']
        assert skill['counts']['reported_self_correction'] == 1
        assert skill['note_ids'] == [note] and skill['state'] == 'observed_only'
        assert skill['independence'] == 'not_demonstrated' and skill['transfer'] == 'unverified'
        c.execute("UPDATE privacy_preference SET cloud_model_text_allowed=0")
        assert project_learner_state(c,child_id='student-a')['skills'] == []
        assert c.in_transaction


def seal_turn(c, tid, at, answer, fields):
    """Persist the same versioned, consent-bound source proof as an admitted Tutor turn."""
    from home_study_agent.ordinary_learning_text_projection import TUTOR_KEY, _hash, _privacy, _tutor_version
    call_id = 'call-' + tid
    row = c.execute('SELECT * FROM tutor_turn WHERE turn_id=?',(tid,)).fetchone()
    env = dict(json.loads(row['output_envelope_json']), **fields, request_id=call_id)
    c.execute('UPDATE tutor_turn SET created_at=?,answer=?,output_envelope_json=? WHERE turn_id=?',
              (at.isoformat(),answer,json.dumps(env),tid))
    row = c.execute('SELECT * FROM tutor_turn WHERE turn_id=?',(tid,)).fetchone()
    identity = dict(purpose='tutor_hint_level_6',prompt_version='test',policy_version='p1',knowledge_version=None)
    transform = {'transmitted':True,'raw_audio_or_video':False}
    proof = {'version':1,'policy':'actual_tutor_text_source_v1','tutor_turn_id':tid,'call_id':call_id,
             'child_id':row['child_id'],'session_id':row['session_id'],'subject':row['subject'],
             'source_sha256':_tutor_version(row),'privacy':_privacy(c),'model_identity':identity,
             'admitted_privacy_sha256':_hash(transform)}
    c.execute("""INSERT INTO model_call(call_id,request_id,session_id,child_id,purpose,provider,model,status,input_chars,
     prompt_version,context_manifest_json,risk_level,provider_preference,policy_version,created_at)
     VALUES(?,?,?,?,'tutor_hint_level_6','test','synth','completed',20,'test',?,'medium','test','p1',?)""",
              (call_id,call_id,row['session_id'],row['child_id'],json.dumps({TUTOR_KEY:proof,'privacy_transform':transform}),at.isoformat()))


@pytest.mark.parametrize(('answer','declared','expected'),[
    ('600米除以8分钟。','correct','independent_correct'),
    ('这题是妈妈教了以后我才写的。我的算式是600÷8。','correct','assisted'),
    ('8分钟除以600米。','incorrect','incorrect')])
def test_prior_step_and_current_receipt_survive_end_of_lesson_and_recheck_source(lesson_db,answer,declared,expected):
    now = datetime.now(timezone.utc)-timedelta(seconds=15)
    with connect(lesson_db) as c:
        turn(c,'orig','old','我不知道用哪个数来除。')
        c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id='orig'",((now-timedelta(days=1)).isoformat(),))
        key = put(c,'orig','old','单位量的列式','我不知道用哪个数来除')
        turn(c,'new-task','new','继续昨天的数学。',consulted=[key])
        seal_turn(c,'new-task',now,'600米走了8分钟，怎样求每分钟走多少米？',
                  {'teaching_move':'independent_attempt','practice_target_note':key})
        turn(c,'reply','new',answer,parent='new-task',consulted=[key])
        seal_turn(c,'reply',now+timedelta(seconds=1),'收到。',
                  {'independent_practice_result':{'source_turn_id':'new-task','status':declared,
                   'confidence':'high','mastery_update_allowed':False}})
        c.execute("UPDATE daily_session SET status='completed' WHERE session_id='new'")
    with connect(lesson_db) as c:
        skill, = project_learner_state(c,child_id='student-a',subject='数学',session_id='new')['skills']
        assert skill['counts'][expected] == 1 and skill['note_ids'] == [key]
        assert skill['evidence_refs'] == ['tutor:reply'] and skill['counts']['distinct_tasks'] == 1
        assert not skill['mastery_claim_allowed']
        c.execute("UPDATE tutor_turn SET answer='已经核对的题目被更换' WHERE turn_id='new-task'")
        assert project_learner_state(c,child_id='student-a',session_id='new')['skills'] == []


def test_parent_confirmed_paper_updates_learning_state_and_reopened_copy(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from home_study_agent.app import create_app
    from home_study_agent.config import Settings
    from test_parent_assisted_pages import LOCAL, BASE, create_reading, start_homework, unlock, A, B
    settings = Settings(data_dir=tmp_path, database_path=tmp_path/'parent-paper.db',
                        maintenance_enabled=False, session_token=LOCAL['X-HSC-Session'])
    with TestClient(create_app(settings),client=('127.0.0.1',4151),headers=LOCAL) as client:
        route, db, generation = start_homework(client)
        sid = route.split('/')[3]
        headers = unlock(client, setup=True)
        preview = create_reading(client, monkeypatch, route, generation, 'state-paper',
                                 items=[('question','1. '+A,False),('question','2. '+B,False)])
        with db.connect() as c:
            assert not project_learner_state(c,child_id=CHILD,session_id=sid)['skills']
        saved = client.post(BASE+'/assisted-pages',headers=headers,json={'session_id':sid,'preview_ids':[preview],
            'subject':'数学','helper':'mother','whole_page_assisted':True,'expected_count':2,
            'expected_question_numbers':[1,2],'client_action_id':'parent-reports-assistance'})
        assert saved.status_code == 200, saved.text
    with sqlite3.connect(settings.database_path) as c:
        state = project_learner_state(c, child_id=CHILD,session_id=sid,subject='数学')
        assert sum(s['counts']['assisted'] for s in state['skills']) == 2
        assert all(s['next_action']=='scaffold' and s['counts']['independent_correct']==0 for s in state['skills'])
        assert all('mother' not in s['summary'] and A not in s['summary'] for s in state['skills'])
        c.execute("UPDATE mistake_learning_card SET status='deleted' WHERE child_id=?",(CHILD,))
        assert not project_learner_state(c,child_id=CHILD, session_id=sid)['skills']


def test_graph_notebook_answer_checks_approved_target_and_runtime_revision(world):
    from test_mistake_cloud_learning import post
    db, service, _, _, sid, _, _, _ = world

    class Matcher:
        version = 'test-graph-one'
        def cache_version(self, *, connection=None):
            return self.version
        def semantic_options(self, graph):
            item = graph['alternatives'][0]
            return [{'ref':'C1','label':item['title']}], {'C1':item['key']}
        def match(self, child_id, source):
            return {'graph_version':self.version, 'status':'matched',
                    'primary':{'key':'graph-main','title':'根的判别式','review_status':'approved','confidence':.99},
                    'prerequisites':[{'key':'graph-prior','title':'平方运算','review_status':'approved',
                                      'relation_review_status':'approved'}],'alternatives':[]}

    service.graph_matcher = matcher = Matcher()
    db.learner_graph_version_reader = matcher.cache_version
    assert post(world,'focus','focus-graph-state').status_code == 200
    first = post(world,'practice','practice-graph-state',count=2).json()['practice_items'][0]
    assert first['graph_target']['title'] == '平方运算'
    item_id = first['practice_item_id']
    answer = post(world,'answer','answer-graph-state',practice_item_id=item_id,utterance='十六，两个不同的实数根。')
    assert answer.status_code == 200, answer.text
    with db.connect() as c:
        child = c.execute('SELECT child_id FROM daily_session WHERE session_id=?',(sid,)).fetchone()[0]
        state = project_learner_state(c, child_id=child, session_id=sid)
        skill, = [s for s in state['skills'] if 'notebook:'+item_id in s['evidence_refs']]
        assert skill['node_id'] == 'graph-prior' and skill['topic']=='平方运算'
        assert skill['transfer'] == 'unverified'
        matcher.version = 'test-graph-revised'
        revised = project_learner_state(c,child_id=child,session_id=sid)
        assert revised['source_version'] != state['source_version']
        assert not any('notebook:'+item_id in s['evidence_refs'] for s in revised['skills'])


def test_delayed_new_task_from_authoritative_review_is_distinct_from_transfer(flow):
    db, learning, sid, clock = flow
    first = learning.submit_diagnostic(sid, ITEM, '90', 'original-independent')
    clock[0] += timedelta(days=3)
    with db.connect() as c:
        task = c.execute("SELECT review_task_id FROM review_task WHERE source_evidence_id=? AND interval_label='48h'",
                         (first['evidence_id'],)).fetchone()[0]
    learning.submit_diagnostic(sid, SECOND, '42','independent-due-review',task)
    with db.connect() as c:
        skill, = project_learner_state(c,child_id=CHILD,subject='数学',as_of=clock[0])['skills']
        assert skill['counts']['independent_distinct_tasks']==2
        assert skill['state']=='delayed_correct' and skill['retention']=='observed_on_due_new_task'
        # The actual due, different task is today's event. Its linked earlier
        # successful response supplies provenance without inflating today's count.
        today, = project_learner_state(c,child_id=CHILD,subject='数学',since=clock[0]-timedelta(hours=1),
                                       as_of=clock[0])['skills']
        assert today['counts']['independent_correct']==1 and today['state']=='delayed_correct'
        assert skill['transfer']=='unverified'


def test_failed_due_task_changes_course_and_parent_guidance_but_does_not_diagnose_forgetting(flow):
    from home_study_agent.course_learning_state import choices, family_view
    from home_study_agent.learner_teaching_policy import family_guidance, strategy
    db, learning, sid, clock = flow
    first = learning.submit_diagnostic(sid, ITEM, '90', 'first-success')
    clock[0] += timedelta(days=3)
    with db.connect() as c:
        task = c.execute("SELECT review_task_id FROM review_task WHERE source_evidence_id=? AND interval_label='48h'",
                         (first['evidence_id'],)).fetchone()[0]
    learning.submit_diagnostic(sid, SECOND, '0', 'different-day-error', task)
    with db.connect() as c:
        skill, = project_learner_state(c,child_id=CHILD,subject='数学',as_of=clock[0])['skills']
        assert skill['signal'] == 'delayed_difficulty' and strategy(skill) == 'reconstruct'
        assert skill['retention'] == 'unverified' and skill['transfer'] == 'unverified'
        assert '隔后换题' in family_guidance(skill)['change']
        goal = dict(node_id=skill['node_id'], title=skill['topic'], cloud_eligible=True)
        focus = choices(c, child_id=CHILD, subject='数学', goals=[goal], as_of=clock[0].isoformat())
        assert focus[0]['strategy'] == 'reconstruct'
        assert '不给公式' in family_view(focus)[0]['instruction']
        from home_study_agent.proactive_course_http import LessonSource
        day = dict(subject='数学', grade='四年级', semester='上册', day_number=2, minutes_per_lesson=20,
                   goals=[goal], review_goals=[], teaching_focus=focus)
        before = LessonSource({}, day)
        assert '不给公式' in before.question()
        assert skill['source_version'] not in str(family_view(focus)) + before.question()
        day['teaching_focus'] = [dict(focus[0],evidence_version='replaced')]
        after = LessonSource({}, day)
        assert after.question() == before.question() and after.action_id != before.action_id
        assert not choices(c, child_id=CHILD, subject='数学', goals=[dict(goal,cloud_eligible=False)])
        window = project_learner_state(c, child_id=CHILD, session_id=sid, since=clock[0]-timedelta(hours=1),
                                      as_of=clock[0], compare_history=True)['skills'][0]
        assert window['counts']['independent_correct'] == 0 and window['counts']['incorrect'] == 1
        assert window['signal'] == skill['signal']


@pytest.mark.parametrize('elapsed',[timedelta(days=1),timedelta(hours=2)])
def test_report_compares_prior_work_without_recounting_it_or_retaining_withdrawn_help(lesson_db,elapsed):
    from home_study_agent.daily_learner_progress import report_progress
    stamp = (datetime.now(timezone.utc)-timedelta(days=1)).replace(hour=4,minute=0)
    with connect(lesson_db) as c:
        for sid, at in [('old', stamp-elapsed), ('new', stamp)]:
            turn(c, sid, sid, '老师帮我写的圆周角证明。')
            c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id=?", (at.isoformat(),sid))
            put(c, sid, sid, '圆周角证明', '老师帮我写的圆周角证明')
            c.execute("""UPDATE daily_session SET started_at=?,ended_at=?,status='completed'
                       WHERE session_id=?""", ((at-timedelta(minutes=1)).isoformat(),
                                                (at+timedelta(minutes=1)).isoformat(),sid))
    with connect(lesson_db) as c:
        progress = report_progress(c, 'student-a', 'new')
        current, = progress['items']
        assert '1 次' in current['observation'] and '2 次' not in current['observation']
        assert '反复' in current['change'] and '那一行' in current['parent_action']
        assert '圆周角证明' not in str(progress['items'])
        c.execute("UPDATE tutor_turn SET answer='记录已订正' WHERE turn_id='old'")
        changed = report_progress(c, 'student-a', 'new')
        assert changed['source_version'] != progress['source_version']
        assert 'change' not in changed['items'][0]
        assert changed['items'][0]['observation'] == current['observation']


def test_prerequisite_probe_requires_current_relation_and_actual_difficulty_on_both_skills(flow):
    db, learning, sid, clock = flow
    foundation = 'node-p4-math-arithmetic'
    target = 'node-p4-math-fractions-decimals'
    learning.submit_diagnostic(sid, 'diag-p4-fraction-decimal-closed-1','3','target-work')
    with db.connect() as c:
        c.execute("""INSERT INTO knowledge_edge(edge_id,source_node_id,target_node_id,relation_type,
            rationale,source_ref,knowledge_version,status) VALUES(?,?,?,'prerequisite_of','合成测试关系',
            'hsc_original_v1','test-local','active')""",('test-relation',foundation,target))
        c.commit()
        only, = project_learner_state(c,child_id=CHILD,subject='数学')['skills']
        assert only['prerequisite_probes'] == []
    wrong = learning.submit_diagnostic(sid,ITEM,'0','prerequisite-work')
    with db.connect() as c:
        def selected():
            return next(s for s in project_learner_state(c,child_id=CHILD,subject='数学')['skills']
                        if s['node_id']==target)
        suggestion, = selected()['prerequisite_probes']
        assert suggestion['node_id']==foundation and suggestion['relation_ref']=='test-relation'
        assert suggestion['status']=='hypothesis_to_check'
        assert suggestion['evidence_refs']==['formal:'+wrong['evidence_id']]
        old_version=selected()['source_version']
        c.execute("UPDATE knowledge_edge SET status='retired' WHERE edge_id='test-relation'")
        assert selected()['prerequisite_probes']==[] and selected()['source_version']!=old_version


def test_amended_observation_withdraws_old_assumption_even_in_prior_report(lesson_db):
    at = datetime.now(timezone.utc)-timedelta(days=2)
    with connect(lesson_db) as c:
        turn(c,'initial','old','妈妈教了我才写出来。')
        c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id='initial'",(at.isoformat(),))
        note = put(c,'initial','old','列式','妈妈教了我才写出来')
        original, = project_learner_state(c,child_id='student-a',session_id='old')['skills']
        assert original['state']=='assisted'
        turn(c,'amended','new','不是这道题妈妈教的，而是另外一道题。',consulted=[note])
        c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id='amended'",((at+timedelta(days=1)).isoformat(),))
        successor = put(c,'amended','new','列式','不是这道题妈妈教的，而是另外一道题',uncertainty='',prior_id=note)
        assert successor
        assert c.execute("SELECT superseded_by FROM lesson_teaching_note WHERE note_id=?",(note,)).fetchone()[0]==successor
        assert project_learner_state(c,child_id='student-a',session_id='old')['skills']==[]


def test_long_supersession_chain_verified_once_per_note_per_snapshot(lesson_db, monkeypatch):
    from home_study_agent import teaching_notes
    at = datetime.now(timezone.utc)-timedelta(days=1)
    previous = None
    count = 36
    with connect(lesson_db) as c:
        for i in range(count):
            key = 'correction-'+str(i)
            words = '不是算错，而是写漏了单位。'
            turn(c,key,'old',words,consulted=[previous] if previous else [])
            c.execute("UPDATE tutor_turn SET created_at=? WHERE turn_id=?",((at+timedelta(seconds=i)).isoformat(),key))
            previous = put(c,key,'old','单位换算',words,prior_id=previous)
            assert previous
        visited = []
        original = teaching_notes._safe
        def counted(connection, note):
            visited.append(1)
            return original(connection,note)
        monkeypatch.setattr(teaching_notes,'_safe',counted)
        skill, = project_learner_state(c,child_id='student-a',subject='数学')['skills']
        assert skill['note_ids']==[previous] and len(visited)==count
        # Memoization belongs only to this read transaction. On the next read,
        # an invalid ancestor must invalidate the complete dependency chain.
        c.execute("UPDATE tutor_turn SET answer='更正来源' WHERE turn_id='correction-0'")
        assert project_learner_state(c,child_id='student-a',subject='数学')['skills']==[]
