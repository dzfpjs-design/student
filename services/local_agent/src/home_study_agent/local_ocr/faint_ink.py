"""Bounded contrast recovery for visible strokes, without inventing missing page content."""
import cv2
import numpy as np


def faint_ink_centers(gray, *, underexposed=False):
    scale = min(1., (960 if underexposed else 800) / max(gray.shape))
    sample = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    kernel = 21 if underexposed else 17
    background = cv2.morphologyEx(sample, cv2.MORPH_CLOSE, np.ones((kernel, kernel), np.uint8))
    residual = cv2.subtract(background, sample)
    noise = float(np.median(cv2.absdiff(sample, cv2.medianBlur(sample, 3))))
    threshold = max(3, int(3 * noise + 1))
    if underexposed:
        # Under a desk lamp the darker half may have no pixels above 35.
        # Look for rows of ink before a global threshold crops that half off.
        threshold = max(3, int(4 * noise + 2))
        visible = (residual >= threshold) & (background >= 10) & (background < 65)
    else:
        visible = (residual >= threshold) & (background >= 35)
    none = np.empty((0, 2), dtype=np.float32)
    if threshold > 16 or not visible.any() or np.count_nonzero(visible) > sample.size * .20:
        return none
    _, labels, stats, centers = cv2.connectedComponentsWithStats(visible.astype(np.uint8), 8)
    # Saturated/dark print is already handled by normal recognition. Also reject
    # solitary flecks and outline boundaries: only groups of letter-sized marks
    # following a common text row can veto a crop or justify a re-read.
    if len(stats) > 12000:
        return none
    x, y, width, height, area = stats[1:].T
    if underexposed:
        glyphs = ((area >= 6) & (width >= 2) & (height >= 2)
                  & (height < sample.shape[0] * .15) & (width < sample.shape[1] * .15))
    else:
        peaks = np.zeros(len(stats), np.uint8)
        np.maximum.at(peaks, labels[visible], residual[visible])
        glyphs = ((area >= 4) & (width >= 2) & (height >= 3) & (height < sample.shape[0] * .09)
                  & (width < sample.shape[1] * .12) & (peaks[1:] <= 24))
    if np.count_nonzero(glyphs) < 4:
        return none
    glyph_labels = np.flatnonzero(glyphs) + 1
    if underexposed:
        # Reject a single shadow edge, black frames and random sensor noise.
        # Orientation is unknown until recognition, so test both axes.
        marks = np.r_[False, glyphs][labels].astype(np.uint8)
        points = centers[glyph_labels]
        xy = points.astype(int)
        for vertical in (False, True):
            kernel = np.ones((23, 5) if vertical else (5, 23), np.uint8)
            _, bands, sizes, _ = cv2.connectedComponentsWithStats(cv2.dilate(marks, kernel), 8)
            membership = bands[xy[:, 1], xy[:, 0]]
            counts = np.bincount(membership, minlength=len(sizes))
            along, across = sizes[:, (3, 2) if vertical else (2, 3)].T
            rows = (counts >= 3) & (along >= 3 * across) & (along >= 50) & (across >= 7)
            rows[0] = False
            if rows.sum() >= 2:
                return points[rows[membership]] * [gray.shape[1] / sample.shape[1], gray.shape[0] / sample.shape[0]]
        return none
    marks = np.zeros(sample.shape, np.uint8)
    for index in glyph_labels:
        left, top, w, h, _ = stats[index]
        marks[top:top+h, left:left+w] = 1
    joined = cv2.dilate(marks, np.ones((3, 15), np.uint8))
    _, bands, sizes, _ = cv2.connectedComponentsWithStats(joined, 8)
    centers = centers[glyph_labels]
    xy = centers.astype(int)
    membership = bands[xy[:, 1], xy[:, 0]]
    counts = np.bincount(membership, minlength=len(sizes))
    rows = (counts >= 4) & (sizes[:, cv2.CC_STAT_WIDTH] >= 3 * sizes[:, cv2.CC_STAT_HEIGHT])
    supported = centers[rows[membership]]
    return supported * [gray.shape[1] / sample.shape[1], gray.shape[0] / sample.shape[0]]


def contrast_view(gray):
    # A local closing estimates the shade of the paper behind thin strokes.
    # Compute the field at bounded resolution, then apply its gain to native
    # pixels. Ink in the image is the sole input; no resizing of text or inpainting.
    scale = min(1., 1200 / max(gray.shape))
    sample = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else gray
    field = cv2.morphologyEx(sample, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
    if scale < 1:
        field = cv2.resize(field, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR)
    levels = (235 - np.minimum(np.arange(256, dtype=np.uint16) * 13, 225)).astype(np.uint8)
    return cv2.cvtColor(cv2.LUT(cv2.subtract(field, gray), levels), cv2.COLOR_GRAY2BGR)


def covered(centers, box):
    left, top, width, height = box
    return ((centers[:, 0] >= left) & (centers[:, 0] <= left + width)
            & (centers[:, 1] >= top) & (centers[:, 1] <= top + height))


def complementary_lines(baseline, alternative, centers, bbox):
    accepted = []
    if len(baseline) + len(alternative) > 512:
        return accepted
    occupied = [box for line in baseline if (box := bbox(line))]
    candidates = [(line, bbox(line)) for line in alternative]
    for index, (line, box) in enumerate(candidates):
        if (not box or line.get('confidence', 0.) < .91
                or sum(ch.isalnum() for ch in str(line.get('text', ''))) < 2
                or np.count_nonzero(covered(centers, box)) < 4):
            continue
        x, y, w, h = box
        # Even a partial overlap can be a competing digit or a new segmentation.
        # An enhancement cannot overwrite or complete a baseline text reading.
        neighbors = [other for i, (_, other) in enumerate(candidates) if i != index and other]
        if any(min(x+w, a+aw) > max(x, a) and min(y+h, b+bh) > max(y, b)
               for a, b, aw, bh in [*occupied, *neighbors]):
            continue
        accepted.append(line)
    return accepted
