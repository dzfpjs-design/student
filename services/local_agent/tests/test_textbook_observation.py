"""Exercise actual preview, publication, storage and report boundaries with synthetic words."""
import base64
import cv2
import numpy as np
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from home_study_agent.database import Database
from home_study_agent.daily_report_frozen_snapshot import _decrypt
from home_study_agent.daily_report_visual_submission import _render
from home_study_agent.daily_visual_evidence import project_daily_visual_evidence
from home_study_agent.document_monitoring import DocumentMonitoringService
from home_study_agent.document_observation_segments import DocumentObservationSegments
from home_study_agent.parent_daily_visual_preview import parent_daily_visual_preview
from home_study_agent.textbook_observation import report_textbooks
from test_app import client_for
from test_daily_report_candidate import synthetic
from test_daily_report_frozen_snapshot import freeze
from test_document_ocr_preview import image_request, start_homework
from test_visual_capture_producer import configure


BOOK = '数学\n第四课 速度与时间\n物体单位时间内行驶的路程叫作速度。\n速度和时间可以用来计算路程。'
TITLE = '速度与时间'


def _day():
    return datetime.now(ZoneInfo('Asia/Shanghai')).date().isoformat()


def _preview(client, monkeypatch, material=BOOK):
    configure(client)
    root, db, generation = start_homework(client)
    engine = client.app.state.local_ocr.engines[0]
    read = engine.recognize
    def lesson(image, route):
        return [{**line, 'text': material} for line in read(image,route)]
    monkeypatch.setattr(engine, 'recognize', lesson)
    token = str(uuid4())
    def post(diagonal, *, page=token):
        payload = dict(image_request(generation, signed=True, diagonal=diagonal),
                       client_action_id=str(uuid4()), expected_phase='homework_capture', page_token=page)
        if diagonal == 'third':
            data = np.frombuffer(base64.b64decode(payload['image_base64']), np.uint8)
            pixels = cv2.imdecode(data, cv2.IMREAD_COLOR)
            cv2.line(pixels, (180, 190), (440, 190), (25, 25, 25), 3)
            raw = cv2.imencode('.png', pixels)[1].tobytes()
            payload.update(image_base64=base64.b64encode(raw).decode(), frame_signature=sha256(raw).hexdigest())
        result = client.post(root + '/previews', json=payload)
        assert result.status_code == 200, result.text
        return result.json()
    return db, root, post


def test_recap_says_shared_terms_once_and_preserves_later_subjects_and_lesson_titles():
    from home_study_agent.textbook_observation import reading_recap

    repeated = ['生字', '组词', '字音']
    items = [
        dict(subject='语文', title='字词', topics=repeated),
        dict(subject='语文', title='字词与阅读', topics=list(reversed(repeated))),
        dict(subject='语文', title='阅读理解', topics=['中心思想', '句意']),
        dict(subject='数学', title='四则运算', topics=['因数', '乘法']),
        dict(subject='英语', title='Unit 4 My family', topics=['My family']),
    ]
    assert reading_recap(items) == '语文的生字、组词、字音、中心思想，数学的因数、乘法，英语的Unit 4 My family'
    assert items[0]['topics'] == ['生字', '组词', '字音']
    digits = dict(subject='数学', title='多位数与近似数',
                  topics=['万位', '近似数', '五位数', '六位数', '四舍五入'])
    assert reading_recap([digits]) == '数学的万位、近似数、四舍五入、五位数'


def test_textbook_preview_keeps_two_independent_readings_local_after_reopen(tmp_path, monkeypatch):
    child = 'child-primary-4'
    def local(db):
        return parent_daily_visual_preview(db,child,_day())['document_observation']
    with client_for(tmp_path) as client:
        db, root, post = _preview(client, monkeypatch)
        first = post(False)
        assert first['question_count'] == 0 and TITLE in first['textbook']['title']
        assert not local(db).get('textbooks')
        post(False)
        assert not local(db).get('textbooks')
        second = post(True)
        assert client.get(root+'/previews').json()['items'][0]['textbook'] == second['textbook']
        book, = local(db)['textbooks']
        assert book['source']=='preview' and book['observations']==2
        assert book['review_required'] and book['estimated_visible_ms']==0
        assert not local(db)['pages']
        assert not project_daily_visual_evidence(db,child,_day()).get('textbooks')
        with db.connect() as c:
            assert not report_textbooks(c, child, root.split('/')[3])
            assert not c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0]
    reopened = Database(db.path)
    assert local(reopened)['textbooks'] == [book]
    with reopened.connect() as c:
        c.execute("UPDATE document_ocr_preview SET text='改写后的文字' WHERE preview_id=?", (second['preview_id'],))
        c.commit()
    assert not local(reopened).get('textbooks')


@pytest.mark.parametrize('mode',['page','owner','history','job','epoch','tombstone','time'])
def test_never_join_different_pages_or_withdrawn_sources(tmp_path, monkeypatch, mode):
    with client_for(tmp_path) as client:
        db, root, post = _preview(client, monkeypatch)
        first = post(False)
        post(True, **({'page':str(uuid4())} if mode == 'page' else {}))
        with db.connect() as c:
            if mode=='owner': c.execute("UPDATE ocr_job SET owner_key='isolated'")
            if mode=='history': c.execute("UPDATE document_ocr_preview SET history_reason='fixed_flicker'")
            if mode=='job': c.execute("UPDATE ocr_job SET result_json='{}'")
            if mode=='epoch': c.execute("UPDATE ocr_cache_epoch SET epoch=epoch+1")
            if mode=='tombstone':
                from home_study_agent.local_ocr.cache_lifecycle import request_digest
                c.execute("INSERT INTO ocr_request_tombstone VALUES (?, 'deleted')",
                          (request_digest('document-preview:'+first['client_action_id']),))
            if mode=='time':
                c.execute('UPDATE document_ocr_preview SET created_at=? WHERE preview_id=?',
                          ((datetime.fromisoformat(first['created_at'])-timedelta(minutes=6)).isoformat(),first['preview_id']))
            c.commit()
        assert not parent_daily_visual_preview(db,'child-primary-4',_day())['document_observation'].get('textbooks')


def test_formal_textbook_without_questions_has_timing_and_redacted_daily_content(synthetic):
    db,day=synthetic
    monitor=DocumentMonitoringService(db)
    with db.connect() as c:
        start=datetime.fromisoformat(day+'T14:00:00+08:00')
        c.execute("UPDATE capture_artifact SET extracted_text=? WHERE artifact_id='art'",(BOOK,))
        c.execute("UPDATE document_page_revision SET content_sha256=?,created_at=?", (sha256(BOOK.encode()).hexdigest(),start.isoformat()))
        c.execute('DELETE FROM observed_question_occurrence')
        c.execute("UPDATE document_monitor_session SET generation_started_at=?",(start.isoformat(),))
        c.execute("INSERT INTO device_profile(device_id,device_type,system_id_hash,capabilities_json,status) VALUES('d','document_camera','synthetic','{}','active')")
        c.execute("INSERT INTO sensor_lease(lease_id,session_id,device_id,device_type,status,opened_at,last_renewed_at,expires_at) VALUES('l','s','d','document_camera','active',?,?,?)", (start.isoformat(),start.isoformat(),(start+timedelta(minutes=1)).isoformat()))
        generation=c.execute('SELECT generation FROM document_monitor_session').fetchone()[0]
        revision=c.execute('SELECT revision_id FROM document_page_revision').fetchone()[0]
        c.commit()
        receipt=monitor._revision(c,revision)
        assert TITLE in receipt['textbook']['title']
    end=start+timedelta(seconds=10)
    segments=DocumentObservationSegments(db,clock=lambda:end+timedelta(seconds=1))
    assert segments.record('s',child_id='a',revision_id=revision,lease_id='l',epoch=segments.epoch,generation=generation,seq=0,segment_id='seg',started_at=start.isoformat(),ended_at=end.isoformat(),visible_ms=9000)['recorded']
    with db.connect() as c:
        c.execute('BEGIN')
        progress=report_textbooks(c,'a','s')
        assert c.in_transaction and not report_textbooks(c,'b','s')
        c.rollback()
    item,=progress['items']
    assert TITLE in item['title'] and item['estimated_visible_ms']==9000 and item['source']=='formal'
    assert '物体单位' not in str(progress) and 'anchors' not in str(progress)
    local, = parent_daily_visual_preview(db,'a',day)['document_observation']['textbooks']
    # The endpoint retains additional definition terms, the email only the heading.
    assert local == {**item, 'topics': [TITLE, '速度']}
    assert item['topics'] == [TITLE]
    _,_,sid=freeze(db,day)
    with Database(db.path).connect() as c:
        body=_decrypt(c.execute('SELECT * FROM daily_observation_report_snapshot WHERE snapshot_id=?',(sid,)).fetchone(), b's'*32)
        assert '课本或阅读材料' in _render(day,body,'standard')[1]
        assert TITLE not in _render(day,body,'minimal')[1]
        assert report_textbooks(c,'a','s')==progress
        c.execute("UPDATE capture_artifact SET extracted_text='unrelated'")
        assert not report_textbooks(c,'a','s')


def test_independent_repeated_categories_can_reach_approved_report_without_preview_text(tmp_path,monkeypatch):
    from home_study_agent.repository import StudyRepository
    from home_study_agent.reports import build_daily_report
    from home_study_agent.parent_reports import ParentReportService
    from home_study_agent.report_delivery import render_message
    raw='测试专用私密段落。\n填空练习\n请用四舍五入法写出近似数。\n这个数有万位和亿位。'
    with client_for(tmp_path) as client:
        db,root,post=_preview(client,monkeypatch,raw)
        sid=root.split('/')[3]
        child='child-primary-4'
        post(False)
        second=post(True)
        with db.connect() as c:
            assert report_textbooks(c, child, sid)=={}
        post('third')
        with db.connect() as c:
            topic,=report_textbooks(c,child,sid)['items']
            assert topic['source']=='repeated_topic' and topic['observations']==3
            assert topic['estimated_visible_ms']==0 and topic['review_required']
            assert '四舍五入' in topic['topics'] and '私密' not in str(topic)
            assert not c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0]
            c.execute("UPDATE daily_session SET state='reflection' WHERE session_id=?",(sid,))
            c.commit()
        repo=StudyRepository(db)
        repo.complete_with_reflection(sid, '', '', 'okay','',True,'end-reading')
        summary, coaching=build_daily_report(repo.report_evidence(sid))
        saved=repo.save_daily_report(sid,summary,coaching)
        record=ParentReportService(db).create_from_daily(saved)
        assert '私密' not in str(record)
    reopened=Database(db.path)
    snap=ParentReportService(reopened).get(record['snapshot_id'])
    text=render_message(snap)[1]
    assert '四舍五入' in text and '整页待核对，未计时' in text
    assert '四舍五入' not in render_message(snap,'minimal')[1]
    with reopened.connect() as c:
        assert report_textbooks(c,child,sid)['items']==[topic]
        c.execute('DELETE FROM document_ocr_preview WHERE preview_id=?',(second['preview_id'],))
        assert not report_textbooks(c,child,sid)
        assert not ParentReportService.source_qualification_fingerprint(c, child, 'daily_report', saved['report_id'])


def test_long_running_session_preserves_today_reading_without_rewriting_earlier_report(tmp_path,monkeypatch):
    from home_study_agent.learning_state import LearningStateService
    from home_study_agent.report_calendar import study_day
    child='child-primary-4'
    with client_for(tmp_path) as client:
        db,root,post=_preview(client,monkeypatch,'课本练习\n请写出近似数，使用四舍五入法。\n写出万位上的数字。')
        sid=root.split('/')[3]
        post(False)
        post(True)
        post('third')
        today=_day()
        previous=(datetime.fromisoformat(today)-timedelta(days=31)).date().isoformat()
        with db.connect() as c:
            assert report_textbooks(c,child,sid)['items']
            c.execute("UPDATE daily_session SET started_at=? WHERE session_id=?", (previous+'T08:00:00+08:00',sid))
            assert study_day(c,sid)==previous
            assert not report_textbooks(c,child,sid)
            c.commit()
    reopened=Database(db.path)
    view=parent_daily_visual_preview(reopened,child,today)['document_observation']
    assert view['cross_day_reading'] and len(view['textbooks'])==1
    assert not parent_daily_visual_preview(reopened,child,previous)['document_observation'].get('textbooks')
    student=LearningStateService(reopened).daily_learning_summary(child,today)
    assert student['document_observation']['textbooks']==view['textbooks']
    assert '近似数' in student['child_response']
    with reopened.connect() as c:
        assert c.execute('SELECT status FROM daily_session WHERE session_id=?',(sid,)).fetchone()[0]=='active'
        assert c.execute('SELECT count(*) FROM daily_report').fetchone()[0]==0
