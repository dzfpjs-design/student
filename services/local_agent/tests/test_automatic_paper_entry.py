"""Desktop paper entry, permission boundaries and restart through the public API."""
from contextlib import closing
import sqlite3
import pytest
from test_app import client_for

CHILD = 'child-primary-4'
OTHER = 'child-junior-3'
CAMERA = 'verified-overhead-camera-0123456789abcdef'


def bind(client):
    token = client.post('/v1/parent/setup', json={'pin': '4826'}).json()['parent_token']
    response = client.put('/v1/parent/device-bindings', headers={'X-HSC-Parent': token}, json={
        'bindings': [{'device_type': 'document_camera', 'system_id_hash': CAMERA,
                      'label': 'Paper', 'capabilities': {}, 'verified_at': '2026-09-10T10:00:00Z'}],
        'client_action_id': 'bind-test-paper-entry',
    })
    assert response.status_code == 200, response.text


def start(client, paper=True):
    response = client.post('/v1/sessions', json={'child_id': CHILD, 'client_action_id': 'paper-start',
                                                  'paper_entry': paper})
    assert response.status_code == 201, response.text
    return response.json()


def open_paper(client, sid, child=CHILD, cold=True):
    return client.post(f'/v1/sessions/{sid}/paper-entry', json={'child_id': child, 'cold_start': cold})


@pytest.mark.parametrize('started', [False, True])
def test_pause_while_opening_without_lease_is_remembered_until_next_launch(tmp_path, started):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client)['session_id']
        monitor = f'/v1/sessions/{sid}/document-monitor'
        if started:
            client.post(monitor+'/start', json={'client_action_id': 'opening-device'}).raise_for_status()
        payload = {'client_action_id':'user-paused', 'pause_origin':'document_control'}
        paused = client.post(monitor+'/pause', json=payload)
        assert paused.status_code == 200 and paused.json()['status']=='paused'
        assert client.post(monitor+'/pause', json=payload).json()['generation']==paused.json()['generation']
        assert client.post(monitor+'/start', json={'client_action_id':'late-device-start'}).status_code == 409
        open_paper(client, sid).raise_for_status()
        assert client.get(monitor).json()['status']=='paused'
    with client_for(tmp_path) as client:
        open_paper(client, sid, cold=False).raise_for_status()
        assert client.get(monitor).json()['status']=='paused'
        open_paper(client, sid).raise_for_status()
        assert client.get(monitor).json()['status']=='active'
        # Never carry an earlier control's consent to an unclassified pause.
        client.post(monitor+'/pause', json={'client_action_id':'other-pause'}).raise_for_status()
    with client_for(tmp_path) as client:
        open_paper(client, sid).raise_for_status()
        assert client.get(monitor).json()['status']=='paused'


def test_new_bound_session_and_voice_switch_skip_check_in_without_fabricating_recall(tmp_path):
    with client_for(tmp_path) as client:
        bind(client)
        session = start(client)
        assert session['state'] == 'homework_capture' and session['paper_entry']
        assert start(client) == session
        assert client.post('/v1/sessions', json={'child_id': OTHER, 'client_action_id': 'paper-start',
                                                 'paper_entry': True}).status_code == 409
        path = '/v1/sessions/' + session['session_id']
        assert client.post(path + '/document-monitor/start', json={'client_action_id': 'paper-monitor'}).json()['status'] == 'active'
        assert not session['recall_declared_empty']
        switched = client.post(path + '/switch-child', json={
            'target_child_id': OTHER, 'client_action_id': 'paper-switch', 'paper_entry': True})
        assert switched.status_code == 200, switched.text
        assert switched.json()['child_id'] == OTHER and switched.json()['state'] == 'homework_capture'
        assert open_paper(client, session['session_id']).status_code == 409
    with client_for(tmp_path) as client:
        restored = client.get('/v1/sessions/' + switched.json()['session_id']).json()['session']
        assert restored['paper_entry'] and restored['state'] == 'homework_capture'
    with closing(sqlite3.connect(tmp_path/'test.db')) as db:
        assert db.execute('SELECT count(*) FROM session_declaration').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM classroom_recall').fetchone()[0] == 0


def test_no_document_camera_binding_preserves_legacy_flow(tmp_path):
    with client_for(tmp_path) as client:
        session = start(client)
        assert session['state'] == 'check_in'
        assert open_paper(client, session['session_id']).json()['state'] == 'check_in'


def test_existing_check_in_without_active_child_confirmation_never_advances(tmp_path):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client, False)['session_id']
        assert open_paper(client, sid, OTHER).status_code == 409
        assert client.get('/v1/sessions/'+sid).json()['session']['state'] == 'check_in'
        for _ in range(2):
            assert open_paper(client, sid).json()['state'] == 'homework_capture'
        with closing(sqlite3.connect(tmp_path/'test.db')) as db:
            assert db.execute("SELECT count(*) FROM session_transition WHERE reason='automatic_paper_entry'").fetchone()[0] == 1
            db.execute("UPDATE daily_session SET state='study' WHERE session_id=?", (sid,))
            db.commit()
        assert open_paper(client, sid).json()['state'] == 'study'


@pytest.mark.parametrize('privacy,manual', [(False, True), (True, True), (False, False)])
def test_only_previous_run_document_pause_can_resume_at_clean_launch(tmp_path, privacy, manual):
    with client_for(tmp_path) as client:
        bind(client)
        sid = start(client)['session_id']
        base = f'/v1/sessions/{sid}'
        monitor = base + '/document-monitor'
        client.post(monitor+'/start', json={'client_action_id':'monitor-start'}).raise_for_status()
        lease = client.post(base+'/devices/register', json={
            'device_type': 'document_camera', 'system_id_hash': CAMERA, 'capabilities': {'label': 'Paper'}})
        assert lease.status_code in (200,201), lease.text
        client.post('/v1/device-leases/'+lease.json()['lease_id']+'/release',json={
            'reason': 'child_paused_document_monitor' if manual else 'document_monitor_unmounted'}).raise_for_status()
        client.post(monitor+'/pause', json={'client_action_id':'monitor-pause'}).raise_for_status()
        open_paper(client,sid).raise_for_status()
        assert client.get(monitor).json()['status']=='paused'
        if privacy:
            client.post(base+'/observation/pause', json={'client_action_id':'privacy-pause'}).raise_for_status()
            assert client.get('/v1/bootstrap').json()['privacy_paused'] is True
    with client_for(tmp_path) as client:
        open_paper(client,sid,cold=False).raise_for_status()
        assert client.get(monitor).json()['status']=='paused'
        for _ in range(2):
            open_paper(client,sid).raise_for_status()
        assert client.get(monitor).json()['status']==('active' if manual and not privacy else 'paused')
        with closing(sqlite3.connect(tmp_path/'test.db')) as db:
            assert db.execute("SELECT count(*) FROM audit_event WHERE action='document_launch_resumed'").fetchone()[0] == int(manual and not privacy)


def test_child_can_save_voluntary_recall_without_check_in_or_changing_stage(tmp_path):
    from test_intake_retry import setup_intake, request, execute
    gateway, phrase = setup_intake('recall')
    with client_for(tmp_path, model_gateway=gateway, agent_runtime_enabled=True) as client:
        bind(client)
        sid = start(client)['session_id']
        turn = request(client, sid, 'after-paper', phrase, voice=True)
        assert turn['runtime_capability'] == 'recall.add_batch'
        execute(client, turn).raise_for_status()
    with client_for(tmp_path) as client:
        session = client.get('/v1/sessions/' + sid).json()['session']
        assert session['state'] == 'homework_capture' and session['paper_entry']
        with closing(sqlite3.connect(tmp_path/'test.db')) as db:
            rows = db.execute("SELECT subject,record_kind,confirmation_status FROM classroom_recall WHERE session_id=?", (sid,)).fetchall()
            assert sorted(r[0] for r in rows if r[1:] == ('child_statement','child_confirmed')) == ['数学','语文']
            assert sum(kind=='system_candidate' and status!='child_confirmed' for _,kind,status in rows) == 2
            assert len(rows) == 4
            assert db.execute("SELECT count(*) FROM homework_item WHERE session_id=?", (sid,)).fetchone()[0] == 0


def test_optional_local_recall_distinguishes_a_request_a_question_and_an_example():
    from home_study_agent.agent_orchestrator import AgentOrchestrator
    from home_study_agent.voice_intent import candidate_intents
    assert 'add_classroom_recall' in candidate_intents('homework_capture')
    def action(text):
        return AgentOrchestrator._classify('homework_capture', text, 5)[2]['type']
    assert action('帮我记下今天数学课上学了长方形面积') == 'add_recall'
    for text in ['今天数学课老师讲了长方形面积，为什么要相乘？','不要记录今天数学课讲了什么',
                 '记下今天同学数学课学了什么','今天学了长方形面积']:
        assert action(text) not in ('add_recall', 'add_recall_batch')


def test_bound_auto_entry_reads_two_views_then_saves_one_stable_revision_across_restart(tmp_path):
    """No manual phase transitions, seeded leases or injected OCR in this journey."""
    from uuid import uuid4
    from test_document_preview_real_ocr import paper

    with client_for(tmp_path) as client:
        bind(client)
        session = start(client)
        sid = session['session_id']
        root = '/v1/sessions/' + sid
        monitor = root + '/document-monitor'
        generation = client.post(monitor + '/start', json={'client_action_id': str(uuid4())}).json()['generation']
        lease = client.post(root+'/devices/register', json={
            'device_type':'document_camera', 'system_id_hash': CAMERA, 'capabilities':{'label':'Paper'}})
        lease.raise_for_status()
        lid = lease.json()['lease_id']
        camera = '/v1/device-leases/' + lid
        client.post(camera+'/confirm-frame', json={'width':1600,'height':1600}).raise_for_status()
        token = str(uuid4())
        for first in (True,False):
            image = paper(first=first, desk_lamp=True)
            client.post(camera+'/renew').raise_for_status()
            response = client.post(monitor+'/previews',json={
                'expected_generation':generation,'expected_lease_id':lid,'image_base64':image,
                'page_token':token,'expected_phase':'homework_capture','client_action_id':str(uuid4())})
            response.raise_for_status()
        result = response.json()
        assert result['page_draft']['merged'] and result['page_draft']['frame_count'] == 2
        assert client.get(monitor).json()['latest_revision'] is None
        client.post(camera+'/renew').raise_for_status()
        clear_image = paper(first=False, desk_lamp=True, uncovered=True)
        formal = client.post(monitor+'/ocr', json={'image_base64':clear_image, 'client_action_id':str(uuid4())})
        formal.raise_for_status()
        assert 'change in volume' in formal.json()['extracted_text'].lower()
        payload = {'artifact_id':formal.json()['artifact_id'],'content_signature':'stable-paper',
                   'client_action_id':str(uuid4())}
        saved = client.post(monitor+'/revisions',json=payload)
        saved.raise_for_status()
        revision = saved.json()['revision_id']
        assert client.post(monitor+'/revisions',json=payload).json()['revision_id'] == revision
        client.post(camera+'/release',json={'reason':'document_monitor_unmounted'}).raise_for_status()
    with client_for(tmp_path) as restarted:
        assert restarted.get(root).json()['session']['paper_entry']
        assert restarted.get(monitor+'/previews').json()['items'][0]['page_draft']==result['page_draft']
        assert restarted.get(monitor).json()['latest_revision']['revision_id']==revision
