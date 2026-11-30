"""Recover competing readings of an overlapped equation from one native paper crop."""

import re
from time import monotonic
from unicodedata import normalize

import cv2
import numpy as np

from .faint_ink import contrast_view


_OPERATORS = '+-−×÷*/'
_COMPLETE = re.compile(r'\d+(?:\.\d+)?(?:[+\-−×÷*/]\d+(?:\.\d+)?)+=\d+(?:\.\d+)?')

# A bracketed physical/counting unit ends the equation explicitly. A number,
# comma, operator, or unpunctuated next item never establishes that boundary.
_UNIT = r'分|人|名|组|个|次|本|份|张|件|辆|棵|箱|袋|盒|支|页|元|角|秒|时|天|米|克|吨|升|分钟|小时|千米|厘米|毫米|千克|毫升|平方米|平方厘米'
_UNIT_DELIMITED = re.compile(r'^(?P<expr>[0-9０-９.．+＋\-－−×÷*/／=＝\s]{3,80}?)\s*[（(]\s*(?P<unit>' + _UNIT + r')\s*[)）]')


def _equation_reading(text):
    form = _form(text)
    if len(form) <= 60 and _COMPLETE.fullmatch(form):
        return form, None
    m = _UNIT_DELIMITED.match(text)
    if not m:
        return None
    prefix = m['expr']
    form = _form(prefix)
    if len(form) > 60 or not _COMPLETE.fullmatch(form):
        return None
    return form, {'text': prefix, 'start': 0, 'end': m.end('expr'),
                  'unit': m['unit'], 'region_scope': 'entire_ocr_line'}


def _form(text):
    return ''.join(normalize('NFKC', text).split())


def _short_work_region(shape, baseline, bbox):
    """Locate a short vertical calculation from its ink lines in one column."""
    height, width = shape
    rows = []
    for row in baseline:
        box = bbox(row)
        text = _form(row.get('text', ''))
        if (box and '=' in text and any(op in text for op in _OPERATORS)
                and sum(c.isdecimal() for c in text) >= 3):
            x,y,w,h = box
            if 0 <= x < x+w <= width and 0 <= y < y+h <= height and .04*width <= w <= .42*width:
                rows.append((box, _equation_reading(text) is None))
    rows.sort(key=lambda item: item[0][1])
    best = None
    for i, (first, _) in enumerate(rows):
        group = [rows[i]]
        for candidate in rows[i+1:]:
            x,y,w,h = candidate[0]
            u,v,s,t = group[-1][0]
            if y > v+t+2.4*max(h,t):
                break
            if (y >= v+.35*min(h,t)
                    and min(u+s,x+w)-max(u,x) >= .38*min(s,w)
                    and y-first[1] < height*.22):
                group.append(candidate)
        if len(group) < 3 or not any(damaged for _,damaged in group):
            continue
        boxes = [box for box,_ in group]
        pad = round(1.75*np.median([h for x,y,w,h in boxes]))
        rect = (max(0,min(x for x,y,w,h in boxes)-pad), max(0,boxes[0][1]-pad),
                min(width,max(x+w for x,y,w,h in boxes)+pad), min(height,max(y+h for x,y,w,h in boxes)+pad))
        size = (rect[2]-rect[0])*(rect[3]-rect[1])
        if size <= min(2_500_000,height*width*.30):
            rank=(sum(damaged for _,damaged in group),len(group),-size)
            if best is None or rank>best[0]:
                best = (rank, rect)
    return best[1] if best is not None else None


def _target(shape, baseline, bbox):
    height, width = shape
    if min(shape) < 800 or len(baseline) > 256:
        return None
    seeds = []
    for line in baseline:
        box = bbox(line)
        text = _form(line.get('text', ''))
        digits = sum(c.isdecimal() for c in text)
        operators = sum(c in _OPERATORS for c in text)
        if (not box or not 10 <= digits <= 64 or '=' not in text or operators < 1
                or digits * 2 < len(text) or (_COMPLETE.fullmatch(text) and digits < 14)):
            continue
        x, y, w, h = box
        if not (0 <= x and x+w <= width and 0 <= y and y+h <= height
                and w >= .10 * width and .006 * height <= h <= .11 * height):
            continue
        seeds.append((line, box, digits))
    if not seeds:
        return _short_work_region(shape, baseline, bbox)
    _, (x, y, w, h), _ = max(seeds, key=lambda seed: seed[2] * seed[1][2])
    # Keep adjacent lines as OCR context, not four crops of the whole page.
    # Native-resolution geometry is just translation back to the prepared page.
    dx = min(.13*width, 3*h)
    dy = min(.10*height, 2*h)
    rect = max(0, int(x-dx)), max(0, int(y-dy)), min(width, int(x+w+dx)), min(height, int(y+h+dy))
    area = (rect[2]-rect[0]) * (rect[3]-rect[1])
    return rect if area <= min(2_500_000, height*width*.30) else None


def _review_view(crop):
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # On dim paper the raw arithmetic is already visible. A hard black-hat
    # threshold floods broad pencil strokes and erases operators or the unit.
    # Use a bounded monotonic lift on that exposure; reserve strong local
    # contrast for pale marks on a normally exposed sheet.
    if np.percentile(gray[::4, ::4], 80) < 170:
        return cv2.cvtColor(cv2.convertScaleAbs(gray, alpha=1.45, beta=17), cv2.COLOR_GRAY2BGR)
    return contrast_view(gray)


def _crop_equations(rows, rect, bbox):
    x1, y1, x2, y2 = rect
    result = []
    for row in rows[:128]:
        reading = _equation_reading(row.get('text',''))
        if not reading or row.get('confidence', 0) < .80:
            continue
        box = bbox(row)
        if not box:
            continue
        x, y, w, h = box
        if min(x, y, x2-x1-(x+w), y2-y1-(y+h)) < 3:
            continue
        points = np.asarray(row['box'])
        if points.shape != (4, 2) or not np.isfinite(points).all():
            continue
        form, prefix = reading
        located = dict(row, box=(points+[x1,y1]).tolist())
        if prefix:
            located['observed_equation_prefix'] = prefix
        result.append((form,(x+x1,y+y1,w,h),located))
    return result


def _overlap(a,b):
    x,y,w,h = a
    u,v,s,t = b
    return max(0, min(x+w,u+s)-max(x,u))*max(0,min(y+h,v+t)-max(y,v))


def _same_location(a,b):
    return _overlap(a,b) >= .64*max(a[2]*a[3], b[2]*b[3])


def reread_arithmetic_region(color, baseline, bbox, recognize, *, budget_seconds=3.0, clock=monotonic):
    """Return review-only alternatives and indices of original split/competing rows.

    Raw and contrast readings of the *same pixels* support local transcription,
    not independent observations of what a child wrote or whether it is correct.
    """
    rect = _target(color.shape[:2], baseline, bbox)
    info = {'attempted': False, 'lines': []}
    if not rect:
        return info, set()
    x,y,right,bottom = rect
    info.update(attempted=True, region_xywh=[x,y,right-x,bottom-y], passes=1)
    crop = color[y:bottom,x:right]
    start = clock()
    raw = _crop_equations(recognize(crop), rect, bbox)
    located = [(i, _form(r.get('text','')), b) for i,r in enumerate(baseline) if (b:=bbox(r))]
    interesting = []
    for form, box, row in raw:
        # A rival has substantial two-dimensional overlap with this particular
        # line, not just a neighboring expression somewhere in a large band.
        rivals = [(i,text) for i,text,b in located if _overlap(box,b) >= .48*box[2]*box[3]
                  and _overlap(box,b) >= .17*b[2]*b[3]]
        has_trailing_content = bool(row.get('observed_equation_prefix') and
            _UNIT_DELIMITED.match(row['text']).end() < len(row['text'].rstrip()))
        if rivals and (has_trailing_content or all(text != _form(row['text']) for _,text in rivals)):
            interesting.append((form,box,row,rivals))
    if not interesting:
        return info, set()
    if clock()-start > budget_seconds/2:
        info['budget_exhausted'] = True
        return info, set()
    info['passes'] = 2
    other = _crop_equations(recognize(_review_view(crop)), rect, bbox)
    disputed = set()
    for form, box, row, rivals in interesting:
        overlaps = [item for item in other if _same_location(box, item[1])]
        if (len(overlaps) != 1 or overlaps[0][0] != form
                or sum(_same_location(box,b) for _,b,_ in raw) != 1):
            continue
        alternate = overlaps[0][2]
        units = [(r.get('observed_equation_prefix') or {}).get('unit') for r in (row, alternate)]
        if units[0] != units[1]:
            continue
        # A complete line carries its observed unit into review. Only an
        # additional unrelated suffix needs a substring with a whole-line box.
        if units[0] and _UNIT_DELIMITED.match(row['text']).end() == len(row['text'].rstrip()):
            row.pop('observed_equation_prefix')
        row['confidence'] = min(row['confidence'], alternate['confidence'])
        row.update(review_only=True, local_reread_conflict=True)
        info['lines'].append(row)
        disputed.update(index for index,_ in rivals)
    return info, disputed
