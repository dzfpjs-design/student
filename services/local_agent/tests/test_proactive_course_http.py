"""HTTP → course schedule → ordinary Tutor → leveled assessment → next lesson."""
import json
from datetime import date, timedelta

from home_study_agent.model_gateway import ModelResult
from test_app import client_for
from test_proactive_practice import Teacher


class CourseGateway(Teacher):
    configured = True
    fallback_configured = True

    verifier_online = True

    def independent_provider(self, provider):
        return ('independent-test','math-verifier') if self.verifier_online else None

    async def complete_on_provider(self, provider, request):
        if request.pre_dispatch:
            request.pre_dispatch()
        return ModelResult(content='METHOD_ONLY',provider=provider,model='math-verifier',latency_ms=1)

    async def complete(self, request):
        if request.request_type.startswith('mistake_'):
            return await super().complete(request)
        self.calls.append((request.request_type, request.messages))
        if request.request_type.startswith('tutor_hint_level'):
            board = {'title':'除法中的等份','segments':[{
                'narration':'举个例子，八十一支铅笔，每二十七支分为一组。你会怎样列式？',
                'blocks':[{'kind':'formula','latex':r'81\div 27','text':'从总量找组数'},
                          {'kind':'question','text':'怎样用乘法检查？'}]}]}
            if '英语上册复习计划' in str(request.messages):
                board = {'title':'问物品数量','segments':[{
                    'narration':'桌上有三个苹果。比如 How many apples are there？你能完整回答吗？',
                    'blocks':[{'kind':'text','text':'How many apples are there?'}]}]}
            content = json.dumps({'blackboard':board},ensure_ascii=False)
        else:
            content = 'VERIFIED'
        return ModelResult(content=content, provider='synthetic-test',model='course-test',latency_ms=1)


def seed_books(db):
    with db.connect() as c:
        c.execute("""INSERT INTO curriculum_corpus(corpus_id,title,corpus_type,source_database_path,transcript_root_path,
            video_root_path,source_ref,license_status,review_status,status,imported_at,updated_at)
            VALUES('sample','合成目录','seyk','fixture','local','local','synthetic','public_personal_use','approved_baseline','ready','now','now')""")
        for ix,(subject,unit,topic) in enumerate([
            ('数学','除法','除数是两位数的除法'),('数学','乘法','乘法结合律'),
            ('英语','How many?','How many?'),('英语','I like dogs','I like dogs')]):
            c.execute("""INSERT INTO curriculum_topic(topic_id,corpus_id,grade_title,subject_title,version_title,semester,
              unit_title,normalized_title,title,lesson_kind,learning_objective,maturity,created_at,updated_at)
              VALUES(?,'sample','四年级',?,'测试版','上册',?,?,?,'instruction',?,'source_structured','now','now')""",
              ('sample-'+str(ix),subject,unit,topic,topic,topic))
        c.commit()


def ok(response):
    assert response.is_success, response.text[:900]
    return response.json()


def test_parent_course_to_current_lesson_and_actual_progress_survives_restart(tmp_path, monkeypatch):
    gateway = CourseGateway()
    cid = 'child-primary-4'
    base = '/v1/parent/children/'+cid+'/review-course'
    with client_for(tmp_path,model_gateway=gateway) as client:
        token = ok(client.post('/v1/parent/setup',json={'pin':'2468'}))['parent_token']
        headers={'X-HSC-Parent':token}
        ok(client.put('/v1/parent/privacy',headers=headers,json={'cloud_model_text_allowed':True}))
        seed_books(client.app.state.repository.database)
        assert client.get(base).status_code in (401,403)
        plans=[]
        for subject in ('数学','英语'):
            books=ok(client.get(base+'/textbooks',params={'subject':subject,'semester':'上册'},headers=headers))['textbooks']
            assert '测试版' in [b['edition'] for b in books]
            body=dict(request='给四年级孩子安排两天'+subject+'复习，每次15分钟', title=subject+'复习',
                subject=subject,semester='上册',days=2,edition='测试版',client_action_id='new-course-'+subject)
            created=ok(client.post(base,headers=headers,json=body))['plan']
            assert ok(client.post(base,headers=headers,json=body))['plan']['plan_id']==created['plan_id']
            plans.append(created['plan_id'])
        sid=ok(client.post('/v1/sessions',json={'child_id':cid,'client_action_id':'test-course-start'}))['session_id']
        url=f'/v1/sessions/{sid}/review-course'
        today=ok(client.get(url))
        assert {x['plan_id'] for x in today['agenda']['scheduled']}==set(plans)
        lesson=f'{url}/{plans[0]}/days/1'
        gateway.verifier_online=False
        blocked=client.post(lesson+'/start',json={'client_action_id':'lesson-one-play'})
        assert blocked.status_code==503 and blocked.json()['detail']['code']=='COURSE_LESSON_VERIFICATION_REQUIRED'
        gateway.verifier_online=True
        turn=ok(client.post(lesson+'/start',json={'client_action_id':'lesson-one-play'}))
        assert turn['output_envelope']['review_course_lesson']['plan_id']==plans[0]
        board=turn['output_envelope']['result']['blackboard']
        assert board['source'] in ('model_structured','model_structured_repaired'), (board['source'],turn['verification_status'])
        assert any(block['kind']=='formula' for seg in board['segments'] for block in seg['blocks'])
        assert turn['answer']
        again=ok(client.post(lesson+'/start',json={'client_action_id':'lesson-other-button'}))
        assert again['turn_id']==turn['turn_id']
        assert client.post(f'{url}/{plans[0]}/days/2/start',json={'client_action_id':'invalid-future-day'}).status_code==409
        pack=ok(client.post(lesson+'/practice',json={'client_action_id':'generate-paper-class'}))
        assert [q['level'] for q in pack['items']]==['基础题','变式题','提高题']
        for i,(item,answer) in enumerate(zip(pack['items'],['3','0','18'])):
            assert item['worksheet_ref'].startswith('XZ-')
            result=ok(client.post(lesson+'/practice/'+item['item_id']+'/answer',json={
                'client_action_id':'course-answer-'+str(i),'answer':answer}))
            if i == 1:
                overview = {p['plan_id']:p for p in ok(client.get(base,headers=headers))['plans']}
                day = overview[plans[0]]['days'][0]
                assert overview[plans[0]]['completed_days'] == 0
                assert day['practice_progress'] == {'total':3,'checked':2,'awaiting_review':0}
                assert day['outcome_counts']['correct_unconfirmed'] == 1
                assert day['outcome_counts']['incorrect'] == 1
                assert 'practice_progress' not in overview[plans[1]]['days'][0]
        assert result['day_completed']
    with client_for(tmp_path,model_gateway=gateway) as client:
        snapshot=ok(client.get(url))
        byid={p['plan_id']:p for p in snapshot['plans']}
        assert byid[plans[0]]['completed_days']==1 and byid[plans[1]]['completed_days']==0
        assert byid[plans[0]]['days'][1]['review_goals'] and not byid[plans[1]]['days'][1]['review_goals']
        assert ok(client.get(lesson+'/practice'))['items'][1]['judgement']=='incorrect'

        english=ok(client.post(f'{url}/{plans[1]}/days/1/start',json={'client_action_id':'start-english-course'}))
        assert english['subject']=='英语' and english['output_envelope']['review_course_lesson']['plan_id']==plans[1]
        assert 'How many' in english['answer']
        assert '变式题未做对' not in english['question']
        tomorrow = date.fromisoformat(byid[plans[0]]['days'][0]['scheduled_date']) + timedelta(days=1)
        monkeypatch.setattr('home_study_agent.proactive_plan._today',lambda:tomorrow)
        tomorrow_url=f'{url}/{plans[0]}/days/2/start'
        second=ok(client.post(tomorrow_url,json={'client_action_id':'next-math-review'}))
        assert second['subject']=='数学' and second['output_envelope']['review_course_lesson']['day_number']==2
        assert '变式题未做对' in second['question'] and 'How many' not in second['question']
        last_request=next(msg for kind,msg in reversed(gateway.calls) if kind.startswith('tutor_hint_level'))
        assert '变式题未做对' in str(last_request) and 'How many apples' not in str(last_request)


def test_same_paper_answer_yesterday_changes_actual_course_and_printable_work_today(tmp_path, monkeypatch):
    """Two isolated installations. The sole difference in the first paper answer is assistance."""
    from datetime import datetime, timezone
    import home_study_agent.proactive_plan as plan_module
    import home_study_agent.proactive_practice as paper_module

    now = datetime.now(timezone.utc).astimezone()
    yesterday = now - timedelta(days=1)
    child = 'child-primary-4'
    outcomes = {}
    for assisted in (True, False, None):
        store = tmp_path / {True:'guided', False:'independent', None:'untouched'}[assisted]
        store.mkdir()
        gateway = CourseGateway()
        with monkeypatch.context() as clock, client_for(store,model_gateway=gateway) as client:
            clock.setattr(plan_module, '_today', lambda:yesterday.date())
            clock.setattr(plan_module, '_now', lambda:yesterday.isoformat())
            clock.setattr(paper_module, '_now', lambda:yesterday.isoformat())
            token = ok(client.post('/v1/parent/setup',json={'pin':'2468'}))['parent_token']
            headers = {'X-HSC-Parent':token}
            ok(client.put('/v1/parent/privacy',headers=headers,json={'cloud_model_text_allowed':True}))
            db = client.app.state.repository.database
            seed_books(db)
            with db.connect() as c:
                c.execute("DELETE FROM curriculum_topic WHERE topic_id='sample-1'")
                c.commit()
            plan = ok(client.post('/v1/parent/children/'+child+'/review-course',headers=headers,json=dict(
                subject='数学',semester='上册',days=2,edition='测试版',minutes_per_lesson=5,
                client_action_id='scope-course-start')))['plan']
            first_id = plan['plan_id']
            sid = ok(client.post('/v1/sessions',json={'child_id':child,'client_action_id':'begin-child-school'}))['session_id']
            api = f'/v1/sessions/{sid}/review-course'
            day1 = f'{api}/{first_id}/days/1'
            initial = ok(client.post(day1+'/practice',json={'client_action_id':'make-first-sheet'}))
            assert [q['level'] for q in initial['items']] == ['基础题']
            item = initial['items'][0]
            # The original client always sent assisted=false for an untouched checkbox.
            body = {'answer':'3', 'assisted':bool(assisted), 'client_action_id':'submit-first-sheet'}
            if assisted is False:
                body['independent_confirmed'] = True
            result = ok(client.post(day1+'/practice/'+item['item_id']+'/answer',json=body))
            assert result['day_completed'] and result['judgement']=='correct'
            assert result['independent'] is (None if assisted is None else not assisted)
        with client_for(store,model_gateway=gateway) as client:
            day2 = f'{api}/{first_id}/days/2'
            overview = ok(client.get(api))['plan']
            assert overview['completed_days']==1
            counts = overview['days'][0]['outcome_counts']
            assert counts['correct_independent'] == int(assisted is False)
            assert counts['correct_assisted'] == int(assisted is True)
            assert counts['correct_unconfirmed'] == int(assisted is None)
            assert ok(client.post(day1+'/practice/'+item['item_id']+'/answer',json=body))==result
            day = overview['days'][1]
            assert len(day['teaching_focus']) == 1
            saved = ok(client.post(day2+'/start',json={'client_action_id':'play-second-lesson'}))
            assert day['teaching_focus'][0]['instruction'] in saved['question']
            sheet = ok(client.post(day2+'/practice',json={'client_action_id':'prepare-second-sheet'}))
            assert sheet['time_budget']['planned_minutes'] <= 3
            assert len(sheet['items']) == 1
            issued = sheet['items'][0]
            assert not issued['judgement'] and issued['worksheet_ref'].startswith('XZ-')
            outcomes[assisted] = (day['teaching_focus'][0]['instruction'], issued['level'], issued['question'])
        with client_for(store,model_gateway=gateway) as client:
            count = len(gateway.calls)
            restored = ok(client.get(day2+'/practice'))
            assert restored['items'] == sheet['items']
            assert ok(client.post(day2+'/start',json={'client_action_id':'restore-second-lesson'}))['turn_id'] == saved['turn_id']
            assert len(gateway.calls) == count
    assert outcomes[True][1]=='基础题'
    assert outcomes[False][1]=='变式题'
    assert outcomes[None][0] not in (outcomes[True][0],outcomes[False][0])
    assert outcomes[True][0]!=outcomes[False][0] and outcomes[True][2]!=outcomes[False][2]
