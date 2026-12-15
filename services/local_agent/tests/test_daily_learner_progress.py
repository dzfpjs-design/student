"""Normal lesson, end-of-session report, restart, approval and combined mail rendering."""
import asyncio
from email import policy
from email.parser import BytesParser
import json
import sqlite3

from fastapi.testclient import TestClient
import httpx
import pytest

from home_study_agent import daily_report_combined_delivery, notification_channels
from home_study_agent.app import create_app
from home_study_agent.cloud_parent_reports import ParentReportGenerationAuthority, enrich_parent_coaching
from home_study_agent.config import Settings
from home_study_agent.daily_report_combined_snapshot import _inspect_in_connection, inspect
from home_study_agent.daily_learner_progress import report_progress
from home_study_agent.model_gateway import ModelGateway
from home_study_agent.parent_reports import ParentReportService
from home_study_agent.report_delivery import render_message
from home_study_agent.reports import build_daily_report
from combined_report_loopback_candidate import send
from test_combined_report_loopback_candidate import install, sink
from test_combined_report_real_sources_fixture import SYNTHETIC_KEY, synthetic_combined_family
from test_daily_report_combined_snapshot import candidate


PRIVATE_TOPIC = '合成面积差的列式'
WORDS = '这题是妈妈教的，我才知道要减掉里面的三角形。'
PROBE = '换图判断应从哪一块面积减去哪一块'


def test_only_public_node_titles_are_named_in_mail_and_generic_results_are_grouped(monkeypatch):
    captured = []
    def project(_c, **scope):
        captured.append(scope)
        skill = {'subject': '数学', 'node_id': 'node-p4-open-math-reasoning', 'topic': '数量关系与说理',
                 'summary': '在帮助下列式一次。', 'action_summary': '让孩子先独立列式。', 'next_probe': PROBE}
        return {'source_version': 'v', 'skills': [skill, {**skill, 'topic': '自己命名的课题'},
                                                  {**skill, 'topic': '另一个私有课题', 'node_id': None}]}
    monkeypatch.setattr('home_study_agent.learner_state.project_learner_state', project)
    with sqlite3.connect(':memory:') as c:
        c.executescript("""CREATE TABLE daily_session (session_id,child_id,status,started_at,ended_at);
            CREATE TABLE daily_plan(session_id,child_id,plan_date,version);
            INSERT INTO daily_session VALUES('s','child','completed','2026-10-20T14:00:00Z','2026-10-20T18:00:00Z');""")
        progress = report_progress(c, 'child', 's')
    named, grouped = progress['items']
    assert named['topic'] == '数量关系与说理' and grouped['skill_count'] == 2 and 'topic' not in grouped
    assert len(progress['local_detail']) == 3 and PROBE not in str(progress['items'])
    ended = captured[0]['as_of']
    assert captured[0]['session_id'] == 's' and ended.isoformat() == '2026-10-20T15:59:59.999999+00:00'


def settings_for_db(db):
    return Settings(data_dir=db.path.parent, database_path=db.path, maintenance_enabled=False,
                        session_token='synthetic-local-progress', model_api_key='test-only',
                        tutor_explanation_api_key='synthetic-teacher-test-only', tutor_explanation_base_url='https://tutor.invalid/v1')


def client_for_db(db, provider=None):
    settings = settings_for_db(db)
    def unexpected(_request):
        pytest.fail('Restoring a report unexpectedly requested cloud inference')
    gateway = ModelGateway(settings, transport=httpx.MockTransport(provider or unexpected))
    return TestClient(create_app(settings, model_gateway=gateway), client=('127.0.0.1', 41200),
                      headers={'X-HSC-Session': settings.session_token})


def assisted_lesson(db, child, session, *, existing_parent=False):
    def provider(req):
        note = dict(topic=PRIVATE_TOPIC, observed=WORDS, move='用图示说明面积差',
                    uncertainty='能否自己区分两个区域', next_check=PROBE)
        board = {'title': PRIVATE_TOPIC, 'segments': [{'narration': '现在只看阴影对应哪个区域。',
                 'blocks': [{'kind': 'question', 'text': '能指出涂色的位置吗？'}]}]}
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
            'message': {'content': json.dumps({'blackboard': board, 'teaching_note': note}, ensure_ascii=False)}}]})
    with client_for_db(db, provider) as client:
        token = client.post('/v1/parent/unlock' if existing_parent else '/v1/parent/setup',
                            json={'pin': '2468'}).json()['parent_token']
        if not existing_parent:
            assert client.put('/v1/parent/privacy', headers={'X-HSC-Parent': token},
                              json={'cloud_model_text_allowed': True}).is_success
        reply = client.post(f'/v1/sessions/{session}/tutor', json={'subject': '数学', 'hint_level': 4,
                            'question': WORDS, 'client_action_id': f'synthetic-assisted-{session}'})
        assert reply.is_success, reply.text
        assert reply.json()['output_envelope']['teaching_note_source'] == 'ordinary_question_v1'


@pytest.mark.parametrize('synthetic_combined_family', [assisted_lesson], indirect=True)
def test_local_parent_overview_keeps_sessions_together_and_respects_withdrawal(synthetic_combined_family):
    family = synthetic_combined_family
    db, child = family['db'], family['child']
    second = family['repo'].start_session(child, 'another-class-for-same-topic')['session_id']
    assert second != family['session']
    assisted_lesson(db, child, second, existing_parent=True)
    with client_for_db(db) as client:
        url = f'/v1/children/{child}/learning-state'
        assert not client.get(url).is_success
        parent = {'X-HSC-Parent': client.post('/v1/parent/unlock', json={'pin': '2468'}).json()['parent_token']}
        skill, = client.get(url, headers=parent).json()['learning_progress']
        assert skill['topic'] == PRIVATE_TOPIC and skill['probe'] == PROBE
        assert '在帮助下作答 2 次' in skill['observation'] and skill['independent_tasks'] == 0
        assert not skill['delayed_check_observed'] and not skill['transfer_observed']
        assert 'evidence_refs' not in skill and WORDS not in str(skill)
        dashboard = client.get('/v1/parent/dashboard', headers=parent)
        assert dashboard.is_success, dashboard.text
        by_child = {item['child_id']: item['learning_state']['learning_progress']
                    for item in dashboard.json()['children']}
        assert by_child[child] == [skill] and not by_child['child-primary-4']
        assert not client.get('/v1/children/child-primary-4/learning-state', headers=parent).json()['learning_progress']
        assert client.put('/v1/parent/privacy', headers=parent, json={'cloud_model_text_allowed': False}).is_success
        assert not client.get(url, headers=parent).json()['learning_progress']


@pytest.mark.parametrize('synthetic_combined_family', [assisted_lesson], indirect=True)
def test_current_parent_report_and_frozen_mail_share_the_observation_and_next_step(candidate, monkeypatch):
    family, _batch, combined_id, _ = candidate
    db, child = family['db'], family['child']
    with client_for_db(db) as client:
        parent = {'X-HSC-Parent': client.post('/v1/parent/unlock', json={'pin': '2468'}).json()['parent_token']}
        url = f'/v1/children/{child}/reports'
        response = client.get(url, headers=parent)
        assert response.is_success, response.text
        report, = response.json()['items']
        progress, = report['summary']['learner_progress']
        detail, = report['learner_progress_detail']
        assert detail['topic'] == PRIVATE_TOPIC and detail['probe'] == PROBE
        assert progress['subject'] == '数学' and progress['next_step']
        repo = family['repo']
        sid = family['session']
        settings = settings_for_db(db)
        evidence = repo.report_evidence(sid)
        summary, baseline = build_daily_report(evidence)
        authority = ParentReportGenerationAuthority(repo, evidence, summary, baseline, lambda: repo.report_evidence(sid),
                                                   ParentReportGenerationAuthority.capture_source(repo, sid))
        sent = []
        def inspect_model(req):
            sent.append(json.loads(req.content)['messages'])
            return httpx.Response(200, json={'choices': [{'message': {'content': '{}'}, 'finish_reason': 'stop'}]})
        gateway = ModelGateway(settings, transport=httpx.MockTransport(inspect_model))
        asyncio.run(enrich_parent_coaching(evidence=evidence, summary=summary, baseline=baseline, gateway=gateway,
                                           repository=repo, settings=settings, cloud_text_allowed=True, authority=authority))
        assert len(sent) == 1
        assert all(value not in str(sent[0]) for value in (PRIVATE_TOPIC, WORDS, PROBE, progress['observation'], progress['next_step']))
        assert not client.get('/v1/children/child-primary-4/reports', headers=parent).json()['items']
        with db.connect() as c:
            c.execute('BEGIN')
            _row, combined = _inspect_in_connection(c, family['telemetry'], combined_id, SYNTHETIC_KEY)
        _, text, html = render_message(family['formal'])
        assert all(progress['observation'] in body and progress['next_step'] in body for body in (text, html))
        assert all(progress['parent_action'] in body for body in (text, html))
        _, minimal, _ = render_message(family['formal'], 'minimal')
        assert progress['observation'] not in minimal and progress['next_step'] not in minimal
        assert progress['parent_action'] not in minimal
        combined_text = daily_report_combined_delivery._render(combined, 'standard')[1]
        assert progress['next_step'] in combined_text and PRIVATE_TOPIC not in combined_text and WORDS not in combined_text
        assert progress['parent_action'] in combined_text
        install(family)
        monkeypatch.setattr(notification_channels, '_admit_external_delivery_budget', lambda: None)
        with sink() as smtp:
            assert send(family['telemetry'], combined_id, smtp.server_address[1]) == 'sent'
            message = BytesParser(policy=policy.default).parsebytes(smtp.messages[0])
            assert progress['next_step'] in message.get_body(preferencelist=('plain',)).get_content()
            assert len([part for part in message.iter_attachments() if part.get_content_type() == 'application/zip']) == 1
        assert client.put('/v1/parent/privacy', headers=parent, json={'cloud_model_text_allowed': False}).is_success
        with pytest.raises(ValueError, match='COMBINED_'):
            inspect(family['telemetry'], combined_id, SYNTHETIC_KEY)
        with db.connect() as c:
            raw = c.execute('SELECT * FROM parent_report_snapshot WHERE snapshot_id=?',
                            (family['formal']['snapshot_id'],)).fetchone()
            assert not ParentReportService.snapshot_source_current(c, raw)
            assert progress['next_step'] in raw['content_json']
        refreshed, = client.get(url, headers=parent).json()['items']
        assert 'learner_progress' not in refreshed['summary'] and 'learner_progress_detail' not in refreshed
