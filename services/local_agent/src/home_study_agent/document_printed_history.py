"""Recover a cropped printed question from corroborating reads in the same capture."""
from collections import defaultdict
import json
import re

from .document_page_question_inventory import _key, _strip_head, inventory_page_questions


def _body(text):
    return _key(_strip_head(text))


def _slot(question):
    return (question.get('section') or '', question['number'])


def _recover(questions, partials, observations, provisional, source_aliases):
    printed = {_slot(q): _body(q['question_text']) for q in questions if q['number'] is not None}
    # Repeated instructions and tiny fragments are weak evidence of identity.
    fragments = [(part, _body(part['observed_text'])) for part in partials
                 if part.get('source_ids') and not set(part.get('missing', ())) & {'conflicting_readings'}]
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

    # A renderer page token can span real page turns. Read the original capture
    # boundaries before choosing sources, even when the selected frames are sparse.
    timeline = connection.execute("""SELECT preview_id,frame_sha256,client_action_id,monitor_generation,
        lease_id,phase,page_token,
        json_extract(page_draft_json,'$.reason') reason,
        json_extract(page_draft_json,'$.alignment_method') alignment,
        json_extract(page_draft_json,'$.merged') merged,
        json_extract(page_draft_json,'$.anchor_preview_id') anchor,
        json_extract(page_draft_json,'$.registration.status') status,
        json_extract(page_draft_json,'$.registration.method') method,
        json_extract(page_draft_json,'$.registration.anchor_frame_sha256') anchor_sha,
        json_extract(page_draft_json,'$.registration.source_frame_sha256') source_sha
        FROM document_ocr_preview WHERE child_id=? AND session_id=? ORDER BY created_at,rowid""", (child, session))
    records, previous_scope, segment = {}, None, 0
    for raw in timeline:
        row = dict(raw)
        scope = tuple(row[k] for k in ('monitor_generation', 'lease_id', 'phase', 'page_token'))
        if (scope != previous_scope or row['reason'] == 'conflicting_page'
                or row['status'] in {'conflicting_page', 'ambiguous_anchor', 'pose_outside_limits', 'holdout_unstable'}):
            segment += 1
        row.update(segment=segment, scope=scope)
        previous_scope = scope
        records[row['preview_id']] = row
    selected = [records[pid] for pid in selected_ids if pid in records]
    if not selected or len(selected) != len(selected_ids) or len({r['scope'] for r in selected}) != 1:
        return
    scope = selected[0]['scope']
    if not scope[1] or not scope[3]:
        return
    records = {pid: r for pid, r in records.items() if r['scope'] == scope}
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
    jobs = connection.execute("""SELECT p.preview_id,p.frame_sha256,j.result_json FROM document_ocr_preview p
        JOIN ocr_job j ON j.request_id='document-preview:'||p.client_action_id AND j.image_hash=p.frame_sha256
          AND j.child_id=p.child_id AND j.session_id=p.session_id AND j.monitor_generation=p.monitor_generation
        WHERE p.preview_id IN (SELECT value FROM json_each(?)) AND p.child_id=? AND p.session_id=?
          AND j.status='completed' AND j.result_json IS NOT NULL ORDER BY p.created_at,p.rowid""",
                              (json.dumps(list(eligible)), child, session))
    for row in jobs:
        confirmed = eligible[row['preview_id']]
        yield {'source_kind': 'preview', 'source_id': row['preview_id'], 'frame_sha256': row['frame_sha256'],
               'result': json.loads(row['result_json']), 'page_association': 'verified' if confirmed else 'unconfirmed',
               'selected_source_ids': confirmed}


def recover_missing_printed_questions(connection, child, session, selected_ids, inventory, expected_count, expected_numbers, *, source_aliases=None):
    """Only add supported printed text; a similar prior sheet cannot supply the child's answer."""
    missing = [p for p in inventory['partial_questions'] if len(_body(p['observed_text'])) >= 24]
    if not selected_ids or not missing or (expected_count and len(inventory['questions']) >= expected_count):
        return
    sources = _history_sources(connection, child, session, selected_ids)
    disputed = {(p.get('section') or '', p.get('number')) for p in inventory['pending']
                if p['reason'] in {'conflicting_readings', 'conflicting_question'}}
    expected = set(expected_numbers or ())
    provisional = []
    recovered, conflicting = _recover(inventory['questions'], missing, sources, provisional, source_aliases or {})
    parts = {item['partial_id']: item for item in missing}
    for question, part_ids in provisional:
        if _slot(question) in disputed or (expected and question['number'] not in expected):
            continue
        for part_id in part_ids:
            parts[part_id]['possible_printed_reading'] = {
                'number': question['number'], 'question_text': question['question_text'],
                'source_ids': question['corroborating_preview_ids'], 'page_association': 'unconfirmed'}
    for section, number in sorted(conflicting - disputed):
        inventory['pending'].append({'section': section, 'number': number, 'reason': 'conflicting_readings'})
    if conflicting:
        inventory['complete'] = False
    additions = [(q, ids) for q, ids in recovered if _slot(q) not in disputed and (not expected or q['number'] in expected)]
    if not additions or (expected_count and len(inventory['questions']) + len(additions) > expected_count):
        return
    inventory['questions'].extend(question for question, _ in additions)
    inventory['recognized_count'] = len(inventory['questions'])
    recovered_numbers = {question['number'] for question, _ in additions}
    recovered_parts = set().union(*(part_ids for _, part_ids in additions))
    inventory['partial_questions'] = [p for p in inventory['partial_questions'] if p['partial_id'] not in recovered_parts]
    inventory['pending'] = [p for p in inventory['pending'] if not (
        p['reason'] == 'expected_count_mismatch' and expected_count == inventory['recognized_count']
        or p['reason'] == 'expected_question_unresolved' and p.get('number') in recovered_numbers
        or p['reason'] == 'expected_numbers_mismatch' and expected == {q['number'] for q in inventory['questions']}
        or p['reason'] == 'unresolved_fragment' and not inventory['partial_questions'])]
    inventory['complete'] = bool((expected_count or expected) and not inventory['partial_questions'] and not inventory['pending'])
