"""Local calendar-day drafts. No delivery service is invoked for transport."""
from datetime import datetime, timedelta

from fastapi.testclient import TestClient
import pytest

from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.daily_report_frozen_snapshot import _decrypt
from home_study_agent.daily_report_visual_submission import _render
from home_study_agent.report_delivery import ReportDeliveryService
from home_study_agent.repository import utc_now
from home_study_agent.textbook_observation import report_textbooks
from test_textbook_observation import _preview, _day

CHILD = 'child-primary-4'
TARGET = 'recipient-day'
KEY = b's' * 32
MATERIAL = '本段仅供本机测试。\n数学练习\n请用四舍五入法写出近似数。\n写出这个数万位上的数字。'


def _app(settings):
    return TestClient(create_app(settings), client=('127.0.0.1', 4200), headers={'X-HSC-Session': 'test-session'})


def _recipient(db):
    now = utc_now()
    with db.connect() as c:
        c.execute("""INSERT INTO report_delivery_recipient
            (recipient_id,child_id,channel,address,label,consent_status,consented_at,created_at)
            VALUES(?,?,'email','parent@example.test','家长','consented',?,?)""", (TARGET, CHILD, now, now))
        c.commit()


@pytest.mark.parametrize('continuing', [True, False])
def test_draft_reads_capture_day_without_closing_session_or_sending(tmp_path, monkeypatch, continuing):
    settings = Settings(data_dir=tmp_path, database_path=tmp_path / 'draft.db', maintenance_enabled=False,
                        session_token='test-session', data_encryption_key=KEY)
    with _app(settings) as client:
        headers = {'X-HSC-Parent': client.post('/v1/parent/setup', json={'pin':'2468'}).json()['parent_token']}
        db, root, post = _preview(client, monkeypatch, MATERIAL)
        sid = root.split('/')[3]
        _recipient(db)
        today = _day()
        prior = (datetime.fromisoformat(today) - timedelta(days=3)).date().isoformat()
        path = f'/api/parent/children/{CHILD}/daily-visual-preview/{today}/delivery-preparation'
        with db.connect() as c:
            if continuing:
                c.execute('UPDATE daily_session SET started_at=? WHERE session_id=?', (prior+'T08:00:00+08:00',sid))
                c.commit()
            started_at = c.execute('SELECT started_at FROM daily_session WHERE session_id=?', (sid,)).fetchone()[0]
        post(False)
        second = post(True)
        assert client.get(path).status_code == 401
        resp = client.post(path, headers=headers, json={'recipient_id': TARGET})
        assert resp.status_code == 200, resp.text
        initial = resp.json()['source_id']
        assert not client.get(path, headers=headers).json()['recipients'][0].get('textbooks')
        post('third')
        status = client.get(path, headers=headers).json()['recipients'][0]
        assert status['status'] == 'source_changed' and not status.get('textbooks')
        payload = {'recipient_id': TARGET, 'expected_source_id': initial}
        current = client.post(path, headers=headers, json=payload).json()['source_id']
        assert current != initial
        other = path.replace(today, prior)
        assert client.post(other, headers=headers, json={'recipient_id': TARGET}).status_code == 200
        assert not client.get(other, headers=headers).json()['recipients'][0].get('textbooks')
        service = ReportDeliveryService(db, KEY)
        snap = service.freeze_daily_observation(CHILD, today, TARGET, current)['snapshot_id']
        with db.connect() as c:
            row = c.execute('SELECT * FROM daily_observation_report_snapshot WHERE snapshot_id=?', (snap,)).fetchone()
            body = _decrypt(row, KEY)
            assert len([x for x in body['dependencies'] if x[0]=='reading_preview']) == 3
            assert '本段仅供' not in str(body)
            assert bool(report_textbooks(c, CHILD, sid)) == (not continuing)
            normal = _render(today, body, 'standard')[1]
            assert '四舍五入' in normal and '整页待核对，未计时' in normal
            assert '四舍五入' not in _render(today, body, 'minimal')[1]
    with _app(settings) as client:
        db = client.app.state.repository.database
        headers = {'X-HSC-Parent': client.post('/v1/parent/unlock', json={'pin':'2468'}).json()['parent_token']}
        response = client.get(path, headers=headers)
        assert response.json()['delivery_enabled'] is False
        item, = response.json()['recipients']
        assert item['status'] == 'prepared' and item['source_id'] == current
        book, = item['textbooks']
        assert book['subject']=='数学' and '近似数' in book['topics']
        assert book['source']=='repeated_topic' and book['review_required'] and book['estimated_visible_ms']==0
        assert '本段仅供' not in response.text and 'preview_id' not in response.text
        service = ReportDeliveryService(db, KEY)
        assert service.inspect_frozen_daily_observation(CHILD, today, TARGET, snap)['current']
        with db.connect() as c:
            assert tuple(c.execute('SELECT status, started_at FROM daily_session WHERE session_id=?', (sid,)).fetchone()) == ('active',started_at)
            assert not c.execute('SELECT 1 FROM daily_report').fetchone()
            assert not c.execute('SELECT 1 FROM report_delivery_outbox').fetchone()
            assert not c.execute('SELECT 1 FROM daily_observation_delivery_ledger').fetchone()
            if continuing:
                c.execute('UPDATE ocr_cache_epoch SET epoch=epoch+1')
            else:
                c.execute('DELETE FROM document_ocr_preview WHERE preview_id=?', (second['preview_id'],))
            c.commit()
        assert not service.inspect_frozen_daily_observation(CHILD, today, TARGET, snap)['current']
        invalid, = client.get(path, headers=headers).json()['recipients']
        assert invalid['status']=='source_changed' and 'textbooks' not in invalid
