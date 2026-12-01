"""Persistent, per-child authorization for DeepSeek worksheet-area photographs."""
from hashlib import sha256
from ipaddress import ip_address
import json
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool


def _recipient(service):
    settings = service.settings
    if (not settings.unified_deepseek or settings.model_provider != 'deepseek'
            or not settings.document_vision_model.lower().startswith('deepseek-') or not service.configured):
        return None
    endpoint = service._endpoint()
    if endpoint is None:
        return None
    model = settings.document_vision_model
    # A new account on the same gateway is a different recipient. Only this
    # opaque commitment leaves process memory; credentials are never stored.
    commitment = sha256(json.dumps([endpoint.base_url, model, endpoint.api_key],
                                    ensure_ascii=True, separators=(',', ':')).encode()).hexdigest()
    return commitment, urlsplit(endpoint.base_url).netloc, model


def ensure_schema(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS worksheet_photo_consent(
        child_id TEXT PRIMARY KEY REFERENCES child_profile(child_id) ON DELETE CASCADE,
        recipient TEXT NOT NULL, revision TEXT NOT NULL, enabled INTEGER NOT NULL CHECK(enabled IN (0,1)))""")


def initialize(connection, service):
    ensure_schema(connection)
    recipient = _recipient(service)
    if recipient:
        connection.execute("DELETE FROM worksheet_photo_consent WHERE recipient<>?", (recipient[0],))
    else:
        connection.execute("DELETE FROM worksheet_photo_consent")


def _global_allowed(connection):
    row = connection.execute('SELECT cloud_model_text_allowed FROM privacy_preference WHERE singleton_id=1').fetchone()
    return bool(row and row[0] == 1)


def photo_consent_signature(connection, child_id, service):
    """Recheck against the same transaction at each potential photo use."""
    recipient = _recipient(service)
    if recipient is None or not _global_allowed(connection):
        return None
    row = connection.execute("""SELECT revision FROM worksheet_photo_consent
        WHERE child_id=? AND recipient=? AND enabled=1""", (child_id, recipient[0])).fetchone()
    return row[0] if row else None


def _status(connection, child_id, service):
    if not connection.execute("SELECT 1 FROM child_profile WHERE child_id=?", (child_id,)).fetchone():
        raise HTTPException(404, detail={'code': 'CHILD_NOT_FOUND'})
    recipient = _recipient(service)
    binding, host, model = recipient if recipient else (None, None, None)
    available = bool(recipient and _global_allowed(connection))
    row = connection.execute('SELECT recipient,revision,enabled FROM worksheet_photo_consent WHERE child_id=?',
                             (child_id,)).fetchone()
    return dict(child_id=child_id, available=available, enabled=bool(available and row and row[0] == binding and row[2]),
                recipient_host=host, model=model, recipient=binding, version=row[1] if row else '0')


class ConsentUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool
    recipient: str = Field(pattern=r'^[0-9a-f]{64}$')
    version: str = Field(pattern=r'^(?:0|[0-9a-f]{32})$')


def create_router(database, service, parent_auth, require_local_session):
    router = APIRouter()
    route = '/v1/parent/children/{child_id}/worksheet-photo-review'

    def authorize(request):
        require_local_session(request)
        try:
            local = request.client and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise HTTPException(403, detail={'code': 'LOCAL_ONLY'})
        parent_auth.require(request.headers.get('X-HSC-Parent'))

    @router.get(route)
    def get_consent(child_id: str, request: Request):
        authorize(request)
        with database.connect() as connection:
            return JSONResponse(_status(connection, child_id, service), headers={'Cache-Control': 'no-store'})

    @router.put(route)
    def save_consent(child_id: str, request: Request, update: ConsentUpdate):
        authorize(request)
        with database.connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            state = _status(connection, child_id, service)
            if update.recipient != state['recipient'] or update.version != state['version']:
                raise HTTPException(409, detail={'code': 'WORKSHEET_PHOTO_SCOPE_CHANGED'})
            if update.enabled and not state['available']:
                raise HTTPException(409, detail={'code': 'WORKSHEET_PHOTO_UNAVAILABLE'})
            if update.enabled != state['enabled']:
                connection.execute("""INSERT INTO worksheet_photo_consent(child_id,recipient,revision,enabled)
                    VALUES(?,?,?,?) ON CONFLICT(child_id) DO UPDATE SET
                    recipient=excluded.recipient,revision=excluded.revision,enabled=excluded.enabled""",
                    (child_id, update.recipient, uuid4().hex, int(update.enabled)))
            saved = _status(connection, child_id, service)
            connection.commit()
        return JSONResponse(saved, headers={'Cache-Control': 'no-store'})

    return router
