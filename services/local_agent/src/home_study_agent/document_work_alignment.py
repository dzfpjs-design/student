"""Provisional pencil-work locations for review. Never a page identity or a grade."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import re
import sqlite3

from .document_page_question_inventory import (
    _bind_response_rows, _key, _printed_number, _separate_responses, _strip_head,
    inventory_page_questions,
)
from .document_preview_accumulator import verified_frame
from .document_text_continuity import _STOP_STATUSES, stored_observation

# A renderer token may survive a page turn. Only look at a short uninterrupted
# run, and require independent printed evidence again at both ends of each gap.
_MAX_FRAMES = 8
_MAX_SECONDS = 300
_MAX_GAP = 90


def _recent(c, session, child, pid, *, target_time=None):
    from .parent_assisted_pages import AssistedPageError, _preview_source
    rows = c.execute("""SELECT preview_id FROM document_ocr_preview
        WHERE session_id=? AND child_id=? AND rowid<=(
          SELECT rowid FROM document_ocr_preview WHERE preview_id=? AND child_id=? AND session_id=?)
        ORDER BY rowid DESC LIMIT ?""", (session, child, pid, child, session, _MAX_FRAMES))
    scope = None
    hashes = set()
    for (preview_id,) in rows:
        try:
            row, result = _preview_source(c, child, session, preview_id)
        except AssistedPageError:
            # An expired receipt ends the window. Keep a newer, independently
            # verified pair, but never look through the gap for older matches.
            break
        tick = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
        current = row['phase'], row['lease_id'], row['monitor_generation'], row['page_token']
        if (not tick.tzinfo or not current[1] or not current[3] or current[0] != 'homework_capture'
                or row['history_reason'] or not row['result_json'] or not row['page_draft_json']):
            break
        if scope is None:
            scope, first, previous = current, target_time or tick, target_time or tick
        if (scope != current or not 0 <= (previous-tick).total_seconds() <= _MAX_GAP
                or (first-tick).total_seconds() > _MAX_SECONDS):
            break
        previous = tick
        draft = json.loads(row['page_draft_json'])
        digest = row['frame_sha256']
        if (draft.get('page_token') != current[3] or draft.get('reason') == 'conflicting_page'
                or (draft.get('registration') or {}).get('status') in _STOP_STATUSES
                or digest in hashes):
            break
        if not result['lines'] or (not hashes and target_time is None and not result.get('written_response_candidates')):
            break
        frame = stored_observation(row['geometry_json'], digest)
        if not frame or verified_frame(result, digest) != frame:
            break
        hashes.add(digest)
        yield dict(source_id=row['preview_id'], source_kind='preview', frame_sha256=digest, result=result)


def _anchors(source, stems):
    """Allow clipped lines, but never approximate a digit, a unit or a question number."""
    found = defaultdict(list)
    for line in source['result']['lines']:
        raw = line['text']
        text = _key(_strip_head(raw))
        if (line['confidence'] < .90 or len(text) < 10 or sum(c.isalpha() for c in text) < 5
                or len(set(text)) < 7):
            continue
        owners = [n for n, stem in stems.items() if text in stem]
        number = _printed_number(raw)
        if number in stems and number not in owners:
            return {}
        if len(owners) != 1:
            continue
        n, = owners
        if number not in (None, n) or stems[n].count(text) != 1:
            return {}
        offset = stems[n].index(text)
        y = sum(point[1] for point in line['box']) / 4
        found[n].append((offset, offset+len(text), y, text))
    anchors = {}
    for n, spans in found.items():
        spans.sort()
        if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
            return {}
        anchors[n] = (min(p[2] for p in spans), max(p[2] for p in spans),
                      sum(len(p[3]) for p in spans), any(re.search(r'\d', p[3]) for p in spans))
    return anchors


def _supported_slots(sources, questions):
    """Only directly observed, ordered pairs may delimit a suggested writing area."""
    if not 2 <= len(questions) <= 40 or len({q['section'] for q in questions}) != 1:
        return set()
    stems = {q['number']: _key(_strip_head(q['question_text'])) for q in questions}
    if (len(stems) != len(questions) or len(set(stems.values())) != len(stems)
            or any(type(n) is not int or not 1 <= n <= 999 for n in stems)):
        return set()
    seen = Counter()
    references = []
    for src in sources:
        rows = _anchors(src, stems)
        pairs = {n for n in rows if n+1 in rows and rows[n][1] < rows[n+1][0]
                 and rows[n][2] >= max(24, len(stems[n])*.55) and rows[n][3]
                 and rows[n+1][2] >= 10}
        if not pairs:
            return set()
        if src is sources[-1]:
            if not all(pairs.intersection(prior) for prior in references):
                return set()
            return {(questions[0]['section'], n) for n in pairs if seen[n] >= 1}
        references.append(pairs)
        seen.update(pairs)
    return set()


def _suggest(sources):
    if len(sources) < 2:
        return None
    inv = inventory_page_questions(sources)
    if any(p['reason'] in ('conflicting_question','conflicting_readings') for p in inv['pending']):
        return None
    questions = inv['questions']
    slots = _supported_slots(sources, questions)
    if not slots:
        return None
    # Run the region checks on a separate projection. Do not set parent
    # confirmation, alter the saved OCR, or pass guessed bindings to grading.
    target = sources[-1]['source_id']
    parts = {s['source_id']: _separate_responses(s) for s in sources}
    prepared = {sid: pair[0] for sid, pair in parts.items()}
    # Earlier responses can veto a changed reading in the same location.
    work = [item for _, items in parts.values() for item in items]
    review = _bind_response_rows(work, questions, prepared, False, review_slots={target: slots})
    groups = {}
    for item in review:
        n = item.get('number')
        if ((item.get('section'), n) not in slots or item.get('binding') != 'question'
                or item.get('source_ids') != [target] or item.get('region_source_id') != target
                or item.get('review_required') is not True):
            continue
        group = groups.setdefault(n, dict(number=n, line_count=0, conflict_count=0))
        group['line_count'] += 1
        if item.get('reading_conflict') or item.get('notation_uncertain') or (item.get('operator_reread') or {}).get('review_required'):
            group['conflict_count'] += 1
    if groups:
        return dict(review_required=True, source_preview_ids=[s['source_id'] for s in sources],
                    groups=[groups[n] for n in sorted(groups)])


def suggest_work(c, session, child, pid):
    """Recompute from verified originals on every read, including after deletion."""
    try:
        sources = list(_recent(c, session, child, pid))
        sources.reverse()
        return _suggest(sources)
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError, sqlite3.OperationalError):
        # Older stores may have no per-line geometry or stable OCR job link.
        return None


def _window_scope(session, child, generation, lease, token):
    from hashlib import sha256
    fields = [session, child, generation, lease, token]
    return sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()


def open_window(c, session, child, capture, context, now):
    """Freeze the last eligible preview before recognition, never after a cloud delay."""
    if (context.expected_generation != capture.generation or context.expected_lease_id != capture.lease_id):
        raise ValueError('DOCUMENT_HOMEWORK_CAPTURE_SOURCE_CHANGED')
    window = dict(scope=_window_scope(session, child, capture.generation, capture.lease_id, context.page_token))
    row = c.execute("""SELECT preview_id,frame_sha256,created_at,history_reason,phase,monitor_generation,
                              lease_id,page_token FROM document_ocr_preview WHERE session_id=? AND child_id=?
                       ORDER BY rowid DESC LIMIT 1""", (session, child)).fetchone()
    if (row and not row['history_reason'] and row['phase']=='homework_capture'
            and row['monitor_generation']==capture.generation and row['lease_id']==capture.lease_id
            and row['page_token']==context.page_token):
        window.update(preview_id=row['preview_id'], frame=row['frame_sha256'], opened=now)
    return window


def formal_suggestion(c, child, session, artifact):
    """Read two distinct jobs, without equating differently encoded camera images.

    The formal job must own a committed revision and the same current capture
    scope. The receipt stores no image, OCR text, question or inferred answer.
    """
    from hashlib import sha256
    from .parent_assisted_pages import _formal_source, _preview_source
    from .observed_question_regions import _local_source
    try:
        row = c.execute("""SELECT r.revision_id, json_extract(a.details_json,'$.monitor_paper_window')
            FROM capture_artifact a JOIN document_page_revision r ON r.artifact_id=a.artifact_id
                AND a.session_id=r.session_id AND a.child_id=r.child_id
            WHERE a.child_id=? AND a.session_id=? AND a.artifact_id=?
            AND a.status IN ('completed','quality_warning')
            AND json_valid(a.details_json)""", (child, session, artifact)).fetchone()
        if not row or not row[1]:
            return None
        window = json.loads(row[1])
        if not window.get('preview_id'):
            return None
        formal, result = _formal_source(c, child, session, artifact, read_only_warning=True)
        if not result.get('written_response_candidates') or formal['phase'] != 'homework_capture':
            return None
        ref, _ = _preview_source(c, child, session, window['preview_id'])
        if (ref['frame_sha256'] != window['frame'] or ref['monitor_generation'] != formal['generation']
                or sha256(ref['lease_id'].encode()).hexdigest() != formal['lease_digest']
                or _window_scope(session,child,formal['generation'],ref['lease_id'],ref['page_token']) != window['scope']):
            return None
        opened = datetime.fromisoformat(window['opened'].replace('Z', '+00:00'))
        if not opened.tzinfo or not 0 <= (opened-datetime.fromisoformat(
                ref['created_at'].replace('Z', '+00:00'))).total_seconds() <= _MAX_GAP:
            return None
        target = _local_source(c, row[0], artifact, child)
        if not target or target['result'] != result or not verified_frame(result, target['frame_sha256']):
            return None
        earlier = list(_recent(c,session,child,window['preview_id'],target_time=opened))[:_MAX_FRAMES-1]
        if not earlier or any(s['frame_sha256']==target['frame_sha256'] for s in earlier):
            return None
        suggestion = _suggest(earlier[::-1]+[target])
        if suggestion:
            suggestion['source_preview_ids'].pop()  # the final source is the separate artifact
        return suggestion
    except (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError, sqlite3.OperationalError):
        return None
