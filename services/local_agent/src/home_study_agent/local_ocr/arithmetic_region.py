"""Recover competing readings of an overlapped equation from one native paper crop."""

import re
from numbers import Real
from time import monotonic
from unicodedata import normalize

import cv2
import numpy as np

from .faint_ink import contrast_view
from .arithmetic_focus import character_focus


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
    When the caller enforces a timeout for each detector call, None avoids
    discarding an otherwise successful first reading solely due to CPU load.
    """
    rect = _target(color.shape[:2], baseline, bbox)
    info = {'attempted': False, 'lines': []}
    if not rect:
        return info, set()
    x,y,right,bottom = rect
    info.update(attempted=True, region_xywh=[x,y,right-x,bottom-y], passes=1)
    crop = color[y:bottom,x:right]
    start = clock() if budget_seconds is not None else None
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
    if budget_seconds is not None and clock()-start > budget_seconds/2:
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


def locate_equation_segments(image, rows, read_line):
    """Locate a whole equation inside two joined readings by independently rereading its crop."""
    for row in rows[:4]:
        prefix = row.get('observed_equation_prefix')
        if not prefix or not row.get('review_only'):
            continue
        segment = _equation_segment(image, row, read_line)
        if segment:
            row['equation_crop'] = segment


def _equation_segment(image, row, read_line):
    prefix = _UNIT_DELIMITED.match(row['text'])
    if not prefix or not row['text'][prefix.end():].lstrip()[:1].isdecimal():
        return None
    expected = _form(prefix.group())
    located = _rectified_work(image, row)
    if not located:
        return None
    crop, full, points = located
    height, width = crop.shape[:2]
    reading = read_line(crop)
    if not reading or reading[1] < .84:
        return None
    text, score, columns, scale = reading
    match = _UNIT_DELIMITED.match(text)
    if not match or _form(match.group()) != expected:
        return None
    # Character positions refer to the recognizer's actual alignment. A new
    # entry must be visible after the unit. An end guessed from string length
    # would cut through wide digits, remove brackets, or swallow adjacent work.
    next_index = match.end()
    while next_index < len(text) and text[next_index].isspace():
        next_index += 1
    if (next_index >= len(text) or not text[next_index].isdecimal() or len(columns) != len(text)
            or not np.isfinite(scale) or not 1 <= scale <= 512):
        return None
    last, following = columns[match.end()-1], columns[next_index]
    if not 0 <= last < following < scale:
        return None
    low, high = [round(width * (last + fraction * (following - last)) / scale) for fraction in (.40, .68)]
    if not height < low < high < width - height / 3:
        return None
    exact = []
    for region in (crop[:, :low], _review_view(crop[:, :high])):
        item = read_line(region)
        if not item or item[1] < .86 or _form(item[0]) != expected:
            return None
        exact.append(item)
    quad = full.copy()
    quad[1:3, 0] = high-1
    box = cv2.perspectiveTransform(quad[None], cv2.getPerspectiveTransform(full, points))[0].round().astype(int)
    return {'text': exact[0][0], 'confidence': round(min(score, *(x[1] for x in exact)), 4),
            'box': box.tolist(), 'basis':'rectified_line_and_two_bounded_reads'}


def _rectified_work(image, row):
    points = np.asarray(row['box'], dtype=np.float32)
    if (points.shape != (4, 2) or not np.isfinite(points).all() or not cv2.isContourConvex(points)
            or np.any(points < 0) or np.any(points >= np.array(image.shape[:2][::-1]))):
        return None
    width = round(float(np.linalg.norm(points[1] - points[0])))
    height = round(float(np.linalg.norm(points[3] - points[0])))
    if not 18 <= height <= 240 or not 3 * height <= width <= min(1800, 30 * height):
        return None
    full = np.float32([[0,0], [width-1,0], [width-1,height-1], [0,height-1]])
    matrix = cv2.getPerspectiveTransform(points, full)
    crop = cv2.warpPerspective(image, matrix, (width, height))
    return crop, full, points


_INLINE = re.compile(r'(?P<math>\d{1,7}(?:\.\d+)?(?:[+×÷*/−-]\d{1,7}(?:\.\d+)?){1,6}'
                     r'=\d{1,7}(?:\.\d+)?)(?:\(?[\u3400-\u9fffA-Za-z]{1,4}\)?)?')
_LABEL = re.compile(r'^[甲乙丙丁]:?')


def _inline_part(raw):
    if len(raw)>160 or re.search(r'示例|参考|解析|举例|例题|例如|样例|示范',raw):
        return None
    if raw.count('?') == 1 and raw.index('?') >= 2:
        kind = 'after_question'
        part = raw.split('?',1)[1]
    elif (label := _LABEL.match(raw)):
        kind = 'label'
        part = raw[label.end():]
    else:
        return None
    match = _INLINE.fullmatch(part)
    if match:
        return kind, match['math'], part if kind=='after_question' else raw


def _below_label(row, above):
    """A misread label is only a possibility on a neighbouring, aligned row."""
    if not above:
        return False
    try:
        a,b = (np.asarray(r.get('box'),dtype=np.float32) for r in (above,row))
    except (ValueError, TypeError, OverflowError):
        return False
    if a.shape!=(4,2) or b.shape!=(4,2) or not np.isfinite([a,b]).all():
        return False
    h = float(np.linalg.norm(a[3]-a[0]))
    return (h>0 and abs(b[0,0]-a[0,0]) <= .5*h and .55*h <= b[0,1]-a[0,1] <= 2.1*h
            and .55*h <= np.linalg.norm(b[3]-b[0]) <= 1.6*h)


def inline_pair(original, reread, aligned_label):
    """Only literal digit/operator agreement. Never solve, repair or strip a digit."""
    raw, other = _form(original), _form(reread)
    a, b = _inline_part(raw), _inline_part(other)
    if a and b and a[:2]==b[:2] and (a[0]!='label' or raw[0]==other[0]):
        return a[0],a[2],b[2]
    if (aligned_label and _INLINE.fullmatch(raw) and re.match(r'^\d:\d',other)
            and other[0]+other[2:] == raw):
        return 'possible_label',raw,other


def verified_inline_pair(lines, index, labels):
    row = lines[index]
    data = row.get('inline_equation_review')
    if (not isinstance(data,dict) or data.get('review_only') is not True
            or row.get('local_reread_conflict') is not True
            or not isinstance(data.get('reread'),str) or not 0<len(data['reread'])<=160
            or type(data.get('confidence')) not in (int,float) or not .8<=data['confidence']<=1):
        return None
    original = row['text']
    reread = data['reread']
    if data.get('kind')=='after_question':
        # Only the arithmetic tail is stored. Do not copy the question into an answer.
        part = _inline_part(_form(original))
        other = _INLINE.fullmatch(reread)
        parts = re.split(r'[?？]',original)
        if (part and part[0]=='after_question' and other and part[1]==other['math']
                and len(parts)==2 and _form(parts[1])==part[2]):
            return part[0],parts[1].strip(),reread
        return None
    link = data.get('label_index')
    aligned = type(link) is int and link in labels and _below_label(row,lines[link])
    pair = inline_pair(original,reread,aligned)
    if pair and pair[0]==data.get('kind'):
        return pair[0],original,pair[2]
    return None


def reread_inline_work(image, rows, read_line):
    """Look for work joined to a question or a short item label, for local review only."""
    labels = []
    remaining = 6
    for i,row in enumerate(rows):
        if not remaining:
            break
        raw = _form(row['text'])
        if ('=' not in raw or len(raw)>160 or row.get('confidence',0)<.80
                or row.get('local_reread_conflict') or 'box' not in row):
            continue
        aligned = next((j for j in reversed(labels) if _below_label(row,rows[j])),None)
        if not _inline_part(raw) and not (aligned is not None and _INLINE.fullmatch(raw)):
            continue
        located = _rectified_work(image,row)
        if not located:
            continue
        remaining -= 1
        read = read_line(located[0])
        if not read or not .80 <= read[1] <= 1 or len(read[0])>180:
            continue
        pair = inline_pair(raw,read[0],aligned is not None)
        if not pair:
            continue
        kind, _, alternate = pair
        if kind=='label':
            labels.append(i)
        row['local_reread_conflict'] = True
        row['inline_equation_review'] = dict(kind=kind,reread=alternate,confidence=round(read[1],4),
            review_only=True, **({'label_index':aligned} if kind=='possible_label' else {}))


def reread_open_group(image, rows, read_line):
    """Record an alternate only when two different pixel windows read the entire closing mark."""
    checked = 0
    for row in rows:
        raw = _form(row['text'])
        if (checked >= 3 or len(raw) > 80 or not re.fullmatch(
                r'[0-9.+*/×÷−-]+\([0-9.]+(?:[+*/×÷−-][0-9.]+)+=[0-9.]+(?:\([\u3400-\u9fff]{1,5}\))?',raw)):
            continue
        checked += 1
        located = _rectified_work(image, row)
        if not located:
            continue
        crop = located[0]
        full = read_line(crop)
        if not full or _form(full[0]) != raw or full[1] < .85:
            continue
        text, _, cols, scale = full
        if len(text) != len(raw) or len(cols) != len(raw) or not 1 <= scale <= 512:
            continue
        opening, equals = raw.index('('),raw.index('=')
        # The first crop ends before the equals sign and sees the entire LHS;
        # the second sees the group and equals sign, from a different left edge.
        width = crop.shape[1]
        def edge(index):
            return round((cols[index-1]+cols[index])*width/(2*scale))
        left, end, past = edge(opening),edge(equals),edge(equals+1)
        if not 0 < left < end < past < width:
            continue
        # Lift the longer, more exposed-to-shadow left side. The shorter
        # overlapping window must see the same group in the native pixels.
        lhs = read_line(_review_view(crop[:, :end]))
        group = read_line(crop[:, left:past])
        if not lhs or not group or min(lhs[1],group[1]) < .84:
            continue
        alternative = _form(lhs[0])
        if (not alternative.endswith(')') or _form(group[0]) != alternative[opening:]+'='
                or alternative[:-1] != raw[:equals-1] or not raw[equals-1].isdecimal()):
            continue
        row['notation_reread'] = dict(text=alternative+raw[equals:], basis='two_same_frame_group_crops',
                                      original_symbol=raw[equals-1], alternate_symbol=')', index=equals-1,
                                      review_required=True)
        focus = character_focus(located, full, equals-1, equals, 'closing_parenthesis')
        if focus:
            row['arithmetic_focus'] = focus


def _operator_alignment(line, minimum):
    """Keep normalized symbols paired with their original recognizer columns."""
    if not isinstance(line, (tuple, list)) or len(line) != 4:
        return None
    text, score, cols, scale = line
    if (not isinstance(text, str) or not 1 <= len(text) <= 512
            or not isinstance(score, Real) or isinstance(score, bool) or not minimum <= score <= 1
            or not isinstance(scale, Real) or isinstance(scale, bool) or not 1 <= scale <= 512
            or not isinstance(cols, (tuple, list)) or len(cols) != len(text)
            or any(not isinstance(c, Real) or isinstance(c, bool) or not 0 <= c < scale for c in cols)
            or any(a >= b for a, b in zip(cols, cols[1:]))):
        return None
    # A ligature expanding into two symbols has no separate position for each.
    symbols = [(normalize('NFKC', ch), c) for ch, c in zip(text, cols) if not ch.isspace()]
    if not symbols or any(len(ch) != 1 for ch, _ in symbols):
        return None
    return ''.join(ch for ch, _ in symbols), score, [float(c) for _, c in symbols], float(scale)


def reread_compound_operator(image, rows, read_line):
    """Keep disagreements about a division glyph without changing the observed equation or its owner."""
    checked = 0
    for row in rows:
        raw = _form(row['text'])
        body = re.fullmatch(r'([0-9]+(?:[+×÷*/−-][0-9]+){2,5})=[0-9]+(?:\([\u3400-\u9fff]{1,5}\))?', raw)
        if checked >= 3 or not body or body[1].count('÷') != 1:
            continue
        checked += 1
        term = re.search(r'[0-9]+÷[0-9]+', body[1])
        if not term:
            continue
        located = _rectified_work(image,row)
        if not located:
            continue
        crop = located[0]
        line = _operator_alignment(read_line(crop), .82)
        if not line or line[0] != raw:
            continue
        index = raw.index('÷')
        focus = character_focus(located, line, index, index+1, 'operator')
        if not focus:
            continue
        _, _, cols, scale = line
        width = crop.shape[1]
        def edge(i):
            return round((cols[i-1]+cols[i])*width/(2*scale)) if i else 0
        left, right = edge(term.start()), edge(term.end())
        shift = max(1, round(width/scale/8))
        if not 0 <= left < right < width-shift:
            continue
        reads = (read_line(crop[:, left:right]), read_line(_review_view(crop[:, left+shift:right+shift])))
        values = []
        before,after = term.group().split('÷')
        for read in reads:
            item = _operator_alignment(read, .73)
            if not item:
                break
            match = re.fullmatch(re.escape(before)+r'([+×÷*/−#-])'+re.escape(after), item[0])
            if not match or match[1] == '÷':
                break
            values.append(match[1])
        if len(values) == 2:
            row['operator_reread'] = dict(index=index, original_symbol='÷',
                alternate_symbols=sorted(set(values)), basis='same_frame_operator_crops',review_required=True)
            row['arithmetic_focus'] = focus
