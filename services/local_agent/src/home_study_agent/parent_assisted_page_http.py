from ipaddress import ip_address
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictInt

from .parent_assisted_pages import AssistedPageError, ParentAssistedPages
from .parent_auth import ParentSessionRequiredError
from .parent_worksheet_reading import WorksheetReadings


class AssistedPageInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: str = Field(min_length=1, max_length=160)
    preview_ids: list[Annotated[str, Field(min_length=1, max_length=160)]
                      ] = Field(default_factory=list, max_length=32)
    artifact_id: Optional[str] = Field(default=None, min_length=1, max_length=160)
    expected_count: Optional[Annotated[StrictInt, Field(ge=1, le=100)]] = None
    expected_question_numbers: list[Annotated[StrictInt, Field(ge=1, le=100)]] = Field(
        default_factory=list, max_length=100)
    whole_page_assisted: Literal[True]
    parent_confirms_same_page: bool = Field(default=False, strict=True)
    helper: Literal['mother', 'father', 'guardian'] = 'guardian'
    subject: str = Field(default='', max_length=40)
    client_action_id: str = Field(min_length=8, max_length=200)


class PrintedRecaptureInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    partial_id: str = Field(pattern=r'^[0-9a-f]{64}$')
    source_session_id: str = Field(min_length=1, max_length=160)
    preview_id: str = Field(min_length=1, max_length=160)
    parent_confirms_original_page: bool = Field(strict=True)
    client_action_id: str = Field(min_length=8, max_length=200)


class HandwritingReviewInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    line_key: str = Field(pattern=r'^[0-9a-f]{64}$')
    expected_revision: StrictInt = Field(ge=0, le=2147483647)
    client_action_id: str = Field(min_length=8, max_length=200)
    action: Literal['save','revoke']
    text: Optional[str] = Field(default=None, min_length=1, max_length=300)
    question_mistake_id: Optional[str] = Field(default=None, min_length=1, max_length=160)


class WorksheetReadingInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: str = Field(min_length=1, max_length=160)
    revision_id: str = Field(min_length=1, max_length=160)
    source_key: str = Field(pattern=r'^[0-9a-f]{64}$')
    expected_version: StrictInt = Field(ge=0, le=2147483647)
    client_action_id: str = Field(min_length=8, max_length=200)
    action: Literal['save', 'revoke']
    text: Optional[str] = Field(default=None, min_length=1, max_length=1500)


def create_router(database, parent_auth, require_local_session):
    pages = ParentAssistedPages(database)
    readings = WorksheetReadings(database)

    def guard(request: Request):
        require_local_session(request)
        try:
            local = request.client and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        if not local:
            raise HTTPException(403, detail={'code': 'LOCAL_ONLY'})
        try:
            parent_auth.require(request.headers.get('X-HSC-Parent'))
        except ParentSessionRequiredError:
            raise HTTPException(401, detail={'code': 'PARENT_SESSION_REQUIRED'}) from None

    def authorize(request: Request, response: Response):
        guard(request)
        response.headers['Cache-Control'] = 'no-store'

    def call(function, *args):
        try:
            return function(*args)
        except AssistedPageError as error:
            code = str(error)
            status = 404 if code.endswith('NOT_FOUND') else 422 if code.endswith(('INVALID', 'REQUIRED')) else 409
            raise HTTPException(status, detail={'code': code}) from None

    router = APIRouter(prefix='/v1/parent/children/{child_id}/mistake-learning', dependencies=[Depends(authorize)])

    @router.get('/worksheet-readings')
    def list_readings(request: Request, child_id: str, session_id: str = Query(min_length=1, max_length=160),
                      before: Optional[str] = Query(default=None, min_length=1, max_length=160)):
        return call(readings.read, child_id, session_id, before, lambda: guard(request))

    @router.post('/worksheet-readings')
    def update_reading(request: Request, child_id: str, payload: WorksheetReadingInput):
        return call(readings.edit, child_id, payload.model_dump(), lambda: guard(request))

    @router.get('/assisted-page-previews')
    def previews(request: Request, child_id: str, session_id: Optional[str] = None, offset: int = Query(default=0, ge=0),
                 include_published: bool = False):
        return call(pages.previews, child_id, session_id, offset, include_published,
                    getattr(request.app.state, 'document_vision', None))

    @router.get('/assisted-page-history')
    def interrupted_history(request: Request, child_id: str,
                            before: Optional[str] = Query(default=None, min_length=1, max_length=64)):
        return call(pages.interrupted_history, child_id, before, lambda: guard(request))

    @router.get('/assisted-pages')
    def history(child_id: str):
        return call(pages.read, child_id)

    @router.get('/assisted-pages/{page_id}')
    def detail(child_id: str, page_id: str):
        return call(pages.read, child_id, page_id)

    @router.post('/assisted-pages')
    def save(child_id: str, payload: AssistedPageInput, request: Request):
        return call(pages.save, child_id, payload.model_dump(), lambda: guard(request))

    @router.post('/assisted-pages/{page_id}/printed-recapture')
    def recapture(child_id: str, page_id: str, payload: PrintedRecaptureInput, request: Request):
        return call(pages.recapture, child_id, page_id, payload.model_dump(), lambda: guard(request))

    @router.post('/assisted-pages/{page_id}/handwriting-reviews')
    def review_handwriting(child_id: str, page_id: str, payload: HandwritingReviewInput, request: Request):
        return call(pages.review_handwriting, child_id, page_id, payload.model_dump(), lambda: guard(request))

    return router
