"""Locate disputed handwriting on the actual line and compare its ink with local reference marks."""
import re
from unicodedata import normalize

import cv2
import numpy as np


def _components(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    kernel = max(11, round(crop.shape[0] * .23) // 2 * 2 + 1)
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel)))
    strength = (background.astype(np.float32) - gray) / (background.astype(np.float32) + 1)
    for threshold in (.23, .30):
        _, labels, stats, _ = cv2.connectedComponentsWithStats(np.uint8(strength >= threshold), 8)
        yield labels, stats[1:].tolist()


def _glyph(components, center, line_height, *, narrow=False):
    labels, stats = components
    candidates = []
    for label, (x, y, width, height, area) in enumerate(stats, 1):
        if (not .25 * line_height < height < .92 * line_height or not 0 < y < y + height < line_height
                or not .045 * line_height <= width <= .65 * line_height or area < max(10, .005 * line_height**2)
                or narrow and width > .31 * height):
            continue
        distance = abs(x + width / 2 - center)
        if distance <= .18 * line_height:
            candidates.append((distance, label, x, y, width, height))
    candidates.sort()
    if not candidates or len(candidates) > 1 and candidates[1][0] - candidates[0][0] < .05 * line_height:
        return None
    _, label, x, y, width, height = candidates[0]
    mask = labels[y:y+height, x:x+width] == label
    foot = np.where(mask[-max(3, height // 8):])[1]
    mid = np.where(mask[height//4:height//2])[1]
    if not len(foot) or not len(mid):
        return None
    return height, float(np.ptp(foot)) / width, float(np.median(mid) - np.median(foot)) / width


def _matches_bracket(components, text, index, centers, height):
    # Two observed numeral exemplars on this line must have a broad base,
    # unlike both the disputed mark and the line's own closing unit bracket.
    if text[index] != '2' or not text.endswith(')'):
        return False
    disputed = _glyph(components, centers[index], height)
    bracket = _glyph(components, centers[-1], height)
    digits = [_glyph(components, centers[i], height) for i, ch in enumerate(text[:index]) if ch == '2']
    digits = [g for g in digits if g]
    return (disputed and bracket and len(digits) >= 2 and min(d[1] for d in digits) >= .80
            and max(disputed[1], bracket[1]) <= .52 and min(disputed[2], bracket[2]) > .23
            and abs(disputed[1] - bracket[1]) <= .24)


def _short_unit_mark(components, text, index, centers, height):
    if text[index] != '1':
        return False
    mark = _glyph(components, centers[index], height, narrow=True)
    digits = [_glyph(components, centers[i], height, narrow=True)
              for i, ch in enumerate(text[:text.rfind('(')]) if ch == '1']
    heights = [d[0] for d in digits if d and d[0] >= .55 * height]
    return mark and heights and mark[0] <= min(heights) * .58


def _separate_lower_mark(components, center, height):
    _, stats = components
    upper = []
    lower = []
    for x, y, w, h, area in stats:
        if abs(x + w / 2 - center) > .14 * height:
            continue
        if (.18*height <= w <= .46*height and .22*height <= h <= .46*height
                and .10*height <= y and .42*height <= y+h <= .65*height):
            upper.append((x, y, w, h))
        if (.03*height <= w <= .14*height and .07*height <= h <= .22*height
                and .58*height < y and y+h < .90*height and area >= .002*height**2):
            lower.append((x, y, w, h))
    if len(upper) != 1 or len(lower) != 1:
        return False
    x, y, w, h = upper[0]
    a, b, c, _ = lower[0]
    return x <= a + c / 2 <= x + w and .055*height <= b - y - h < .24*height


def character_focus(located, reading, start, end, component):
    crop, flat, points = located
    height, width = crop.shape[:2]
    original, _, cols, scale = reading
    text = normalize('NFKC', original)
    if (len(text) != len(original) or len(cols) != len(text) or not 0 <= start < end <= len(text)
            or not np.isfinite(scale) or not 1 <= scale <= 512
            or not all(np.isfinite(col) and 0 <= col < scale for col in cols)
            or any(a >= b for a, b in zip(cols, cols[1:]))):
        return None
    centers = np.array(cols) * width / scale
    left = (centers[start-1] + centers[start])/2 if start else 0
    right = (centers[end-1] + centers[end])/2 if end < len(text) else width
    # CTC columns locate firing centres. Preserve a small contextual margin
    # because the end of a curved or slanted stroke can extend into the gap.
    left = max(0, int(np.floor(left - .12*height)))
    right = min(width-1, int(np.ceil(right + .12*height)))
    if not 4 < right-left <= min(.60*width, 3*height):
        return None
    quad = flat.copy()
    quad[[0, 3], 0], quad[[1, 2], 0] = left, right
    box = cv2.perspectiveTransform(quad[None], cv2.getPerspectiveTransform(flat, points))[0]
    focus = {'component':component, 'box':box.round().astype(int).tolist(), 'basis':'bounded_character_alignment'}
    if component == 'closing_parenthesis':
        supports = all(_matches_bracket(m, text, start, centers, height) for m in _components(crop))
        observation = 'same_line_closing_parenthesis'
    elif component == 'unit':
        extra = end-2
        supports = all(_short_unit_mark(m, text, extra, centers, height) for m in _components(crop))
        observation = 'shorter_than_same_line_digit'
    else:
        supports = all(_separate_lower_mark(m, centers[start], height) for m in _components(crop))
        observation = 'separate_lower_mark'
    if supports:
        focus['stroke_observation'] = observation
    return focus


def locate_mixed_units(image, rows, read_line):
    from .arithmetic_region import _form, _rectified_work

    checked = 0
    for row in rows:
        text = _form(row.get('text', ''))
        unit = re.search(r'=\d+(?:\.\d+)?(\([\u3400-\u9fff]{1,4}\d{1,2}\))$', text)
        if not unit or checked >= 3 or len(text) > 70:
            continue
        checked += 1
        located = _rectified_work(image, row)
        reading = read_line(located[0]) if located else None
        if reading and normalize('NFKC', reading[0]) == text and reading[1] >= .82:
            focus = character_focus(located, reading, unit.start(1), unit.end(1), 'unit')
            if focus:
                row['arithmetic_focus'] = focus


def _focal_alternative(text, component, stroke):
    """Only one disputed glyph may change. Preserve every digit of the calculation."""
    if component == 'unit' and stroke == 'shorter_than_same_line_digit':
        if re.fullmatch(r'[0-9.+*/÷×−()-]{3,60}=[0-9.]+\([\u3400-\u9fff]{1,4}1\)', text):
            return text[:-2] + ')'
    if component == 'closing_parenthesis' and stroke == 'same_line_closing_parenthesis':
        if re.fullmatch(r'[0-9.+*/÷×−-]+\([0-9.]+(?:[+*/÷×−-][0-9.]+)+2=[0-9.]+(?:\([\u3400-\u9fff]{1,5}\))?', text):
            return text.replace('2=', ')=', 1)
    return None


def validated_pixel_reading(original, focus):
    """Validate a stored secondary transcription against the original verified OCR line."""
    witness = focus.get('pixel_reading')
    if not isinstance(witness, dict) or not isinstance(original, str):
        return None
    component = focus.get('component')
    text = normalize('NFKC', original)
    alternative = _focal_alternative(text, component, focus.get('stroke_observation'))
    basis = {'unit':'normalized_line_and_unit_ink', 'closing_parenthesis':'padded_line_and_group_ink'}.get(component)
    score = witness.get('confidence')
    if (not alternative or witness.get('text') != alternative or witness.get('basis') != basis
            or type(score) not in (int, float) or not .85 <= score <= 1):
        return None
    return dict(text=alternative, basis=basis, confidence=score)


def _unit_start(ink, midpoint):
    """Snap the aligned unit opening to the closest short gap between physical strokes."""
    height,width=ink.shape
    margin=max(2,round(.13*height))
    lo,hi=max(0,midpoint-margin),min(width,midpoint+margin+1)
    if hi-lo<3:
        return midpoint
    density=ink[:,lo:hi].sum(axis=0)
    sparse=np.flatnonzero(density <= max(2, .08*height))
    gaps=np.split(sparse,np.where(np.diff(sparse)>1)[0]+1)
    centers=[lo+round(float(np.mean(g))) for g in gaps if len(g)>=2 and len(g)<.22*height]
    return min(centers,key=lambda col:abs(col-midpoint),default=midpoint)


def _relative_light(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    size = max(9, round(.25 * len(gray)) // 2 * 2 + 1)
    paper = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size,size)))
    return np.minimum(1., (gray.astype(np.float32) + 4) / (paper.astype(np.float32) + 4))


def reread_focal_transcripts(image, rows, read_line):
    from .arithmetic_region import _rectified_work

    for row in rows:
        focus = row.get('arithmetic_focus')
        if not focus:
            continue
        component = focus['component']
        original = normalize('NFKC', row['text'])
        alternative = _focal_alternative(original, component, focus.get('stroke_observation'))
        if not alternative:
            continue
        located = _rectified_work(image, row)
        if located is None:
            continue
        crop = located[0]
        ratio = _relative_light(crop)
        if component == 'closing_parenthesis':
            context = row.get('notation_reread') or {}
            if context.get('basis') != 'two_same_frame_group_crops' or context.get('text') != alternative:
                continue
            # Keep every original pixel and add a small baseline margin. The
            # whole-line result must agree with the earlier two bounded reads.
            corrected = cv2.cvtColor(np.uint8(245 * ratio), cv2.COLOR_GRAY2BGR)
            expanded = cv2.copyMakeBorder(corrected, 0, max(2, round(.12 * len(crop))), 0, 0, cv2.BORDER_REPLICATE)
            pairs = [[(expanded, alternative)]]
            basis = 'padded_line_and_group_ink'
        else:
            # Estimate paper light around each stroke, including on paper with
            # a blue cast. Re-read the complete equation, then the actual unit
            # at its character-aligned position under a second ink threshold.
            whole = np.uint8(245 * ratio**2)
            _, flat, points = located
            mapped = cv2.perspectiveTransform(np.float32([focus['box']]), cv2.getPerspectiveTransform(points, flat))[0]
            # character_focus includes a contextual margin on either side of
            # its CTC interval; retain the original lower and upper rows.
            left = max(0, round(float(mapped[:,0].min()) + .12 * len(crop)))
            ink = ratio < .74
            left = _unit_start(ink, left)
            if not 0 < left < crop.shape[1]:
                continue
            whole = cv2.cvtColor(whole, cv2.COLOR_GRAY2BGR)
            binary = cv2.cvtColor(np.uint8(~ink)*255, cv2.COLOR_GRAY2BGR)
            unit_text = alternative[alternative.rfind('('):]
            pairs = [[(whole, alternative), (binary[:,left:], unit_text)],
                     [(binary, alternative), (whole[:,left:], unit_text)]]
            basis = 'normalized_line_and_unit_ink'
        for witnesses in pairs:
            scores = []
            for view, expected in witnesses:
                reading = read_line(view)
                if not reading or normalize('NFKC', reading[0]) != expected or not .85 <= reading[1] <= 1:
                    break
                scores.append(reading[1])
            if len(scores) == len(witnesses):
                focus['pixel_reading'] = dict(text=alternative, basis=basis, confidence=round(min(scores), 4))
                break
