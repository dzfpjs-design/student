"""Synthetic, offline source records through the actual lesson and notebook services."""
from datetime import datetime, timedelta, timezone

from home_study_agent.course_learning_state import choices
from home_study_agent.knowledge_graph.catalog_bootstrap import CatalogGraphBootstrapper
from home_study_agent.learner_state import project_learner_state
from home_study_agent.proactive_plan import authored_terms, day_context
from home_study_agent.teaching_notes import save_note
from test_mistake_cloud_learning import world, post
from test_proactive_practice import classroom, normal_provider_owner, run
from test_shared_teaching_note_store import lesson_db, connect


def _note(c, child, sid, topic, ref, subject='数学'):
    at = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    words = '这题是妈妈教了以后我才写的。'
    c.execute("""INSERT INTO tutor_turn(turn_id,child_id,session_id,subject,question,answer,status,hint_level,
        output_envelope_json,created_at,client_action_id) VALUES(?,?,?,?,?,'请先看看第一步','completed',6,
        '{"teaching_note_source":"ordinary_question_v1"}',?,?)""", (ref,child,sid,subject,words,at,ref))
    note = save_note(c, child_id=child, session_id=sid, subject=subject, source_kind='tutor',
                     source_id=ref, note=dict(topic=topic,observed=words,uncertainty='暂未独立完成',
                                             move='对照两种思路',next_check='换题独立写第一步'))
    assert note
    return 'note:' + note


def _goal(title, grade='四年级', subject='数学'):
    return dict(node_id=authored_terms(grade, subject)[title], title=title, cloud_eligible=True)


def test_tutor_alias_drives_authorized_lesson_and_sheet_then_reopens_with_both_sources(classroom):
    db, plans, cloud, svc, (scope, _) = classroom
    with db.connect() as c:
        note = _note(c, 'student', 'a', '两位数作除数的除法', 'teacher')
        c.commit()
    day = plans.get(child_id='student', plan_id=scope['plan_id'])['days'][0]
    assert day['teaching_focus'][0]['title'] == '除数是两位数的除法'
    with db.connect() as c:
        focus, = day_context(c, **scope)['teaching_focus']
        assert focus['action'] == 'scaffold' and '妈妈' not in str(focus)
    items = run(svc.generate(**scope,client_action_id='sheet'))['items']
    assert '两位数作除数的除法' not in str(cloud.calls)
    # The adapted first item requires an explanation. A scalar alone cannot
    # settle it. Use the next, exact-answer transfer task for the observation.
    pending = run(svc.answer(**scope,item_id=items[0]['item_id'],answer='3',assisted=True,client_action_id='pending'))
    assert pending['judgement'] == 'needs_review'
    answered = run(svc.answer(**scope,item_id=items[1]['item_id'],answer='6',assisted=True,client_action_id='response'))
    assert answered['judgement'] == 'correct'
    with db.connect() as c:
        skill, = project_learner_state(c, child_id='student')['skills']
        assert set(skill['evidence_refs']) == {note,'course:' + items[1]['item_id']}
        assert not skill['mastery_claim_allowed']
        c.execute("UPDATE tutor_turn SET question='撤回了原回答' WHERE turn_id='teacher'")
        c.commit()
    with db.connect() as c:
        after, = project_learner_state(c, child_id='student')['skills']
        assert after['evidence_refs'] == ['course:' + items[1]['item_id']]
        assert skill['source_version'] != after['source_version']


def test_subject_grade_role_and_ambiguous_goal_boundaries(lesson_db):
    with connect(lesson_db) as c:
        c.execute("UPDATE child_profile SET grade='四年级'")
        for i, name in enumerate(('已知路程和时间求速度', '速度=路程÷时间', '时间=路程÷速度',
                                  '路程=速度×时间', '速度=时间÷路程', '速度、时间和路程的关系')):
            _note(c,'student-a','old',name,'role-'+str(i))
        _note(c, 'student-a','old','除以两位数','division')
        _note(c, 'student-a','old','How many问答','quantity','英语')
    with connect(lesson_db) as c:
        math = dict(child_id='student-a',subject='数学')
        state = project_learner_state(c, **math)
        assert sorted(len(s['evidence_refs']) for s in state['skills']) == [1,1,1,1,1,2]
        goal = _goal('除数是两位数的除法')
        assert choices(c, **math, goals=[goal])
        assert choices(c, child_id='student-a', subject='英语',
                       goals=[_goal('用英语询问物品数量并作答', subject='英语')])
        assert not choices(c, child_id='student-b',subject='数学',goals=[goal])
        assert not choices(c, **math, goals=[goal, {**goal,'node_id':'homonym'}])
        assert not choices(c, **math, goals=[{**goal,'cloud_eligible':False}])
        c.execute("UPDATE child_profile SET grade='初三'")
        assert not choices(c, **math, goals=[goal])
        assert len(project_learner_state(c, **math)['skills']) == 7


def test_duplicate_or_ineligible_anchor_refuses_title_inference_and_version_is_rechecked(lesson_db):
    with connect(lesson_db) as c:
        _note(c,'student-a','old','公式法解一元二次方程','quadratic')
        options = dict(child_id='student-a',subject='数学',goals=[_goal('一元二次方程公式法', '初三')])
        c.execute("""INSERT INTO knowledge_node VALUES('a','knowledge_point','school','数学','初三','M1',
                    '一元二次方程求根公式','synthetic','hsc_original_v1','v1','active')""")
        initial, = choices(c, **options)
        c.execute("UPDATE knowledge_node SET knowledge_version='v2'")
        assert initial['evidence_version'] != choices(c, **options)[0]['evidence_version']
        c.execute("""INSERT INTO knowledge_node SELECT 'b',node_type,track,subject,grade_band,
                    'M2',title,description,source_ref,knowledge_version,status FROM knowledge_node WHERE code='M1'""")
        assert not choices(c, **options)
        c.execute("DELETE FROM knowledge_node WHERE code='M2'")
        c.execute("UPDATE knowledge_node SET source_ref='not-granted'")
        assert not choices(c, **options)
        c.execute("UPDATE knowledge_node SET source_ref='hsc_original_v1'")
        c.execute("UPDATE privacy_preference SET cloud_model_text_allowed=0")
        assert not choices(c, **options)


def test_ordinary_notebook_and_course_share_authorized_anchor_until_graph_withdrawal(world):
    db, service, _, _, sid, _, _, _ = world
    CatalogGraphBootstrapper(db).run(rebuild_local_candidates=False)
    child = 'child-junior-3'
    with db.connect() as c:
        note = _note(c, child, sid, '一元二次方程的判别式', 'ordinary')
        node = c.execute("""SELECT node_id,title FROM kg_node WHERE title='根的判别式'
                AND license_boundary='official_standard'""").fetchone()
        goal = dict(node_id=node[0], title=node[1], cloud_eligible=True)
        c.commit()

    class Matcher:
        version = 'active'

        def cache_version(self, *, connection=None):
            return self.version

        def semantic_options(self, graph):
            option = graph['alternatives'][0]
            return [{'ref':'C1','label':option['title']}], {'C1':option['key']}

        def match(self, child_id, source):
            return dict(graph_version=self.version, status='matched', alternatives=[],
                        prerequisites=[dict(key='starter:J3.MATH.QUADRATIC.DISCRIMINANT', title='根的判别式',
                                            review_status='approved', relation_review_status='approved')],
                        primary=dict(key='starter:J3.MATH.QUADRATIC.FORMULA', title='一元二次方程求根公式',
                                     review_status='approved', confidence=.99))

    service.graph_matcher = matcher = Matcher()
    db.learner_graph_version_reader = matcher.cache_version
    assert post(world,'focus','focus-linked').status_code == 200
    task = post(world,'practice','practice-linked',count=2).json()['practice_items'][0]
    assert task['graph_target']['title'] == '根的判别式'
    item_id = task['practice_item_id']
    assert post(world,'answer','answer-linked',practice_item_id=item_id,utterance='十六，两个不同的实数根。').status_code == 200
    with db.connect() as c:
        options = dict(child_id=child, subject='数学')
        skill, = project_learner_state(c, **options)['skills']
        assert set(skill['evidence_refs']) == {note, 'notebook:' + item_id}
        routed, = choices(c, **options, goals=[goal])
        assert routed['node_id'] == goal['node_id'] and routed['evidence_version'] == skill['source_version']
        matcher.version = 'changed'
        changed, = project_learner_state(c, **options)['skills']
        assert changed['evidence_refs'] == [note] and changed['source_version'] != skill['source_version']
        c.execute("UPDATE kg_node SET review_status='restricted' WHERE node_id=?", (goal['node_id'],))
        assert not choices(c, **options, goals=[goal])
