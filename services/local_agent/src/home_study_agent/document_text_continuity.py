"""Source-preserving OCR reading views when a pixel registration is unavailable."""
from collections import Counter
import json
from math import atan2, degrees, hypot
import re

import cv2
import numpy as np

from .document_preview_accumulator import MAX_LINES, _scale, partition_registered_observations, verified_frame
from .document_text_overlap import polygon_intersections, text_key
from .document_visual_registration import (
    _body_corroboration, _body_readings, _incompatible_readings, _registration_support, _similarity_least_squares,
)


METHOD = 'ocr_text_geometry_v1'
# A reading view is a new direct comparison of original observations. Never
# project coordinates from an earlier view, even on a long continuous capture.
MAX_PRIOR_FRAMES = 3
_STOP_STATUSES = {'conflicting_page', 'ambiguous_anchor', 'pose_outside_limits', 'holdout_unstable',
                  'unconfirmed_alignment'}


def stored_observation(raw, digest):
    """Older previews may have only text, or incomplete geometry after recovery."""
    if not raw:
        return None
    try:
        frame = json.loads(raw)
        if not isinstance(frame, dict) or frame.get('frame_sha256') != digest:
            return None
        size = np.asarray(frame['frame_size'], dtype=float)
        lines = frame['lines']
        if size.shape != (2,) or not np.isfinite(size).all() or np.any(size <= 0) or not 0 < len(lines) <= MAX_LINES:
            return None
        shapes = np.asarray([l['original_polygon'] for l in lines], dtype=float)
        confidence = np.asarray([l['confidence'] for l in lines], dtype=float)
        if (shapes.shape != (len(lines), 4, 2) or not np.isfinite(shapes).all() or np.any((shapes < 0) | (shapes > 1))
                or not np.isfinite(confidence).all() or np.any((confidence < 0) | (confidence > 1))
                or any(not isinstance(l['text'], str) or not isinstance(l['confidence'], (int, float)) for l in lines)):
            return None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return frame


def _distinct_body_centres(readings, scale):
    counts = Counter(text for text, _ in readings)
    return {text: polygon.mean(axis=0) * scale for text, polygon in readings if counts[text] == 1
            and sum(c.isalnum() for c in text) >= 8 and len({c.casefold() for c in text if c.isalnum()}) >= 4}


def fit_text_observations(anchor, frame):
    """Return a text-coordinate candidate, never a receipt for physical identity."""
    if not anchor or not frame or anchor['frame_sha256'] == frame['frame_sha256']:
        return None
    fixed_scale, moving_scale = _scale(anchor), _scale(frame)
    if abs((moving_scale[0] / moving_scale[1]) / (fixed_scale[0] / fixed_scale[1]) - 1) > .05:
        return None
    previous, current = _body_readings(anchor), _body_readings(frame)
    fixed = _distinct_body_centres(previous, fixed_scale)
    moving = _distinct_body_centres(current, moving_scale)
    keys = sorted(fixed.keys() & moving.keys())
    if len(keys) < 6:
        return None
    target = np.array([fixed[key] for key in keys])
    source = np.array([moving[key] for key in keys])
    matrix, mask = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=.004)
    if matrix is None or mask is None or not np.isfinite(matrix).all():
        return None
    inliers = mask.ravel().astype(bool)
    if inliers.sum() < 6 or inliers.mean() < .80:
        return None
    # Six copies of one numbered instruction are a form, even at distinct locations.
    if len({re.sub(r'\d+', '#', key.casefold()) for key, use in zip(keys, inliers) if use}) < 4:
        return None
    length = hypot(matrix[0, 0], matrix[1, 0])
    angle = abs(degrees(atan2(matrix[1, 0], matrix[0, 0])))
    shift = np.linalg.norm(matrix[:, :2] @ (moving_scale / 2) + matrix[:, 2] - fixed_scale / 2)
    if not .9 <= length <= 1.1 or angle > 5 or shift > .08:
        return None
    source, target = source[inliers], target[inliers]
    if not _registration_support(source, moving_scale) or not _registration_support(target, fixed_scale):
        return None
    midpoint = (source.min(axis=0) + source.max(axis=0)) / 2
    cells = (source[:, 0] > midpoint[0]).astype(int) + 2 * (source[:, 1] > midpoint[1])
    occupied = np.unique(cells)
    if len(occupied) < 3:
        return None
    worst = 0.
    for cell in occupied:
        training = cells != cell
        if training.sum() < 3:
            return None
        fold = _similarity_least_squares(source[training], target[training])
        if fold is None:
            return None
        error = np.linalg.norm(source[~training] @ fold[:, :2].T + fold[:, 2] - target[~training], axis=1)
        worst = max(worst, float(error.max()))
    if worst > .004:
        return None
    aligned = _body_readings(frame, matrix, fixed_scale)
    # A copied form may differ in just one printed quantity. A single such
    # replacement is enough to stop a text-only link, even if most of the
    # worksheet is identical. A trailing answer or a cropped numeric suffix
    # is a competing reading instead: keep both versions in the draft.
    def printed_values(rows):
        by_template = {}
        for text, _ in rows:
            if len(re.findall(r'[a-zA-Z\u4e00-\u9fff]', text)) >= 7 and re.search(r'\d[a-zA-Z\u4e00-\u9fff]', text):
                by_template.setdefault(re.sub(r'\d+', '#', text), set()).add(text)
        return by_template
    old_values, new_values = printed_values(previous), printed_values(aligned)
    if any(old_values[k].isdisjoint(new_values[k]) for k in old_values.keys() & new_values.keys()):
        return None
    evidence = {}
    if not _body_corroboration(previous, aligned, fixed_scale, evidence) or _incompatible_readings(previous, aligned):
        return None
    # The support is the actual ink area of the agreeing rows. Extrapolation
    # to a distant adjoining page cannot earn a historical line a position.
    by_key = {key: polygon for key, polygon in previous if key in fixed}
    checked = {k for k, use in zip(keys, inliers) if use}
    matched = [by_key[k] for k, polygon in aligned if k in checked
               and np.max(np.linalg.norm((polygon - by_key[k]) * fixed_scale, axis=1)) <= .020]
    support = cv2.convexHull(np.float32(matched).reshape(-1, 2)).reshape(-1, 2)
    evidence.update(support_polygon=support.tolist(), method=METHOD, status='candidate', anchor_frame_sha256=anchor['frame_sha256'],
                    source_frame_sha256=frame['frame_sha256'], holdout_regions=len(occupied),
                    holdout_max_diagonal=round(worst, 6))
    return matrix, evidence


def _printed_row_pieces(whole, pieces, scale):
    """Compare the actual text in baseline order when OCR splits one printed row."""
    if (not 2 <= len(pieces) <= 3 or len({p['preview_id'] for p in pieces}) != 1
            or whole['confidence'] < .90 or whole.get('conflict') or any(p['confidence'] < .90 or p.get('conflict') for p in pieces)):
        return False
    key = text_key(whole['text'])
    if len(key) < 12 or sum(c.isalpha() for c in key) < 8:
        return False
    polygon = np.asarray(whole['canonical_polygon']) * scale
    baseline = polygon[1] - polygon[0]
    length_squared = baseline @ baseline
    if length_squared <= 1e-10:
        return False
    origin = (polygon[0] + polygon[3]) / 2
    spans = []
    for piece in pieces:
        text = text_key(piece['text'])
        if len(text) < 2:
            return False
        position = (np.asarray(piece['canonical_polygon']) * scale - origin) @ baseline / length_squared
        spans.append((position.min(), position.max(), text))
    spans.sort()
    if (abs(spans[0][0]) > .07 or abs(spans[-1][1] - 1) > .07
            or any(abs(left[1] - right[0]) > .06 for left, right in zip(spans, spans[1:]))):
        return False
    words = [text for _, _, text in spans]
    # Two adjacent numeric or Latin tokens can have different meanings
    # with a missing space. The detector boundary cannot certify that join.
    if key == ' '.join(words):
        return True
    for left, right in zip(words, words[1:]):
        a, b = left[-1], right[0]
        if a.isdecimal() and b.isdecimal() or a.isascii() and b.isascii() and a.isalnum() and b.isalnum():
            return False
    return key == ''.join(words)


def _matched_pieces(whole, pieces, neighbours, intersections, whole_areas, piece_areas, scale):
    for index, line in enumerate(whole):
        members = np.flatnonzero(neighbours[index])
        if (not 2 <= len(members) <= 3 or np.any(neighbours[:,members].sum(axis=0) != 1)
                or np.any(intersections[index,members] < .85 * piece_areas[members])
                or intersections[index,members].sum() < .90 * whole_areas[index]):
            continue
        parts = [pieces[j] for j in members]
        if _printed_row_pieces(line, parts, scale):
            yield index, members


def _combine_readings(previous, incoming, support, scale):
    """Display a competing value only on a well-supported one-to-one region."""
    intersections, old_areas, new_areas = polygon_intersections(previous, incoming)
    smaller = np.minimum(new_areas[:, None], old_areas)
    larger = np.maximum(new_areas[:, None], old_areas)
    # Any appreciable overlap makes a partly covered reading ambiguous. A
    # conflict requires a much stricter near-complete footprint in BOTH frames.
    neighbours = (smaller > 0) & (intersections >= .20 * smaller)
    comparable = (larger > 0) & (intersections >= .70 * larger)
    # A detector can split the very same printed line in either observation.
    # Keep the current emit and its witnesses only if the complete observed words
    # and the original adjoining polygons agree in the printed reading direction.
    accounted = set()
    for n, parts in _matched_pieces(incoming, previous, neighbours, intersections, new_areas, old_areas, scale):
        incoming[n]['corroborating_preview_ids'] = sorted({previous[o]['preview_id'] for o in parts})
        accounted.update(parts)
    for o, parts in _matched_pieces(previous, incoming, neighbours.T, intersections.T, old_areas, new_areas, scale):
        for n in parts:
            incoming[n]['corroborating_preview_ids'] = [previous[o]['preview_id']]
        accounted.add(o)
    new_keys = [text_key(line['text']) for line in incoming]
    # Two versions of the same field from different frames are not a
    # split line. Re-reading one version must not hide the unresolved other
    # version. Only carry over previously marked one-to-one disagreements.
    previous_counts, incoming_counts = comparable.sum(axis=1), comparable.sum(axis=0)
    same_field = previous_counts == 1
    for n in np.flatnonzero(previous_counts > 1):
        members = np.flatnonzero(comparable[n])
        same_field[n] = (
            len({previous[o]['preview_id'] for o in members}) == len(members)
            and all(previous[o].get('conflict') and incoming_counts[o] == 1 for o in members)
        )
    hull = np.float32(np.asarray(support) * scale)
    kept, separate = list(incoming), []
    for o, source in enumerate(previous):
        if o in accounted:
            continue
        line = {**source, 'status': 'historical'}
        key = text_key(line['text'])
        if any(key == new_keys[n] and line.get('ink_reading') == incoming[n].get('ink_reading')
               for n in np.flatnonzero(comparable[:, o])):
            continue
        shape = np.asarray(line['canonical_polygon']) * scale
        nearby = np.flatnonzero(neighbours[:, o])
        if line['confidence'] < .9:
            reason = 'low_ocr_confidence'
        elif (cv2.pointPolygonTest(hull, tuple(shape.mean(0)), True) < -.025
              or any(cv2.pointPolygonTest(hull, tuple(point), True) < -.055 for point in shape)):
            reason = 'outside_text_support'
        elif not len(nearby):
            kept.append(line)
            continue
        else:
            strong = np.flatnonzero(comparable[:, o])
            if len(strong) == 1:
                n = int(strong[0])
                other = new_keys[n]
                if same_field[n] and incoming[n]['confidence'] >= .9:
                    # Only the exact observed longer printed reading may supply
                    # its missing suffix/prefix. A change to a numeric answer
                    # remains a competing reading even if one value is a prefix.
                    if (key != other and (key in other or other in key)
                            and not line.get('ink_reading') and not incoming[n].get('ink_reading')
                            and min(sum(c.isalpha() for c in text) for text in (key, other)) >= 8):
                        longer, shorter = sorted((key, other), key=len, reverse=True)
                        extra = longer.replace(shorter, '', 1)
                        # A leading minus, decimal point, operation or
                        # percent sign can change the child's whole answer.
                        if all(c.isalpha() or c in ' ，。！？、' for c in extra):
                            if longer == key and any(c.isalnum() for c in extra):
                                kept.append(line)
                            continue
                    incoming[n]['conflict'] = line['conflict'] = True
                    kept.append(line)
                    continue
            reason = 'ambiguous_text_overlap'
        line.pop('canonical_polygon')
        separate.append({**line, 'reason': reason})
    return kept, separate


def _reading_view(sources):
    anchor_id, anchor = sources[0]
    lines, _ = partition_registered_observations(anchor_id, anchor)
    unmapped, comparisons = [], []
    for source_id, frame in sources[1:]:
        match = fit_text_observations(anchor, frame)
        if match is None:
            return None
        matrix, evidence = match
        mapped, outside = partition_registered_observations(source_id, frame, anchor=anchor, matrix=matrix)
        if not mapped:
            return None
        lines, uncertain = _combine_readings(lines, mapped, evidence['support_polygon'], _scale(anchor))
        unmapped.extend(uncertain)
        if source_id != sources[-1][0]:
            for line in outside:
                line['status'] = 'historical'
        unmapped.extend(outside)
        if lines is None or len(lines) + len(unmapped) > MAX_LINES:
            return None
        comparisons.append({**evidence, 'source_preview_id': source_id})
    lines.sort(key=lambda line: (round(min(y for _, y in line['canonical_polygon']), 2),
                                 min(x for x, _ in line['canonical_polygon'])))
    return {**comparisons[-1], 'anchor_preview_id': anchor_id, 'frame_count': len(sources),
            'comparisons': comparisons, 'lines': lines, 'unmapped_lines': unmapped}


def _complementary_prompts(sources):
    """Propose a reading of two adjacent frames. Never certify physical identity or assign ink."""
    from .document_printed_history import _body, _slot, inventory_page_questions

    left, right = [inventory_page_questions([s]) for s in sources]
    def numbered(inv):
        return {_slot(q): _body(q['question_text']) for q in inv['questions']
                if q['number'] is not None and q.get('region')}
    a, b = numbered(left), numbered(right)
    shared = a.keys() & b.keys()
    if (not (a.keys() - b.keys() and b.keys() - a.keys()) or any(a[k] != b[k] for k in shared)
            or not any(len(a[k]) >= 20 and len(set(a[k])) >= 12
                       and len(re.findall(r'\d+', a[k])) >= 2 for k in shared)):
        return None
    all_stems = {**a, **b}
    for inv in (left, right):
        for part in inv['partial_questions']:
            observed = _body(part['observed_text'])
            if _slot(part) in all_stems and len(observed) >= 10 and observed not in all_stems[_slot(part)]:
                return None
    joint = inventory_page_questions(sources)
    if (numbered(joint) != all_stems or any(item['reason'] in ('conflicting_question','conflicting_readings')
                                            for item in joint['pending'])):
        return None
    return dict(previous_preview_id=sources[0]['source_id'], question_count=len(all_stems),
                recovered_numbers=sorted({n for _, n in a.keys() - b.keys()}))


def _paired_reading(connection, child, session, sources, current_result):
    bound = []
    for pid, frame in sources:
        result = current_result if pid == sources[-1][0] else None
        if result is None:
            row = connection.execute("""SELECT j.result_json FROM document_ocr_preview p JOIN ocr_job j
                ON j.request_id='document-preview:'||p.client_action_id AND j.child_id=p.child_id
                AND j.session_id=p.session_id AND j.image_hash=p.frame_sha256
                AND j.monitor_generation=p.monitor_generation AND j.status='completed'
                WHERE p.child_id=? AND p.session_id=? AND p.preview_id=? AND p.frame_sha256=?""",
                (child, session, pid, frame['frame_sha256'])).fetchone()
            if not row or not row[0]:
                return None
            result = json.loads(row[0])
        if not result.get('question_blocks') or verified_frame(result, frame['frame_sha256']) != frame:
            return None
        bound.append(dict(source_id=pid, source_kind='preview', frame_sha256=frame['frame_sha256'], result=result))
    return _complementary_prompts(bound)


def _stationary_subset(first, partial, last):
    """A sparse frame can veto a direct comparison, never establish one."""
    if (not 4 <= len(partial['lines']) < 6 or first['frame_size'] != partial['frame_size']
            or last['frame_size'] != partial['frame_size']):
        return False
    scale = _scale(partial)
    keys = _distinct_body_centres(_body_readings(partial), scale)
    if (len(keys) != len(partial['lines']) or not _registration_support(list(keys.values()), scale)
            or len({re.sub(r'\d+', '#', k.casefold()) for k in keys}) < 4):
        return False
    # Even one extra or moved reading can indicate a different page. Compare
    # every original polygon, including its corners, without fitting a transform.
    for endpoint in (first, last):
        unique = _distinct_body_centres(_body_readings(endpoint), scale)
        if not keys.keys() <= unique.keys():
            return False
        for line in partial['lines']:
            found = [r for r in endpoint['lines'] if r['text'] == line['text']]
            if len(found) != 1 or line.get('ink_reading') or found[0].get('ink_reading'):
                return False
            delta = np.asarray(line['original_polygon']) - np.asarray(found[0]['original_polygon'])
            if np.max(np.linalg.norm(delta * scale, axis=1)) > .004:
                return False
    return True


def attach_text_continuity(connection, scope, page_token, preview_id, frame, draft, observed_at, *,
                           before_rowid=None, current_result=None, pair_only=False):
    """Read a bounded contiguous capture window, always inside the same user's page scope."""
    if (not frame or not page_token or draft.get('merged') or draft.get('reason') not in
            {'insufficient_anchors', 'anchor_started'} or (draft.get('registration') or {}).get('status') in _STOP_STATUSES):
        return
    session_id, child_id, phase, lease, generation = scope
    parameters = (phase, lease, generation, page_token, observed_at, session_id, child_id)
    before = ''
    if before_rowid is not None:
        before = ' AND rowid < ?'
        parameters += (before_rowid,)
    rows = connection.execute(f"""SELECT preview_id,frame_sha256,
        CASE WHEN phase=? AND lease_id=? AND monitor_generation=? AND page_token=? THEN geometry_json END AS geometry_json,
        (julianday(?) - julianday(created_at)) * 86400 AS age_seconds,
        json_extract(page_draft_json,'$.reason') AS reason,
        json_extract(page_draft_json,'$.registration.status') AS visual_status FROM document_ocr_preview
        WHERE session_id=? AND child_id=?
        {before} ORDER BY rowid DESC LIMIT ?""", (*parameters, 1 if pair_only else MAX_PRIOR_FRAMES))
    sources = [(preview_id, frame)]
    seen_hashes = {frame['frame_sha256']}
    recent = False
    prior_rows = []
    for row in rows:
        if (row['age_seconds'] is None or not 0 <= row['age_seconds'] <= 300
                or not row['geometry_json']):
            break
        if row['frame_sha256'] == frame['frame_sha256']:
            return
        if row['frame_sha256'] in seen_hashes:
            break
        prior = stored_observation(row['geometry_json'], row['frame_sha256'])
        if prior is None:
            break
        if len(sources) == 1:
            recent = row['age_seconds'] <= 90
        sources.insert(0, (row['preview_id'], prior))
        prior_rows.append(row)
        seen_hashes.add(row['frame_sha256'])
        # A conflict starts a new reference. It cannot connect to anything earlier.
        if row['visual_status'] in _STOP_STATUSES or row['reason'] == 'conflicting_page':
            break
    while len(sources) >= 2:
        view = _reading_view(sources)
        if view:
            if recent and lease and (len(sources) == 2 or fit_text_observations(sources[-2][1], frame)):
                try:
                    pair = _paired_reading(connection, child_id, session_id, sources[-2:], current_result)
                except (TypeError, ValueError, KeyError, IndexError, AttributeError):
                    # Older, incomplete OCR payloads cannot invalidate this capture.
                    pair = None
                if pair:
                    view['printed_pair'] = pair
            draft['text_continuity'] = view
            return
        if len(sources) == 3 and lease and not pair_only:
            middle, older = prior_rows[:2]
            if (0 <= middle['age_seconds'] <= older['age_seconds'] <= 90
                    and all(r['reason'] in {'insufficient_anchors','anchor_started'}
                            and r['visual_status'] not in _STOP_STATUSES for r in (middle, older))
                    and _stationary_subset(*(source[1] for source in sources))):
                # Both endpoints must still pass the full direct fit. The
                # intervening reading supplies no lines, no registration and
                # no adjacent-pair privilege for intake or answer binding.
                direct = _reading_view([sources[0], sources[-1]])
                if direct:
                    draft['text_continuity'] = direct
                    return
        sources.pop(0)
