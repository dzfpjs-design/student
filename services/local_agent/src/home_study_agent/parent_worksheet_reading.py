"""Local parent transcriptions of printed questions. Never modify the OCR or an answer."""
import json
import re
from hashlib import sha256

from .document_monitoring import DocumentMonitoringService
from .mistake_learning_intake import _digest, _now
from .parent_assisted_pages import AssistedPageError, _child
from .worksheet_geometry import _text
from .worksheet_review_sections import review_sections

SCHEMA = """
CREATE TABLE IF NOT EXISTS parent_worksheet_reading(
    child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE,
    revision_id TEXT NOT NULL REFERENCES document_page_revision ON DELETE CASCADE,
    source_key TEXT NOT NULL, version INTEGER NOT NULL CHECK(version>0),
    action_id TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL, text TEXT, updated_at TEXT NOT NULL,
    PRIMARY KEY(child_id,revision_id,source_key,version)
);
"""

_BATCH = 32
_SCOPE = """ FROM document_page_revision r
    JOIN capture_artifact a ON a.artifact_id=r.artifact_id
        AND a.child_id=r.child_id AND a.session_id=r.session_id
    WHERE r.child_id=:child AND r.session_id=:session AND a.artifact_type='document_ocr'
        AND a.status IN ('completed','quality_warning') AND instr(a.extracted_text,'图')>0
        AND NOT EXISTS (SELECT 1 FROM deletion_job d WHERE d.child_id=r.child_id
            AND d.target_id=r.artifact_id AND d.target_type IN ('capture_artifact','capture_artifact_raw_media'))"""
_RECEIPT = """SELECT r.revision_id,r.child_id,r.session_id,r.content_sha256,a.created_at,a.artifact_id,
    a.extracted_text,a.details_json""" + _SCOPE


def _comparison(section, key):
    # A label can recur on other pages. Only point out differing readings
    # with matching wording. Do not infer a common page, answer or result.
    body = _text(''.join(section['lines'])).partition(section['figure'])[2]
    bodies = [body] + [_text(''.join(p['lines'])) for p in section['parts']]
    words = [''.join(re.findall(r'[a-zA-Z\u3400-\u9fff]', text)) for text in bodies]
    if len(words[0]) < 12:
        return key, key
    values = [re.findall(r'[0-9]+(?:\.[0-9]+)?|[+÷×−*/=<>≤≥%-]', text) for text in bodies]
    return _digest([section['figure'], words]), _digest(values)


def _readings(row):
    text = row['extracted_text']
    if sha256(DocumentMonitoringService._normalized_text(text).encode()).hexdigest() != row['content_sha256']:
        return
    try:
        receipt = json.loads(row['details_json'])
    except (ValueError, TypeError):
        return
    for section in review_sections(receipt, text):
        key = _digest(['worksheet-original-v1', row['child_id'], row['session_id'], row['revision_id'],
                       row['artifact_id'], receipt['monitor_frame_sha256'],
                       receipt['local_pipeline']['text_geometry']['geometry_sha256'], section])
        wording, numbers = _comparison(section, key)
        yield dict(**section, source_key=key, revision_id=row['revision_id'], created_at=row['created_at'],
                   wording=wording, numbers=numbers, correction=None, version=0)


def _attach_notes(c, child, items):
    by_key = {item['source_key']: item for item in items}
    if not by_key:
        return
    notes = c.execute("""SELECT n.* FROM parent_worksheet_reading n
        JOIN json_each(?) j ON j.value=n.source_key
        WHERE n.child_id=? AND n.version=(
            SELECT max(v.version) FROM parent_worksheet_reading v WHERE v.child_id=n.child_id
            AND v.revision_id=n.revision_id AND v.source_key=n.source_key)""", (json.dumps(list(by_key)), child))
    for note in notes:
        item = by_key[note['source_key']]
        if item['revision_id'] == note['revision_id']:
            item.update(correction=note['text'], version=note['version'], updated_at=note['updated_at'])


class WorksheetReadings:
    def __init__(self, database):
        self.database = database
        with database.connect() as c:
            c.executescript(SCHEMA)

    def read(self, child, session, before, guard):
        with self.database.connect() as c:
            c.execute('BEGIN')
            _child(c, child)
            params = dict(child=child, session=session, limit=_BATCH + 1)
            selection = 'SELECT r.revision_id' + _SCOPE
            if before:
                cursor = c.execute('SELECT r.created_at' + _SCOPE
                                   + ' AND r.revision_id=:before', dict(params, before=before)).fetchone()
                if not cursor:
                    raise AssistedPageError('WORKSHEET_READING_CURSOR_CHANGED')
                params.update(before=before, stamp=cursor[0])
                selection += ' AND (r.created_at,r.revision_id)<(:stamp,:before)'
            ids = [r[0] for r in c.execute(selection + ' ORDER BY r.created_at DESC,r.revision_id DESC LIMIT :limit',
                                           params)]
            items = []
            if ids:
                query = _RECEIPT + ' AND r.revision_id IN (SELECT value FROM json_each(:ids))'
                for row in c.execute(query, dict(params, ids=json.dumps(ids[:_BATCH]))):
                    items.extend(_readings(row))
                rank = {key: i for i, key in enumerate(ids)}
                items.sort(key=lambda item: rank[item['revision_id']])
                _attach_notes(c, child, items)
            guard()
            return dict(child_id=child, session_id=session, items=items,
                        before=ids[_BATCH-1] if len(ids) > _BATCH else None)

    def edit(self, child, request, guard):
        session, revision, key = (request[k] for k in ('session_id', 'revision_id', 'source_key'))
        saved = request['action'] == 'save'
        text = (request.get('text') or '').strip() if saved else None
        if (saved and (not text or any(ord(ch) < 32 and ch != '\n' for ch in text))) or (
                not saved and request.get('text') is not None):
            raise AssistedPageError('WORKSHEET_READING_TEXT_INVALID')
        action = request['client_action_id']
        signature = _digest([child, session, revision, key, request['expected_version'], text])
        with self.database.external_effect_guard(), self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            guard()
            _child(c, child)
            row = c.execute(_RECEIPT + ' AND r.revision_id=:revision',
                            dict(child=child, session=session, revision=revision)).fetchone()
            item = next((s for s in _readings(row) if s['source_key'] == key), None) if row else None
            if item is None:
                raise AssistedPageError('WORKSHEET_READING_NOT_FOUND')
            _attach_notes(c, child, [item])
            previous = c.execute('SELECT request_hash FROM parent_worksheet_reading WHERE action_id=?',
                                 (action,)).fetchone()
            if previous:
                if previous[0] != signature or item['version'] != request['expected_version'] + 1:
                    raise AssistedPageError('WORKSHEET_READING_CHANGED')
            else:
                if item['version'] != request['expected_version'] or (not saved and not item['correction']):
                    raise AssistedPageError('WORKSHEET_READING_CHANGED')
                c.execute("""INSERT INTO parent_worksheet_reading
                    (child_id,revision_id,source_key,version,action_id,request_hash,text,updated_at)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (child, revision, key, item['version'] + 1, action, signature, text, _now()))
                _attach_notes(c, child, [item])
            guard()
            c.commit()
            return dict(child_id=child, session_id=session, item=item)
