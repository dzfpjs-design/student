"""Align local OCR observations to one fixed source frame, without joining pixels."""
from collections import Counter
from math import atan2, degrees, hypot
import re
from unicodedata import normalize

import cv2
import numpy as np

from .local_ocr.text_geometry import validate as validate_geometry
from .local_ocr.arithmetic_ink import valid_operator_reading
from .document_text_overlap import compare as compare_text_overlap, text_key as overlap_text

MAX_SOURCE_FRAMES = 32
MAX_LINES = 300
_ANCHOR_CONFIDENCE = .9
_RESIDUAL = .006
_SAME_REGION_COVERAGE = .85
_TEMPLATE = re.compile(
    r"^(?:[【〔\[(]?\s*(?:姓名|班级|年级|日期|学号|考号|学校|座号|成绩|得分|满分|考试时间|注意事项|答题要求)"
    r"|(?:name|class|grade|date|school|student|score|instructions)\b)", re.IGNORECASE,
)


def _text_key(text):
    return ' '.join(normalize('NFC', text).split())


def verified_frame(result, frame_sha256):
    """Only admit trusted engine geometry, bound to the exact OCR bytes and text."""
    lines = result.get('lines')
    if result.get('engine') != 'rapidocr-onnx' or not isinstance(lines, list) or not 0 < len(lines) <= MAX_LINES:
        return None
    try:
        source_text = '\n'.join(line['text'] for line in lines)
        geometry = validate_geometry(result.get('text_geometry'), lines, frame_sha256=frame_sha256, text=source_text)
        size = np.asarray(geometry['frame_size'], dtype=float) - 1
        entries = []
        for line, span in zip(lines, geometry['lines']):
            confidence = line['confidence']
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
                return None
            # Store normalized locations from the original decoded frame.
            points = (np.asarray(span['frame_polygon']) / size).clip(0, 1)
            entry = {'text': line['text'], 'confidence': confidence, 'original_polygon': points.tolist()}
            if valid_operator_reading(line['text'], line.get('ink_reading')):
                entry['ink_reading'] = line['ink_reading']
            entries.append(entry)
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        return None
    return {'frame_sha256': frame_sha256, 'frame_size': size.tolist(), 'geometry_sha256': geometry['geometry_sha256'],
            'lines': entries}


def _scale(frame):
    width, height = frame['frame_size']
    return np.asarray([width, height]) / hypot(width, height)


def _anchor_centers(frame):
    keys = [_text_key(line['text']) for line in frame['lines']]
    counts = Counter(keys)
    scale = _scale(frame)
    return {
        key: np.mean(line['original_polygon'], axis=0) * scale
        for key, line in zip(keys, frame['lines'])
        if counts[key] == 1 and line['confidence'] >= _ANCHOR_CONFIDENCE
        and len({char.casefold() for char in key if char.isalnum()}) >= 8 and not _TEMPLATE.match(key)
    }


def _spread(points, scale, *, min_quadrants=3, span=.25):
    if not len(points):
        return False
    quadrants = {tuple(point > scale / 2) for point in points}
    return len(quadrants) >= min_quadrants and bool(np.all(np.ptp(points, axis=0) >= span * scale))


def qualifies_as_anchor(frame):
    if frame is None:
        return False
    points = np.asarray(list(_anchor_centers(frame).values()))
    return len(points) >= 5 and _spread(points, _scale(frame))


def _alignment(anchor, frame):
    """Fit a near similarity on matched text and test a held-out landmark."""
    anchor_scale = _scale(anchor)
    incoming_scale = _scale(frame)
    if abs((incoming_scale[0] / incoming_scale[1]) / (anchor_scale[0] / anchor_scale[1]) - 1) > .05:
        return None
    fixed, moving = _anchor_centers(anchor), _anchor_centers(frame)
    keys = sorted(fixed.keys() & moving.keys())
    if len(keys) < 5:
        return None
    target = np.asarray([fixed[key] for key in keys], dtype=np.float32)
    source = np.asarray([moving[key] for key in keys], dtype=np.float32)
    # Try each held-out match on small pages. On dense pages sample the
    # fixed coordinate range deterministically so fitting stays bounded.
    holdouts = np.linspace(0, len(keys) - 1, num=min(12, len(keys)), dtype=int)
    for holdout in holdouts:
        selected = np.arange(len(keys)) != holdout
        if not _spread(target[selected], anchor_scale) or not _spread(source[selected], incoming_scale):
            continue
        try:
            matrix, _ = cv2.estimateAffinePartial2D(
                source[selected], target[selected], method=cv2.RANSAC,
                ransacReprojThreshold=_RESIDUAL, maxIters=300, confidence=.99, refineIters=10)
        except cv2.error:
            continue
        if matrix is None or not np.isfinite(matrix).all():
            continue
        scale = hypot(matrix[0, 0], matrix[1, 0])
        rotation = abs(degrees(atan2(matrix[1, 0], matrix[0, 0])))
        if not .9 <= scale <= 1.1 or rotation > 5 or np.linalg.norm(matrix[:, 2]) > .08:
            continue
        predicted = source @ matrix[:, :2].T + matrix[:, 2]
        residuals = np.linalg.norm(predicted - target, axis=1)
        consensus = selected & (residuals <= _RESIDUAL)
        if (residuals[holdout] <= _RESIDUAL and np.count_nonzero(consensus) >= 4
                and np.count_nonzero(residuals > _RESIDUAL) * 5 <= len(keys)
                and _spread(target[consensus], anchor_scale) and _spread(source[consensus], incoming_scale)):
            return matrix
    return None


def partition_registered_lines(frame, *, anchor=None, matrix=None):
    """Keep source-only readings separate from a checked reference projection.

    A new marginal reading may be outside the fixed frame even though body
    registration is reliable. It retains its original coordinates and source;
    it must never be clipped into a made-up canonical position or passed to
    overlap matching as if it were registered.
    """
    if frame is None:
        return [], []
    rows, unmapped = [], []
    for source in frame['lines']:
        original = np.asarray(source['original_polygon'])
        canonical = original
        reason = None
        if matrix is not None:
            aligned = (original * _scale(frame)) @ matrix[:, :2].T + matrix[:, 2]
            canonical = aligned / _scale(anchor)
            if not np.isfinite(canonical).all():
                reason = 'degenerate_projection'
            elif np.any(canonical < -.006) or np.any(canonical > 1.006):
                reason = 'outside_reference_frame'
            else:
                canonical = np.clip(canonical, 0, 1)
                if cv2.contourArea(canonical.astype(np.float32)) <= 0:
                    reason = 'degenerate_projection'
        observation = dict(source)
        if reason:
            observation.pop('canonical_polygon', None)
            unmapped.append({**observation, 'reason': reason})
        else:
            rows.append({**observation, 'canonical_polygon': canonical.tolist()})
    return rows, unmapped


def partition_registered_observations(preview_id, frame, *, anchor=None, matrix=None):
    mapped, unmapped = partition_registered_lines(frame, anchor=anchor, matrix=matrix)
    def bind(line):
        return {**line, 'frame_sha256': frame['frame_sha256'], 'preview_id': preview_id,
                'status': 'current', 'conflict': False}
    return [bind(line) for line in mapped], [bind(line) for line in unmapped]


def _observations(preview_id, frame):
    return partition_registered_observations(preview_id, frame)[0]


def _boxes(lines):
    polygons = np.asarray([line['canonical_polygon'] for line in lines], dtype=float)
    return polygons.min(axis=1), polygons.max(axis=1)


def _redundant_alternatives(previous, incoming, old_indices, new_indices):
    if len(old_indices) < 2 or not new_indices:
        return set()
    old_indices, new_indices = sorted(old_indices), sorted(new_indices)
    old_low, old_high = _boxes([previous[index] for index in old_indices])
    new_low, new_high = _boxes([incoming[index] for index in new_indices])
    intersection = np.prod(np.maximum(
        np.minimum(old_high[:, None], new_high) - np.maximum(old_low[:, None], new_low), 0), axis=2)
    larger = np.maximum(np.prod(old_high - old_low, axis=1)[:, None], np.prod(new_high - new_low, axis=1))
    same_region = (larger > 0) & (intersection >= _SAME_REGION_COVERAGE * larger)
    regions = {}
    for row in np.flatnonzero(same_region.sum(axis=1) == 1):
        region = int(np.flatnonzero(same_region[row])[0])
        regions.setdefault(region, []).append(old_indices[row])
    discarded = set()
    for alternatives in regions.values():
        comparison = max(alternatives, key=lambda index: (
            previous[index]['status'] == 'current', previous[index]['confidence']))
        discarded.update(index for index in alternatives if index != comparison)
    return discarded


def _filled_equation(blank, completed):
    """A visibly longer, complete answer can supersede its empty slot on a registered draft.

    A change to even one existing digit remains disputed. Never stitch separate
    readings, infer a missing result or evaluate what the learner should write.
    """
    if min(blank['confidence'], completed['confidence']) < .80 or blank.get('conflict'):
        return False
    prefix, full = overlap_text(blank['text']), overlap_text(completed['text'])
    number = r'\d+(?:[.．]\d+)?'
    if (not re.fullmatch(number + r'(?:[+\-−×*÷/]' + number + r')+=', prefix)
            or not full.startswith(prefix) or not re.fullmatch(r'[+\-−]?' + number, full[len(prefix):])):
        return False
    low, high = _boxes([blank, completed])
    widths, heights = (high-low).T
    return (min(heights) > 0 and abs(low[0,0]-low[1,0]) <= min(.009, .1*widths[0])
            and min(high[:,1])-max(low[:,1]) >= .70*max(heights)
            and high[1,0]-high[0,0] >= .05*widths[0])


def _ink_objections(previous, incoming):
    """Allow a local ink reread to veto replacement, never to establish a match."""
    if not any(line.get('ink_reading') for rows in (previous, incoming) for line in rows):
        return {}

    def readings(rows):
        # Reuse the same polygon and split/join checks without rewriting any
        # source text. A line cannot supply an operator to a neighbouring row.
        return [{**line, 'text': line['ink_reading']} if line.get('ink_reading') else line for line in rows]

    return {old: group.conflicting_new
            for group in compare_text_overlap(readings(previous), readings(incoming))
            for old in group.conflicting_old}


def _merge(previous, incoming, anchor_id, *, allow_page_reset=True, compact_alternatives=False):
    # Compare placement in the fixed original coordinate system. A repeat at
    # another location is a different line. An overlapped contradictory line
    # remains visible as a competing reading.
    if not previous or not incoming:
        return None, 'insufficient_anchors', False
    replaced = set()
    older_conflicts = set()
    broad_conflicts = []
    objections = _ink_objections(previous, incoming)
    for group in compare_text_overlap(previous, incoming):
        # Equal raw digits may have different division marks, or the mark
        # might be hidden in this frame. Neither case resolves the earlier read.
        vetoed = group.replaced_old & objections.keys()
        replaced.update(group.replaced_old - vetoed)
        disputed = group.conflicting_old | vetoed
        conflicting_new = group.conflicting_new.union(*(objections[i] for i in vetoed))
        if compact_alternatives and conflicting_new and len(conflicting_new | group.matched_new) == 1:
            new = incoming[next(iter(conflicting_new))]
            filled = {old for old in disputed if _filled_equation(previous[old], new)}
            replaced.update(filled)
            # A new partial reading does not erase digits seen earlier, or
            # prove that they are still on the page. Keep them historical.
            disputed = {old for old in disputed - filled if not _filled_equation(new, previous[old])}
            if not disputed:
                continue
        older_conflicts.update(disputed)
        for index in conflicting_new:
            incoming[index]['conflict'] = True
        if group.broad_conflict:
            broad_conflicts.extend(group.conflict_centers)
    if allow_page_reset and len(broad_conflicts) >= 3:
        points = np.asarray(broad_conflicts)
        quadrants = {tuple(point > .5) for point in points}
        if len(quadrants) >= 2 and np.ptp(points, axis=0).max() >= .22:
            return None, 'conflicting_page', False
    discarded = _redundant_alternatives(
        previous, incoming, older_conflicts - replaced,
        [index for index, line in enumerate(incoming) if line['conflict']],
    ) if compact_alternatives else set()
    retained = [{**line, 'status': 'historical', 'conflict': line['conflict'] or index in older_conflicts}
                for index, line in enumerate(previous) if index not in replaced and index not in discarded]
    combined = incoming + retained
    if len(combined) > MAX_LINES:
        return None, 'line_limit', False
    sources = {anchor_id, *(line['preview_id'] for line in combined)}
    if len(sources) > MAX_SOURCE_FRAMES:
        return None, 'source_limit', False
    return combined, 'merged', bool(discarded)


def build_page_draft(page_token, preview_id, frame, *, anchor_id=None, anchor=None, previous=None, duplicate=False,
                     visual_anchor=False, visual_matrix=None, visual_conflict=False, registration=None, allow_text_anchor=True):
    current = _observations(preview_id, frame)
    draft = {'page_token': page_token, 'anchor_preview_id': anchor_id, 'frame_count': 1, 'merged': False,
             'reason': 'geometry_unavailable' if frame is None else 'insufficient_anchors', 'lines': current}
    if registration is not None:
        draft['registration'] = registration
    if frame is None:
        return draft
    if anchor is None:
        if (allow_text_anchor and qualifies_as_anchor(frame)) or visual_anchor:
            draft.update(anchor_preview_id=preview_id, reason='anchor_started')
            if visual_anchor:
                draft['alignment_method'] = 'local_orb_v1'
        return draft
    if duplicate:
        return {**draft, 'reason': 'duplicate_frame'}
    if visual_conflict:
        return {**draft, 'anchor_preview_id': preview_id, 'reason': 'conflicting_page',
                'alignment_method': 'local_orb_v1'}
    matrix = visual_matrix if visual_matrix is not None else _alignment(anchor, frame)
    if matrix is None:
        return draft
    aligned, unmapped = partition_registered_observations(preview_id, frame, anchor=anchor, matrix=matrix)
    if unmapped and visual_matrix is None:
        # The standalone text-only utility has no checked image registration.
        # Its legacy conservative boundary must not become a live fallback.
        return {**draft, 'reason': 'geometry_outside_anchor'}
    # On a strongly registered source, several corrections are revisions of
    # this reading, not proof that the child physically turned the page.
    lines, reason, compacted = _merge(
        previous['lines'], aligned, anchor_id, allow_page_reset=visual_matrix is None,
        compact_alternatives=visual_matrix is not None and (registration or {}).get('status') == 'verified',
    )
    if lines is not None and len(lines) + len(unmapped) > MAX_LINES:
        lines, reason = None, 'line_limit'
    if reason in {'line_limit', 'source_limit'}:
        limited = {**{key: value for key, value in previous.items() if key != 'unmapped_lines'},
                   'reason': reason, 'merged': False,
                   'lines': [{**line, 'status': 'historical'} for line in previous['lines']]}
        if visual_matrix is not None:
            limited.update(alignment_method='local_orb_v1', registration=registration)
        return limited
    if lines is None:
        # The text-only path lacks a checked visual registration; keep its
        # conservative separate-candidate boundary for broad disagreement.
        new_anchor = preview_id if reason == 'conflicting_page' else anchor_id
        result = {**draft, 'anchor_preview_id': new_anchor, 'reason': reason}
        if visual_matrix is not None:
            result['alignment_method'] = 'local_orb_v1'
        return result
    lines.sort(key=lambda line: (
        round(min(point[1] for point in line['canonical_polygon']), 2),
        min(point[0] for point in line['canonical_polygon']),
    ))
    result = {**draft, 'lines': lines, 'frame_count': previous['frame_count'] + 1, 'merged': True, 'reason': reason}
    if compacted or previous.get('has_archived_alternatives'):
        result['has_archived_alternatives'] = True
    if unmapped:
        result['unmapped_lines'] = unmapped
    if visual_matrix is not None:
        result.update(alignment_method='local_orb_v1', registration=registration)
    return result
