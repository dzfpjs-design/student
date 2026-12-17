"""Recover a cropped printed question from corroborating reads in the same capture."""
from collections import defaultdict
import json
import re

from .document_page_question_inventory import (
    _key, _line_box, _printed_number, _strip_head, _union, _wrapped_rows, inventory_page_questions,
)


def _body(text):
    return _key(_strip_head(text))


def _slot(question):
    return (question.get('section') or '', question['number'])


def _recover(questions, partials, observations, provisional, source_aliases):
    printed = {_slot(q): _body(q['question_text']) for q in questions if q['number'] is not None}
    # Repeated instructions and tiny fragments are weak evidence of identity.
    fragments = [(part, _body(part['observed_text'])) for part in partials
                 if part.get('source_ids') and not set(part.get('missing', ())) & {'conflicting_readings','orphan_subquestion'}]
    fragments = [(part, text) for part, text in fragments if len(text) >= 24 and len(set(text)) >= 12
                 and not any(text in body for body in printed.values())]
    all_votes = defaultdict(lambda: defaultdict(dict))
    verified_votes = defaultdict(lambda: defaultdict(dict))
    for source in observations:
        if not fragments:
            break
        if not re.fullmatch(r'[0-9a-f]{64}', source.get('frame_sha256') or ''):
            continue
        inventory = inventory_page_questions([source])
        siblings = {_slot(q) for q in inventory['questions'] if q['number'] is not None
                    and len(_body(q['question_text'])) >= 16 and _body(q['question_text']) == printed.get(_slot(q))}
        if len(siblings) < 2:
            continue
        for q in inventory['questions']:
            if q['number'] is None or _slot(q) in printed or not q.get('region'):
                continue
            body = _body(q['question_text'])
            for part, text in fragments:
                if (part.get('number') not in (None, q['number']) or (part.get('section') or '') != _slot(q)[0]
                        or len(text) < .65 * len(body) or body.count(text) != 1):
                    continue
                key = (_slot(q), body)
                reading = (q, source['source_id'])
                all_votes[part['partial_id']][key][source['frame_sha256']] = reading
                fragment_sources = set(part['source_ids'])
                for source_id in part['source_ids']:
                    fragment_sources.update(source_aliases.get(source_id, ()))
                if source.get('page_association') == 'verified' and fragment_sources.intersection(source['selected_source_ids']):
                    verified_votes[part['partial_id']][key][source['frame_sha256']] = reading
    confirmed, disputed = _agreed_readings(fragments, verified_votes)
    confirmed_slots = {_slot(q) for q, _ in confirmed}
    for question, part_ids in _agreed_readings(fragments, all_votes)[0]:
        if _slot(question) not in confirmed_slots | disputed:
            provisional.append((question, part_ids))
    return confirmed, disputed


def _agreed_readings(fragments, votes):
    suggestions = {}
    disputed_slots = {slot for readings in votes.values() if len(readings) > 1 for slot, _ in readings}
    for part, _ in fragments:
        readings = votes.get(part['partial_id'], {})
        if len(readings) != 1:
            continue
        (key, supported), = readings.items()
        if len(supported) < 2:
            continue
        item, history, resolved = suggestions.setdefault(key, (dict(next(iter(supported.values()))[0]), set(), set()))
        resolved.add(part['partial_id'])
        history.update(source_id for _, source_id in supported.values())
        item['source_ids'] = sorted(set(item['source_ids']) | set(part['source_ids']) | history)
        item['corroborating_preview_ids'] = sorted(history)
    conflicts = {slot for slot, _ in suggestions if sum(1 for other_slot, _ in suggestions if other_slot == slot) > 1}
    disputed_slots.update(conflicts)
    recovered = [(item, matched) for (slot, _), (item, _, matched) in suggestions.items()
                 if slot not in disputed_slots]
    return recovered, disputed_slots


def _history_sources(connection, child, session, selected_ids):
    from .document_visual_registration import METHOD
    from .local_ocr.cache_lifecycle import request_digest
    from .parent_assisted_pages import _PREVIEW_RECEIPT_JOIN, _preview_result

    # A renderer page token can span real page turns. Read the original capture
    # boundaries, including unusable receipts. Dropping those in a WHERE clause
    # would silently reconnect captures on opposite sides of a missing page.
    receipt = """SELECT p.preview_id,p.frame_sha256,p.client_action_id,p.monitor_generation,p.lease_id,
        p.phase,p.page_token,p.child_id,p.session_id,p.frame_signature,p.inspection_turn_id,p.text,
        j.result_json,j.owner_key,j.owner_epoch """
    where = "WHERE p.child_id=? AND p.session_id=? "
    order = "ORDER BY p.created_at,p.rowid"
    timeline = connection.execute(receipt + ",p.page_draft_json " + _PREVIEW_RECEIPT_JOIN + where + order,
                                  (child, session))
    # Keep only registration metadata in memory, never the session's OCR payloads.
    rows = []
    for raw in timeline:
        try:
            _preview_result(raw)
            draft = json.loads(raw['page_draft_json']) if raw['page_draft_json'] is not None else {}
            proof = draft.get('registration') if isinstance(draft, dict) else None
            if proof is None:
                proof = {}
            if not isinstance(draft, dict) or not isinstance(proof, dict):
                raise ValueError
            row = dict(preview_id=raw['preview_id'], frame_sha256=raw['frame_sha256'],
                       digest=request_digest('document-preview:' + raw['client_action_id']),
                       scope=tuple(raw[k] for k in ('monitor_generation', 'lease_id', 'phase', 'page_token')),
                       reason=draft.get('reason'), alignment=draft.get('alignment_method'),
                       merged=draft.get('merged'), anchor=draft.get('anchor_preview_id'),
                       status=proof.get('status'), method=proof.get('method'),
                       anchor_sha=proof.get('anchor_frame_sha256'), source_sha=proof.get('source_frame_sha256'))
            if any(row[k] is not None and not isinstance(row[k], str)
                   for k in ('anchor', 'status', 'anchor_sha', 'source_sha')):
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            row = None
        rows.append(row)
    revoked = {r[0] for r in connection.execute("""
        SELECT request_digest FROM ocr_request_tombstone WHERE request_digest IN (SELECT value FROM json_each(?))
        """, (json.dumps([r['digest'] for r in rows if r]),))}
    records, previous_scope, segment, boundary = {}, None, 0, 0
    for row in rows:
        if not row or row['digest'] in revoked:
            previous_scope = None
            boundary += 1
            continue
        scope = row['scope']
        if (scope != previous_scope or row['reason'] == 'conflicting_page'
                or row['status'] in {'conflicting_page', 'ambiguous_anchor', 'pose_outside_limits', 'holdout_unstable'}):
            segment += 1
        row.update(segment=segment, boundary=boundary)
        previous_scope = scope
        records[row['preview_id']] = row
    selected = [records[pid] for pid in selected_ids if pid in records]
    if not selected or len(selected) != len(selected_ids) or len({(r['scope'], r['boundary']) for r in selected}) != 1:
        return
    scope = selected[0]['scope']
    if not scope[1] or not scope[3]:
        return
    records = {pid: r for pid, r in records.items()
               if r['scope'] == scope and r['boundary'] == selected[0]['boundary']}
    roots = {}
    forbidden = set()
    for pid, r in records.items():
        anchor = records.get(r['anchor'])
        if r['anchor'] == pid and r['alignment'] == METHOD and r['reason'] in ('anchor_started', 'conflicting_page'):
            roots[pid] = pid
        elif (anchor and anchor['anchor'] == anchor['preview_id'] and anchor['alignment'] == METHOD
              and anchor['reason'] in ('anchor_started', 'conflicting_page') and anchor['segment'] == r['segment']
              and ((r['reason'] == 'merged' and r['merged'] == 1 and r['alignment'] == METHOD)
                   or r['reason'] == 'duplicate_frame')
              and r['status'] == 'verified' and r['method'] == METHOD
              and r['source_sha'] == r['frame_sha256'] and r['anchor_sha'] == anchor['frame_sha256']):
            roots[pid] = anchor['preview_id']
        if (r['status'] == 'conflicting_page' and r['method'] == METHOD and r['source_sha'] == r['frame_sha256']
                and r['anchor_sha']):
            forbidden.add(frozenset((r['source_sha'], r['anchor_sha'])))

    def hashes(row):
        return {row['frame_sha256'], records[roots.get(row['preview_id'], row['preview_id'])]['frame_sha256']}

    selected_hashes = {r['frame_sha256'] for r in selected}
    selected_families = set().union(*(hashes(r) for r in selected))
    eligible = {}
    for pid, r in records.items():
        if r['frame_sha256'] in selected_hashes or any(frozenset((a, b)) in forbidden
                for a in selected_families for b in hashes(r)):
            continue
        neighbours = [other for other in selected if other['segment'] == r['segment']]
        confirmed = [other['preview_id'] for other in neighbours if pid in roots
                     and roots[pid] == roots.get(other['preview_id'])]
        eligible[pid] = confirmed
    if not eligible:
        return
    jobs = connection.execute(receipt + _PREVIEW_RECEIPT_JOIN + where +
                              "AND p.preview_id IN (SELECT value FROM json_each(?)) " + order,
                              (child, session, json.dumps(list(eligible))))
    for row in jobs:
        confirmed = eligible[row['preview_id']]
        yield {'source_kind': 'preview', 'source_id': row['preview_id'], 'frame_sha256': row['frame_sha256'],
               'result': _preview_result(row), 'page_association': 'verified' if confirmed else 'unconfirmed',
               'selected_source_ids': confirmed}


def _located_suffix(part, question):
    tail, body = _body(part['observed_text']), _body(question['question_text'])
    return (part.get('region') and set(part['missing']) <= {'question_start_unconfirmed', 'frame_edge'}
            and 'question_start_unconfirmed' in part['missing']
            and part.get('number') in (None, question['number']) and _slot(part)[0] == _slot(question)[0]
            and len(tail) >= max(24, .65 * len(body)) and len(set(tail)) >= 12
            and body.endswith(tail) and body.count(tail) == 1)


def _finish_inventory(inventory, resolved, slots, expected_count, expected):
    inventory['partial_questions'] = [p for p in inventory['partial_questions'] if p['partial_id'] not in resolved]
    questions = inventory['questions']
    numbers = {q['number'] for q in questions}
    inventory['recognized_count'] = len(questions)
    unresolved_slots = {_slot(p) for p in inventory['partial_questions']}
    inventory['pending'] = [p for p in inventory['pending'] if not (
        p['reason'] == 'expected_count_mismatch' and expected_count == len(questions)
        or p['reason'] == 'expected_question_unresolved' and p.get('number') in numbers
        or p['reason'] == 'expected_numbers_mismatch' and expected == numbers and len(numbers) == len(questions)
        or p['reason'] == 'unresolved_fragment' and not inventory['partial_questions']
        or p['reason'] == 'incomplete_question' and _slot(p) in slots - unresolved_slots)]
    inventory['complete'] = bool((expected_count or expected) and not inventory['partial_questions'] and not inventory['pending'])


def _located_header_box(part, source):
    """An opening may wrap. Verify every printed row in place, including the overlap."""
    words = [_key(text) for text in part['observed_text'].splitlines() if _key(text)]
    if not 1 <= len(words) <= 2 or any(_printed_number(text) is not None for text in words[1:]):
        return None
    lines = source['result'].get('lines', [])
    headings = [line for line in lines if _printed_number(line['text']) == part['number']]
    if len(headings) != 1:
        return None
    boxes = []
    for word in words:
        matches = [row for row in lines if _key(row['text']) == word]
        if len(matches) != 1:
            return None
        row = matches[0]
        confidence = row.get('confidence')
        box = _line_box(row)
        if (not box or type(confidence) not in (float, int) or not .90 <= confidence <= 1
                or row.get('local_reread_conflict')):
            return None
        boxes.append(box)
    if not _wrapped_rows(boxes):
        return None
    x, y, w, h = _union(boxes)
    if len(boxes) == 2:
        if boxes[1][1] < y + .75 * boxes[0][3] or abs(boxes[1][0] - boxes[0][0]) > .20 * w:
            return None
        # Reject an intervening row or another column inside the proposed crop.
        for row in lines:
            if _key(row['text']) in words:
                continue
            rect = _line_box(row)
            if rect and x < rect[0]+rect[2]/2 < x+w and y < rect[1]+rect[3]/2 < y+h:
                return None
    rect = part['region']
    if (rect['x'] <= x and rect['y'] <= y and x+w <= rect['x']+rect['width']
            and y+h <= rect['y']+rect['height'] and w*h >= .75*rect['width']*rect['height']):
        return dict(zip(('x','y','width','height'), (x,y,w,h)))
    return None


def _selected_header(question, tail, partials, selected):
    """Every missing character and a distinctive overlap must actually appear on this page."""
    body = _body(question['question_text'])
    suffix = _body(tail['observed_text'])
    missing = len(body) - len(suffix)
    prefixes = []
    for part in partials:
        if _slot(part) != _slot(question) or not part.get('region'):
            continue
        if _printed_number(part['observed_text']) != question['number']:
            continue
        prefix = _body(part['observed_text'])
        if len(prefix) < 12:
            continue
        # A competing premise for the same numbered slot disqualifies this recovery.
        if not body.startswith(prefix):
            return None
        if (not set(part['missing']) <= {'question_end_not_seen','incomplete_question','frame_edge'}
                or len(prefix) >= len(body) or len(prefix) - missing < 12 or len(set(prefix[missing:])) < 8):
            continue
        src = selected.get(part.get('region_source_id'))
        if not src or src['frame_sha256'] == selected[tail['region_source_id']]['frame_sha256']:
            continue
        box = _located_header_box(part, src)
        if box:
            prefixes.append({**part, 'region': box})
    return prefixes or None


def _capture_span(part, role):
    return {'source_id': part['region_source_id'], 'region': part['region'], 'role': role,
            'observed_text': part['observed_text']}


def recover_missing_printed_questions(connection, child, session, selected_ids, inventory, expected_count, expected_numbers, *, source_aliases=None, selected_sources=(), parent_confirmed=False):
    """Only add supported printed text; a similar prior sheet cannot supply the child's answer."""
    expected = set(expected_numbers or ())
    selected = {s['source_id']: s for s in selected_sources} if parent_confirmed else {}
    # A complete new reading may now explain an older cutoff. Retain the
    # full reading's actual rectangle and close only the uniquely matching tail.
    resolved = set()
    for part in inventory['partial_questions'] if selected else ():
        matches = [q for q in inventory['questions'] if q['number'] is not None and _located_suffix(part, q)]
        if len(matches) != 1:
            continue
        question = matches[0]
        if (question.get('region_source_id') not in selected or part.get('region_source_id') not in selected
                or selected[question['region_source_id']]['frame_sha256'] == selected[part['region_source_id']]['frame_sha256']):
            continue
        resolved.add(part['partial_id'])
        question['source_ids'] = sorted(set(question['source_ids']) | set(part['source_ids']))
    if resolved:
        _finish_inventory(inventory, resolved, set(), expected_count, expected)
    missing = [p for p in inventory['partial_questions'] if len(_body(p['observed_text'])) >= 24]
    if not selected_ids or not missing or (expected_count and len(inventory['questions']) >= expected_count):
        return
    sources = _history_sources(connection, child, session, selected_ids)
    disputed = {(p.get('section') or '', p.get('number')) for p in inventory['pending']
                if p['reason'] in {'conflicting_readings', 'conflicting_question'}}
    provisional = []
    recovered, conflicting = _recover(inventory['questions'], missing, sources, provisional, source_aliases or {})
    parts = {item['partial_id']: item for item in missing}
    for question, part_ids in provisional:
        if _slot(question) in disputed or (expected and question['number'] not in expected):
            continue
        witnessed = []
        for part_id in sorted(part_ids):
            tail = parts[part_id]
            reading = {'number': question['number'], 'question_text': question['question_text'],
                       'source_ids': question['corroborating_preview_ids'], 'page_association': 'unconfirmed'}
            if _located_suffix(tail, question):
                reading['recapture_overlap'] = _body(tail['observed_text'])[:16]
                reading['missing_prefix_length'] = len(_body(question['question_text'])) - len(_body(tail['observed_text']))
                if tail.get('region_source_id') in selected:
                    heads = _selected_header(question, tail, inventory['partial_questions'], selected)
                    if heads:
                        witnessed.append((tail, heads))
            tail['possible_printed_reading'] = reading
        if witnessed:
            tail, heads = witnessed[0]
            head = heads[0]
            # The other sheets supply an independently corroborated transcription.
            # The numbered opening and all remaining characters also have directly
            # observed support in the two selected captures. Neither has a full box.
            question = {**question, 'region': None, 'region_source_id': None,
                        'source_ids': sorted(set(question['source_ids']) | set(head['source_ids'])),
                        'selected_text_spans': [_capture_span(head,'numbered_opening'), _capture_span(tail,'ending')]}
            resolved = {p['partial_id'] for t, hs in witnessed for p in (t, *hs)}
            recovered.append((question, resolved))
    for section, number in sorted(conflicting - disputed):
        inventory['pending'].append({'section': section, 'number': number, 'reason': 'conflicting_readings'})
    if conflicting:
        inventory['complete'] = False
    additions = [(q, ids) for q, ids in recovered if _slot(q) not in disputed and (not expected or q['number'] in expected)]
    if not additions or (expected_count and len(inventory['questions']) + len(additions) > expected_count):
        return
    inventory['questions'].extend(question for question, _ in additions)
    _finish_inventory(inventory, set().union(*(ids for _, ids in additions)),
                      {_slot(q) for q, _ in additions}, expected_count, expected)

def full_recapture_target(inventory, count, expected_numbers):
    """Invite a new complete scan. A gap in the parent's list is never itself a reading."""
    expected = set(expected_numbers)
    present = {q['number'] for q in inventory['questions']}
    if (not expected or len(expected - present) != 1 or not present <= expected
            or len(present) != len(inventory['questions']) or count and count != len(expected)
            or any(p['reason'] in {'conflicting_readings','conflicting_question','historical_support_unavailable'}
                   for p in inventory['pending'])):
        return None
    number, = expected - present
    candidates = []
    for part in inventory['partial_questions']:
        if (part.get('possible_printed_reading') or part.get('number') not in (None, number)
                or not part.get('region_source_id') or not part.get('region')
                or 'question_start_unconfirmed' not in part['missing']
                or set(part['missing']) - {'question_start_unconfirmed', 'frame_edge'}):
            continue
        body = _body(part['observed_text'])
        if (len(body) >= 24 and len(set(body)) >= 12
                and not any(body in _body(q['question_text']) for q in inventory['questions'])):
            candidates.append(part)
    if len(candidates) != 1:
        return None
    tail, = candidates
    if (any((q.get('section') or '') != (tail.get('section') or '') for q in inventory['questions'])
            or any(p is not tail and (p.get('number') == number
                   or (p.get('possible_printed_reading') or {}).get('number') == number)
                   for p in inventory['partial_questions'])):
        return None
    body = _body(tail['observed_text'])
    stop = re.search('[，,。；;！？?!]', body[9:24])
    overlap = body[:9 + stop.start()] if stop else body[:16]
    return tail, dict(expected_number=number, overlap=overlap)


def apply_targeted_printed_recapture(inventory, partial_id, source, original_sources, count, expected_numbers):
    """Admit just the identified opening on a parent-selected follow-up scan."""
    selected = {s['source_id']: s for s in original_sources}
    parts = inventory['partial_questions']
    tail = next((p for p in parts if p['partial_id'] == partial_id), None)
    if not tail or tail.get('region_source_id') not in selected:
        return False
    suggestion = tail.get('possible_printed_reading') or {}
    if suggestion:
        if not suggestion.get('recapture_overlap'):
            return False
        number = suggestion['number']
    else:
        target = full_recapture_target(inventory, count, expected_numbers)
        if not target or target[0] is not tail:
            return False
        number = target[1]['expected_number']
    slot = (tail.get('section') or '', number)
    expected = set(expected_numbers)
    if (any(_slot(q) == slot for q in inventory['questions']) or count and len(inventory['questions']) >= count
            or expected and number not in expected
            or any(p['reason'] in {'conflicting_readings','conflicting_question'} and _slot(p) == slot
                   for p in inventory['pending'])
            or suggestion and sum((p.get('section') or '', (p.get('possible_printed_reading') or {}).get('number')) == slot
                   for p in parts) != 1):
        return False
    # Count visible numbered starts even when the block splitter left one
    # unassigned. Two copies of a heading in the picture are ambiguous.
    starts = [row for row in source['result'].get('lines', []) if isinstance(row, dict)
              and isinstance(row.get('text'), str) and _printed_number(row['text']) == number and _line_box(row)]
    if len(starts) != 1:
        return False
    confidence = starts[0].get('confidence')
    if type(confidence) not in (int,float) or not .90 <= confidence <= 1 or starts[0].get('local_reread_conflict'):
        return False
    fresh = inventory_page_questions([source])
    known = {_slot(q): _body(q['question_text']) for q in inventory['questions']}
    if any(_slot(q) in known and _body(q['question_text']) != known[_slot(q)] for q in fresh['questions']):
        return False
    for part in fresh['partial_questions']:
        sibling = known.get(_slot(part))
        observed = _body(part['observed_text'])
        if sibling and len(observed) >= 16 and observed not in sibling:
            return False
    if any(p['reason'] in {'conflicting_readings','conflicting_question'} and _slot(p) == slot for p in fresh['pending']):
        return False
    fresh_number = [q for q in fresh['questions'] if _slot(q) == slot]
    # With no corroborated prior opening, accept only a complete, independently
    # located question in the new frame. Never splice or infer its first line.
    if not suggestion:
        if (len(fresh_number) != 1 or fresh_number[0].get('region_source_id') != source['source_id']
                or any(p.get('number') == number for p in fresh['partial_questions'])):
            return False
        suggestion = dict(question_text=fresh_number[0]['question_text'], source_ids=[])
    question = dict(number=number, section=slot[0], question_text=suggestion['question_text'], worksheet_ref=None)
    if not _located_suffix(tail, question):
        return False
    selected[source['source_id']] = source
    if fresh_number:
        if len(fresh_number) != 1 or not fresh_number[0].get('region'):
            return False
        full = fresh_number[0]
        if _key(full['question_text']) != _key(question['question_text']):
            return False
        head = {**full, 'observed_text':full['question_text']}
        question.update(region=full['region'], region_source_id=source['source_id'])
    else:
        heads = _selected_header(question, tail, fresh['partial_questions'], selected)
        if not heads or len(heads) != 1:
            return False
        head = heads[0]
        question.update(region=None, region_source_id=None)
    question.update(printed_recapture_partial_id=partial_id,
                    selected_text_spans=[_capture_span(head, 'numbered_opening'), _capture_span(tail, 'ending')],
                    corroborating_preview_ids=suggestion['source_ids'],
                    source_ids=sorted(set(tail['source_ids'] + suggestion['source_ids'] + [source['source_id']])))
    inventory['questions'].append(question)
    _finish_inventory(inventory, {partial_id}, {slot}, count, expected)
    return True
