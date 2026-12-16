from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor

import pytest
from home_study_agent.database import Database
from home_study_agent.repository import StudyRepository
from home_study_agent.proactive_plan import (PlanError, ProactivePlan, day_context, record_day_result,
    export_course_data, purge_course_data, _prerequisites)
from home_study_agent.proactive_practice import SCHEMA as PRACTICE_SCHEMA

CHILD='child-primary-4'
OTHER='child-junior-3'


def seed_book(c, edition, subject, titles, semester='上册'):
    for i,title in enumerate(titles,1):
        key=f'{edition}-{subject}-{semester}-{i}'
        c.execute("""INSERT INTO curriculum_topic(topic_id,corpus_id,grade_title,subject_title,version_title,semester,
            unit_title,normalized_title,title,lesson_kind,learning_objective,maturity,created_at,updated_at)
            VALUES(?, 'school', '四年级',?, ?,?,?,?,?,'instruction','练习','source_structured','t','t')""",
            (key,subject,edition,semester,f'{i}、{title}',title,title))


@pytest.fixture
def family(tmp_path):
    db=Database(tmp_path/'family.db')
    db.initialize()
    repo=StudyRepository(db)
    repo.seed_family()
    sid=repo.start_session(CHILD,'course-test-session')['session_id']
    with db.connect() as c:
        c.execute("""INSERT INTO curriculum_corpus(corpus_id,title,corpus_type,source_database_path,transcript_root_path,
            video_root_path,source_ref,license_status,review_status,status,imported_at,updated_at)
            VALUES('school','测试课程','seyk','synthetic','synthetic','synthetic','test','public_personal_use',
              'approved_baseline','ready','t','t')""")
        seed_book(c,'甲版','小学数学',['升和毫升','除数是两位数的除法','角的度量','平均数'])
        seed_book(c,'乙版','小学数学',['本机专用单元名'])
        seed_book(c,'甲版','小学数学',['正方形面积'],'下册')
        seed_book(c,'英语甲版','小学英语',['How many?', 'I like dogs'])
        c.commit()
    return db,sid,ProactivePlan(db)


def create(service,action='create',**overrides):
    options=dict(child_id=CHILD,subject='数学',semester='上册',edition='甲版',days=3,
                 start_date=(date.today()-timedelta(days=3)).isoformat(),client_action_id=action)
    return service.create(**dict(options,**overrides))


def test_editions_calendar_multi_course_isolation_and_concurrent_retry(family):
    db,sid,service=family
    assert {s['edition'] for s in service.textbooks(child_id=CHILD,subject='数学',semester='上册')}=={'甲版','乙版'}
    with pytest.raises(PlanError,match='教材版本'):
        create(service,edition=None)
    with ThreadPoolExecutor(2) as pool:
        ids=list(pool.map(lambda _:create(service)['plan_id'],range(2)))
    assert ids[0]==ids[1] and len(service.list(child_id=CHILD))==1
    second=create(service,'second',title='我的第二门数学课')
    english=create(service,'third',subject='英语',edition='英语甲版')
    first=service.get(child_id=CHILD,plan_id=ids[0])
    assert len(first['days'])==3 and first['days'][0]['goals'][0]['origin']=='project_authored'
    assert not any(g['title']=='正方形面积' for d in first['days'] for g in d['goals'])
    assert len(service.agenda(child_id=CHILD)['scheduled'])==3
    assert {p['plan_id'] for p in service.list(child_id=CHILD)}=={ids[0],second['plan_id'],english['plan_id']}
    with pytest.raises(PlanError,match='学生的课程'):
        service.get(child_id=OTHER,plan_id=ids[0])
    with pytest.raises(PlanError,match='另一项'):
        create(service,title='重用请求号')
    assert ProactivePlan(db).get(child_id=CHILD,plan_id=ids[0])==first


def test_authority_and_graded_weakness_adjust_only_this_course(family):
    db,sid,service=family
    plan=create(service)
    peer=create(service,'parallel')
    scope=dict(child_id=CHILD,session_id=sid,plan_id=plan['plan_id'])
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day=day_context(c,day_number=1,**scope)
        node=day['goals'][0]
        with pytest.raises(PlanError): day_context(c,day_number=2,**scope)
        with pytest.raises(PlanError): record_day_result(c,day_number=1,results=[],**scope)
        got=record_day_result(c,day_number=1,results=[dict(node_id=node['node_id'],judgement='correct',independent=False)],**scope)
        c.commit()
    assert got['current_day']==2 and got['days'][1]['review_goals']==[node] and got['weak_goals']==[node]
    assert got['days'][0]['completed_minutes_planned']==25
    assert got['days'][0]['outcome_counts']['correct_assisted']==1
    assert service.get(child_id=CHILD,plan_id=peer['plan_id'])['current_day']==1
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        day=day_context(c,day_number=2,**scope)
        cleaned=record_day_result(c,day_number=2,results=[dict(node_id=g['node_id'],judgement='correct',independent=True)
            for g in day['goals']+day['review_goals']],**scope)
        c.commit()
    assert not cleaned['weak_goals'] and not cleaned['days'][2]['review_goals']
    with db.connect() as c:
        c.execute("UPDATE curriculum_topic SET title='改过的目录项' WHERE topic_id LIKE '%甲版-小学数学-上册-1'")
        c.commit()
        with pytest.raises(PlanError,match='教材目录'): day_context(c,day_number=3,**scope)
    assert ProactivePlan(db).get(child_id=CHILD,plan_id=plan['plan_id'])['completed_days']==2


def test_local_chapter_private_and_calendar_edit_and_pause(family):
    db,sid,service=family
    local=create(service,edition='乙版')
    assert local['coverage']['matched_chapters']==0
    with db.connect() as c, pytest.raises(PlanError,match='本地查阅'):
        day_context(c,child_id=CHILD,session_id=sid,plan_id=local['plan_id'],day_number=1)
    start=date.today()
    plan=create(service,'three-days',start_date=start.isoformat(),end_date=(start+timedelta(days=20)).isoformat(),
                weekdays=[1,3,5])
    key=dict(child_id=CHILD,plan_id=plan['plan_id'])
    updated=service.update(**key,expected_version=1,client_action_id='pause',operation='pause')
    assert updated['status']=='paused'
    with db.connect() as c, pytest.raises(PlanError,match='不可开始'):
        day_context(c,session_id=sid,day_number=1,**key)
    resumed=service.update(**key,expected_version=2,client_action_id='resume',operation='resume')
    assert resumed['status']=='active'
    with pytest.raises(PlanError,match='课程已更新'):
        service.update(**key,expected_version=2,operation='edit',client_action_id='stale',title='新课')
    original=plan['days'][-1]['original_date']
    new_date=(date.fromisoformat(original)+timedelta(days=1)).isoformat()
    revised=service.update(**key,expected_version=3,client_action_id='reschedule',operation='reschedule',day_number=3,scheduled_date=new_date)
    assert revised['days'][-1]['original_date']==original and revised['days'][-1]['scheduled_date']==new_date
    assert service.agenda(child_id=CHILD,date=new_date)['scheduled'][0]['plan_id']==key['plan_id']
    with pytest.raises(PlanError,match='排不下'):
        create(service,'impossible',start_date=start.isoformat(),end_date=start.isoformat())


def test_prerequisite_order_or_explicit_conflict():
    goals=[{'node_id':x} for x in ('area','units','parallel')]
    assert [r['node_id'] for r in _prerequisites(goals,[('units','area')])]==['units','area','parallel']
    with pytest.raises(PlanError,match='先后关系'): _prerequisites(goals,[('units','area'),('area','units')])


def test_selective_paper_erasure_and_child_export(family):
    db,sid,service=family
    plan=create(service)
    other_course=create(service,'other-plan')
    with db.connect() as c:
        c.executescript(PRACTICE_SCHEMA)
        c.execute('BEGIN IMMEDIATE')
        key={'child_id':CHILD,'plan_id':plan['plan_id'],'session_id':sid,'day_number':1}
        node=day_context(c,**key)['goals'][0]
        record_day_result(c,**key,results=[{'node_id':node['node_id'],'judgement':'incorrect','independent':True}])
        c.execute("INSERT INTO proactive_practice_batch(plan_id,day_number,child_id,state,scope_hash) VALUES(?,1,?,'done','test')",(plan['plan_id'],CHILD))
        c.execute("""INSERT INTO proactive_practice_item(item_id,plan_id,day_number,child_id,position,level,node_id,question,
                reference_json,validation_json,artifact_ref,answer) VALUES('item',?,1,?,1,'basic',?,'测试题','{}','{}','paper','答案')""",
                (plan['plan_id'],CHILD,node['node_id']))
        assert len(export_course_data(c,CHILD)['courses'])==2
        assert not export_course_data(c,OTHER)['courses']
        assert purge_course_data(c,CHILD,'media')['courses_rewound_after_media_erasure']==1
        assert not export_course_data(c,CHILD)['practice_items']
        c.commit()
    assert service.get(child_id=CHILD,plan_id=plan['plan_id'])['current_day']==1
    assert service.get(child_id=CHILD,plan_id=other_course['plan_id'])==other_course


def test_easy_success_does_not_clear_pending_transfer_and_challenge_needs():
    from home_study_agent.proactive_plan import _apply_results
    target={'node_id':'g','title':'单位换算'}
    weak={}
    def answer(level,judgement,independent):
        _apply_results(weak,{'g':target},[dict(node_id='g',level=level,judgement=judgement,independent=independent)])
    answer('变式题','incorrect',True)
    answer('提高题','correct',False)
    answer('基础题','correct',True)
    assert weak['g']['weak_at']==[dict(level='变式题',kind='incorrect'),dict(level='提高题',kind='needed_help')]
    answer('变式题','correct',True)
    assert weak['g']['weak_at']==[dict(level='提高题',kind='needed_help')]
    answer('提高题','correct',True)
    assert weak=={}


def test_parent_selection_revocation_blocks_previously_scheduled_dispatch(family):
    from home_study_agent.curriculum_supply import CurriculumSupplyService
    db,sid,svc=family
    with db.connect() as c:
        c.execute("""INSERT INTO knowledge_source(source_id,child_id,source_type,title,subject,grade_band,version_label,
             source_ref,license_status,review_status,content_hash,imported_at)
             VALUES('math-book',?,'textbook_index','测试教材索引','数学','四年级','甲版','test','family_owned_index','approved','hash','t')""",
             (CHILD,))
        c.commit()
    CurriculumSupplyService(db).select_curriculum(CHILD,{'grade':'四年级','subject':'数学','edition':'甲版','semester':'上学期',
           'standard_scope':'测试学段','textbook_source_id':'math-book'},actor='parent',action_id='pick-math',expected_version=0)
    plan=create(svc,edition=None)
    assert plan['edition']=='甲版'
    key=dict(child_id=CHILD,plan_id=plan['plan_id'],day_number=1,session_id=sid)
    with db.connect() as c:
        assert day_context(c,**key)['subject']=='数学'
        c.execute("UPDATE knowledge_source SET review_status='withdrawn' WHERE source_id='math-book'")
        c.commit()
        with pytest.raises(PlanError,match='教材已更新'):
            day_context(c,**key)
    assert svc.get(child_id=CHILD,plan_id=plan['plan_id'])['current_day']==1


def test_privacy_service_erases_only_selected_childs_learning_calendars(family,tmp_path):
    from home_study_agent.privacy_lifecycle import PrivacyLifecycleService
    db,_,service=family
    mine=create(service)
    create(service,'simultaneous')
    with db.connect() as c:
        c.execute("UPDATE child_profile SET grade='四年级' WHERE child_id=?",(OTHER,))
        c.commit()
    sibling=create(service,'sibling',child_id=OTHER)
    # The fixture has no upstream transcript/video directory to include in the
    # privacy service's automatic post-deletion backup. Retain both real plan records.
    with db.connect() as c:
        c.execute("DELETE FROM curriculum_corpus WHERE corpus_id='school'")
        c.commit()
    privacy=PrivacyLifecycleService(db,tmp_path)
    privacy.initialize()
    assert privacy.deletion_preview(CHILD)['proactive_courses']==2
    assert privacy.delete_child_scope(CHILD,'learning','确认删除','proactive-delete-learning')['status']=='completed'
    assert not service.list(child_id=CHILD)
    assert service.get(child_id=OTHER,plan_id=sibling['plan_id'])==sibling
    with db.connect() as c:
        assert not c.execute('SELECT 1 FROM proactive_plan_day WHERE plan_id=?',(mine['plan_id'],)).fetchone()


def test_form_edit_preserves_single_day_moves_and_history_minutes(family):
    db, sid, service = family
    start = date.today() - timedelta(days=3)
    plan = create(service, start_date=start.isoformat(), end_date=date.today().isoformat())
    key = dict(child_id=CHILD, plan_id=plan['plan_id'])
    scope = dict(**key, session_id=sid)
    with db.connect() as c:
        c.execute('BEGIN IMMEDIATE')
        first = day_context(c, **scope, day_number=1)
        plan = record_day_result(c, **scope, day_number=1, results=[
            dict(node_id=g['node_id'], judgement='correct', independent=True) for g in first['goals']])
        c.commit()
    combined = plan['days'][1]['scheduled_date']
    plan = service.update(**key, operation='reschedule', client_action_id='move-to-same-day',
                          expected_version=plan['version'], day_number=3, scheduled_date=combined)
    plan = service.update(**key, operation='edit', client_action_id='form-edit-duration',
                          expected_version=plan['version'], title='复习短课', minutes_per_lesson=15,
                          start_date=plan['start_date'], end_date=plan['end_date'], weekdays=plan['weekdays'])
    assert plan['days'][2]['scheduled_date'] == combined != plan['days'][2]['original_date']
    assert service.agenda(child_id=CHILD, date=combined)['total_minutes'] == 30
    service.update(**key, operation='pause', client_action_id='pause-after-edit', expected_version=plan['version'])
    assert not service.agenda(child_id=CHILD, date=combined)['scheduled']
    old_day = service.agenda(child_id=CHILD, date=start.isoformat())
    assert old_day['total_minutes'] == 25 and old_day['scheduled'][0]['status'] == 'completed'


def test_observed_page_alone_does_not_change_course_or_paper_difficulty(monkeypatch):
    from home_study_agent import course_learning_state, learner_state
    skill = {'subject':'数学', 'state':'observed_only', 'evidence_refs':['observed'], 'node_id':'n1',
             'topic':'单位量', 'next_action':'probe', 'last_at':'2026-11-28T00:00:00Z', 'summary':'仅看见作业页。'}
    monkeypatch.setattr(learner_state, 'project_learner_state', lambda *args, **kwargs: {'skills':[skill]})
    assert course_learning_state.choices(None, child_id=CHILD, subject='数学',
        goals=[{'node_id':'n1','title':'单位量','cloud_eligible':True}]) == []


def test_course_order_requires_both_approved_endpoints_and_same_child(family):
    import json
    from home_study_agent.proactive_plan import _inventory, authored_terms
    db, _, _ = family
    with db.connect() as c:
        terms = authored_terms('四年级','数学')
        def inventory():
            goals, _, _ = _inventory(c, CHILD, '四年级', '数学', '上册', '甲版')
            return [g['node_id'] for g in goals]
        for ident, title, status in [('angle', '角的度量', 'unreviewed'), ('mean', '平均数', 'approved')]:
            c.execute("""INSERT INTO kg_node VALUES(?, 'knowledge_point', ?, ?, '', ?, 'test-source', NULL, 'v1',
                'official_standard', 1, ?, 'active', 'now', 'now')""", (ident, terms[title], title,
                json.dumps(dict(grade='四年级',subject='数学',track='school')), status))
        c.execute("""INSERT INTO kg_edge VALUES('before','mean','angle','prerequisite_of','','test','v1',
            1,'approved','now','now')""")
        order = inventory()
        assert order.index('angle') < order.index('mean')
        c.execute("UPDATE kg_node SET review_status='approved' WHERE node_id='angle'")
        order = inventory()
        assert order.index('mean') < order.index('angle')
        c.execute("UPDATE kg_node SET scope_json=json_set(scope_json,'$.child_id',?) WHERE node_id='angle'", (OTHER,))
        order = inventory()
        assert 'angle' not in order and terms['角的度量'] in order


@pytest.mark.parametrize('field', ['goals_json', 'review_json'])
def test_reopened_course_cannot_send_altered_day_goals_to_tutor(family,field):
    db, sid, svc = family
    plan = create(svc)
    with db.connect() as c:
        c.execute(f"""UPDATE proactive_plan_day SET {field}=json_set(goals_json,'$[0].title','原始作业中的本机备注')
                     WHERE plan_id=? AND day_number=1""",(plan['plan_id'],))
        c.commit()
    with Database(db.path).connect() as c, pytest.raises(PlanError,match='知识点'):
        day_context(c, child_id=CHILD, session_id=sid, plan_id=plan['plan_id'], day_number=1)
