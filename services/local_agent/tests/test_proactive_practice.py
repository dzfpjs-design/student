"""Two isolated, real SQLite course plans. Model and OCR adapters are controlled fixtures."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest
from normal_provider_owner import normal_provider_owner

from home_study_agent.database import Database
from home_study_agent.model_gateway import ModelResult
from home_study_agent.privacy_lifecycle import PrivacyLifecycleService
from home_study_agent.proactive_plan import ProactivePlan
from home_study_agent.proactive_practice import LEVELS, ProactivePractice, ProactivePracticeError


class Teacher:
    def __init__(self):
        self.calls = []
        self.verify = True
        self.before_verify = None

    async def complete(self, request):
        if self.before_verify and request.request_type == 'mistake_learning_verify':
            self.before_verify()
        request.pre_dispatch()
        material = json.loads(request.messages[-1]['content'])
        self.calls.append((request.request_type,material))
        if request.request_type == 'mistake_learning_practice':
            math = {
                '基础题': [('把 81 支笔每 27 支分为一组，一共可以分几组？','3'),
                          ('直接计算 96 ÷ 24，写出商。','4'),
                          ('口算 360 除以 60，结果是多少？','6'),
                          ('一箱 48 个本子，每班领 12 个，能分给几个班？','4'),
                          ('根据乘法算式 15 × 7 = 105，写出 105 ÷ 15 的结果。','7'),
                          ('被除数是 420，除数是 35，商是多少？','12')],
                '变式题': [('货架上原来有 90 支铅笔；每组分 15 支。如果把问题从每组多少改成分给几组，结果是多少？','6'),
                          ('一袋球的数量是另一袋的 12 倍，多的一袋有 84 个；要求少的一袋，有几个？','7'),
                          ('原有若干本书，每箱装 16 本，恰好装 8 箱。改变装法，每箱放 32 本，能装几箱？','4'),
                          ('两种说明分别是“每车坐几人”和“要派几辆车”。135 人坐每辆 15 人的车，所求车辆数是多少？','9'),
                          ('某数乘 13 得到 104，要反推这个数，应求得多少？','8'),
                          ('用 96 厘米长的绳围正方形。若已知边长改求周长会用乘法，这次边长是多少厘米？','24')],
                '提高题': [('两车分别运来 350 和 280 瓶水，每箱装 35 瓶。合在一起恰好要装几箱？','18'),
                          ('一批货物有 136 箱；第一天已运走 40 箱，余下平均放在 12 辆车上，每辆放几箱？','8'),
                          ('42 份材料每人发 2 份，多出的和另外 18 份合并。若有 15 人，最后能凑满几个 10 份的包？','3'),
                          ('甲班收 176 个纸盒，乙班比甲班少 32 个，两班合计每袋装 16 个，需要几袋？','20'),
                          ('准备了 12 箱笔，每箱 18 支，先借出 24 支。剩下平均分给 16 人，每人几支？','12'),
                          ('两个车队各拉 8 车，每车 15 箱。送走 60 箱后，余下每堆 20 箱，可以分几堆？','9')]}
            if material['lesson_number']==2:
                math['基础题'].insert(0,('用乘法结合律计算 8 × 125 × 3，结果是多少？','3000'))
                math['变式题'].insert(0,('用掉一部分梨后留下 66 个，把余数按每篮 11 个装。求篮数该怎样列式，需几篮？','6'))
                math['提高题'].insert(0,('两层现有 450 和 458 本书，每格最多放 45 本，至少需要几格？','21'))
            known = set(material.get('previous_questions', []))
            samples = []
            for t in material['targets']:
                pair = next(pair for pair in math[t['层次']] if pair[0] not in known)
                samples.append(pair)
                known.add(pair[0])
            content = {'candidates':[{'stage':t['stage'],'prompt':question,'expected_answer':{'exact_answers':[answer],
                'answer_format':'rational'},'explanation':'根据题目中的总量和每份数量核对所求。','difficulty':i+1,'answer_type':'text'}
                for i,(t,(question,answer)) in enumerate(zip(material['targets'],samples))]}
            for target, candidate, (_, answer) in zip(material['targets'], content['candidates'], samples):
                if target.get('本课安排'):
                    candidate['expected_answer'] = {'keywords':['指出总量和每份或份数的关系', '算得的数值为'+answer]}
        elif request.request_type == 'mistake_learning_verify':
            rows = []
            for t, q in zip(material['targets'],material['questions']):
                question = q['question']
                half = len(question)//2
                steps = [{'quote':question[:half], 'decision':'利用题中给出的具体数量判断所求的量。','uses':0}]
                if t['层次']=='提高题':
                    steps.append({'quote':question[half:], 'decision':'根据剩余条件将上一步的数量换算为所求份数。','uses':1})
                depth = {'基础题':'direct','变式题':'transfer','提高题':'linked'}[t['层次']]
                rows.append(dict(stage=t['stage'],sound=self.verify,on_target=True,grade_fit=True,workload_fit=True,
                                 distinct=True,depth=depth,pupil_decides=True,steps=steps))
                if t.get('本课安排'):
                    rows[-1].update(focus_fit=self.verify, focus_quote=question[:half])
                if depth=='transfer':
                    rows[-1]['transfer'] = dict(kind='reverse',cue=question[:half],baseline='按题面顺序直接计算每份数量',
                                                new_decision='从已知每份数量反推组数或另一份数量')
            content = {'checks':rows}
        else:
            content = {'status':'uncertain','task_points':[]}
        return ModelResult(content=json.dumps(content,ensure_ascii=False),provider='synthetic',model='teacher',latency_ms=1)


@pytest.fixture
def classroom(tmp_path):
    db = Database(tmp_path/'class.db')
    db.initialize()
    PrivacyLifecycleService(db,tmp_path).initialize()
    with db.connect() as c:
        c.execute("INSERT INTO child_profile VALUES('student','小禾','四年级','南京','active','now','now')")
        c.execute("""INSERT INTO daily_session(session_id,child_id,status,state,started_at,last_checkpoint_at,client_action_id,
            observation_status) VALUES('a','student','active','study','now','now','start','enabled')""")
        c.execute("""INSERT OR REPLACE INTO privacy_preference VALUES(1,1,0,0,0,90,90,90,'now')""")
        c.execute("INSERT INTO consent_record VALUES('grant','cloud_model_text_allowed',1,'v1','parent','now')")
        c.execute("""INSERT INTO curriculum_corpus(corpus_id,title,corpus_type,source_database_path,transcript_root_path,
            video_root_path,source_ref,license_status,review_status,status,imported_at,updated_at)
            VALUES('corpus','测试目录','seyk','fixture','local','local','synthetic','public_personal_use','approved_baseline','ready','now','now')""")
        for topic,unit in [('除数是两位数的除法','一、除法'),('乘法结合律','二、运算')]:
            c.execute("""INSERT INTO curriculum_topic(topic_id,corpus_id,grade_title,subject_title,version_title,semester,
              unit_title,normalized_title,title,lesson_kind,learning_objective,maturity,created_at,updated_at)
              VALUES(?,'corpus','四年级','数学','测试版','上册',?, ?,?,'instruction',?,'source_structured','now','now')""",
              (topic,unit,topic,topic,topic))
        c.execute("""INSERT INTO device_profile VALUES('dev','document_camera','cam','{}','verified','now')""")
        c.execute("""INSERT INTO sensor_lease(lease_id,session_id,device_id,device_type,status,opened_at,last_renewed_at,expires_at)
            VALUES('lease','a','dev','document_camera','active','now','now','2099-01-01')""")
        c.commit()
    plans = ProactivePlan(db)
    courses = [plans.create(child_id='student',semester='上册',subject='数学',edition='测试版',days=2,minutes_per_lesson=15,title=title,client_action_id=title)
               for title in ('周末班','平日晚课')]
    cloud = Teacher()
    service = ProactivePractice(db,cloud)
    scopes = [dict(child_id='student',session_id='a',plan_id=p['plan_id'],day_number=1) for p in courses]
    return db,plans,cloud,service,scopes


def run(coro):
    return asyncio.run(coro)


def test_numbered_worksheet_selective_progress_restart_and_idempotency(classroom,monkeypatch):
    db,plans,cloud,svc,(scope,b) = classroom
    items = run(svc.generate(**scope,client_action_id='make'))['items']
    assert [i['level'] for i in items] == list(LEVELS) and [i['position'] for i in items] == [1,2,3]
    assert len({i['worksheet_ref'] for i in items}) == 3 and 'expected_answer' not in str(items)
    old = run(svc.generate(**b,client_action_id='make-second'))['items']
    reopened = ProactivePractice(db,cloud)
    assert run(reopened.generate(**scope,client_action_id='another-key'))['items'] == items and len(cloud.calls)==4
    with pytest.raises(ProactivePracticeError,match='PRACTICE_ITEM_NOT_FOUND'):
        run(svc.answer(**b,item_id=items[0]['item_id'],answer='3',client_action_id='crossed'))
    for i,(item,answer) in enumerate(zip(items, ['3','6','17'])):
        result=run(reopened.answer(**scope,item_id=item['item_id'],answer=answer,assisted=i==1,client_action_id=f'r{i}'))
        assert result['day_completed'] == (i==2)
        assert result['judgement'] == ('incorrect' if i==2 else 'correct')
    assert run(svc.answer(**scope,item_id=items[2]['item_id'],answer='17',client_action_id='r2')) == result
    assert plans.get(child_id='student',plan_id=b['plan_id'])['current_day']==1
    plan=plans.get(child_id='student',plan_id=scope['plan_id'])
    assert plan['current_day']==2 and plan['days'][1]['review_goals']
    weak = plan['days'][1]['review_goals'][0]['weak_at']
    assert {'level':'提高题','kind':'incorrect'} in weak and {'level':'变式题','kind':'needed_help'} in weak
    assert svc.list_items(**scope)['day_completed'] and svc.list_items(**b)['items']==old
    from home_study_agent import proactive_plan
    from datetime import date
    tomorrow = date.fromisoformat(plan['days'][1]['scheduled_date'])
    monkeypatch.setattr(proactive_plan, '_today', lambda:tomorrow)
    next_sheet = run(svc.generate(**(scope | {'day_number':2}),client_action_id='next-class'))
    assert len(next_sheet['items'])==3
    targets = next(material['targets'] for kind,material in reversed(cloud.calls) if kind=='mistake_learning_practice')
    assert [(t['层次'],t['复测']) for t in targets if t['知识点']=='除数是两位数的除法'] == [('变式题',['needed_help']),('提高题',['incorrect'])]
    assert not {i['question'] for i in items}.intersection(i['question'] for i in next_sheet['items'])
    with db.connect() as c:
        assert [tuple(r) for r in c.execute('SELECT judgement,independent FROM proactive_practice_item WHERE plan_id=? AND day_number=1 ORDER BY position',(scope['plan_id'],))] == [('correct',1),('correct',0),('incorrect',1)]


def test_unfinished_work_is_visible_after_restart_without_advancing_or_mixing_plans(classroom):
    db, plans, cloud, service, (first, other) = classroom
    items = run(service.generate(**first, client_action_id='sheet-a'))['items']
    run(service.generate(**other, client_action_id='sheet-b'))
    def submit(i, answer, key, assisted=None):
        return run(service.answer(**first, item_id=items[i]['item_id'], answer=answer,
                                  assisted=assisted, client_action_id=key))
    submit(1,'6','helped',True)
    submit(1,'6','helped',True)
    submit(0,'3','unknown')
    assert submit(2,'我准备先从图上看看','retry')['judgement'] == 'needs_review'
    reopened = ProactivePlan(Database(db.path))
    summary = {p['plan_id']:p for p in reopened.list(child_id='student')}
    plan = summary[first['plan_id']]
    current = plan['days'][0]
    assert plan['completed_days'] == 0 and plan['current_day'] == 1 and not plan['weak_goals']
    assert current['practice_progress'] == {'total':3, 'checked':2, 'awaiting_review':1}
    assert current['outcome_counts'] == dict(correct_unconfirmed=1, correct_assisted=1,
                                             correct_independent=0, incorrect=0, partial=0)
    assert summary[other['plan_id']]['days'][0]['practice_progress'] == {'total':3, 'checked':0, 'awaiting_review':0}
    assert '我准备先从图上看看' not in str(summary)
    assert submit(2,'17','resolved',False)['day_completed']
    refreshed = plans.get(child_id='student',plan_id=first['plan_id'])
    assert refreshed['completed_days'] == 1 and refreshed['days'][0]['outcome_counts']['incorrect'] == 1
    assert all('practice_progress' not in day for day in refreshed['days'])


def test_parent_course_retains_level_of_incorrect_helped_work_across_completion(classroom):
    db, plans, _, service, (scope, other) = classroom
    items = run(service.generate(**scope, client_action_id='guided-review'))['items']
    for i in (2, 0, 1):
        run(service.answer(**scope, item_id=items[i]['item_id'], answer='17',
                           assisted=(True if i == 2 else False if i == 0 else None),
                           client_action_id=f'guided-level-{i}'))
        plan = ProactivePlan(Database(db.path)).get(child_id='student',plan_id=scope['plan_id'])
        day = plan['days'][0]
        assert day['assisted_review'] == [{'level':'提高题','incorrect':1,'partial':0}]
        assert day['outcome_counts']['incorrect'] == {2:1, 0:2, 1:3}[i]
        assert not any(item['question'] in str(day) for item in items)
        assert plan['completed_days'] == int(i == 1)
    assert 'assisted_review' not in plans.get(child_id='student',plan_id=other['plan_id'])['days'][0]


def test_report_keeps_course_level_and_support_together_for_validated_items_only(classroom, monkeypatch):
    from home_study_agent.daily_learner_progress import report_progress
    from home_study_agent import proactive_practice
    import sqlite3
    db, _, _, service, (scope, other) = classroom
    monkeypatch.setattr(proactive_practice, '_now', lambda:'2026-11-28T08:00:00Z')
    items = run(service.generate(**scope, client_action_id='report-sheet'))['items']
    for i, answer in enumerate(('3','6','17')):
        run(service.answer(**scope, item_id=items[i]['item_id'], answer=answer,
                           assisted=i!=0, client_action_id=f'report-{i}'))
    with db.connect() as c:
        c.execute("""UPDATE daily_session SET started_at='2026-11-28T07:00:00Z', status='completed',
                     ended_at='2026-11-28T09:00:00Z' WHERE session_id='a'""")
        c.commit()
    with sqlite3.connect(db.path) as c:
        entry = report_progress(c, 'student', 'a')
        rendered = ' '.join(r['observation'] for r in entry['items'])
        assert '基础题独立答对 1 题' in rendered
        assert '变式题提示后答对 1 题' in rendered
        assert '提高题提示后仍有误 1 题' in rendered
        assert '周末班' not in str(entry['items']) and scope['plan_id'] not in str(entry)
        assert not any(i['question'] in str(entry['items']) for i in items)
        assert not c.in_transaction
        c.execute("UPDATE proactive_practice_item SET answer='changed' WHERE item_id=?", (items[1]['item_id'],))
        after = report_progress(c, 'student', 'a')
        assert c.in_transaction
        assert '变式题提示后答对' not in str(after)
        assert after['source_version'] != entry['source_version']
        c.rollback()
        assert report_progress(c, 'student', 'a') == entry


def test_rejected_or_revoked_generation_leaves_no_questions(classroom):
    db,_,cloud,svc,(scope,_) = classroom
    cloud.verify=False
    with pytest.raises(ProactivePracticeError,match='PRACTICE_QUESTIONS_UNVERIFIED'):
        run(svc.generate(**scope,client_action_id='bad-questions'))
    assert svc.list_items(**scope)['items']==[]
    cloud.verify=True
    def revoke():
        with db.connect() as c:
            c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0')
            c.commit()
    cloud.before_verify=revoke
    with pytest.raises(ProactivePracticeError):
        run(svc.generate(**scope,client_action_id='revoked'))
    assert svc.list_items(**scope)['items']==[]


def test_independence_unknown_by_default_and_disclosure_survives_correction(classroom):
    from home_study_agent.learner_state import project_learner_state
    db,plans,cloud,svc,(scope,_) = classroom
    first,second,last = run(svc.generate(**scope,client_action_id='g'))['items']
    mark = dict(item_id=first['item_id'],answer='3',client_action_id='unknown')
    correct = run(svc.answer(**scope, **mark))
    assert correct['independent'] is None and correct['judgement']=='correct'
    assert run(svc.answer(**scope, **mark)) == correct
    with pytest.raises(ProactivePracticeError,match='PRACTICE_ACTION_CONFLICT'):
        run(svc.answer(**scope,**mark,assisted=False))
    explanation = '妈妈把算式写在纸上，我跟着填的。'
    result = run(svc.answer(**scope,item_id=second['item_id'],answer=explanation,assisted=False,client_action_id='explain'))
    assert result['judgement']=='needs_review' and result['pending_assisted'] is True
    reopened = ProactivePractice(db,cloud)
    assert reopened.list_items(**scope)['items'][1]['pending_assisted'] is True
    corrected = dict(item_id=second['item_id'],answer='6',assisted=False,client_action_id='corrected')
    saved = run(reopened.answer(**scope,**corrected))
    assert saved['judgement']=='correct' and saved['independent'] is False
    assert run(reopened.answer(**scope,**corrected))==saved
    run(reopened.answer(**scope,item_id=last['item_id'],answer='17',client_action_id='last'))
    plan = plans.get(child_id=scope['child_id'],plan_id=scope['plan_id'])
    counts = plan['days'][0]['outcome_counts']
    assert counts == dict(correct_independent=0, correct_unconfirmed=1, correct_assisted=1, incorrect=1, partial=0)
    assert {'level':'基础题','kind':'unconfirmed'} in plan['days'][1]['review_goals'][0]['weak_at']
    with db.connect() as c:
        skill, = project_learner_state(c, child_id='student')['skills']
        assert skill['counts']['correct_unconfirmed']==skill['counts']['assisted_correct']==1
        assert skill['counts']['independent_correct']==0 and skill['counts']['graded_correct']==2


def test_old_unchecked_box_is_unconfirmed_on_every_read_without_rewriting_history(classroom):
    from home_study_agent.learner_state import project_learner_state
    from home_study_agent.proactive_plan import export_course_data
    from home_study_agent.proactive_practice import _hash
    db,plans,cloud,svc,(scope,_) = classroom
    items = run(svc.generate(**scope,client_action_id='g'))['items']
    for i,(item,answer) in enumerate(zip(items,['3','6','17'])):
        run(svc.answer(**scope,item_id=item['item_id'],answer=answer,assisted=i==1,client_action_id=f'old-{i}'))
    with db.connect() as c:
        for row in c.execute('SELECT * FROM proactive_practice_item').fetchall():
            validation = json.loads(row['validation_json'])
            reported = validation['answer_check'].pop('reported_assisted')
            digest = _hash(['student','a',scope['plan_id'],1,row['item_id'],row['answer'],None,reported])
            c.execute('UPDATE proactive_practice_item SET validation_json=?,submit_hash=? WHERE item_id=?',
                      (json.dumps(validation),digest,row['item_id']))
        records = json.loads(c.execute('SELECT results_json FROM proactive_plan_day WHERE results_json IS NOT NULL').fetchone()[0])
        for record in records:
            record.pop('independence_confirmed',None)
        c.execute('UPDATE proactive_plan_day SET results_json=? WHERE results_json IS NOT NULL',(json.dumps(records),))
        c.commit()
    reopened = ProactivePractice(db,cloud)
    assert [i['independent'] for i in reopened.list_items(**scope)['items']] == [None,False,None]
    assert run(reopened.answer(**scope,item_id=items[0]['item_id'],answer='3',client_action_id='old-0'))['independent'] is None
    with db.connect() as c:
        exported = export_course_data(c,'student')
        assert [r['independent'] for r in exported['practice_items']] == [None,False,None]
        counts = exported['courses'][0]['days'][0]['outcome_counts']
        assert counts['correct_unconfirmed']==counts['correct_assisted']==1 and counts['correct_independent']==0
        skill, = project_learner_state(c,child_id='student')['skills']
        assert skill['counts']['correct_unconfirmed']==skill['counts']['assisted_correct']==1
        assert skill['counts']['independent_correct']==0
        assert c.execute('SELECT independent FROM proactive_practice_item WHERE position=1').fetchone()[0] == 1


def test_parent_sees_ungraded_draft_after_close_without_counting_it_as_an_attempt(classroom,monkeypatch):
    import sqlite3
    from home_study_agent import proactive_practice
    from home_study_agent.daily_learner_progress import report_progress
    from home_study_agent.learner_state import project_learner_state
    from home_study_agent.report_delivery import render_message
    db, _, cloud, service, (scope, other) = classroom
    monkeypatch.setattr(proactive_practice, '_now', lambda:'2026-11-28T08:00:00Z')
    item = run(service.generate(**scope,client_action_id='draft-sheet'))['items'][1]
    answer = '妈妈提示我先把图上的数量圈出来。'
    reply = run(service.answer(**scope,item_id=item['item_id'],answer=answer,assisted=True,client_action_id='retry'))
    assert reply['judgement']=='needs_review' and reply['pending_assisted']
    with db.connect() as c:
        c.execute("""UPDATE daily_session SET started_at='2026-11-28T07:00:00Z', status='completed',
                    ended_at='2026-11-28T09:00:00Z' WHERE session_id='a'""")
        c.commit()
    reopened = ProactivePlan(Database(db.path))
    def day():
        return reopened.get(child_id='student',plan_id=scope['plan_id'])['days'][0]
    assert day()['practice_progress'] == dict(total=3,checked=0,awaiting_review=1,resubmit_positions=[2])
    assert sum(day()['outcome_counts'].values())==0 and not day()['completed_at']
    assert 'practice_progress' not in reopened.get(child_id='student',plan_id=other['plan_id'])['days'][0]
    with sqlite3.connect(db.path) as c:
        entry = report_progress(c,'student','a')
        assert '变式题 1 题待核对' in str(entry['items']) and '独立答对' not in str(entry)
        assert not project_learner_state(c,child_id='student')['skills']
        assert all(secret not in str(entry) for secret in (answer,item['question'],item['item_id'],scope['plan_id'],'周末班'))
        snapshot = {'content':{'summary':{'learner_progress':entry['items']}},'parent_edit':{},'confidence':{}}
        _, text, html = render_message(snapshot)
        assert all('变式题 1 题待核对' in body and answer not in body for body in (text,html))
        assert '变式题' not in str(render_message(snapshot, 'minimal'))
        assert report_progress(c,'other','a') == {}
        c.execute("UPDATE daily_session SET ended_at='2026-11-28T07:45:00Z' WHERE session_id='a'")
        assert report_progress(c,'student','a') == {}
        c.rollback()
        c.execute("UPDATE proactive_practice_item SET validation_json=json_remove(validation_json, '$.pending_submitted_at')")
        assert report_progress(c,'student','a') == {}
        c.rollback()
        c.execute("UPDATE proactive_practice_item SET validation_json=json_set(validation_json, '$.pending_submitted_at', '2026-11-28T00:01:00Z')")
        c.execute("UPDATE daily_session SET started_at='2026-11-27T15:59:00Z' WHERE session_id='a'")
        assert report_progress(c,'student','a') == {}  # first minute after the family day ended
        c.rollback()
        assert report_progress(c,'student','a') == entry
        c.execute("""INSERT INTO daily_session(session_id,child_id,status,state,started_at,last_checkpoint_at,client_action_id,
            observation_status) VALUES('b','student','active','study','2026-11-28T10:00:00Z','now','later','enabled')""")
        c.commit()
    later = dict(scope,session_id='b')
    retry = ProactivePractice(Database(db.path), cloud)
    assert 'pending_answer' not in retry.list_items(**later)['items'][1]
    result = run(retry.answer(**later,item_id=item['item_id'],answer='6',assisted=False,client_action_id='resolved'))
    assert result['independent'] is False and result['judgement']=='correct'
    assert day()['practice_progress']==dict(total=3,checked=1,awaiting_review=0)
    assert day()['outcome_counts']['correct_assisted']==1
    with sqlite3.connect(db.path) as c:
        assert report_progress(c,'student','a') == {}


def test_paper_scope_manual_confirmation_restart_and_uncertainty(classroom):
    db,_,cloud,svc,(scope,_) = classroom
    first,second,last=run(svc.generate(**scope,client_action_id='g'))['items']
    def process(sid, image, key, keep):
        assert not keep
        text=image.decode()
        digest=hashlib.sha256(image).hexdigest()
        artifact='art-'+digest[:12]
        with db.connect() as c:
            c.execute("""INSERT INTO capture_artifact VALUES(?,'student',?,'document_ocr',null,?,.85,?,'completed','now',?)""",
                      (artifact,sid,text,json.dumps({'local_pipeline':{'image_sha256':digest}}),key))
            c.commit()
        return dict(artifact_id=artifact)
    workflow=SimpleNamespace(process=process)
    async def capture(item,key,text):
        return await svc.capture(workflow,**scope,item_id=item['item_id'],lease_id='lease',image_bytes=text.encode(),client_action_id=key)
    with pytest.raises(ProactivePracticeError,match='PRACTICE_DIFFERENT_WORKSHEET'):
        run(capture(first,'other',second['worksheet_ref']+' 6'))
    with db.connect() as c:
        assert c.execute("SELECT artifact_type FROM capture_artifact WHERE child_id='student'").fetchone()[0]=='course_practice_rejected'
    text= first['worksheet_ref']+'\n孩子的答案 3'
    paper = run(capture(first,'photo',text))
    assert paper['needs_confirmation'] and paper['recognized_text']==text
    assert run(capture(first,'photo',text))==paper
    reopen=ProactivePractice(db,cloud)
    assert reopen.list_items(**scope)['items'][0]['pending_capture']==paper
    def progress():
        return ProactivePlan(Database(db.path)).get(child_id='student',plan_id=scope['plan_id'])['days'][0]['practice_progress']
    assert progress()==dict(total=3,checked=0,awaiting_review=1,paper_positions=[1])
    from home_study_agent.daily_learner_progress import report_progress
    with db.connect() as c:
        c.execute("""UPDATE daily_session SET started_at='2026-11-28T07:00:00Z', status='completed',
                    ended_at='2026-11-28T09:00:00Z' WHERE session_id='a'""")
        c.execute("UPDATE capture_artifact SET created_at='2026-11-28T08:00:00Z'")
        entry = report_progress(c, 'student', 'a')
        assert '基础题 1 题待核对' in str(entry['items']) and text not in str(entry)
        c.execute("UPDATE daily_session SET observation_revision=observation_revision+1 WHERE session_id='a'")
        assert report_progress(c, 'student', 'a') == {}
        c.execute("UPDATE daily_session SET observation_revision=observation_revision-1 WHERE session_id='a'")
        c.execute("DELETE FROM capture_artifact WHERE artifact_id=?", (paper['artifact_id'],))
        assert report_progress(c, 'student', 'a') == {}
        c.rollback()
    with pytest.raises(ProactivePracticeError,match='PRACTICE_CAPTURE_CHANGED'):
        run(reopen.answer(**scope,item_id=second['item_id'],answer='6',artifact_id=paper['artifact_id'],client_action_id='cross'))
    with pytest.raises(ProactivePracticeError,match='PRACTICE_SELECT_CURRENT_RESPONSE'):
        run(reopen.answer(**scope,item_id=first['item_id'],answer=text,artifact_id=paper['artifact_id'],client_action_id='whole'))
    assert run(reopen.answer(**scope,item_id=first['item_id'],answer='3',artifact_id=paper['artifact_id'],client_action_id='r'))['judgement']=='correct'
    assert progress()==dict(total=3,checked=1,awaiting_review=0)
    # A paragraph not addressed by the structured checks cannot advance the class.
    r=run(reopen.answer(**scope,item_id=last['item_id'],answer='我准备先从图上看看',client_action_id='ambiguous'))
    assert r['judgement']=='needs_review' and not r['day_completed']
    saved = ProactivePractice(db,cloud).list_items(**scope)['items'][-1]
    assert saved['status']=='ready' and saved['pending_answer']=='我准备先从图上看看'
    from home_study_agent.proactive_plan import purge_course_data
    pending = run(capture(last,'photo2',last['worksheet_ref']+' 17'))
    assert progress()['awaiting_review']==1
    r = run(reopen.answer(**scope,item_id=last['item_id'],answer='我准备先从图上看看',
                          artifact_id=pending['artifact_id'],assisted=False,client_action_id='ambiguous-photo'))
    assert r['judgement']=='needs_review' and r['pending_assisted'] is False
    assert progress()['awaiting_review']==1
    with db.connect() as c:
        purge_course_data(c,'student','media',pending['artifact_id'])
        c.commit()
        row = c.execute('SELECT * FROM proactive_practice_item WHERE item_id=?',(last['item_id'],)).fetchone()
        assert row['pending_assisted'] is None and 'pending_independent' not in json.loads(row['validation_json'])
    assert progress()==dict(total=3,checked=1,awaiting_review=0)


def test_real_local_ocr_on_printed_paper_keeps_response_bound_after_restart(classroom,tmp_path):
    import io
    from PIL import Image, ImageDraw, ImageFont
    from home_study_agent.app import create_app
    from home_study_agent.config import Settings
    db,_,cloud,svc,(scope,_) = classroom
    item = run(svc.generate(**scope,client_action_id='prepare-paper'))['items'][0]
    image = Image.new('RGB',(1200,800),'white')
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=45)
    for y,text in [(90,'Mathematics review'),(240,'Exercise 1     81 / 27'),(410,'My answer is 3')]:
        draw.text((140,y),text,fill='black',font=font)
    picture=io.BytesIO()
    image.save(picture,'PNG')
    settings=Settings(data_dir=tmp_path,database_path=db.path,maintenance_enabled=False)
    workflow=create_app(settings).state.ocr_workflow
    receipt=run(svc.capture(workflow,**scope,item_id=item['item_id'],lease_id='lease',image_bytes=picture.getvalue(),
                            client_action_id='actual-local-ocr'))
    assert 'answer' in receipt['recognized_text'].lower() and '3' in receipt['recognized_text']
    restored=ProactivePractice(db,cloud)
    assert restored.list_items(**scope)['items'][0]['pending_capture']==receipt
    assert run(restored.answer(**scope,item_id=item['item_id'],artifact_id=receipt['artifact_id'],
                               answer='3',client_action_id='confirmed-real-ocr'))['judgement']=='correct'


def test_concurrent_preparation_cannot_replace_printed_sheet(classroom):
    db,_,cloud,svc,(scope,_) = classroom
    async def race():
        started, release = asyncio.Event(), asyncio.Event()
        original = cloud.complete
        async def delayed(req):
            if req.request_type=='mistake_learning_practice':
                started.set()
                await release.wait()
            return await original(req)
        cloud.complete=delayed
        first=asyncio.create_task(svc.generate(**scope,client_action_id='create-first'))
        await started.wait()
        try:
            with pytest.raises(ProactivePracticeError,match='PRACTICE_GENERATION_IN_PROGRESS'):
                await svc.generate(**scope,client_action_id='concurrent')
        finally:
            release.set()
        sheet=await first
        assert (await svc.generate(**scope,client_action_id='repeat'))==sheet and len(cloud.calls)==2
    run(race())


def test_dedicated_gateway_verifies_minimal_cloud_questions_before_publication(classroom,tmp_path,normal_provider_owner):
    import httpx
    from home_study_agent.config import Settings
    from home_study_agent.model_gateway import ModelGateway
    db,_,teacher,_,(scope,_) = classroom
    sent = []
    async def transport(req):
        payload=json.loads(req.content)
        assert req.url.host == 'tutor.invalid'
        assert scope['plan_id'] not in req.content.decode() and '小禾' not in req.content.decode()
        messages=payload['messages']
        kind='mistake_learning_verify' if '独立题目核对员' in messages[0]['content'] else 'mistake_learning_practice'
        result=await teacher.complete(SimpleNamespace(pre_dispatch=lambda:None,request_type=kind,messages=messages))
        sent.append(kind)
        return httpx.Response(200,request=req,json={'choices':[{'message':{'content':result.content},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':81,'completion_tokens':55}})
    settings=Settings(data_dir=tmp_path,database_path=db.path,maintenance_enabled=False,model_api_key='synthetic-primary',
                      tutor_explanation_api_key='synthetic-course-teacher',tutor_explanation_base_url='https://tutor.invalid/v1')
    async def flow():
        gateway=ModelGateway(settings,transport=httpx.MockTransport(transport))
        try:
            return await ProactivePractice(db,gateway).generate(**scope,client_action_id='actual-gateway')
        finally:
            await gateway.close()
    assert len(run(flow())['items'])==3
    assert sent==['mistake_learning_practice','mistake_learning_verify']
    with db.connect() as c:
        proof=json.loads(c.execute('SELECT validation_json FROM proactive_practice_item LIMIT 1').fetchone()[0])
        assert proof['check']['generation']['prompt_tokens']==81 and proof['check']['verification']['completion_tokens']==55


@pytest.mark.parametrize("steps_shown", [True, False])
def test_explained_answer_scored_only_with_two_evidence_based_reviews(classroom, steps_shown):
    from dataclasses import replace
    db,_,cloud,svc,(scope,_) = classroom
    original=cloud.complete
    replies=[]
    async def review(req):
        if req.request_type == 'mistake_learning_practice':
            generated=await original(req)
            payload=json.loads(generated.content)
            first=payload['candidates'][0]
            first['prompt']+='请写出算式和结果。'
            first['expected_answer']={'keywords':['列出81÷27','商为三，允许等价说法']}
            return replace(generated,content=json.dumps(payload,ensure_ascii=False))
        if req.request_type != 'mistake_learning_answer':
            return await original(req)
        req.pre_dispatch()
        payload=json.loads(req.messages[-1]['content'])
        replies.append(payload)
        if 'response' not in payload:
            reply={'status':'ready','task_points':['列出81÷27','商为三，允许等价说法']}
        else:
            reply={'version':'formative_criterion_review_v1','confidence':.94,'rubric_dimensions':[],
                   'criterion_checks':[{'criterion_index':0,'status':'supported' if steps_shown else 'not_addressed',
                                        'response_quotes':['81÷27'] if steps_shown else [],'rationale':'核对列式。'},
                                       {'criterion_index':1,'status':'supported','response_quotes':['三个'],
                                       'rationale':'孩子说明了平均分以后每组所得。'}],
                   'feedback':{'acknowledgement':'你解释了平均分后每组所得。','focus_index':None if steps_shown else 0,
                               'question':None if steps_shown else '你是怎样列式的？'},
                   'next_check':'换一个分组情境独立计算。'}
        return ModelResult(content=json.dumps(reply,ensure_ascii=False),provider='controlled',
                           model='criterion-check',latency_ms=2)
    cloud.complete=review
    item=run(svc.generate(**scope,client_action_id='make'))['items'][0]
    answer='用81÷27求组数，共三个组。' if steps_shown else '共有三个组。'
    result=run(svc.answer(**scope,item_id=item['item_id'],answer=answer,client_action_id='explain'))
    expected='correct' if steps_shown else 'partial'
    assert result['judgement']==expected and len(replies)==3
    assert ProactivePractice(db,cloud).list_items(**scope)['items'][0]['judgement']==expected
    with db.connect() as c:
        evidence=json.loads(c.execute('SELECT validation_json FROM proactive_practice_item WHERE item_id=?',(item['item_id'],)).fetchone()[0])
        assert evidence['answer_check']['checks'][1]['response_quotes']==['三个']
        assert set(evidence['answer_check']['calls'])=={'rubric','assessment','verify'}


@pytest.mark.parametrize('field,changed', [('judgement','incorrect'), ('question','换过题干'),
                                         ('level','提高题'), ('reference_json','{}')])
def test_changed_graded_task_cannot_advance_or_change_later_lessons(classroom,field,changed):
    from home_study_agent.learner_state import project_learner_state
    db, plans, cloud, svc, (scope, _) = classroom
    items = run(svc.generate(**scope,client_action_id='start-day'))['items']
    def answer(i):
        return run(svc.answer(**scope, item_id=items[i]['item_id'], answer=['3','6','17'][i],
                              assisted=False, client_action_id='response-'+str(i)))
    assert answer(0)['judgement']=='correct'
    assert answer(1)['judgement']=='correct'
    ident = items[0]['item_id']
    with db.connect() as c:
        before = c.execute(f'SELECT {field} FROM proactive_practice_item WHERE item_id=?',(ident,)).fetchone()[0]
        assert before != changed
        c.execute(f'UPDATE proactive_practice_item SET {field}=? WHERE item_id=?',(changed,ident))
        c.commit()
    svc = ProactivePractice(Database(db.path),cloud)
    with db.connect() as c:
        state = project_learner_state(c,child_id=scope['child_id'],session_id=scope['session_id'])
        assert not any('course:'+ident in s['evidence_refs'] for s in state['skills'])
    day = plans.get(child_id=scope['child_id'],plan_id=scope['plan_id'])['days'][0]
    assert day['practice_progress']==dict(total=3,checked=1,awaiting_review=1)
    with pytest.raises(ProactivePracticeError, match='PRACTICE_ACTION_CONFLICT'):
        answer(0)
    with pytest.raises(ProactivePracticeError, match='PRACTICE_SOURCE_CHANGED'):
        answer(2)
    assert plans.get(child_id=scope['child_id'],plan_id=scope['plan_id'])['completed_days']==0
    with db.connect() as c:
        c.execute(f'UPDATE proactive_practice_item SET {field}=? WHERE item_id=?',(before,ident))
        c.commit()
    assert svc.list_items(**scope)['items'][2]['pending_answer']=='17'
    assert answer(2)['day_completed']


@pytest.mark.parametrize('foreign', [False, True])
@pytest.mark.parametrize('legacy', [False, True])
def test_resume_grades_requires_same_child_but_not_same_active_session(classroom, foreign, legacy):
    from home_study_agent.proactive_plan import export_course_data
    from home_study_agent.proactive_practice import _hash
    db, plans, cloud, svc, (scope, _) = classroom
    items = run(svc.generate(**scope, client_action_id='resume-sheet'))['items']
    def answer(i):
        return run(svc.answer(**scope, item_id=items[i]['item_id'], answer=['3','6','17'][i],
                              assisted=False, client_action_id='answer-'+str(i)))
    assert answer(0)['judgement'] == 'correct'
    first = items[0]['item_id']
    with db.connect() as c:
        if legacy:
            old_hash = _hash(['student','a',scope['plan_id'],1,first,'3',None,False])
            c.execute("""UPDATE proactive_practice_item SET validation_json=json_remove(validation_json,
                '$.answer_check.reported_assisted','$.answer_check.receipt_version','$.issued_digest'),
                submit_hash=? WHERE item_id=?""", (old_hash, first))
        c.execute("INSERT INTO child_profile VALUES('other','小海','四年级','南京','active','now','now')")
        c.execute("UPDATE daily_session SET child_id=?,status='completed',state='completed' WHERE session_id='a'",
                  ('other' if foreign else 'student',))
        c.execute("""INSERT INTO daily_session(session_id,child_id,status,state,started_at,last_checkpoint_at,
            client_action_id,observation_status) VALUES('b','student','active','study','now','now','start-b','enabled')""")
        c.commit()
    scope = {**scope, 'session_id':'b'}
    svc = ProactivePractice(Database(db.path), cloud)
    def course():
        return plans.get(child_id='student',plan_id=scope['plan_id'])
    assert course()['days'][0]['practice_progress'] == dict(total=3, checked=int(not foreign), awaiting_review=int(foreign))
    with db.connect() as c:
        exported = export_course_data(c, 'student')['practice_items']
        assert any(r['item_id']==first and r['answer']=='3' for r in exported) is (not foreign)
    if foreign:
        with pytest.raises(ProactivePracticeError, match='PRACTICE_SOURCE_CHANGED'):
            svc.list_items(**scope)
        with pytest.raises(ProactivePracticeError, match='PRACTICE_SOURCE_CHANGED'):
            answer(1)
        assert course()['completed_days']==0
        with db.connect() as c:
            c.execute("UPDATE daily_session SET child_id='student' WHERE session_id='a'")
            c.commit()
    original = svc.list_items(**scope)['items'][0]
    assert original['reviewed_answer']=='3' and original['independent'] is (None if legacy else True)
    assert answer(1)['judgement']=='correct'
    assert answer(2)['day_completed']
    assert course()['completed_days']==1


def test_issued_reference_must_still_match_before_first_grading(classroom):
    db, _, cloud, svc, (scope, _) = classroom
    first = run(svc.generate(**scope,client_action_id='issue'))['items'][0]
    with db.connect() as c:
        c.execute("UPDATE proactive_practice_item SET question='换题' WHERE item_id=?", (first['item_id'],))
        c.commit()
    reopened = ProactivePractice(Database(db.path),cloud)
    with pytest.raises(ProactivePracticeError,match='PRACTICE_SOURCE_CHANGED'):
        reopened.list_items(**scope)
    with pytest.raises(ProactivePracticeError,match='PRACTICE_SOURCE_CHANGED'):
        run(reopened.answer(**scope,item_id=first['item_id'],answer='3',assisted=False,client_action_id='answer-after-change'))
    with db.connect() as c:
        row = c.execute("SELECT answer,judgement,answer_claim FROM proactive_practice_item WHERE item_id=?",(first['item_id'],)).fetchone()
        assert tuple(row)==(None,None,None)
