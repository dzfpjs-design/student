"""Parent-reported assistance and local, independently reviewable question cards."""
import json
import re
from datetime import datetime
from uuid import uuid4
from hashlib import sha256

from .document_text_continuity import attach_text_continuity, stored_observation
from .mistake_learning_intake import _digest, _now, insert_intake_card
from .parent_paper_vision import add_paper_vision_readings, add_page_geometry
from .worksheet_review_sections import flag_numeric_differences, review_sections
from .parent_handwriting_reviews import SCHEMA as HANDWRITING_REVIEW_SCHEMA, add_handwriting_reviews, write_handwriting_review


class AssistedPageError(ValueError):
    pass


# Only published page revisions can appear as standalone sources in the parent desk.
# Only the parent's explicit listing may show a quality warning. Source
# resolution and preview matching still require a completed artifact.
_FORMAL_PAGES = """WITH formal AS (
    SELECT a.artifact_id, a.child_id, a.session_id, a.created_at, a.extracted_text,
           a.status='quality_warning' AS review_only,
           json_extract(a.details_json,'$.local_pipeline.image_sha256') AS image_hash,
           json_extract(a.details_json,'$.monitor_generation') AS generation,
           a.client_action_id, json_extract(a.details_json,'$.monitor_capture_phase') AS phase,
           json_extract(a.details_json,'$.monitor_lease_digest') AS lease_digest,
           CASE WHEN json_type(a.details_json,'$.monitor_paper_window') IS NOT NULL
                THEN coalesce(json_extract(a.details_json,'$.monitor_paper_window.scope'),'') END AS paper_scope,
           json_extract(a.details_json,'$.monitor_frame_sha256') AS monitor_frame
    FROM document_page_revision r JOIN capture_artifact a
      ON a.artifact_id=r.artifact_id AND a.child_id=r.child_id AND a.session_id=r.session_id
    JOIN daily_session s ON s.session_id=r.session_id AND s.child_id=r.child_id
    JOIN document_monitor_session m ON m.monitor_id=r.monitor_id AND m.session_id=r.session_id AND m.child_id=r.child_id
    WHERE a.child_id=:child AND a.artifact_type='document_ocr' AND json_valid(a.details_json)
      AND (a.status='completed' OR (:show_warnings AND a.status='quality_warning'
           AND length(trim(a.extracted_text))>0
           AND json_extract(a.details_json,'$.monitor_frame_sha256') =
               json_extract(a.details_json,'$.local_pipeline.image_sha256')))
      AND coalesce(json_extract(a.details_json,'$.monitor_capture_kind'),'single_frame')='single_frame'
      AND length(json_extract(a.details_json,'$.local_pipeline.image_sha256'))=64) """


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def _add_review_sections(c, child, session, items):
    # Fetch geometry only for the displayed warnings in this read transaction.
    # Avoid copying all the session's OCR receipts into the pagination sort.
    wanted = {r['artifact_id']: r for r in items if r.get('artifact_id') and r.get('review_only')}
    if not wanted:
        return
    rows = c.execute("""SELECT a.artifact_id,a.details_json
        FROM json_each(?) k JOIN capture_artifact a ON a.artifact_id=k.value
        WHERE a.child_id=? AND a.session_id=? AND a.artifact_type='document_ocr'
          AND a.status='quality_warning'""", (_json(list(wanted)), child, session))
    readings = []
    for row in rows:
        item = wanted[row['artifact_id']]
        details = json.loads(row['details_json'])
        pipeline = details.get('local_pipeline') if isinstance(details, dict) else None
        quality = pipeline.get('quality') if isinstance(pipeline, dict) else None
        metrics = quality.get('metrics') if isinstance(quality, dict) else None
        if isinstance(metrics, dict) and metrics.get('unread_boundary_ink') is True:
            item['unread_boundary_ink'] = True
            pairs = pipeline.get('boundary_sign_review')
            if isinstance(pairs, list):
                originals = {''.join(s.split()) for s in (item['text'] or '').splitlines()}
                for pair in pairs[:3]:
                    whole = pair.get('whole') if isinstance(pair, dict) else None
                    if (isinstance(whole, str) and whole in originals and len(whole) <= 80
                            and re.fullmatch(r'\d[\d.,+×÷*/=−()-]+', whole) and pair.get('crop') == '-' + whole):
                        item.setdefault('boundary_sign_review', []).append({'whole': whole, 'crop': pair['crop']})
        if '图' not in (item['text'] or ''):
            continue
        sections = review_sections(details, item['text'])
        if sections:
            item['paper_sections'] = sections
            readings.append((item, details))
    flag_numeric_differences(readings)


# The source belongs to the original capture transaction, never to whichever
# camera happens to be attached when a parent opens a past homework page.
_PREVIEW_RECEIPT_JOIN = """FROM document_ocr_preview p
    JOIN daily_session s ON s.session_id=p.session_id AND s.child_id=p.child_id
    LEFT JOIN ocr_job j ON j.request_id='document-preview:'||p.client_action_id
        AND j.child_id=p.child_id AND j.session_id=p.session_id
        AND j.image_hash=p.frame_sha256 AND j.monitor_generation=p.monitor_generation
        AND j.parent_artifact_id IS NULL AND j.artifact_id IS NULL AND j.publication_started=0
        AND j.owner_epoch=(SELECT epoch FROM ocr_cache_epoch WHERE singleton=1) AND j.owner_key!='isolated'
        AND j.status='completed' AND json_valid(j.result_json) AND p.history_reason IS NULL """
_PREVIEW_RECEIPT = _PREVIEW_RECEIPT_JOIN + "WHERE p.child_id=? AND p.session_id=? AND p.preview_id=?"


def _owned_receipt(row, preview=False):
    # Match local_ocr.cache_lifecycle.resolve_owner without requiring a live
    # session. A parent must be able to review finished homework on another day.
    fields = {key: row[key] for key in ('child_id', 'session_id', 'owner_epoch', 'monitor_generation')}
    fields['parent_artifact_id'] = None
    if preview:
        fields['preview_lease_id'] = row['lease_id']
        signature = row['frame_signature']
        if signature is not None and signature != row['frame_sha256']:
            return False
        # Before phases were recorded the homework signature was unqualified.
        if row['inspection_turn_id'] is not None or row['phase'] not in (None, 'homework_capture'):
            signature = sha256(json.dumps([signature, row['inspection_turn_id'], row['phase']]).encode()).hexdigest()
        if row['page_token'] is not None:
            signature = sha256(json.dumps([signature, row['page_token']]).encode()).hexdigest()
        if signature is not None:
            fields['preview_signature'] = signature
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest() == row['owner_key']


def _check_retained(c, request_id):
    from .local_ocr.cache_lifecycle import OcrSourceInvalid, reject_deleted
    try:
        reject_deleted(c, request_id)
    except OcrSourceInvalid as exc:
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH') from exc


def _preview_source(c, child, session, pid):
    row = c.execute('SELECT p.*,j.result_json,j.owner_epoch,j.owner_key ' + _PREVIEW_RECEIPT,
                    (child, session, pid)).fetchone()
    if not row:
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_NOT_FOUND')
    _check_retained(c, 'document-preview:' + row['client_action_id'])
    return row, _preview_result(row)


def _preview_result(row):
    if not row['result_json'] or not _owned_receipt(row, preview=True):
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
    result = _source_result(row)
    if '\n'.join(line['text'] for line in result['lines'] if line['text'].strip()) != row['text']:
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
    return result


def _source_result(row):
    result = json.loads(row['result_json'])
    if (not isinstance(result, dict) or not isinstance(result.get('lines'), list)
            or not isinstance(result.get('question_blocks'), list)
            or any(not isinstance(block, dict) for block in result['question_blocks'])
            or any(not isinstance(line, dict) or not isinstance(line.get('text'), str) for line in result['lines'])):
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
    return result


_FORMAL_JOB = """JOIN ocr_job j ON j.request_id='pipeline:'||f.client_action_id
    AND j.artifact_id=f.artifact_id AND j.child_id=f.child_id AND j.session_id=f.session_id
    AND j.parent_artifact_id IS NULL AND j.publication_started=1 AND j.status='completed'
    AND j.owner_epoch=(SELECT epoch FROM ocr_cache_epoch WHERE singleton=1) AND j.owner_key!='isolated'
    AND j.monitor_generation IS f.generation AND j.image_hash=f.image_hash AND json_valid(j.result_json)
    AND (f.monitor_frame IS NULL OR f.monitor_frame=f.image_hash) """


def _formal_source(c, child, session, artifact, *, read_only_warning=False):
    row = c.execute(_FORMAL_PAGES + """SELECT f.*,j.result_json,j.monitor_generation,j.owner_epoch,j.owner_key
                    FROM formal f """ + _FORMAL_JOB +
                    'WHERE f.artifact_id=:artifact AND f.session_id=:session',
                    {'child': child, 'session': session, 'artifact': artifact, 'show_warnings': read_only_warning}).fetchone()
    if not row:
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_NOT_FOUND')
    _check_retained(c, 'pipeline:' + row['client_action_id'])
    if not _owned_receipt(row):
        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
    return row, _source_result(row)


def _unverified_reason(c, child, session, row):
    request = ('pipeline:' if row['artifact_id'] else 'document-preview:') + row['client_action_id']
    isolated = c.execute("""SELECT 1 FROM ocr_job WHERE request_id=? AND child_id=? AND session_id=?
        AND status='quarantined' AND error_code='OCR_RESTORE_QUARANTINED'""", (request, child, session)).fetchone()
    return 'quarantined' if isolated else 'source_unverified'


def _same_paper_window(lease_digest, paper_scope, preview):
    from .document_work_alignment import _window_scope
    if lease_digest is not None and (not preview['lease_id'] or lease_digest != sha256(preview['lease_id'].encode()).hexdigest()):
        return False
    # Only captures predating paper windows may use the legacy pixel/lease
    # match. A present but incomplete window must not silently downgrade.
    if paper_scope is None:
        return True
    return bool(preview['page_token']) and paper_scope == _window_scope(
        preview['session_id'], preview['child_id'], preview['monitor_generation'],
        preview['lease_id'], preview['page_token'])


def _same_capture(formal, preview):
    return (preview['frame_sha256'] == formal['image_hash']
            and preview['monitor_generation'] == formal['generation']
            and preview['phase'] == formal['phase']
            and formal['monitor_frame'] == formal['image_hash']
            and _same_paper_window(formal['lease_digest'], formal['paper_scope'], preview))


def _anchor(row):
    draft = json.loads(row['page_draft_json'] or '{}')
    anchor = draft.get('anchor_preview_id')
    if anchor == row['preview_id']:
        return anchor
    proof = draft.get('registration') or {}
    if anchor and draft.get('reason') in ('merged', 'duplicate_frame') and proof.get('status') == 'verified' and proof.get('source_frame_sha256') == row['frame_sha256']:
        return anchor
    return row['preview_id']


def _scope(row):
    return (row['session_id'], row['child_id'], row['phase'], row['lease_id'],
            row['monitor_generation'], row['page_token'], _anchor(row))


def _child(c, child):
    if not c.execute("SELECT 1 FROM child_profile WHERE child_id=? AND status='active'", (child,)).fetchone():
        raise AssistedPageError('ASSISTED_PAGE_NOT_FOUND')


# Keep the interrupted archive out of _FORMAL_PAGES, _formal_source and the
# selectable preview list. Read only the original local OCR, never cloud text.
_HISTORY_SCOPE = """ FROM capture_artifact a
    JOIN daily_session s ON s.session_id=a.session_id AND s.child_id=a.child_id
    JOIN document_monitor_session m ON m.session_id=s.session_id AND m.child_id=s.child_id
    JOIN document_operation_receipt r ON r.client_action_id=a.client_action_id AND r.operation='ocr'
        AND r.artifact_id=a.artifact_id AND r.child_id=a.child_id AND r.session_id=a.session_id
    JOIN ocr_job j ON j.request_id='pipeline:'||a.client_action_id
        AND j.artifact_id=a.artifact_id AND j.child_id=a.child_id AND j.session_id=a.session_id
        AND j.parent_artifact_id IS NULL AND j.publication_started=1 AND j.status='completed'
        AND j.owner_epoch=(SELECT epoch FROM ocr_cache_epoch WHERE singleton=1) AND j.owner_key!='isolated'
        AND j.monitor_generation BETWEEN 0 AND m.generation
    WHERE a.child_id=:child AND a.artifact_type='document_ocr_history'
        AND a.status IN ('completed','quality_warning') AND length(trim(a.extracted_text))>0
        AND NOT EXISTS (SELECT 1 FROM document_page_revision p WHERE p.artifact_id=a.artifact_id)
        AND NOT EXISTS (SELECT 1 FROM deletion_job d WHERE d.child_id=a.child_id
            AND d.target_id=a.artifact_id AND d.target_type IN ('capture_artifact','capture_artifact_raw_media'))"""


def _interrupted_item(c, row):
    from .document_monitoring import DocumentMonitoringService
    try:
        if not _owned_receipt(row) or not DocumentMonitoringService._accepted_text_matches(row):
            return None
        _check_retained(c, row['request_id'])
        result = _source_result(row)
        details = json.loads(row['details_json'])
        if (not isinstance(details, dict) or not isinstance(details.get('local_pipeline'), dict)
                or not isinstance(details.get('quality'), dict)):
            return None
        queued = datetime.fromisoformat(row['created_at'])
        archived = datetime.fromisoformat(details.get('monitor_history_at'))
        if queued.tzinfo is None or archived.tzinfo is None or archived < queued:
            return None
    except (AssistedPageError, ValueError, TypeError, RecursionError):
        return None
    digest = row['image_hash']
    history_id = details.get('monitor_history_id')
    if (not isinstance(history_id, str) or not re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', history_id)
            or details.get('monitor_capture_kind') != 'single_frame'
            or details.get('monitor_capture_phase') != 'homework_capture'
            or type(details.get('monitor_generation')) is not int
            or details['monitor_generation'] != row['monitor_generation']
            or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)
            or digest != details.get('monitor_frame_sha256') or digest != details['local_pipeline'].get('image_sha256')
            or '\n'.join(line['text'] for line in result['lines']) != row['extracted_text']):
        return None
    # A later lease or a new camera cannot supply proof for this old frame.
    # Database.end_runtime and crash recovery write SQLite whole seconds.
    # Retain a valid read made in that final second without extending live leases.
    leases = c.execute("""SELECT lease_id FROM sensor_lease WHERE session_id=:session AND device_type='document_camera'
        AND julianday(opened_at)<=julianday(:at) AND julianday(expires_at)>julianday(:at)
        AND (released_at IS NULL OR julianday(released_at)>=julianday(:at)
             OR (release_reason IN ('app_shutdown','unclean_restart') AND released_at=datetime(:at)))""",
        {'session': row['session_id'], 'at': row['created_at']})
    if not any(isinstance(lease[0], str) and sha256(lease[0].encode()).hexdigest() == details.get('monitor_lease_digest')
               for lease in leases):
        return None
    return dict(history_id=history_id, created_at=row['created_at'], text=row['extracted_text'],
                quality_warning=row['status'] == 'quality_warning' or details['quality'].get('passed') is not True,
                review_only=True, history_reason='interrupted')


def _suggest_complementary_previews(c, child, session, items):
    """Re-evaluate adjacent scans, including pre-upgrade captures. No transitive selections."""
    from .document_work_alignment import formal_suggestion, suggest_work
    visible = {item['preview_id']: item for item in items if 'preview_id' in item and not item.get('review_only')}
    if visible:
        for item in items:
            if item.get('artifact_id') and not item.get('history_reason'):
                match = formal_suggestion(c, child, session, item['artifact_id'])
                if match and set(match['source_preview_ids']) <= visible.keys():
                    item['suggested_work'] = match
    if len(visible) < 2:
        return
    rows = c.execute("""SELECT rowid AS capture_order, preview_id, phase, lease_id, monitor_generation, page_token,
        frame_sha256, geometry_json, page_draft_json, created_at FROM document_ocr_preview
        WHERE session_id=? AND child_id=? AND preview_id IN (SELECT value FROM json_each(?))
        AND geometry_json IS NOT NULL AND page_token IS NOT NULL AND page_draft_json IS NOT NULL""",
        (session, child, _json(list(visible))))
    for row in rows:
        pid = row['preview_id']
        match = suggest_work(c, session, child, pid)
        if match and set(match['source_preview_ids']) <= visible.keys():
            visible[pid]['suggested_work'] = match
        frame = stored_observation(row['geometry_json'], row['frame_sha256'])
        draft = json.loads(row['page_draft_json'] or '{}')
        if not draft:
            continue
        draft.pop('text_continuity', None)
        scope = (session, child, row['phase'], row['lease_id'], row['monitor_generation'])
        attach_text_continuity(c, scope, row['page_token'], pid, frame, draft, row['created_at'],
                               before_rowid=row['capture_order'], pair_only=True)
        pair = draft.get('text_continuity', {}).get('printed_pair')
        if pair and pair['previous_preview_id'] in visible:
            visible[pid]['printed_pair'] = pair


class ParentAssistedPages:
    def __init__(self, database):
        self.database = database
        with database.connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS parent_assisted_page(
              page_id TEXT PRIMARY KEY, child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE,
              session_id TEXT NOT NULL REFERENCES daily_session ON DELETE CASCADE, source_key TEXT NOT NULL,
              subject TEXT NOT NULL, helper TEXT NOT NULL, preview_ids TEXT NOT NULL, artifact_id TEXT,
              expected_count INTEGER, expected_numbers TEXT NOT NULL, pending TEXT NOT NULL, complete INTEGER NOT NULL,
              created_at TEXT NOT NULL, updated_at TEXT NOT NULL, parent_confirms_same_page INTEGER NOT NULL DEFAULT 0, source_roots TEXT NOT NULL,
              UNIQUE(child_id,session_id,source_key));
            CREATE TABLE IF NOT EXISTS parent_assisted_page_question(
              page_id TEXT NOT NULL REFERENCES parent_assisted_page ON DELETE CASCADE, slot TEXT NOT NULL,
              child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE, number INTEGER, section TEXT NOT NULL,
              mistake_id TEXT NOT NULL REFERENCES mistake_learning_card ON DELETE CASCADE, provenance TEXT NOT NULL,
              PRIMARY KEY(page_id,slot));
            CREATE TABLE IF NOT EXISTS parent_assisted_page_action(
              action_id TEXT PRIMARY KEY, child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE,
              page_id TEXT NOT NULL REFERENCES parent_assisted_page ON DELETE CASCADE, request_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS parent_assisted_page_printed_recapture(
              page_id TEXT NOT NULL REFERENCES parent_assisted_page ON DELETE CASCADE,
              child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE, partial_id TEXT NOT NULL,
              source_session_id TEXT NOT NULL, preview_id TEXT NOT NULL, frame_sha256 TEXT NOT NULL,
              PRIMARY KEY(page_id,partial_id));
            CREATE TABLE IF NOT EXISTS parent_assisted_page_reading(
              page_id TEXT PRIMARY KEY REFERENCES parent_assisted_page ON DELETE CASCADE,
              child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE,
              partial_questions TEXT NOT NULL, written_response_candidates TEXT NOT NULL);
            """ + HANDWRITING_REVIEW_SCHEMA)

    def interrupted_history(self, child, before, guard):
        """Independent keyset page of non-actionable OCR held under its original lifecycle."""
        with self.database.connect() as c:
            c.execute('BEGIN')
            _child(c, child)
            if c.execute("SELECT 1 FROM deletion_job WHERE child_id=? AND status!='completed' LIMIT 1",
                         (child,)).fetchone():
                raise AssistedPageError('ASSISTED_PAGE_DELETION_PENDING')
            params = {'child': child}
            # Only sort keys. The OCR payload can be large and every exposed
            # entry needs both independent receipts checked in the same snapshot.
            index = 'SELECT j.created_at, a.artifact_id' + _HISTORY_SCOPE
            if before:
                cursor = c.execute(index + """ AND CASE WHEN json_valid(a.details_json) THEN
                    json_extract(a.details_json,'$.monitor_history_id') END=:before""",
                    dict(params, before=before)).fetchone()
                if not cursor:
                    raise AssistedPageError('ASSISTED_PAGE_HISTORY_CURSOR_CHANGED')
                index += ' AND (j.created_at,a.artifact_id)<(:stamp,:id)'
                params.update(stamp=cursor[0], id=cursor[1])
            items = []
            for key in c.execute(index + ' ORDER BY j.created_at DESC,a.artifact_id DESC', params):
                row = c.execute("""SELECT a.child_id,a.session_id,a.status,a.extracted_text,a.details_json,
                    r.content_sha256,j.request_id,j.owner_epoch,j.owner_key,j.monitor_generation,
                    j.created_at,j.image_hash,j.result_json""" + _HISTORY_SCOPE + ' AND a.artifact_id=:id',
                    dict(child=child, id=key['artifact_id'])).fetchone()
                item = _interrupted_item(c, row)
                if item:
                    items.append(item)
                    if len(items) == 11:
                        break
            guard()
            return dict(child_id=child, items=items[:10], next_before=items[9]['history_id'] if len(items) > 10 else None)

    def previews(self, child, session, offset, include_published=False, vision=None):
        with self.database.connect() as c:
            # The page, its local OCR and the current optical review grant must
            # belong to the same read snapshot, including during a revocation.
            c.execute('BEGIN')
            _child(c, child)
            params = {'child': child, 'offset': offset, 'session': session, 'include_published': include_published,
                      'show_warnings': include_published}
            if not session:
                rows = c.execute(_FORMAL_PAGES + """SELECT s.session_id,s.started_at,s.status FROM daily_session s
                    WHERE s.child_id=:child AND (EXISTS (SELECT 1 FROM document_ocr_preview p
                        WHERE p.session_id=s.session_id AND p.child_id=s.child_id)
                        OR (:include_published AND EXISTS (SELECT 1 FROM formal f WHERE f.session_id=s.session_id)))
                    ORDER BY s.started_at DESC,s.session_id LIMIT 41 OFFSET :offset""",
                                 params).fetchall()
                return {'sessions': [dict(r) for r in rows[:40]], 'has_more': len(rows) > 40}
            rows = c.execute(_FORMAL_PAGES + """
                SELECT p.preview_id AS id,p.created_at,p.text,p.question_count,p.page_draft_json,
                       p.frame_sha256,p.preview_id,NULL AS artifact_id,
                       p.phase,p.client_action_id,p.monitor_generation,p.history_reason IS NOT NULL AS review_only,p.history_reason
                FROM document_ocr_preview p JOIN daily_session s ON s.session_id=p.session_id AND s.child_id=p.child_id
                WHERE p.child_id=:child AND p.session_id=:session
                UNION ALL
                SELECT f.artifact_id,f.created_at,
                       CASE WHEN f.review_only THEN f.extracted_text ELSE substr(f.extracted_text,1,500) END,NULL,NULL,
                       CASE WHEN NOT f.review_only AND f.monitor_frame=f.image_hash THEN f.image_hash END,NULL,f.artifact_id,
                       f.phase,f.client_action_id,f.generation,f.review_only,NULL
                FROM formal f WHERE :include_published AND f.session_id=:session
                ORDER BY created_at DESC,id LIMIT 21 OFFSET :offset""", params).fetchall()
            items, selectable, geometry = [], [], []
            for row in rows[:20]:
                item = {k: row[k] for k in ('created_at', 'text', 'question_count')}
                if row['artifact_id']:
                    item['artifact_id'] = row['artifact_id']
                else:
                    item.update(preview_id=row['preview_id'], anchor_id=_anchor(row))
                if row['review_only']:
                    item['review_only'] = True
                    if row['preview_id']:
                        origin = row['history_reason']
                        item['history_reason'] = origin if origin in ('fixed_flicker', 'interrupted') else 'source_unverified'
                else:
                    # Resolve only the visible slice. A restored, archived or
                    # mismatched receipt is readable but not selectable.
                    try:
                        if row['artifact_id']:
                            _formal_source(c, child, session, row['artifact_id'])
                        else:
                            _preview_source(c, child, session, row['preview_id'])
                    except AssistedPageError:
                        item.update(review_only=True, history_reason=_unverified_reason(c, child, session, row))
                    else:
                        selectable.append(item)
                        geometry.append(row)
                items.append(item)
            _add_review_sections(c, child, session, items)
            _suggest_complementary_previews(c, child, session, items)
            add_page_geometry(c, child, session, geometry, selectable, vision)
            return {'items': items, 'has_more': len(rows) > 20}

    @staticmethod
    def _matching_formal(c, child, session, ids):
        rows = c.execute(_FORMAL_PAGES + """SELECT DISTINCT f.artifact_id,f.lease_digest,f.paper_scope,p.lease_id,p.page_token,
            j.child_id,j.session_id,j.monitor_generation,j.owner_epoch,j.owner_key FROM formal f """ + _FORMAL_JOB + """
            JOIN document_ocr_preview p ON p.session_id=f.session_id AND p.child_id=f.child_id
            AND p.frame_sha256=f.image_hash AND p.monitor_generation=f.generation AND p.history_reason IS NULL
            AND p.phase=f.phase AND f.monitor_frame=f.image_hash
            WHERE f.session_id=:session AND p.preview_id IN (SELECT value FROM json_each(:ids))""",
            {'child': child, 'session': session, 'ids': _json(ids), 'show_warnings': False})
        matches = {r['artifact_id'] for r in rows
                   if _same_paper_window(r['lease_digest'], r['paper_scope'], r) and _owned_receipt(r)}
        if len(matches) != 1:
            return None
        artifact = next(iter(matches))
        try:
            _formal_source(c, child, session, artifact)
        except AssistedPageError:
            # A damaged sibling must not invalidate the parent's own verified preview.
            return None
        return artifact

    @staticmethod
    def _sources(c, child, session, preview_ids, artifact, confirmed):
        sources, scopes, previews = [], set(), []
        for pid in preview_ids:
            row, result = _preview_source(c, child, session, pid)
            scopes.add(_scope(row))
            previews.append(row)
            sources.append({'source_id': pid, 'source_kind': 'preview', 'frame_sha256': row['frame_sha256'],
                            'result': result})
        if len(scopes) > 1:
            capture_scopes = {scope[:-1] for scope in scopes}
            if not confirmed or len(capture_scopes) != 1 or not next(iter(capture_scopes))[-1]:
                raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
        if artifact:
            row, result = _formal_source(c, child, session, artifact)
            if previews and not any(_same_capture(row, preview) for preview in previews):
                # Distinct camera frames remain distinct evidence. Only the
                # exact proposed group with an explicit parent confirmation
                # may accompany a differently encoded formal frame.
                from .document_work_alignment import formal_suggestion
                match = formal_suggestion(c, child, session, artifact) if confirmed is True else None
                if not match or sorted(preview_ids) != sorted(match['source_preview_ids']):
                    raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
            sources.append({'source_id': artifact, 'artifact_id': artifact,
                           'source_kind': 'artifact', 'frame_sha256': row['image_hash'], 'result': result})
        if not sources:
            raise AssistedPageError('ASSISTED_PAGE_SOURCE_REQUIRED')
        keys = {_digest(scope) for scope in scopes}
        if not keys:
            key = _digest(['artifact', artifact])
        elif len(keys) == 1:
            key = next(iter(keys))
        else:
            key = _digest(sorted(keys))
        return key, keys, sources

    @staticmethod
    def _view(c, child, page_id, *, include_readings=True):
        row = c.execute('SELECT * FROM parent_assisted_page WHERE child_id=? AND page_id=?',
                        (child, page_id)).fetchone()
        if not row:
            raise AssistedPageError('ASSISTED_PAGE_NOT_FOUND')
        ids = json.loads(row['preview_ids'])
        sources = [dict(r) for r in c.execute("""SELECT preview_id AS source_id,created_at FROM document_ocr_preview
            WHERE child_id=? AND session_id=? AND preview_id IN (SELECT value FROM json_each(?)) ORDER BY created_at,preview_id""",
                                              (child, row['session_id'], row['preview_ids']))]
        if row['artifact_id']:
            sources.extend(dict(r) for r in c.execute("""SELECT artifact_id AS source_id,created_at FROM capture_artifact
                WHERE child_id=? AND session_id=? AND artifact_id=?""", (child, row['session_id'], row['artifact_id'])))
        questions = []
        for q in c.execute("""SELECT q.*,m.prompt_summary FROM parent_assisted_page_question q JOIN mistake_learning_card m
            ON m.mistake_id=q.mistake_id AND m.child_id=q.child_id AND m.status='active' WHERE q.child_id=? AND q.page_id=?
            ORDER BY q.section,q.number IS NULL,q.number,q.rowid""", (child, page_id)):
            questions.append({'mistake_id': q['mistake_id'], 'number': q['number'], 'section': q['section'],
                              'question_text': q['prompt_summary'], **json.loads(q['provenance'])})
        readings = {}
        if include_readings:
            saved = c.execute('SELECT partial_questions,written_response_candidates FROM parent_assisted_page_reading WHERE page_id=? AND child_id=?',
                              (page_id, child)).fetchone()
            if saved:
                readings = {key: json.loads(saved[key]) for key in saved.keys()}
                from .document_printed_history import full_recapture_target
                target = full_recapture_target(
                    {**readings, 'questions': questions, 'pending': json.loads(row['pending'])},
                    row['expected_count'], json.loads(row['expected_numbers']))
                if target and target[0]['region_source_id'] in {s['source_id'] for s in sources}:
                    target[0]['full_recapture'] = target[1]
                add_paper_vision_readings(c, child, row['session_id'], ids, row['artifact_id'], readings)
                for work in readings['written_response_candidates']:
                    work.pop('additional_regions', None)
            add_handwriting_reviews(c, child, page_id, readings, {source['source_id'] for source in sources})
        history_ids = {pid for q in questions for pid in q.get('corroborating_preview_ids', [])} - set(ids)
        possible_ids = {pid for part in readings.get('partial_questions', [])
                        for pid in part.get('possible_printed_reading', {}).get('source_ids', [])} - set(ids)
        if history_ids or possible_ids:
            for source in c.execute('''SELECT preview_id AS source_id,created_at FROM document_ocr_preview
                    WHERE child_id=? AND session_id=? AND preview_id IN (SELECT value FROM json_each(?))
                    ORDER BY created_at,preview_id''', (child, row['session_id'], _json(sorted(history_ids | possible_ids)))):
                role = 'printed_corroboration' if source['source_id'] in history_ids else 'possible_printed_reading'
                sources.append({**dict(source), 'role': role})
        recaptures = c.execute("""SELECT p.preview_id AS source_id,p.created_at,'printed_recapture' AS role
            FROM parent_assisted_page_printed_recapture r JOIN document_ocr_preview p ON p.child_id=r.child_id
                AND p.session_id=r.source_session_id AND p.preview_id=r.preview_id AND p.frame_sha256=r.frame_sha256
            WHERE r.page_id=? AND r.child_id=? ORDER BY p.created_at,p.preview_id""", (page_id, child))
        sources.extend(dict(r) for r in recaptures)
        return {**readings, **{k: row[k] for k in ('page_id', 'child_id', 'session_id', 'subject', 'helper', 'artifact_id', 'created_at', 'updated_at', 'expected_count')},
                'observation': 'completed_with_parent_explanation', 'needs_independent_retest': True,
                'parent_confirms_same_page': bool(row['parent_confirms_same_page']),
                'expected_question_numbers': json.loads(row['expected_numbers']), 'preview_ids': ids, 'sources': sources,
                'recognized_count': len(questions), 'complete': bool(row['complete']), 'pending': json.loads(row['pending']), 'questions': questions}

    def review_handwriting(self, child, page_id, request, guard):
        with self.database.external_effect_guard(), self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            guard()
            _child(c, child)
            page = self._view(c, child, page_id)
            write_handwriting_review(c, child, page_id, request, page)
            result = self._view(c, child, page_id)
            guard()
            c.commit()
            return result

    def read(self, child, page_id=None):
        with self.database.connect() as c:
            c.execute('BEGIN')
            _child(c, child)
            if page_id:
                return self._view(c, child, page_id)
            rows = c.execute(
                'SELECT page_id FROM parent_assisted_page WHERE child_id=? ORDER BY updated_at DESC,page_id LIMIT 50', (child,))
            return {'items': [self._view(c, child, r[0], include_readings=False) for r in rows]}

    @staticmethod
    def _record_questions(c, child, session, page_id, subject, now, inventory, pending):
        # A later frame can disprove a previously accepted reading. Keep its
        # provenance and old work, but withhold the card from independent review.
        for disputed in pending:
            if disputed.get('reason') in ('conflicting_readings', 'historical_support_unavailable'):
                c.execute("""UPDATE mistake_learning_card SET status='deleted' WHERE child_id=? AND mistake_id IN
                    (SELECT mistake_id FROM parent_assisted_page_question WHERE page_id=? AND section=? AND number IS ?)""",
                          (child, page_id, disputed.get('section') or '', disputed.get('number')))
        for question in inventory['questions']:
            text = question['question_text']
            section = question.get('section') or ''
            number = question.get('number')
            slot = _digest([section, number] if number is not None else [section, ' '.join(text.split())])
            provenance = {k: question[k] for k in (
                'source_ids', 'region_source_id', 'region', 'worksheet_ref', 'corroborating_preview_ids', 'selected_text_spans', 'printed_recapture_partial_id') if question.get(k) is not None}
            current = c.execute("""SELECT m.prompt_summary,q.slot,q.mistake_id FROM parent_assisted_page_question q
                JOIN mistake_learning_card m ON m.mistake_id=q.mistake_id AND m.child_id=q.child_id WHERE q.page_id=? AND q.child_id=? AND
                (q.slot=? OR (q.section=? AND q.number=?))""", (page_id, child, slot, section, number)).fetchone()
            if not current and number is not None:
                current = c.execute("""SELECT m.prompt_summary,q.slot,q.mistake_id FROM parent_assisted_page_question q
                    JOIN mistake_learning_card m ON m.mistake_id=q.mistake_id AND m.child_id=q.child_id WHERE q.page_id=? AND q.child_id=?
                    AND q.section=? AND q.number IS NULL AND m.prompt_summary=?""", (page_id, child, section, text)).fetchone()
            if current:
                if ' '.join(current[0].split()) != ' '.join(text.split()):
                    pending.append({'number': number, 'section': section, 'reason': 'conflicting_question'})
                    c.execute('UPDATE parent_assisted_page SET pending=?,complete=0 WHERE page_id=?',
                              (_json(pending), page_id))
                    c.execute("UPDATE mistake_learning_card SET status='deleted' WHERE mistake_id=?",
                              (current['mistake_id'],))
                else:
                    c.execute('UPDATE parent_assisted_page_question SET number=COALESCE(?,number),provenance=? WHERE page_id=? AND slot=?',
                              (number, _json(provenance), page_id, current['slot']))
                    c.execute("UPDATE mistake_learning_card SET status='active' WHERE mistake_id=?",
                              (current['mistake_id'],))
                continue
            ref = 'parent-assisted-page:'+page_id+':'+slot
            mid = insert_intake_card(c, child_id=child, session_id=session, subject=subject, question=text, answer='',
                                     source_type='parent_assisted_page', source_ref=ref, fingerprint=_digest([ref]), now=now)
            c.execute('INSERT INTO parent_assisted_page_question VALUES(?,?,?,?,?,?,?)',
                      (page_id, slot, child, number, section, mid, _json(provenance)))

    def _apply_recaptures(self, c, child, page, original_sources, inventory, count, numbers, request):
        from .document_printed_history import apply_targeted_printed_recapture
        saved = {r['partial_id']: dict(r) for r in c.execute(
            'SELECT * FROM parent_assisted_page_printed_recapture WHERE page_id=? AND child_id=?',
            (page['page_id'], child))}
        if request:
            current = saved.get(request['partial_id'])
            if current and any(current[k] != request[k] for k in ('source_session_id','preview_id')):
                raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
            saved = {request['partial_id']: current or request}
        for piece, link in saved.items():
            required = bool(request and request['partial_id'] == piece)
            try:
                preview, result = _preview_source(c, child, link['source_session_id'], link['preview_id'])
            except AssistedPageError:
                if required:
                    raise
                continue
            captured_later = c.execute('SELECT julianday(?)>julianday(?)',
                                       (preview['created_at'], page['created_at'])).fetchone()[0]
            # Previously viewed images from the old capture cannot be relabelled
            # as a fresh close-up, even when copied into a later session.
            reused = c.execute("""SELECT 1 FROM document_ocr_preview WHERE frame_sha256=? AND child_id=?
                    AND julianday(created_at)<=julianday(?) LIMIT 1""",
                    (preview['frame_sha256'],child,page['created_at'])).fetchone()
            distinct = (not reused and all(s['frame_sha256'] != preview['frame_sha256'] for s in original_sources))
            accepted = False
            if (distinct and preview['phase'] == 'homework_capture' and captured_later
                    and link.get('frame_sha256', preview['frame_sha256']) == preview['frame_sha256']):
                source = {'source_id': link['preview_id'], 'frame_sha256': preview['frame_sha256'],
                          'result': result}
                accepted = apply_targeted_printed_recapture(inventory, piece, source, original_sources, count, numbers)
            if required:
                if not accepted:
                    raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
                c.execute("""INSERT INTO parent_assisted_page_printed_recapture VALUES(?,?,?,?,?,?)
                          ON CONFLICT(page_id,partial_id) DO NOTHING""",
                          (page['page_id'],child,piece,link['source_session_id'],link['preview_id'],preview['frame_sha256']))

    @staticmethod
    def _inventory(c, child, session, ids, artifact, sources, count, numbers, confirmed):
        from .document_page_question_inventory import inventory_page_questions
        from .document_printed_history import recover_missing_printed_questions
        inventory = inventory_page_questions(sources, expected_count=count, expected_question_numbers=numbers,
                                             parent_confirmed_physical_page=confirmed is True)
        history_seeds = ids
        aliases = {}
        if not ids and artifact and inventory['partial_questions']:
            # A published OCR artifact can refer to a frame also captured as a preview.
            # The history reader rejects ambiguous scopes if those pixels were seen in several.
            seeds = c.execute(_FORMAL_PAGES + """SELECT p.preview_id,p.lease_id,p.page_token,p.session_id,
                p.child_id,p.monitor_generation,f.lease_digest,f.paper_scope FROM formal f
                JOIN document_ocr_preview p ON p.child_id=f.child_id AND p.session_id=f.session_id
                  AND p.frame_sha256=f.image_hash AND p.monitor_generation=f.generation
                  AND p.phase=f.phase AND f.monitor_frame=f.image_hash AND p.history_reason IS NULL
                WHERE f.artifact_id=:artifact AND f.session_id=:session""",
                {'child': child, 'session': session, 'artifact': artifact, 'show_warnings': False})
            history_seeds = [r['preview_id'] for r in seeds
                             if _same_paper_window(r['lease_digest'], r['paper_scope'], r)]
            aliases[artifact] = history_seeds
        elif artifact:
            artifact_sha = next(s['frame_sha256'] for s in sources if s['source_kind'] == 'artifact')
            aliases[artifact] = [s['source_id'] for s in sources if s['source_kind'] == 'preview' and s['frame_sha256'] == artifact_sha]
        recover_missing_printed_questions(c, child, session, history_seeds, inventory, count, numbers, source_aliases=aliases,
                                         selected_sources=sources, parent_confirmed=confirmed is True)
        # _history_sources validates the complete run in this same transaction,
        # including its unselected anchors and intervening revoked previews.
        return inventory

    def recapture(self, child, page_id, req, guard):
        """Amend exactly one registered printed question. The new scan stays in its own homework session."""
        signature = _digest(['printed_recapture',page_id,req])
        action = req['client_action_id']
        with self.database.external_effect_guard(), self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            guard()
            _child(c, child)
            page = c.execute('SELECT * FROM parent_assisted_page WHERE child_id=? AND page_id=?',
                             (child,page_id)).fetchone()
            if not page:
                raise AssistedPageError('ASSISTED_PAGE_NOT_FOUND')
            if req['parent_confirms_original_page'] is not True:
                raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_CONFIRMATION_REQUIRED')
            replay = c.execute('SELECT * FROM parent_assisted_page_action WHERE action_id=?', (action,)).fetchone()
            if replay:
                if replay['child_id'] != child or replay['request_hash'] != signature:
                    raise AssistedPageError('ASSISTED_PAGE_ACTION_CONFLICT')
                return self._view(c, child, page_id)
            old = self._view(c, child, page_id, include_readings=False)
            admitted = c.execute("""SELECT preview_id,source_session_id,frame_sha256 FROM parent_assisted_page_printed_recapture
                WHERE child_id=? AND page_id=? AND partial_id=?""",(child,page_id,req['partial_id'])).fetchone()
            if admitted and all(admitted[k] == req[k] for k in ('preview_id', 'source_session_id')) and any(
                    q.get('printed_recapture_partial_id') == req['partial_id'] for q in old['questions']):
                preview, _ = _preview_source(c, child, admitted['source_session_id'], admitted['preview_id'])
                if preview['frame_sha256'] != admitted['frame_sha256']:
                    raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
                c.execute('INSERT INTO parent_assisted_page_action VALUES(?,?,?,?)',(action,child,page_id,signature))
                guard()
                result = self._view(c, child, page_id)
                c.commit()
                return result
            reading = c.execute('SELECT partial_questions FROM parent_assisted_page_reading WHERE child_id=? AND page_id=?',
                                (child,page_id)).fetchone()
            parts = json.loads(reading[0]) if reading else []
            def claim(inventory):
                from .document_printed_history import full_recapture_target
                part = next((p for p in inventory['partial_questions'] if p['partial_id'] == req['partial_id']), None)
                if part is None:
                    return None
                reading = part.get('possible_printed_reading')
                if reading:
                    return ('history', reading['number'], reading['question_text'], reading['source_ids'])
                target = full_recapture_target(inventory, old['expected_count'], old['expected_question_numbers'])
                if target and target[0] is part:
                    return ('whole', target[1]['expected_number'], part['observed_text'], part['region_source_id'],
                            part['region'], part.get('section'), part['source_ids'])
                return None
            previous = claim({**old, 'partial_questions':parts})
            if not previous:
                raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
            ids, artifact = old['preview_ids'], old['artifact_id']
            numbers, count, confirmed = old['expected_question_numbers'], old['expected_count'], old['parent_confirms_same_page']
            _, _, sources = self._sources(c, child, old['session_id'], ids, artifact, confirmed)
            # Revalidate the historical transcription before projecting anything into the notebook.
            # Changes in the recognizer may affect other slots; this one-question action must never edit them.
            fresh = self._inventory(c,child,old['session_id'],ids,artifact,sources,count,numbers,confirmed)
            if previous != claim(fresh):
                raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
            verified = next(p for p in fresh['partial_questions'] if p['partial_id'] == req['partial_id'])
            parts = [verified if p['partial_id'] == req['partial_id'] else p for p in parts]
            inventory = {**old, 'partial_questions': parts}
            self._apply_recaptures(c, child, page, sources, inventory, count, numbers, req)
            added = inventory['questions'][-1]
            now = _now()
            conflicts = []
            self._record_questions(c,child,old['session_id'],page_id,old['subject'],now,{'questions':[added]},conflicts)
            if conflicts:
                raise AssistedPageError('ASSISTED_PAGE_RECAPTURE_UNCONFIRMED')
            c.execute('UPDATE parent_assisted_page SET pending=?,complete=?,updated_at=? WHERE page_id=? AND child_id=?',
                      (_json(inventory['pending']),int(inventory['complete']),now,page_id,child))
            c.execute('UPDATE parent_assisted_page_reading SET partial_questions=? WHERE page_id=? AND child_id=?',
                      (_json(inventory['partial_questions']),page_id,child))
            c.execute('INSERT INTO parent_assisted_page_action VALUES(?,?,?,?)',(action,child,page_id,signature))
            guard()
            result = self._view(c, child, page_id)
            c.commit()
            return result

    def save(self, child, req, guard):
        session = req['session_id']
        ids = sorted(set(req['preview_ids']))
        numbers = sorted(set(req['expected_question_numbers']))
        count = req['expected_count']
        action = req['client_action_id']
        signature = _digest({**req, 'preview_ids': ids, 'expected_question_numbers': numbers})
        if count is not None and len(numbers) > count:
            raise AssistedPageError('ASSISTED_PAGE_RANGE_INVALID')
        with self.database.external_effect_guard(), self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            guard()
            _child(c, child)
            replay = c.execute('SELECT * FROM parent_assisted_page_action WHERE action_id=?', (action,)).fetchone()
            if replay:
                if replay['request_hash'] != signature or replay['child_id'] != child:
                    raise AssistedPageError('ASSISTED_PAGE_ACTION_CONFLICT')
                return self._view(c, child, replay['page_id'])
            artifact = req.get('artifact_id') or (self._matching_formal(c, child, session, ids) if ids else None)
            confirmed = req['parent_confirms_same_page']
            key, roots, sources = self._sources(c, child, session, ids, artifact, confirmed)
            matches = c.execute("""SELECT * FROM parent_assisted_page p WHERE child_id=? AND session_id=? AND (
                source_key=? OR EXISTS (SELECT 1 FROM json_each(p.source_roots) WHERE value IN (SELECT value FROM json_each(?)))
                OR artifact_id=? OR EXISTS
                (SELECT 1 FROM json_each(p.preview_ids) WHERE value IN (SELECT value FROM json_each(?)))) LIMIT 2""",
                                (child, session, key, _json(sorted(roots)), artifact, _json(ids))).fetchall()
            if len(matches) > 1:
                raise AssistedPageError('ASSISTED_PAGE_EXISTING_PAGES_CONFLICT')
            existing = matches[0] if matches else None
            now = _now()
            subject = req['subject'].strip()
            helper = req['helper']
            if existing:
                if existing['subject'] and subject and subject != existing['subject'] or helper != existing['helper']:
                    raise AssistedPageError('ASSISTED_PAGE_CONTEXT_CONFLICT')
                page_id = existing['page_id']
                subject = subject or existing['subject']
                count = count if count is not None else existing['expected_count']
                numbers = sorted(set(numbers+json.loads(existing['expected_numbers'])))
                if count is not None and len(numbers) > count:
                    raise AssistedPageError('ASSISTED_PAGE_RANGE_INVALID')
                old_ids = json.loads(existing['preview_ids'])
                old_confirmed = bool(existing['parent_confirms_same_page'])
                if old_confirmed and not confirmed:
                    if roots-set(json.loads(existing['source_roots'])):
                        raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
                confirmed = confirmed or old_confirmed
                ids = sorted(set(ids+old_ids))
                if len(ids) > 32 or req.get('artifact_id') and existing['artifact_id'] and existing['artifact_id'] != artifact:
                    raise AssistedPageError('ASSISTED_PAGE_SOURCE_MISMATCH')
                artifact = existing['artifact_id'] or artifact
                key, roots, sources = self._sources(c, child, session, ids, artifact, confirmed)
            else:
                page_id = str(uuid4())
            inventory = self._inventory(c, child, session, ids, artifact, sources, count, numbers, confirmed)
            if existing:
                self._apply_recaptures(c, child, existing, sources, inventory, count, numbers, None)
            pending = [{k: p[k] for k in ('number', 'section', 'reason') if k in p} for p in inventory['pending']]
            if existing:
                # Re-evaluation can withdraw earlier inferred provenance without deleting the
                # original audit or review attempts. Only currently supported cards stay due.
                supported = {(q.get('section') or '', q.get('number')) for q in inventory['questions']}
                disputed = {(p.get('section') or '', p.get('number')) for p in pending if p['reason'] == 'conflicting_readings'}
                earlier = c.execute('''SELECT section,number,provenance FROM parent_assisted_page_question
                    WHERE page_id=? AND child_id=?''', (page_id, child))
                for row in earlier:
                    slot = (row['section'], row['number'])
                    if slot not in supported and slot not in disputed and json.loads(row['provenance']).get('corroborating_preview_ids'):
                        pending.append({'section': row['section'], 'number': row['number'], 'reason': 'historical_support_unavailable'})
            if not count and not numbers and not pending:
                pending.append({'reason': 'question_total_unconfirmed'})
            complete = bool(inventory['complete'] and (count or numbers) and not pending)
            c.execute("""INSERT INTO parent_assisted_page VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(page_id) DO UPDATE SET source_key=excluded.source_key,subject=excluded.subject,
                    preview_ids=excluded.preview_ids,artifact_id=excluded.artifact_id,expected_count=excluded.expected_count,
                    expected_numbers=excluded.expected_numbers,pending=excluded.pending,complete=excluded.complete,updated_at=excluded.updated_at,
                    parent_confirms_same_page=excluded.parent_confirms_same_page,source_roots=excluded.source_roots""",
                      (page_id, child, session, key, subject, helper, _json(ids), artifact, count, _json(numbers), _json(pending), int(complete), now, now, int(confirmed), _json(sorted(roots))))
            self._record_questions(c, child, session, page_id, subject, now, inventory, pending)
            c.execute("""INSERT INTO parent_assisted_page_reading(page_id,child_id,partial_questions,written_response_candidates)
                VALUES(?,?,?,?) ON CONFLICT(page_id) DO UPDATE SET partial_questions=excluded.partial_questions,
                written_response_candidates=excluded.written_response_candidates""",
                (page_id, child, _json(inventory.get('partial_questions', [])), _json(inventory.get('written_response_candidates', []))))
            c.execute('INSERT INTO parent_assisted_page_action VALUES(?,?,?,?)',
                      (action, child, page_id, signature))
            guard()
            result = self._view(c, child, page_id)
            c.commit()
            return result
