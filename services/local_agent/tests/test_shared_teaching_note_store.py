"""Synthetic cases distilled from the parent's lesson summaries; no child or teacher identities."""
import json
import sqlite3

import pytest
from home_study_agent.database import SCHEMA
from home_study_agent import teaching_notes as notes

@pytest.fixture()
def lesson_db(tmp_path):
    path = tmp_path/'lesson.db'
    with sqlite3.connect(path) as c:
        c.executescript(SCHEMA)
        c.execute("INSERT INTO privacy_preference VALUES(1,1,0,0,0,90,90,90,'now')")
        c.execute("INSERT INTO consent_record VALUES('grant','cloud_model_text_allowed',1,'v1','parent','now')")
        for child in ('student-a', 'student-b'):
            c.execute("INSERT INTO child_profile VALUES(?,?,?,?,?,?,?)",(child,child,'初三','地区','active','now','now'))
        for sid, child in [('old','student-a'),('new','student-a'),('other','student-b')]:
            c.execute("""INSERT INTO daily_session(session_id,child_id,status,state,started_at,last_checkpoint_at,client_action_id)
                VALUES(?,?,?,'study','now','now',?)""",(sid,child,'active' if sid=='old' else 'completed',sid))
    return path

def connect(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c

def turn(c, tid, sid, question, *, subject='数学', parent=None, permitted=True, consulted=()):
    if not c.execute("SELECT 1 FROM daily_session WHERE session_id=? AND status='active'", (sid,)).fetchone():
        c.execute("UPDATE daily_session SET status='completed' WHERE status='active'")
        c.execute("UPDATE daily_session SET status='active' WHERE session_id=?", (sid,))
    envelope = {'teaching_note_source': 'ordinary_question_v1'} if permitted else {'local_only':True}
    if parent:
        row = c.execute("SELECT * FROM tutor_turn WHERE turn_id=?", (parent,)).fetchone()
        envelope['ordinary_followup_source'] = {'turn_id': parent, 'source_sha256': notes._tutor_version(row)}
    if consulted:
        envelope['consulted_teaching_notes'] = list(consulted)
    c.execute("""INSERT INTO tutor_turn(turn_id,child_id,session_id,subject,question,answer,status,hint_level,
        output_envelope_json,created_at,client_action_id) VALUES(?,'student-a',?,?,?,'本轮讲述','completed',6,?,'now',?)""",
        (tid,sid,subject,question,json.dumps(envelope),tid))

def put(c, tid, sid, topic, observed, uncertainty='等待独立尝试', subject='数学', **kwargs):
    record = {'topic':topic,'observed':observed,'uncertainty':uncertainty,'move':'在当前位置停下来',
              'next_check':'独立画出一个新函数的大致图像' if uncertainty else ''}
    return notes.save_note(c,child_id='student-a',session_id=sid,subject=subject,
                           source_kind='tutor',source_id=tid,note=record,**kwargs)

def get(c, words, *, subject='数学', sid='new', child='student-a'):
    return notes.relevant_notes(c,child_id=child,session_id=sid,subject=subject,question=words)

def test_new_class_proposes_one_current_subject_check_and_preserves_differences(lesson_db):
    with connect(lesson_db) as c:
        turn(c,'proof','old','怎么求圆里这一段的长度？')
        put(c,'proof','old','圆综合题的线段计算','会证明，计算步骤尚未弄清')
        turn(c,'curve','old','二次函数图像与各项系数怎么联系？')
        curve = put(c,'curve','old','二次函数的系数和图像','上节示范过，课内还没有独立练习')
        turn(c,'chem','old','如何由元素质量推算原子个数比？',subject='化学')
        put(c,'chem','old','原子个数比','已列出元素质量，尚未解释如何换算',subject='化学')
        c.execute("UPDATE daily_session SET status='completed' WHERE session_id='old'")
        c.execute("UPDATE daily_session SET status='active' WHERE session_id='new'")
    with connect(lesson_db) as c:
        for words in ('开始上数学课','今天开始数学课吧','从上次数学课没弄清的地方接着教'):
            result = get(c, words)
            assert [v['note_id'] for v in result] == [curve]
        assert get(c,'常规垂径定理作业怎么写？') == []
        assert get(c,'先帮我检查今天化学作业',subject='化学') == []
        assert get(c,'复习原子个数比',subject='化学')[0]['topic'] == '原子个数比'
        assert get(c,'开始上数学课',child='student-b',sid='other') == []
        assert list(notes.cloud_notes(result)[0]) == list(notes.FIELDS)

def test_authority_change_blocks_cross_session_replay_and_dependency(lesson_db):
    with connect(lesson_db) as c:
        turn(c,'circle','old','圆中的最值需要用哪个模型？')
        step = put(c,'circle','old','全等三角形模型','最值关系需要核对')
        turn(c,'next','new','继续讲刚才的全等三角形模型')
        child_note = put(c,'next','new','全等三角形的对应边','能够找到一组对应边',consulted_ids=(step,))
        result = get(c,'全等三角形的对应边')
        assert notes.assert_current(c, child_id='student-a',session_id='new',notes=result)
        c.execute("UPDATE tutor_turn SET answer='已修订' WHERE turn_id='circle'")
        assert not notes.source_current(c, child_id='student-a',note_id=child_note)
        assert not notes.assert_current(c, child_id='student-a',session_id='new',notes=result)
        assert get(c,'全等三角形的对应边') == []
        c.execute("UPDATE tutor_turn SET answer='本轮讲述' WHERE turn_id='circle'")
        c.execute("INSERT INTO consent_record VALUES('new-grant','cloud_model_text_allowed',1,'v1','parent','later')")
        assert get(c,'全等三角形的对应边') == []

def test_specific_same_question_updates_or_dismisses_without_marking_mastery(lesson_db):
    with connect(lesson_db) as c:
        turn(c,'first','old','怎么判断二次函数图像？')
        first = put(c,'first','old','二次函数的系数','已听过示范')
        turn(c,'second','new','开始上数学课',consulted=(first,))
        second = put(c,'second','new','二次函数的系数','能指出开口方向，尚未解释原因',prior_id=first)
        assert [row['note_id'] for row in get(c,'二次函数的系数')] == [second]
        turn(c,'dismiss','new','下次不用提醒这一步了',parent='second')
        notes.apply_turn_preference(c,'dismiss')
        notes.apply_turn_preference(c,'dismiss')
        assert get(c,'二次函数的系数') == []
        assert c.execute('SELECT COUNT(*) FROM lesson_teaching_note_disposition').fetchone()[0] == 1
        assert c.execute('SELECT COUNT(*) FROM tutor_feedback').fetchone()[0] == 0
        turn(c,'reopen','new','下次还是提醒这一步',parent='dismiss')
        notes.apply_turn_preference(c,'reopen')
        assert get(c,'二次函数的系数')[0]['note_id'] == second

def test_model_or_unbound_preference_cannot_close_an_existing_note(lesson_db):
    with connect(lesson_db) as c:
        turn(c,'one','old','如何比较碳的两种氧化物的性质？',subject='化学')
        step = put(c,'one','old','碳的氧化物','两种气体的物理性质混在了一起',subject='化学')
        turn(c,'false','new','我会了',subject='化学')
        assert put(c,'false','new','碳的氧化物','听懂了',subject='化学',uncertainty='',prior_id=step) is None
        turn(c,'dismiss','new','下次不用提醒这一步了',subject='化学')
        notes.apply_turn_preference(c,'dismiss')
        turn(c,'secret','new','一条受限原题',permitted=False)
        assert put(c,'secret','new','几何相关','已讲过') is None
        turn(c,'identified','new','一道普通题')
        assert put(c,'identified','new','二次函数图像','student-a回答了') is None
        assert get(c,'开始上化学课',subject='化学')[0]['note_id'] == step


def test_voice_lesson_opening_requires_bound_live_request_and_preserves_named_new_work(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from home_study_agent.app import create_app
    from home_study_agent.config import Settings
    from test_realtime_native_curriculum import CHILD, KEY, TOKEN, native_voice, propose, signed_post

    path = tmp_path / 'voice-lesson.db'
    monkeypatch.setenv('HSC_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('HSC_DATABASE_PATH', str(path))
    app = create_app(Settings(data_dir=tmp_path, database_path=path, session_token=TOKEN,
                              native_launch_attestation_key=KEY, maintenance_enabled=False))
    with TestClient(app, client=('127.0.0.1', 50000), headers={'X-HSC-Session': TOKEN}) as client:
        parent = client.post('/v1/parent/setup', json={'pin':'8264'}).json()['parent_token']
        assert client.put('/v1/parent/privacy', headers={'X-HSC-Parent':parent}, json={
            'cloud_model_text_allowed':True, 'cloud_audio_allowed':True}).status_code == 200
        session = client.post('/v1/sessions', json={'child_id':CHILD,'client_action_id':'voice-lesson-start'})
        assert session.status_code == 201
        sid = session.json()['session_id']
        root = '/v1/sessions/' + sid
        cases = [('resume','数学，前天卡住那块咱们接上吧',True), ('new-topic','数学，今天先讲概率',False)]
        for key, words, should_resume in cases:
            assert not notes.lesson_opening(words,'数学')
            identity = native_voice(client,root,key,words)
            outcome = propose(client,root,identity,'learning.explain',{'subject':'数学','question_source':'spoken_request',
                'material_scope':'standalone_concept','support_level':6,'question_relation':'next_lesson'})
            assert outcome['execution']['status'] == 'pending', outcome
            dispatch = outcome['client_dispatch']
            request = dispatch['turn']['action']['tutor_request_action_id']
            with app.state.repository.database.connect() as c:
                assert not notes._semantic_opening(c,request,'数学',words,sid,CHILD)
            assert signed_post(client,root,'client',{**identity,'phase':'claim','dispatch_id':dispatch['dispatch_id']})['status'] == 'claimed'
            with app.state.repository.database.connect() as c:
                assert notes._semantic_opening(c,request,'数学',words,sid,CHILD) is should_resume
                assert not notes._semantic_opening(c,request,'数学',words,sid,'other-child')


def test_untagged_original_revised_since_linked_followup_blocks_derived_note(lesson_db):
    with connect(lesson_db) as c:
        turn(c,'old-lesson','old','这道题里路程与时间怎么对应？')
        turn(c,'followup-answer','old','我把经过的时间找出来了',parent='old-lesson')
        saved = put(c,'followup-answer','old','路程除以时间','已指出经过的时间')
        assert saved and notes.source_current(c,child_id='student-a',note_id=saved)
        c.execute("UPDATE tutor_turn SET question='原来问的是另一道题' WHERE turn_id='old-lesson'")
        assert not notes.source_current(c,child_id='student-a',note_id=saved)
        assert not get(c,'路程除以时间',sid='old')


def test_knowledge_erasure_removes_notebook_trace_and_all_derivatives_but_keeps_independent_lesson(tmp_path):
    from home_study_agent.database import Database
    from home_study_agent.privacy_lifecycle import PrivacyLifecycleService

    db = Database(tmp_path/'erase.db')
    db.initialize()
    privacy = PrivacyLifecycleService(db,tmp_path)
    privacy.initialize()
    with db.connect() as c:
        c.execute("INSERT INTO child_profile VALUES('learner','孩子','四年级','地区','active','now','now')")
        c.execute("""INSERT INTO daily_session(session_id,child_id,status,state,started_at,last_checkpoint_at,client_action_id)
            VALUES('sid','learner','active','study','now','now','sid')""")
        for ident, kind, parents in [('book','mistake',[]),('derived','tutor',['book']),('later','tutor',['derived']),('free','tutor',[])]:
            c.execute('''INSERT INTO lesson_teaching_note(note_id,child_id,session_id,subject,source_kind,source_id,
                source_hash,content_json,consent_hash,consulted_json,is_pending) VALUES(?,'learner','sid','数学',?,?,
                'hash','{}','grant',?,1)''', (ident,kind,ident,json.dumps(parents)))
        c.commit()
    assert privacy.delete_child_scope('learner','knowledge','确认删除','clear-notebook-history')['status']=='completed'
    with db.connect() as c:
        assert [r[0] for r in c.execute('SELECT note_id FROM lesson_teaching_note')] == ['free']
