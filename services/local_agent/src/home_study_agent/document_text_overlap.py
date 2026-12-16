"""Compare physical OCR regions, including exact arithmetic split/join readings.

Only arithmetic operator whitespace is optional. Digits, operators, word
boundaries and unobserved fragments are never supplied or corrected here.
"""
from dataclasses import dataclass
import re
from unicodedata import normalize

import cv2
import numpy as np


_MATH = re.compile(r'^[\d\s+\-−×*÷/=<>≤≥≠:：.．,，()（）\[\]{}%％²³]+$')
_OPERATOR_SPACE = re.compile(r'\s*([+\-−×*÷/=<>≤≥≠:：])\s*')
_OPERATORS = frozenset('+-−×*÷/=<>≤≥≠:：')
_HALFWIDTH_MATH = str.maketrans('０１２３４５６７８９＋－＝＊／＜＞％．（）', '0123456789+-=*/<>%.()')


def _piece(text):
    original = ' '.join(normalize('NFC', text).split())
    # Fold width only for arithmetic comparison. NFKC would turn ² into 2.
    folded = original.translate(_HALFWIDTH_MATH)
    return folded if _MATH.fullmatch(folded) else original


def text_key(text):
    key = _piece(text)
    return _OPERATOR_SPACE.sub(r'\1', key) if _MATH.fullmatch(key) else key


def _bounds(lines):
    polygons = np.asarray([line['canonical_polygon'] for line in lines], dtype=float)
    return polygons.min(axis=1), polygons.max(axis=1)


def _extent(low, high, indices):
    return low[indices].min(axis=0), high[indices].max(axis=0)


def _complete_extent(old, new):
    overlap = np.maximum(np.minimum(old[1], new[1]) - np.maximum(old[0], new[0]), 0)
    larger = np.maximum(old[1] - old[0], new[1] - new[0])
    return bool(np.all(overlap >= larger * (.8, .5)))


def _math_reading(lines, low, high, indices):
    """Only one horizontally ordered line can be an exact arithmetic tiling."""
    ordered = sorted(indices, key=lambda n: (low[n, 0], low[n, 1]))
    pieces = [_piece(lines[n]['text']) for n in ordered]
    if not all(_MATH.fullmatch(piece) for piece in pieces):
        return None
    if len(ordered) > 1:
        heights = high[ordered, 1] - low[ordered, 1]
        centers = (high[ordered, 1] + low[ordered, 1]) / 2
        if np.ptp(centers) > np.median(heights) * .5:
            return None
        for left, right in zip(ordered, ordered[1:]):
            widths = high[[left, right], 0] - low[[left, right], 0]
            # Large overlap is an alternative reading, not adjacent fragments.
            if high[left, 0] - low[right, 0] > min(widths) * .25:
                return None
    joined = pieces[0]
    for piece in pieces[1:]:
        # A detector boundary between digits cannot prove the absence of a
        # space. Only an explicitly observed operator permits a tight join.
        separator = '' if joined[-1] in _OPERATORS or piece[0] in _OPERATORS else ' '
        joined += separator + piece
    return text_key(joined)


def _complete_equation(text):
    key = text_key(text)
    if not _MATH.fullmatch(key) or key.count('=') > 1:
        return False
    number = r'[+\-−]?\d+(?:[.．]\d+)?'
    expression = number + r'(?:[+\-−×*÷/]' + number + r')*'
    if '=' in key:
        left, right = key.split('=')
        return bool(re.fullmatch(expression, left) and re.fullmatch(expression, right))
    return bool(re.fullmatch(expression, key) and re.search(r'\d[+\-−×*÷/]'+number, key))


@dataclass(frozen=True)
class Overlap:
    replaced_old: frozenset
    conflicting_old: frozenset
    conflicting_new: frozenset
    identity_key: object
    center: tuple
    broad_conflict: bool
    conflict_centers: tuple
    matched_new: frozenset


def _convex_intersection(subject, clip):
    """Clip a convex OCR polygon against each half-plane of a CCW hull.

    Coordinates are normalized to a page. OpenCV's float intersection can
    lose most of a thin, almost coincident line at this scale. Use Python
    doubles after the hull and keep the actual oblique edges.
    """
    points = subject
    x0, y0 = clip[-1]
    for x1, y1 in clip:
        dx, dy = x1 - x0, y1 - y0
        clipped = []
        x, y = points[-1]
        last = dx * (y - y0) - dy * (x - x0)
        for u, v in points:
            side = dx * (v - y0) - dy * (u - x0)
            if (side < 0) != (last < 0):
                t = last / (last - side)
                clipped.append((x + t * (u - x), y + t * (v - y)))
            if side >= 0:
                clipped.append((u, v))
            x, y, last = u, v, side
        if len(clipped) < 3:
            return 0.
        points, x0, y0 = clipped, x1, y1
    x, y = points[0]
    return .5 * abs(sum((u-x)*(b-y) - (v-y)*(a-x)
                       for (u, v), (a, b) in zip(points[1:], points[2:])))


def polygon_intersections(previous, incoming):
    """Measure actual OCR quadrilaterals, including oblique printed lines."""
    old, new = (np.asarray([r['canonical_polygon'] for r in rows], dtype=np.float32) for rows in (previous, incoming))
    old_polygons, new_polygons = ([cv2.convexHull(p) for p in shapes] for shapes in (old, new))
    old_areas, new_areas = (np.asarray([cv2.contourArea(p) for p in shapes]) for shapes in (old_polygons, new_polygons))
    box_overlap = (np.minimum(new.max(1)[:, None], old.max(1)) > np.maximum(new.min(1)[:, None], old.min(1))).all(2)
    intersections = np.zeros((len(new), len(old)))
    old_points, new_points = ([p.reshape(-1, 2).tolist() for p in polygons]
                              for polygons in (old_polygons, new_polygons))
    for n, o in zip(*np.nonzero(box_overlap)):
        limit = min(old_areas[o], new_areas[n])
        if limit > 0:
            intersections[n, o] = min(limit, _convex_intersection(new_points[n], old_points[o]))
    return intersections, old_areas, new_areas


def compare(previous, incoming):
    """Return one decision per bipartite physical-overlap component."""
    if not previous or not incoming:
        return []
    old_low, old_high = _bounds(previous)
    new_low, new_high = _bounds(incoming)
    intersection, old_areas, new_areas = polygon_intersections(previous, incoming)
    smaller = np.minimum(new_areas[:, None], old_areas)
    overlaps = (smaller > 0) & (intersection >= .52 * smaller)
    old_keys, new_keys = [text_key(line['text']) for line in previous], [text_key(line['text']) for line in incoming]
    parent = list(range(len(previous) + len(incoming)))
    def find(n):
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n
    for new, old in zip(*np.nonzero(overlaps)):
        parent[find(len(previous) + int(new))] = find(int(old))
    components = {}
    for new, old in zip(*np.nonzero(overlaps)):
        old_set, new_set = components.setdefault(find(int(old)), (set(), set()))
        old_set.add(int(old))
        new_set.add(int(new))
    decisions = []
    for old_set, new_set in components.values():
        old_indices, new_indices = sorted(old_set), sorted(new_set)
        replaced, matched_new = set(), set()
        for new in new_indices:
            same = [old for old in old_indices if overlaps[new, old] and new_keys[new] == old_keys[old] and old not in replaced]
            if same:
                replaced.add(max(same, key=lambda old: intersection[new, old]))
                matched_new.add(new)
        identity = None
        new_math = _math_reading(incoming, new_low, new_high, new_indices)
        # Historical alternatives from different source frames must never be
        # concatenated into an invented old equation.
        sources = {}
        for old in old_indices:
            sources.setdefault(previous[old].get('preview_id'), []).append(old)
        if new_math is not None:
            for indices in sources.values():
                if (_math_reading(previous, old_low, old_high, indices) == new_math
                        and _complete_extent(_extent(old_low, old_high, indices), _extent(new_low, new_high, new_indices))):
                    replaced.update(indices)
                    matched_new.update(new_indices)
                    identity = new_math
        if identity is None and len(new_indices) == 1 and matched_new:
            identity = new_keys[new_indices[0]]
        conflicts = old_set - replaced
        conflicting_new = {new for new in new_indices if any(overlaps[new, old] for old in conflicts)}
        old_extent, new_extent = _extent(old_low, old_high, old_indices), _extent(new_low, new_high, new_indices)
        center = (np.minimum(old_extent[0], new_extent[0]) + np.maximum(old_extent[1], new_extent[1])) / 2
        reliable = [new for new in sorted(conflicting_new) if incoming[new]['confidence'] >= .9
                    and any(previous[old]['confidence'] >= .9 and overlaps[new, old] for old in conflicts)]
        math_only = all(_MATH.fullmatch(' '.join(normalize('NFC', line['text']).split()))
                        for line in [*(previous[n] for n in old_indices), *(incoming[n] for n in new_indices)])
        conflict_centers = []
        if math_only:
            equations = [new for new in reliable if _complete_equation(incoming[new]['text'])]
            # A wide old detector box must not hide several independent, fully
            # observed changed equations. Numeric fragments are not equations.
            independent = []
            for new in equations:
                if all(np.any(np.minimum(new_high[new], new_high[other]) <= np.maximum(new_low[new], new_low[other]))
                       for other in independent):
                    independent.append(new)
            if len(independent) > 1:
                conflict_centers = [tuple((new_low[n] + new_high[n]) / 2) for n in independent]
            elif reliable and _complete_extent(old_extent, new_extent):
                conflict_centers = [tuple(center)]
        else:
            # Preserve word/line semantics outside arithmetic: no concatenation
            # and the existing per-observed-region contradiction accounting.
            conflict_centers = [tuple((new_low[n] + new_high[n]) / 2) for n in reliable]
        decisions.append(Overlap(frozenset(replaced), frozenset(conflicts), frozenset(conflicting_new),
                                 identity, tuple(center), bool(conflict_centers), tuple(conflict_centers), frozenset(matched_new)))
    return decisions
