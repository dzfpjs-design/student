"""Synthetic tilted pages retain their text locally, without becoming student answers."""
from datetime import datetime, timedelta
import json

from home_study_agent.database import Database
from home_study_agent.daily_page_observation import daily_page_observation
from home_study_agent.daily_visual_evidence import project_daily_visual_evidence
from home_study_agent.daily_observed_report_source import build_daily_observed_source
from home_study_agent.document_monitoring import DocumentMonitoringService
from home_study_agent.observed_question_regions import projected_questions, occurrence_supported
from home_study_agent.parent_daily_visual_preview import parent_daily_visual_preview
from test_daily_report_candidate import synthetic
from test_daily_report_frozen_snapshot import freeze
from test_document_monitoring import _service, _artifact
from test_observed_question_regions import split_page, seed_page
from test_textbook_observation import BOOK, TITLE, _day

FLAG = {'local_review_only': True, 'ambiguous': False}


def test_slanted_inventory_never_promotes_on_backfill_or_replay(tmp_path):
    db, service = _service(tmp_path)
    service.start('study','begin')
    result = split_page()
    result['quality']['orientation_evidence'] = FLAG
    seed_page(db, result)
    saved = service.record_revision('study','paper','print','accept')
    assert saved['extracted_text']
    for page in [saved, DocumentMonitoringService(Database(db.path)).status('study')['latest_revision']]:
        assert page['study_signal']['kind'] == 'needs_review' and page['review_required']
        assert not page['paper_inventory'] and not page['observed_questions']
        assert not page['observed_question_count'] and not page['observed_answer_evidence_count']
        assert not page['paper_work_readings'] and not page['auto_saved_mistakes']
    with db.connect() as c:
        assert not projected_questions(c, saved['revision_id'], 'paper', 'child')
        for table in ('observed_question_occurrence','observed_answer_evidence','mistake_capture_candidate'):
            assert not c.execute(f'SELECT 1 FROM {table}').fetchone()


def test_slanted_lesson_visible_only_locally_and_not_the_next_baseline(tmp_path):
    db, service = _service(tmp_path)
    service.start('study', 'begin')
    _artifact(db, 'lesson', BOOK)
    pipeline = dict(quality={'orientation_evidence':FLAG},question_blocks=[
        dict(text=BOOK,block_kind='question',confidence=.99,needs_manual_boundary_check=False)])
    with db.connect() as c:
        c.execute("UPDATE capture_artifact SET details_json=? WHERE artifact_id='lesson'",
                  (json.dumps(dict(local_pipeline=pipeline)),))
        c.commit()
    saved = service.record_revision('study', 'lesson', 'print', 'accept')
    assert saved['extracted_text'] == BOOK and TITLE in saved['textbook']['title']
    db = Database(db.path)
    status = DocumentMonitoringService(db).status('study')['latest_revision']
    assert status['review_required'] and not status['observed_question_count']
    visible = parent_daily_visual_preview(db,'child',_day())['document_observation']
    assert visible['pages'][0]['text'] == BOOK and TITLE in visible['textbooks'][0]['title']
    assert visible['textbooks'][0]['estimated_visible_ms'] == 0 and not visible['questions']
    assert not project_daily_visual_evidence(db, 'child', _day())['pages']
    with db.connect() as c:
        c.execute('BEGIN')
        assert not build_daily_observed_source(c, 'child', _day())['pages']
        assert not occurrence_supported(c,{},'child',saved['revision_id'],'lesson','legacy',TITLE,BOOK)
    _artifact(db, 'clear', '1. 求 2 + 2')
    clean = service.record_revision('study', 'clear', 'clear-view', 'accept-clean')
    assert clean['study_signal']['kind'] == 'baseline' and TITLE not in str(clean['change_summary'])


def test_late_orientation_restriction_revokes_frozen_page_and_visibility(synthetic):
    db, day = synthetic
    start = datetime.fromisoformat(day+'T12:00:00+08:00')
    now, end = start.isoformat(), (start+timedelta(seconds=2)).isoformat()
    with db.connect() as c:
        revision, monitor = c.execute("SELECT revision_id,monitor_id FROM document_page_revision WHERE child_id='a'").fetchone()
        c.execute("INSERT INTO device_profile(device_id,device_type,system_id_hash,capabilities_json,status) VALUES('device','document_camera','hash','{}','active')")
        c.execute("INSERT INTO sensor_lease(lease_id,session_id,device_id,device_type,status,opened_at,last_renewed_at,expires_at) VALUES('lease','s','device','document_camera','active',?,?,?)", (now,now,end))
        c.execute("INSERT INTO document_observation_segment VALUES('seg','s','a',?,?,'lease','epoch',1,0,?,?,1000,'hash',?)", (monitor,revision,now,end,now))
        c.commit()
    assert daily_page_observation(db,'a',day)['pages'][0]['estimated_visible_ms'] == 1000
    service, _, snap = freeze(db,day)
    with db.connect() as c:
        c.execute("UPDATE capture_artifact SET details_json=? WHERE artifact_id='art'",
                  (json.dumps({'local_pipeline':{'quality':{'orientation_evidence':FLAG}}}),))
        c.commit()
    assert not daily_page_observation(db,'a',day)['pages']
    assert not service.inspect_frozen_daily_observation('a',day,'recipient-a',snap)['current']
