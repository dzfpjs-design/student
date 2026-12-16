"""OCR ambiguity and worksheet ownership through the real course HTTP routes."""
import base64
import hashlib
import json
from uuid import uuid4
from test_app import client_for
from test_proactive_course_http import CourseGateway, ok, seed_books


def test_multi_item_paper_is_scoped_before_the_child_confirms_and_after_restart(tmp_path, monkeypatch):
    gateway = CourseGateway()
    cid = 'child-primary-4'
    with client_for(tmp_path,model_gateway=gateway) as client:
        token = ok(client.post('/v1/parent/setup',json={'pin':'2468'}))['parent_token']
        headers = {'X-HSC-Parent':token}
        ok(client.put('/v1/parent/privacy',headers=headers,json={'cloud_model_text_allowed':True}))
        db = client.app.state.repository.database
        seed_books(db)
        sid=ok(client.post('/v1/sessions',json={'child_id':cid,'client_action_id':'paper-test-session'}))['session_id']
        with db.connect() as c:
            c.execute("""INSERT INTO device_profile VALUES('test-camera','document_camera','camera','{}','verified','now')""")
            c.execute("""INSERT INTO sensor_lease(lease_id,session_id,device_id,device_type,status,opened_at,last_renewed_at,expires_at)
                VALUES('test-lease',?,'test-camera','document_camera','active','now','now','2099-01-01')""",(sid,))
            c.commit()
        def recognized(session,image,key,store_raw):
            assert not store_raw
            ident, digest = str(uuid4()),hashlib.sha256(image).hexdigest()
            with db.connect() as c:
                c.execute("""INSERT INTO capture_artifact VALUES(?, ?,?,'document_ocr',null,?,.95,?,'completed','now',?)""",
                    (ident,cid,session,image.decode(),json.dumps({'local_pipeline':{'image_sha256':digest}}),key))
                c.commit()
            return {'artifact_id':ident}
        monkeypatch.setattr(client.app.state.ocr_workflow,'process',recognized)
        lessons = []
        for title in ('数学周末复习','数学课前复习'):
            plan = ok(client.post('/v1/parent/children/'+cid+'/review-course',headers=headers,json={
                'title':title,'subject':'数学','semester':'上册','days':2,'minutes_per_lesson':15,'edition':'测试版',
                'client_action_id':'paper-course-'+title}))['plan']
            lesson = f'/v1/sessions/{sid}/review-course/{plan["plan_id"]}/days/1/practice'
            items = ok(client.post(lesson,json={'client_action_id':'paper-supply-'+title}))['items']
            lessons.append((lesson,items))
        path, items = lessons[0]
        middle = items[1]
        target = path+'/'+middle['item_id']
        def capture(text):
            return client.post(target+'/capture',json={'client_action_id':'paper-'+str(uuid4()),'lease_id':'test-lease',
                                                     'image_base64':base64.b64encode(text.encode()).decode()})
        foreign = lessons[1][1][1]['worksheet_ref']
        def fullwidth(text):
            return ''.join(chr(ord(c)+0xFEE0) for c in text)
        for text in ['第2题题号'+fullwidth(foreign)+'\n确认作答：6\n',
                     middle['worksheet_ref']+'\n第一张纸的作答：3\n第2张纸题号'+foreign+'\n作答：6']:
            wrong = capture(text)
            assert wrong.status_code==409 and wrong.json()['detail']['code']=='PRACTICE_DIFFERENT_WORKSHEET', wrong.text
        unreadable = capture('第２题 XZ-??????29\n纸面有局部遮挡，上一行未读清。')
        assert unreadable.status_code==422 and unreadable.json()['detail']['code']=='PRACTICE_OCR_UNREADABLE'
        missing = capture('第 1 题 基础题\n作答 3\n第 2 题 变式题\n作答 6')
        assert missing.status_code==422 and missing.json()['detail']['code']=='PRACTICE_OCR_UNREADABLE'
        first, second, third = [i['worksheet_ref'] for i in items]
        raw=f'第 1 题 基础题 {first}\n作答 3\n第２题 变式题{fullwidth(second)}\n作答 6\n第 3 题 提高题 {third}\n作答 18'
        saved=ok(capture(raw))
        assert saved['needs_confirmation'] and '作答 6' in saved['recognized_text']
        assert all(t not in saved['recognized_text'] for t in ['作答 3','作答 18','第 3 题'])
        overview = ok(client.get('/v1/parent/children/'+cid+'/review-course', headers=headers))['plans']
        counts = {p['title']:p['days'][0]['practice_progress'] for p in overview}
        assert counts['数学周末复习']==dict(total=3,checked=0,awaiting_review=1,paper_positions=[2])
        assert counts['数学课前复习']==dict(total=3,checked=0,awaiting_review=0)
        assert '作答 6' not in str(overview) and second not in str(overview)
    with client_for(tmp_path,model_gateway=gateway) as client:
        reopened=ok(client.get(path))['items']
        assert all(i['status']=='ready' for i in reopened)
        assert reopened[1]['pending_capture']==saved
        grade=ok(client.post(target+'/answer',json={'answer':'6','artifact_id':saved['artifact_id'],
                                                   'client_action_id':'pupil-confirms-scoped-answer'}))
        assert grade['judgement']=='correct' and not grade['day_completed']
        current = ok(client.get(f'/v1/sessions/{sid}/review-course'))['plans']
        updated = next(p for p in current if p['title']=='数学周末复习')['days'][0]
        assert updated['practice_progress']==dict(total=3,checked=1,awaiting_review=0)
        assert updated['outcome_counts']['correct_unconfirmed']==1
        assert all(i['status']=='ready' for i in ok(client.get(lessons[1][0]))['items'])
