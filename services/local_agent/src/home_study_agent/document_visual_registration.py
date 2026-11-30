"""Short-lived local image landmarks; only a checked transform leaves this module.

There is no image/descriptor serialization. Landmarks are restricted to OCR ink
neighbourhoods: a stationary desk must never register two different worksheets.
"""
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from hashlib import sha256
from math import atan2, degrees, hypot
import re
from threading import RLock, Timer
from time import monotonic
from weakref import WeakKeyDictionary, WeakSet

import cv2
import numpy as np

from .document_lighting import compensate_lighting, estimate_page_lighting

from .document_preview_accumulator import _scale, _spread, _text_key, _TEMPLATE, partition_registered_lines
from .document_text_overlap import compare as compare_text_overlap
from .document_frame_overlap import reference_overlap

METHOD = 'local_orb_v1'
EXTRACTION_REASONS = frozenset({'ready', 'geometry', 'sha', 'no_text', 'text_spread', 'shape', 'dark',
                                'keypoints', 'landmark_spread', 'opencv_error'})
_registry = WeakKeyDictionary()
_registry_lock = RLock()


def register_cache(database, cache):
    with _registry_lock:
        _registry.setdefault(database, WeakSet()).add(cache)


def clear_registered_landmarks(database, child_id=None):
    """Privacy/restore boundary, including standalone services on the same DB."""
    with _registry_lock:
        caches = list(_registry.get(database, ()))
    for cache in caches:
        cache.clear(child_id)


@dataclass(frozen=True)
class Landmarks:
    frame_sha256: str
    points: np.ndarray = field(repr=False)
    descriptors: np.ndarray = field(repr=False)


ANCHOR_LIMIT = 3


class LandmarkCache:
    """A bounded set of independent fixed references for one live capture source."""
    def __init__(self, *, ttl=300, limit=ANCHOR_LIMIT, clock=monotonic):
        self._items = OrderedDict()
        self._ttl, self._limit, self._clock = ttl, limit, clock
        self._lock = RLock()
        self._timer = None
        self._timer_generation = 0

    def _schedule(self):
        self._timer_generation += 1
        generation = self._timer_generation
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self._items:
            delay = max(.001, min(value[3] + self._ttl for value in self._items.values()) - self._clock())
            self._timer = Timer(delay, self._expire, args=(generation,))
            self._timer.daemon = True
            self._timer.start()

    def _expire(self, generation):
        with self._lock:
            if generation != self._timer_generation:
                return
            now = self._clock()
            for key, (_, _, _, at) in list(self._items.items()):
                if now - at >= self._ttl:
                    del self._items[key]
            self._schedule()

    def clear(self, child_id=None):
        with self._lock:
            for key in list(self._items):
                if child_id is None or key[0][1] == child_id:
                    del self._items[key]
            self._schedule()

    def activate(self, scope):
        with self._lock:
            now = self._clock()
            removed = False
            for key, (_, _, _, at) in list(self._items.items()):
                if key[0] != scope or now - at >= self._ttl:
                    del self._items[key]
                    removed = True
            if removed:
                self._schedule()

    def get(self, scope, anchor_id, frame_sha):
        with self._lock:
            self.activate(scope)
            value = self._items.get((scope, anchor_id))
            if value is None or value[:2] != (anchor_id, frame_sha):
                return None
            # Merely looking up an anchor cannot extend its lifetime. The
            # caller refreshes it only after verified registration commits.
            return value[2]

    def anchor_ids(self, scope):
        with self._lock:
            self.activate(scope)
            return tuple(key[1] for key in reversed(self._items))

    def touch(self, scope, anchor_id, frame_sha):
        """Renew idle time without replacing the original geometry/descriptors."""
        with self._lock:
            key = (scope, anchor_id)
            value = self._items.get(key)
            if value is None or value[:2] != (anchor_id, frame_sha):
                return False
            now = self._clock()
            if now - value[3] >= self._ttl:
                del self._items[key]
                self._schedule()
                return False
            self._items[key] = (*value[:3], now)
            self._items.move_to_end(key)
            self._schedule()
            return True

    def put(self, scope, anchor_id, landmarks):
        with self._lock:
            self.activate(scope)
            key = (scope, anchor_id)
            self._items[key] = (anchor_id, landmarks.frame_sha256, landmarks, self._clock())
            self._items.move_to_end(key)
            while len(self._items) > self._limit:
                self._items.popitem(last=False)
            self._schedule()


def _usable_text(frame):
    return [line for line in frame['lines'] if line['confidence'] >= .9
            and sum(char.isalnum() for char in line['text']) >= 2
            and not _TEMPLATE.match(_text_key(line['text']))]


def _registration_support(points, scale, *, metrics=None):
    """Require broad 2-D support without depending on the full frame centre.

    Preserve the old minimum hull area of 1/64 frame, without requiring a
    quarter of each frame dimension. Shape is measured in pixel-isotropic
    coordinates; area and local-cell occupancy use normalized frame locations.
    This checks coordinate support, not physical page identity.
    """
    points, scale = np.asarray(points, dtype=float), np.asarray(scale, dtype=float)
    if (points.ndim != 2 or points.shape[1] != 2 or len(points) < 3 or scale.shape != (2,)
            or not np.isfinite(points).all() or not np.isfinite(scale).all() or np.any(scale <= 0)):
        return False
    normalized = points / scale
    low, high = normalized.min(axis=0), normalized.max(axis=0)
    span = high - low
    box_area = float(np.prod(span))
    hull_area = float(cv2.contourArea(cv2.convexHull(normalized.astype(np.float32))))
    hull_ratio = min(1., max(0., hull_area / box_area)) if box_area > 0 else 0.
    occupied = len({tuple(point > (low + high) / 2) for point in normalized})
    hull = cv2.convexHull(points.astype(np.float32)).reshape(-1, 2).astype(float)
    width, diameter = 0., 0.
    if len(hull) >= 3:
        edges = np.roll(hull, -1, axis=0) - hull
        lengths = np.linalg.norm(edges, axis=1)
        if np.all(lengths > 1e-12):
            normals = np.c_[-edges[:, 1], edges[:, 0]] / lengths[:, None]
            width = float(np.min(np.ptp(hull @ normals.T, axis=0)))
            diameter = float(np.max(np.linalg.norm(hull[:, None] - hull, axis=2)))
    width_ratio = width / diameter if diameter > 1e-12 else 0.
    if metrics is not None:
        metrics.update(hull_frame_area=round(hull_area, 6), hull_bbox_ratio=round(hull_ratio, 6), support_cells=occupied,
                       min_width_diagonal=round(width, 6), diameter_diagonal=round(diameter, 6),
                       width_diameter_ratio=round(width_ratio, 6))
    return bool(hull_area >= 1 / 64 and hull_ratio >= .25 and occupied >= 3 and width_ratio >= .10)


def _similarity_least_squares(source, target):
    source_center, target_center = source.mean(axis=0), target.mean(axis=0)
    centered, expected = source - source_center, target - target_center
    denominator = float(np.sum(centered * centered))
    if denominator <= 1e-12:
        return None
    a = float(np.sum(centered * expected) / denominator)
    b = float(np.sum(centered[:, 0] * expected[:, 1] - centered[:, 1] * expected[:, 0]) / denominator)
    linear = np.array([[a, -b], [b, a]])
    return np.c_[linear, target_center - linear @ source_center]


def _spatial_holdout(source, target):
    """Check every occupied spatial group, conditional on the RANSAC consensus.

    This measures spatial stability, not independent statistical validation or
    the behaviour of unobserved bent paper. No heldout point is discarded.
    """
    source, target = np.asarray(source, dtype=float), np.asarray(target, dtype=float)
    midpoint = (source.min(axis=0) + source.max(axis=0)) / 2
    labels = (source[:, 0] > midpoint[0]).astype(int) + 2 * (source[:, 1] > midpoint[1]).astype(int)
    counts = np.bincount(labels, minlength=4)
    groups = np.flatnonzero(counts)
    evidence = {'holdout_groups': len(groups), 'holdout_min_training': int(len(source) - counts.max()),
                'holdout_cell_counts': counts.tolist()}
    if len(groups) < 3 or evidence['holdout_min_training'] < 24:
        return False, {**evidence, 'status': 'holdout_budget_insufficient'}
    worst_p90, worst_max = 0., 0.
    for group in groups:
        selected = labels != group
        matrix = _similarity_least_squares(source[selected], target[selected])
        if matrix is None or not np.isfinite(matrix).all():
            return False, {**evidence, 'status': 'holdout_unstable'}
        fold_scale = hypot(matrix[0, 0], matrix[1, 0])
        if (not .9 <= fold_scale <= 1.1 or abs(degrees(atan2(matrix[1, 0], matrix[0, 0]))) > 5
                or np.linalg.norm(matrix[:, 2]) > .08):
            return False, {**evidence, 'status': 'holdout_unstable'}
        residuals = np.linalg.norm(source[~selected] @ matrix[:, :2].T + matrix[:, 2] - target[~selected], axis=1)
        worst_p90 = max(worst_p90, float(np.quantile(residuals, .9)))
        worst_max = max(worst_max, float(residuals.max()))
    evidence.update(holdout_p90=round(worst_p90, 6), holdout_max=round(worst_max, 6))
    if worst_p90 > .003 or worst_max > .005:
        return False, {**evidence, 'status': 'holdout_unstable'}
    return True, evidence


def extract_landmarks(image, frame, diagnostics=None):
    """Decode exact validated bytes once; retain only bounded ink descriptors."""
    if diagnostics is not None:
        diagnostics.clear()
        diagnostics.update(method=METHOD, status='unavailable', reason='geometry')

    def report(reason, **counts):
        if diagnostics is not None:
            diagnostics.update(reason=reason, status='ready' if reason == 'ready' else 'unavailable', **counts)

    def spread_counts(points, prefix):
        return {prefix + '_span': np.round(np.ptp(points, axis=0), 4).tolist(),
                prefix + '_quadrants': len({tuple(point > .5) for point in points})}

    try:
        if frame is None:
            return None
        if sha256(image).hexdigest() != frame['frame_sha256']:
            report('sha')
            return None
        lines = _usable_text(frame)
        report('no_text', line_count=len(frame['lines']),
               high_confidence_lines=sum(line['confidence'] >= .9 for line in frame['lines']), usable_lines=len(lines))
        if len(lines) < 6:
            return None
        centers = np.asarray([np.mean(line['original_polygon'], axis=0) for line in lines])
        glyphs = np.asarray([line['original_polygon'] for line in lines]).reshape(-1, 2)
        frame_scale = _scale(frame)
        text_support = {}
        supported = _registration_support(glyphs * frame_scale, frame_scale, metrics=text_support)
        report('text_spread', **spread_counts(centers, 'text'), text_support_basis='glyph_polygons',
               text_support_span=np.round(np.ptp(glyphs, axis=0), 4).tolist(),
               **{'text_' + key: value for key, value in text_support.items()})
        if not supported:
            return None
        gray = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_GRAYSCALE)
        width, height = (int(value) + 1 for value in frame['frame_size'])
        report('shape', expected_frame_size=[width, height],
               decoded_frame_size=[gray.shape[1], gray.shape[0]] if gray is not None else None)
        if gray is None or gray.shape != (height, width):
            return None
        brightness, contrast = float(gray.mean()), float(gray.std())
        report('dark', brightness=round(brightness, 1), contrast=round(contrast, 1))
        if brightness < 20:
            return None
        factor = min(1., 1920 / max(width, height))
        if factor < 1:
            gray = cv2.resize(gray, (round(width * factor), round(height * factor)), interpolation=cv2.INTER_AREA)
        lighting = estimate_page_lighting(gray)
        if contrast < 7 and lighting is None:
            return None
        if lighting is not None:
            gray = compensate_lighting(gray, lighting)
        h, w = gray.shape
        mask = np.zeros_like(gray)
        for line in lines:
            polygon = np.rint(np.asarray(line['original_polygon']) * (w - 1, h - 1)).astype(np.int32)
            cv2.fillConvexPoly(mask, polygon, 255)
        mask = cv2.dilate(mask, np.ones((5, 5), np.uint8))
        points, descriptors = cv2.ORB_create(nfeatures=2500, edgeThreshold=15, fastThreshold=12).detectAndCompute(gray, mask)
        report('keypoints', raw_keypoints=len(points) if points is not None else 0)
        if descriptors is None or points is None or len(points) < 64:
            return None
        # Bound density as well as total memory: one detailed digit is not a page.
        cells, chosen = {}, []
        for index in sorted(range(len(points)), key=lambda n: -points[n].response):
            cell = (int(points[index].pt[0] * 4 / w), int(points[index].pt[1] * 4 / h))
            if cells.get(cell, 0) < 96:
                cells[cell] = cells.get(cell, 0) + 1
                chosen.append(index)
        locations = np.asarray([points[index].pt for index in chosen], dtype=np.float32) / (w - 1, h - 1)
        landmark_support = {}
        supported = _registration_support(locations * frame_scale, frame_scale, metrics=landmark_support)
        report('landmark_spread', bounded_keypoints=len(chosen), **spread_counts(locations, 'landmark'),
               **{'landmark_' + key: value for key, value in landmark_support.items()})
        if len(chosen) < 64 or not supported:
            return None
        report('ready')
        return Landmarks(frame['frame_sha256'], locations.astype(np.float32), descriptors[chosen].copy())
    except cv2.error as error:
        # Never serialize OpenCV's message, which can contain input/private text.
        code = getattr(error, 'code', None)
        report('opencv_error', error_code='CV_OPERATION_FAILED',
               opencv_code=code if type(code) is int and -1_000_000 <= code <= 1_000_000 else None)
        return None
    except (ValueError, TypeError, KeyError, IndexError, OverflowError):
        report('geometry')
        return None


def _text_evidence(anchor, frame, matrix, diagnostics=None):
    """Digits may establish identity, but labels and shared form headers cannot."""
    # Single digits/operators may be fragments of one arithmetic reading. They
    # participate in exact split/join checks but cannot alone prove identity.
    fixed = [line for line in anchor['lines'] if line['confidence'] >= .9 and not _TEMPLATE.match(_text_key(line['text']))]
    mapped, unmapped = partition_registered_lines(frame, anchor=anchor, matrix=matrix)
    moving = [line for line in mapped if line['confidence'] >= .9 and not _TEMPLATE.match(_text_key(line['text']))]
    if diagnostics is not None:
        diagnostics.update(content_conflict_count=0, mapped_line_count=len(mapped), unmapped_line_count=len(unmapped))
    if not fixed or not moving:
        return False, False
    target = np.asarray([line['original_polygon'] for line in fixed])
    original = np.asarray([line['original_polygon'] for line in moving])
    aligned = ((original * _scale(frame)) @ matrix[:, :2].T + matrix[:, 2]) / _scale(anchor)
    previous = [{**line, 'canonical_polygon': polygon.tolist()} for line, polygon in zip(fixed, target)]
    # Keep the original independent-text distance calculation. The partition
    # determines admissibility; its tolerated edge clipping must not make an
    # otherwise nonmatching group closer to a reference label.
    incoming = [{**line, 'canonical_polygon': polygon.tolist()} for line, polygon in zip(moving, aligned)]
    accepted, keys, conflicts, fixed_glyphs, moving_glyphs, fixed_groups = [], set(), [], [], [], []
    for group in compare_text_overlap(previous, incoming):
        if group.identity_key is not None and sum(char.isalnum() for char in group.identity_key) >= 2:
            accepted.append(group.center)
            keys.add(group.identity_key)
            fixed_glyphs.extend(previous[n]['canonical_polygon'] for n in group.replaced_old)
            moving_glyphs.extend(incoming[n]['canonical_polygon'] for n in group.matched_new)
            fixed_groups.append([previous[n]['canonical_polygon'] for n in group.replaced_old])
        if group.broad_conflict:
            conflicts.extend(group.conflict_centers)
    broad_conflict = (len(conflicts) >= 3 and _spread(np.asarray(conflicts), np.ones(2), min_quadrants=2, span=0)
                      and np.ptp(conflicts, axis=0).max() >= .22)
    character_count = len({char for key in keys for char in key if char.isalnum()})
    coverage = []
    for polygons in (fixed_glyphs, moving_glyphs):
        points = np.asarray(polygons).reshape(-1, 2) if polygons else np.empty((0, 2))
        supported = bool(len(points) and np.all(np.ptp(points, axis=0) >= .20)
                         and _registration_support(points * _scale(anchor), _scale(anchor)))
        coverage.append(supported)
    crossline_span, typical_height = 0., 0.
    if fixed_glyphs and accepted:
        polygons = np.asarray(fixed_glyphs) * _scale(anchor)
        edges = polygons[:, 1] - polygons[:, 0]
        lengths = np.linalg.norm(edges, axis=1)
        if np.all(lengths > 1e-12):
            directions = edges / lengths[:, None]
            _, vectors = np.linalg.eigh(directions.T @ directions)
            baseline = vectors[:, -1]
            normal = np.array([-baseline[1], baseline[0]])
            # Polygon bottom edges approximate each text baseline. Centres
            # would misclassify a single mixed-font headline as several rows.
            row_positions = [float(np.median(((np.asarray(group) * _scale(anchor))[:, 2:4].mean(axis=1)) @ normal))
                             for group in fixed_groups]
            crossline_span = float(np.ptp(row_positions))
            typical_height = float(np.median(np.ptp(polygons @ normal, axis=1)))
    multiline = typical_height > 0 and crossline_span >= typical_height
    consistent = len(accepted) >= 6 and len(keys) >= 4 and character_count >= 4 and all(coverage) and multiline
    if diagnostics is not None:
        diagnostics['content_conflict_count'] = min(300, len(conflicts))
        diagnostics.update(agreement_groups=min(300, len(accepted)), agreement_keys=min(300, len(keys)),
                           agreement_characters=min(4096, character_count), agreement_coverage=all(coverage),
                           agreement_multiline=multiline, agreement_crossline_span=round(crossline_span, 6),
                           agreement_typical_height=round(typical_height, 6))
    return bool(consistent), bool(broad_conflict)


def _body_readings(frame, matrix=None, scale=None):
    readings = []
    frame_scale = _scale(frame)
    if scale is None:
        scale = frame_scale
    for line in frame['lines']:
        if line['confidence'] < .9:
            continue
        key = _text_key(line['text'])
        if not key or _TEMPLATE.match(key):
            continue
        polygon = np.asarray(line['original_polygon']) * frame_scale
        if matrix is not None:
            polygon = polygon @ matrix[:, :2].T + matrix[:, 2]
        readings.append((key, polygon / scale))
    return readings


def _inside_unchanged_division_exercise(low, high, labels, dividends, divisors):
    """Check the result slot beside a divisor under a numbered, unchanged dividend."""
    x, middle = low[0], (low[1] + high[1]) / 2
    height = high[1] - low[1]
    above = [(a, b) for a, b in dividends if abs(x - a[0]) <= .65 * height
             and .85 * height <= middle - (a[1] + b[1]) / 2 <= 2.2 * height]
    left = [(a, b) for a, b in divisors if .1 * height <= x - b[0] <= 4 * height
            and abs(middle - (a[1] + b[1]) / 2) <= .45 * height]
    if len(above) != 1 or len(left) != 1:
        return False
    dividend_low, dividend_high = above[0]
    divisor_low, _ = left[0]
    dividend_middle = (dividend_low[1] + dividend_high[1]) / 2
    return sum(abs(a[0] - divisor_low[0]) <= .65 * height
               and abs((a[1] + b[1]) / 2 - dividend_middle) <= .45 * height
               for a, b in labels) == 1


def _incompatible_readings(previous, current):
    """Veto spatially separate substitutions on copied forms with shared body text.

    Compare only reciprocal, similarly sized regions. A larger OCR region
    spanning unchanged smaller rows is ambiguous, not a confirmed substitution.
    Text resemblance here can only suppress a veto; it cannot establish identity.
    """
    if not previous or not current:
        return False
    old, new = (np.asarray([polygon for _, polygon in rows]) for rows in (previous, current))
    old_low, old_high, new_low, new_high = old.min(1), old.max(1), new.min(1), new.max(1)
    overlap = np.prod(np.maximum(0, np.minimum(new_high[:, None], old_high) - np.maximum(new_low[:, None], old_low)), axis=2)
    union = np.prod(new_high - new_low, axis=1)[:, None] + np.prod(old_high - old_low, axis=1) - overlap
    iou = overlap / np.maximum(union, 1e-12)
    old_best = iou.argmax(axis=0)
    new_best = iou.argmax(axis=1)
    labels, dividends, divisors = [], [], []
    for n, o in enumerate(new_best):
        text = current[n][0]
        if old_best[o] != n or iou[n, o] < .85 or previous[o][0] != text:
            continue
        if re.fullmatch(r'\d{1,3}[.．、]', text):
            labels.append((new_low[n], new_high[n]))
        elif text.isdecimal():
            dividends.append((new_low[n], new_high[n]))
        elif re.fullmatch(r'[/÷]\s*\d+', text):
            divisors.append((new_low[n], new_high[n]))
    agreeing_rows = np.array([i for i, j in enumerate(new_best)
                              if iou[i, j] >= .60 and previous[j][0] == current[i][0]
                              and sum(c.isalnum() for c in current[i][0]) >= 8], dtype=int)
    disputed = []
    for n, o in enumerate(new_best):
        if old_best[o] != n or iou[n, o] < .60:
            continue
        left, right = previous[o][0], current[n][0]
        if left == right:
            continue
        # Several answer edits on one page must retain both source readings.
        # Only waive the form-substitution veto for this local, unchanged
        # arithmetic layout; the independent visual/text identity is still required.
        if (left.isdecimal() and right.isdecimal()
                and _inside_unchanged_division_exercise(new_low[n], new_high[n], labels, dividends, divisors)
                and _inside_unchanged_division_exercise(old_low[o], old_high[o], labels, dividends, divisors)):
            continue
        if len(agreeing_rows) >= 2:
            # A paragraph-sized duplicate OCR box spanning several agreed
            # source lines cannot independently contradict those same rows.
            covered = overlap[agreeing_rows, o] / np.maximum(1e-12, np.prod((new_high - new_low)[agreeing_rows], axis=1))
            if np.count_nonzero(covered >= .85) >= 2:
                continue
        # Common stems on two worksheets can differ only in their numbers.
        # OCR splits/joins and a local correction can still be kept as alternatives.
        left_grams = {left[i:i + 3] for i in range(len(left) - 2)}
        right_grams = {right[i:i + 3] for i in range(len(right) - 2)}
        if min(len(left_grams), len(right_grams)) >= 3:
            related = len(left_grams & right_grams) >= .35 * min(len(left_grams), len(right_grams))
            numerical_change = (any(c.isdigit() for c in left) and any(c.isdigit() for c in right)
                                and ''.join(c for c in left if not c.isdigit()) == ''.join(c for c in right if not c.isdigit()))
            if related and not numerical_change:
                continue
        elif not (left.isdecimal() and right.isdecimal()):
            continue
        center = new[n].mean(0)
        if any(np.linalg.norm(center - other) >= .15 for other in disputed):
            return True
        disputed.append(center)
    return False


def _body_corroboration(previous, current, scale, diagnostics):
    """Test an image-only transform on unique, substantial OCR lines held out of its fit."""
    by_key = []
    totals = []
    for rows in (previous, current):
        counts = Counter(key for key, _ in rows)
        totals.append(sum(sum(c.isalnum() for c in key) for key, _ in rows))
        by_key.append({key: polygon for key, polygon in rows if counts[key] == 1
                       and sum(c.isalnum() for c in key) >= 8
                       and len({c.casefold() for c in key if c.isalnum()}) >= 4})
    fixed, moving = by_key
    shared = sorted(fixed.keys() & moving.keys())
    accepted = [k for k in shared if np.linalg.norm((fixed[k].mean(0) - moving[k].mean(0)) * scale) <= .006
                and np.max(np.linalg.norm((fixed[k] - moving[k]) * scale, axis=1)) <= .020]
    amount = sum(sum(c.isalnum() for c in k) for k in accepted)
    coverage = amount / max(1, *totals)
    diagnostics.update(body_agreement_lines=len(accepted), body_agreement_characters=amount,
                       body_agreement_fraction=round(coverage, 4))
    if len(accepted) < 6 or len(accepted) < .75 * len(shared) or amount < 80 or coverage < .45:
        return False
    for collection in by_key:
        shapes = np.asarray([collection[k] for k in accepted]) * scale
        if not _registration_support(shapes.reshape(-1, 2), scale):
            return False
        directions = shapes[:, 1] - shapes[:, 0]
        lengths = np.linalg.norm(directions, axis=1)
        if np.any(lengths <= 1e-12):
            return False
        _, axes = np.linalg.eigh((directions / lengths[:, None]).T @ (directions / lengths[:, None]))
        normal = np.array([-axes[1, -1], axes[0, -1]])
        rows = shapes.mean(1) @ normal
        depth = np.ptp(rows)
        if depth < max(.07, 3 * np.median(np.ptp(shapes @ normal, axis=1))):
            return False
        if len(set(np.minimum(2, ((rows - rows.min()) / depth * 3).astype(int)))) < 3:
            return False
    return True


def register(anchor, frame, fixed, moving):
    """Return a checked transform or an unconfirmed-content boundary; no warp."""
    if fixed is None or moving is None:
        evidence = {'method': METHOD, 'status': 'landmarks_unavailable'} if fixed is not None else None
        return None, False, evidence
    if fixed.frame_sha256 != anchor['frame_sha256'] or moving.frame_sha256 != frame['frame_sha256']:
        return None, False, None
    anchor_scale, incoming_scale = _scale(anchor), _scale(frame)
    if abs((incoming_scale[0] / incoming_scale[1]) / (anchor_scale[0] / anchor_scale[1]) - 1) > .05:
        return None, False, None
    try:
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        forward = matcher.knnMatch(moving.descriptors, fixed.descriptors, k=2)
        backward = matcher.knnMatch(fixed.descriptors, moving.descriptors, k=2)
        reverse = {pair[0].queryIdx: pair[0].trainIdx for pair in backward
                   if len(pair) == 2 and pair[0].distance < .72 * pair[1].distance}
        matches = [pair[0] for pair in forward if len(pair) == 2 and pair[0].distance < .72 * pair[1].distance
                   and reverse.get(pair[0].trainIdx) == pair[0].queryIdx]
        if len(matches) < 32:
            return None, False, {'method': METHOD, 'status': 'insufficient_matches', 'matches': len(matches)}
        source = np.asarray([moving.points[m.queryIdx] * incoming_scale for m in matches], dtype=np.float32)
        target = np.asarray([fixed.points[m.trainIdx] * anchor_scale for m in matches], dtype=np.float32)
        matrix, mask = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC,
            ransacReprojThreshold=.003, maxIters=1000, confidence=.999, refineIters=10)
        if matrix is None or mask is None or not np.isfinite(matrix).all():
            return None, False, None
        inliers = mask.ravel().astype(bool)
        weak_consensus = inliers.mean() < .65
        # A weaker ratio is only a candidate for the separate, stricter
        # body-text corroboration below; it cannot use the usual text shortcut.
        if inliers.sum() < 24 or (weak_consensus and (inliers.sum() < 72 or inliers.mean() < .55)):
            return None, False, {'method': METHOD, 'status': 'insufficient_inliers',
                                 'matches': len(matches), 'inliers': int(inliers.sum())}
        residuals = np.linalg.norm(source @ matrix[:, :2].T + matrix[:, 2] - target, axis=1)[inliers]
        scale = hypot(matrix[0, 0], matrix[1, 0])
        angle = abs(degrees(atan2(matrix[1, 0], matrix[0, 0])))
        # The affine offset is motion at the upper-left corner. Rotation or
        # zoom about the sheet centre adds an offset there even on a fixed desk.
        # Bound centre motion and rotation independently in frame-diagonal units.
        centre_motion = np.linalg.norm(matrix[:, :2] @ (incoming_scale / 2) + matrix[:, 2] - anchor_scale / 2)
        pose = {'centre_motion_diagonal': round(float(centre_motion), 5),
                'rotation_degrees': round(angle, 3), 'linear_scale': round(scale, 5)}
        if not .9 <= scale <= 1.1 or angle > 5 or centre_motion > .08:
            return None, False, {'method': METHOD, 'status': 'pose_outside_limits', **pose}
        if (np.quantile(residuals, .9) > .003 or residuals.max() > .005
                or not _registration_support(source[inliers], incoming_scale)
                or not _registration_support(target[inliers], anchor_scale)):
            return None, False, None
        corners = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=float)
        transformed = ((corners * incoming_scale) @ matrix[:, :2].T + matrix[:, 2]) / anchor_scale
        intersection = reference_overlap(transformed)
        if intersection < .80:
            return None, False, None
        stable, holdout = _spatial_holdout(source[inliers] - incoming_scale / 2, target[inliers] - anchor_scale / 2)
        if not stable:
            return None, False, {'method': METHOD, **holdout}
        content = {}
        consistent, conflict = _text_evidence(anchor, frame, matrix, diagnostics=content)
        previous = _body_readings(anchor, scale=anchor_scale)
        current = _body_readings(frame, matrix, anchor_scale)
        # Two distinct printed passages/numeric fields replaced at the same
        # locations defeat apparent identity from the rest of a common form.
        incompatible = _incompatible_readings(previous, current)
        if weak_consensus or not consistent:
            # Geometry is established solely by pixels (including all normal
            # spatial holdouts). Test that transform against exact OCR text;
            # a guessed alignment from shared text cannot enter this path.
            precise = (inliers.sum() >= 72 and np.quantile(residuals, .9) <= .0015
                       and holdout['holdout_p90'] <= .002 and holdout['holdout_max'] <= .003)
            consistent = precise and _body_corroboration(previous, current, anchor_scale, content)
        if incompatible:
            consistent, conflict = False, True
        stats = {'method': METHOD, 'anchor_frame_sha256': fixed.frame_sha256,
                 'source_frame_sha256': moving.frame_sha256, 'inliers': int(inliers.sum()),
                 'matches': len(matches), 'p90_residual': round(float(np.quantile(residuals, .9)), 6),
                 'status': 'verified' if consistent else 'conflicting_page' if conflict else 'text_identity_unconfirmed',
                 **pose, **holdout, **content}
        # The geometry and independent unchanged text establish a usable
        # coordinate registration, not immutable page content. Preserve edits
        # as competing readings; physical boundaries belong to the source/page
        # token lifecycle. With no independent agreement, remain separate.
        return (matrix if consistent else None), bool(conflict and not consistent), stats
    except (cv2.error, ValueError, TypeError, OverflowError):
        return None, False, None
