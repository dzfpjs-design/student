"""Exercise the local parent-facing consent surface with real SQLite and no provider calls."""
from dataclasses import replace

from fastapi.testclient import TestClient
from home_study_agent.app import create_app
from home_study_agent.config import Settings
from home_study_agent.worksheet_photo_consent import photo_consent_signature

from test_document_vision_regions import parent


CHILD = 'child-primary-4'
OTHER = 'child-junior-3'
BASE = '/v1/parent/children/{}/worksheet-photo-review'
LOCAL = {'X-HSC-Session': 'worksheet-photo-synthetic-session'}


def app_options(tmp, **overrides):
    key = 'synthetic-worksheet-photo-only-password'
    base = 'https://vision.example.org/v1'
    values = dict(data_dir=tmp, database_path=tmp/'paper.sqlite', session_token=LOCAL['X-HSC-Session'],
        data_encryption_key=b'8'*32, maintenance_enabled=False, model_provider='deepseek',
        model_name='deepseek-v4.1-flash', model_api_key=key, model_base_url=base, unified_deepseek=True,
        document_vision_enabled=True, document_vision_provider='openai_compatible',
        document_vision_credential_source='dedicated_vision',document_vision_base_url=base,
        document_vision_api_key=key,document_vision_model='deepseek-v4.1-flash')
    values.update(overrides)
    return Settings(**values)


def client(settings):
    return TestClient(create_app(settings), headers=LOCAL, client=('127.0.0.1', 4421))


def status(c, token, child=CHILD):
    response=c.get(BASE.format(child), headers=token)
    assert response.status_code==200
    assert response.headers['cache-control']=='no-store'
    return response.json()


def toggle(c,token,state,enabled):
    return c.put(BASE.format(state['child_id']),headers=token,json={
        'recipient':state['recipient'],'version':state['version'],'enabled':enabled})


def signature(c, child=CHILD):
    service=c.app.state.document_vision
    with service.database.connect() as conn:
        return photo_consent_signature(conn,child,service)


def test_photo_opt_in_revocation_recipient_binding_and_restart(tmp_path,monkeypatch):
    opts=app_options(tmp_path)
    with client(opts) as c:
        token=parent(c)
        url=BASE.format(CHILD)
        assert c.get(url).status_code==401
        assert c.get(url,headers={**token,'X-HSC-Session':'wrong'}).status_code==401
        with TestClient(c.app,headers=LOCAL,client=('192.0.2.14',8000)) as remote:
            assert remote.get(url,headers=token).status_code==403
        assert c.get(BASE.format('unknown'),headers=token).status_code==404
        paper=status(c,token);assert paper['available'] and not paper['enabled'] and paper['recipient_host']=='vision.example.org'
        assert opts.model_api_key not in str(paper) and signature(c) is None
        result=toggle(c,token,paper,True)
        assert result.is_success,result.text
        first=result.json();assert first['enabled'] and signature(c)==first['version']
        assert not status(c,token,OTHER)['enabled'] and signature(c,OTHER) is None
        service=c.app.state.document_vision
        service.settings=replace(opts, model_name='deepseek-another',document_vision_model='deepseek-another')
        assert signature(c) is None and not status(c,token)['enabled']
        assert toggle(c,token,first,True).status_code==409
        service.settings=opts
    with client(opts) as c:
        token=parent(c,unlock=True)
        assert status(c,token)==first and signature(c)==first['version']
        clears=[]
        monkeypatch.setattr(c.app.state.privacy_lifecycle,'clear_pending_cloud_previews',lambda: clears.append('global'))
        off=toggle(c,token,first,False)
        assert off.is_success and not off.json()['enabled'] and clears==[] and signature(c) is None
        assert toggle(c,token,first,True).status_code==409
        again=toggle(c,token,off.json(),True).json()
        assert again['enabled'] and again['version']!=first['version']
        assert c.put('/v1/parent/privacy',headers=token,json={'cloud_model_text_allowed':False}).is_success
        assert clears==['global'] and not status(c,token)['available'] and signature(c) is None
        assert c.put('/v1/parent/privacy',headers=token,json={'cloud_model_text_allowed':True}).is_success
        assert not status(c,token)['enabled'] and signature(c) is None
        with c.app.state.document_vision.database.connect() as conn:
            assert not conn.execute('SELECT 1 FROM worksheet_photo_consent').fetchone()


def test_photo_grant_erased_with_media_and_recipient_change(tmp_path):
    opts=app_options(tmp_path)
    with client(opts) as c:
        token=parent(c)
        assert toggle(c,token,status(c,token),True).is_success
        assert toggle(c,token,status(c,token,OTHER),True).is_success
        c.app.state.privacy_lifecycle.delete_child_scope(CHILD, 'media', '确认删除', 'test-photo-consent-delete')
        assert signature(c) is None and signature(c,OTHER)
    new_key='another-synthetic-worksheet-photo-password'
    with client(replace(opts,model_api_key=new_key,document_vision_api_key=new_key)) as c:
        token=parent(c,unlock=True);p=status(c,token,OTHER);assert p['available'] and not p['enabled']
        assert signature(c,OTHER) is None
    with client(opts) as c:
        assert not status(c,parent(c,unlock=True),OTHER)['enabled']


def test_restore_old_receipt_columns_and_discard_backup_photo_permission(tmp_path):
    from hashlib import sha256
    from uuid import uuid4
    from synthetic_native_restore_fixture import KEY, signed_local_restore_post
    opts = app_options(tmp_path, native_launch_attestation_key=KEY)
    with client(opts) as c:
        token = parent(c)
        assert toggle(c, token, status(c, token), True).is_success
        service = c.app.state.document_vision
        privacy = c.app.state.privacy_lifecycle
        with service.database.connect() as conn:
            # Shape a populated old request table while preserving the approved
            # worksheet grant in the backup, the conservative restore case.
            conn.execute('DROP INDEX idx_document_photo_material')
            conn.execute('ALTER TABLE document_vision_request DROP COLUMN photo_material')
            conn.execute('ALTER TABLE document_vision_request DROP COLUMN provider_request_id')
            conn.execute("""INSERT INTO document_vision_request
                (child_id,request_id,image_hash,status,reserved_tokens,charged_tokens,created_at,error_code)
                VALUES(?, 'past-receipt', 'past-frame', 'failed', 100, 100,
                       '2026-09-01T12:00:00+00:00','DOCUMENT_VISION_HTTP_404')""", (CHILD,))
            conn.commit()
        backup = privacy.create_backup()
        assert toggle(c, token, status(c, token), False).is_success
        generation = c.get('/v1/parent/privacy-operations/generation',headers=token).json()['generation']
        op = {'request_id':str(uuid4()),'expected_generation':generation,
              'cleanup_manifest_sha256':sha256(b'synthetic restore cleanup').hexdigest()}
        restored = signed_local_restore_post(c, headers=token, json={
            'operation':op, 'backup_id':backup['backup_id'], 'confirmation':'确认恢复'})
        assert restored.is_success, restored.text
        assert signature(c) is None
        assert service.request_status(child_id=CHILD, request_id='past-receipt')['error_code']=='DOCUMENT_VISION_HTTP_404'
        with service.database.connect() as conn:
            assert conn.execute("SELECT photo_material,provider_request_id FROM document_vision_request").fetchone()[:] == (None,None)
            assert conn.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='idx_document_photo_material'").fetchone()
    with client(opts) as c:
        assert not status(c, parent(c, unlock=True))['enabled']


def test_new_capture_can_retry_stale_photo_without_changing_the_old_receipt(tmp_path):
    from datetime import datetime, timedelta, timezone
    import pytest
    from home_study_agent.document_vision import DocumentVisionError
    opts = app_options(tmp_path, document_vision_min_interval_seconds=0)
    with client(opts) as c:
        service = c.app.state.document_vision
        parent(c)
        def reserve(request_id):
            return service._reserve(CHILD, request_id, '1'*64, photo_material='2'*64, frame_sha='3'*64)
        assert reserve('first-capture') is None
        with pytest.raises(DocumentVisionError, match='OUTCOME_UNKNOWN'):
            reserve('new-capture')
        with service.database.connect() as connection:
            expired = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            connection.execute("UPDATE document_vision_request SET created_at=? WHERE request_id='first-capture'", (expired,))
            connection.commit()
        assert reserve('new-capture') is None
        with pytest.raises(DocumentVisionError, match='OUTCOME_UNKNOWN'):
            reserve('first-capture')
        with service.database.connect() as connection:
            receipts = connection.execute('SELECT request_id,status,charged_tokens FROM document_vision_request ORDER BY request_id').fetchall()
        assert [(r[0],r[1]) for r in receipts] == [('first-capture','reserved'),('new-capture','reserved')]
        assert receipts[0][2] == receipts[1][2] and receipts[0][2] > 0
