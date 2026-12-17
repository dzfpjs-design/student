"""A textbook is report context only, never exercise or mastery evidence."""
from datetime import date, datetime, timedelta, timezone

import pytest

from home_study_agent.database import Database
from home_study_agent.document_monitoring import DocumentMonitoringService
from home_study_agent.family_clock import FAMILY_ZONE
from home_study_agent.parent_reports import ParentReportService
from home_study_agent.period_reports import PeriodReportService
from home_study_agent.report_auto_delivery import verify_and_schedule_reports
from home_study_agent.report_delivery import render_message
from home_study_agent.report_source_fingerprint import report_source_fingerprint
from home_study_agent.repository import ReportNotReadyError, StudyRepository, utc_now
from home_study_agent.reports import build_daily_report
from home_study_agent.textbook_observation import report_textbooks
from test_combined_report_real_sources_fixture import synthetic_combined_family
from test_daily_report_evidence_versions import CHILD, MemoryEmail, prepare_daily_report


TITLE = '第四课 速度与时间'
PARAGRAPH = '物体单位时间内行驶的路程叫作速度。'


def add_textbook(db, child, session):
    text = f'{TITLE}\n{PARAGRAPH}\n速度和时间可以用来计算路程。'
    with db.connect() as c:
        c.execute("""INSERT INTO capture_artifact(artifact_id,child_id,session_id,artifact_type,
            extracted_text,confidence,details_json,status,created_at,client_action_id)
            VALUES('lesson',?,?,'document_ocr',?,.9,'{}','completed',?,'read-lesson')""",
                  (child, session, text, utc_now()))
        c.commit()
    DocumentMonitoringService(db).record_revision(session, 'lesson', 'book-page', 'book-revision')


@pytest.mark.parametrize('synthetic_combined_family', [add_textbook], indirect=True)
def test_textbook_formal_snapshot_reopen_and_withdrawal(synthetic_combined_family):
    family = synthetic_combined_family
    child, session, day = family['child'], family['session'], family['day']
    db = Database(family['db'].path)
    db.initialize()
    reports = ParentReportService(db)
    formal = reports.get(family['formal']['snapshot_id'])
    repo = StudyRepository(db)
    report = repo.get_daily_report(formal['report_id'])
    observation, = report['summary']['textbook_observations']
    assert observation['title'] == TITLE and observation['source'] == 'formal'
    assert 'anchors' not in observation and PARAGRAPH not in str(formal)
    assert TITLE not in str(report['summary']['facts'])
    assert TITLE not in str(report['parent_coaching'])
    assert TITLE not in str(report['summary'].get('learner_progress'))
    assert reports.validate_current_for_delivery(formal['snapshot_id'])
    with db.connect() as c:
        c.execute('BEGIN')
        assert report_textbooks(c, 'child-primary-4', session) == {}
        assert report_textbooks(c, child, session)['source_version'] == report['evidence']['textbook_observations_version']
        before = report_source_fingerprint(c, session)
        # A late worker retains the original study day. China midnight is 16:00 UTC.
        boundary = (datetime.fromisoformat(day + 'T00:00:00+08:00') + timedelta(days=1)).astimezone(timezone.utc)
        c.execute("UPDATE document_page_revision SET created_at=? WHERE artifact_id='lesson'",
                  ((boundary - timedelta(seconds=1)).isoformat(),))
        assert report_textbooks(c, child, session)['items'][0]['title'] == TITLE
        c.execute("UPDATE document_page_revision SET created_at=? WHERE artifact_id='lesson'", (boundary.isoformat(),))
        assert not report_textbooks(c, child, session)
        c.rollback()
        # Legacy reports were sometimes saved under the job's processing
        # date. Do not attach new content under that date or approve it.
        c.execute("UPDATE daily_report SET report_date=? WHERE report_id=?",
                  ((date.fromisoformat(day) + timedelta(days=1)).isoformat(), report['report_id']))
        assert not report_textbooks(c, child, session)
        assert not reports.source_qualification_fingerprint(c, child, 'daily_report', report['report_id'])
        c.rollback()
    periods = PeriodReportService(db)
    week = periods.generate(child, 'weekly', date.fromisoformat(day))
    period = reports.create_from_period(week)
    summary = week['content']['learning_summary']
    assert summary['textbook_observations'] == [{**observation, 'report_date': day}]
    assert not summary['qualified_observations']
    for snapshot in (formal, period):
        subject, body, html = render_message(snapshot)
        assert TITLE not in subject
        assert all(TITLE in text and '页面可见时间' in text and PARAGRAPH not in text for text in (body, html))
        assert all(TITLE not in text for text in render_message(snapshot, 'minimal'))
    with db.connect() as c:
        c.execute("UPDATE capture_artifact SET extracted_text='changed' WHERE artifact_id='lesson'")
        assert report_source_fingerprint(c, session) != before
        for snapshot in (formal, period):
            row = c.execute('SELECT * FROM parent_report_snapshot WHERE snapshot_id=?', (snapshot['snapshot_id'],)).fetchone()
            assert not reports.snapshot_source_current(c, row)
        c.commit()
    # Rebuild the week before refreshing the daily row. The old approved
    # summary still contains the title but must not seed a new period.
    current = periods.generate(child, 'weekly', date.fromisoformat(day))
    assert 'textbook_observations' not in current['content']['learning_summary']
    assert not reports.validate_current_for_delivery(formal['snapshot_id'])
    refreshed = repo.get_daily_report(report['report_id'])
    assert 'textbook_observations' not in refreshed['summary']
    assert 'textbook_observations_version' not in refreshed['evidence']


def test_textbook_changes_during_save_roll_back_without_touching_practice(tmp_path):
    db = Database(tmp_path / 'book.db')
    db.initialize()
    repo = StudyRepository(db)
    repo.seed_family()
    child = 'child-primary-4'
    sid = repo.start_session(child, 'read')['session_id']
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='study' WHERE session_id=?", (sid,))
        c.commit()
    DocumentMonitoringService(db).start(sid, 'reading-monitor')
    add_textbook(db, child, sid)
    with db.connect() as c:
        c.execute("UPDATE daily_session SET state='reflection' WHERE session_id=?", (sid,))
        c.commit()
    repo.complete_with_reflection(sid, '', '', 'okay', '', True, 'finish-reading')
    evidence = repo.report_evidence(sid)
    summary, coaching = build_daily_report(evidence)
    assert summary['textbook_observations'][0]['title'] == TITLE
    no_book, _ = build_daily_report({**evidence, 'textbook_observations': {}})
    assert no_book['evidence_count'] == summary['evidence_count']
    assert no_book['facts'] == summary['facts']

    def change_before_save(c):
        c.execute("UPDATE capture_artifact SET extracted_text='changed' WHERE artifact_id='lesson'")

    with pytest.raises(ReportNotReadyError):
        repo.save_daily_report(sid, summary, coaching, pre_persist=change_before_save)
    with db.connect() as c:
        assert c.execute('SELECT count(*) FROM daily_report').fetchone()[0] == 0
        assert report_textbooks(c, child, sid)['items'][0]['title'] == TITLE
    # An outdated or forged caller cannot supply arbitrary titles for an email.
    summary['textbook_observations'] = [{'title': '错误标题'}]
    saved = repo.save_daily_report(sid, summary, coaching)
    assert saved['summary']['textbook_observations'][0]['title'] == TITLE
    with db.connect() as c:
        c.execute("INSERT INTO deletion_job(deletion_id,child_id,scope,target_type,target_id,status,created_at,updated_at) "
                  "VALUES('d',?,'capture_artifact','capture_artifact','lesson','deleting',?,?)",
                  (child, utc_now(), utc_now()))
        assert not ParentReportService.source_qualification_fingerprint(c, child, 'daily_report', saved['report_id'])
        c.rollback()
        c.execute("DELETE FROM document_page_revision WHERE artifact_id='lesson'")
        c.commit()
    refreshed = repo.get_daily_report(saved['report_id'])
    assert 'textbook_observations' not in refreshed['summary']
    assert 'textbook_observations_version' not in refreshed['evidence']


@pytest.mark.parametrize('before_dispatch', ['none', 'minimal', 'withdraw'])
def test_scheduled_and_manual_share_a_single_checked_delivery(tmp_path, before_dispatch):
    def place_book(db, repo, sid):
        DocumentMonitoringService(db).start(sid, 'read-book')
        add_textbook(db, CHILD, sid)

    db, _, report, delivery = prepare_daily_report(tmp_path, while_studying=place_book)
    snapshot = delivery.snapshots.create_from_daily(report)
    slot = datetime.now(FAMILY_ZONE).hour
    start, end = f'{(slot+2)%24:02d}:00', f'{(slot+3)%24:02d}:00'
    delivery.update_preferences(CHILD, start, end, 90)
    delivery.save_channel_config("email", {"host":"127.0.0.1","from_address":"sender@example.test"})
    recipient = delivery.add_recipient(CHILD, 'email', 'parent@example.test', '家长', True)['recipient_id']
    sink = MemoryEmail()
    delivery.adapters['email'] = sink
    assert delivery.test_channel(CHILD, 'email', 'synthetic-channel', recipient)['status'] == 'passed'
    sink.messages.clear()
    result = verify_and_schedule_reports(delivery.snapshots, delivery, CHILD, [snapshot])
    assert result['verified'] == result['scheduled'] == 1
    queue = delivery.enqueue(snapshot['snapshot_id'], recipient)
    if before_dispatch == 'minimal':
        delivery.update_preferences(CHILD, start, end, 90, redaction_level='minimal')
    elif before_dispatch == 'withdraw':
        with db.connect() as c:
            c.execute("DELETE FROM document_page_revision WHERE artifact_id='lesson'")
            c.commit()
    delivery.process_due()
    status = delivery.get_delivery(queue['delivery_id'])['status']
    if before_dispatch == 'withdraw':
        assert status == 'cancelled' and not sink.messages
    else:
        assert status == 'sent'
        body, = sink.messages
        assert (TITLE in body) == (before_dispatch == 'none')
        assert PARAGRAPH not in body
    assert not delivery.process_due()
