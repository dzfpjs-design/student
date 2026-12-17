"""Bind existing model-labelled writing to a unique printed problem on the same page."""
import math
import re
from dataclasses import dataclass
from statistics import median


def _bounds(block):
    box = block.get('bbox')
    if (isinstance(box,list) and len(box)==4 and all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=1 for v in box)
            and box[0]<box[2] and box[1]<box[3]):
        return box
    return None


def _overlap(a, b):
    return max(0., min(a[2], b[2])-max(a[0],b[0]))


def _beside_answer_slot(head, line):
    if (line.get('source') not in ('handwritten', 'grading_mark') or len(line['text'].strip()) > 24
            or not re.search(r'(?:[=＝_＿]+|[（(]\s*[)）])\s*[?？]?\s*$', head['text'])):
        return False
    box, rect = line['bbox'], head['bbox']
    height, entry_height = rect[3] - rect[1], box[3] - box[1]
    overlap_y = min(rect[3], box[3]) - max(rect[1], box[1])
    return (box[2] - box[0] <= .18 and 0 <= box[0] - rect[2] <= min(.22, .8 * (rect[2] - rect[0]))
            and .35 * height <= entry_height <= 1.8 * height and overlap_y >= .65 * min(height, entry_height)
            and abs((rect[1] + rect[3]) - (box[1] + box[3])) <= .8 * height)


def _inline_answer_head(line, heads, barriers, visible):
    """A short entry beside an explicit answer slot on one printed row."""
    aligned = [head for head in heads if _beside_answer_slot(head, line)]
    if len(aligned) != 1:
        return None, bool(aligned)
    head = aligned[0]
    rect, box = head['bbox'], line['bbox']
    # Across a wide blank strip require a second separately numbered row
    # with the same printed and written lanes. One mark in a margin is
    # insufficient; evidence from another page is never an alignment witness.
    if box[0] - rect[2] > .10 and not any(
        other is not head and other['text'] != head['text']
        and abs(other['bbox'][0] - rect[0]) <= .06
        and (other['bbox'][3] < rect[1] or other['bbox'][1] > rect[3])
        and any(entry is not line and abs(entry['bbox'][0] - box[0]) <= .055
                and _beside_answer_slot(other, entry) for entry in visible)
        for other in heads
    ):
        return None, True
    for other in visible:
        if other is head or other is line or other.get('source') not in ('uncertain', 'printed'):
            continue
        bounds = other['bbox']
        on_row = min(rect[3], bounds[3], box[3]) > max(rect[1], bounds[1], box[1])
        if (on_row and bounds[2] > rect[2] and bounds[0] < box[2]
                or any(other is b for b in barriers) and rect[2] <= bounds[0] <= box[2]):
            return None, True
    return head, True


def grouped_answer_regions(blocks, question_marker, *, inline=True):
    """Return (printed header, ordered region blocks), preserving unverified OCR confidence.

    New model responses use normalized page boxes. Legacy observations without
    boxes may still describe printed prompts, but cannot bind handwriting.
    """
    visible=[block for block in blocks if isinstance(block,dict) and block.get('kind') in ('text','formula')
             and isinstance(block.get('text'),str) and block['text'].strip()]
    if not visible:
        return []
    if all('source' not in block and 'bbox' not in block for block in visible):
        groups=[]
        for block in visible:
            if question_marker.match(block['text']):
                groups.append((block,[block]))
            elif groups:
                groups[-1][1].append(block)
        return groups
    visible=[block for block in visible if _bounds(block)]
    visible.sort(key=lambda b:(b['bbox'][1],b['bbox'][0]))
    heads=[b for b in visible if b.get('source')=='printed' and question_marker.match(b['text'])]
    # A visibly numbered block with uncertain provenance can interrupt a
    # question. It cannot start a new confirmed printed question or donate
    # subsequent handwriting to the preceding printed question.
    barriers=heads+[b for b in visible if b.get('source')=='uncertain' and question_marker.match(b['text'])]
    groups=[(h,[h]) for h in heads]
    head_ids={id(b) for b in heads}
    for line in visible:
        if id(line) in head_ids or line.get('source') not in ('printed','handwritten','grading_mark'):
            continue
        box=line['bbox']
        cy=(box[1]+box[3])/2
        # A whole-question box supplied by the OCR often contains the answer.
        # An answer crossing a neighbouring problem boundary has no unique owner.
        eligible=[(h,items) for h,items in groups if _overlap(h['bbox'],box) >= .65*(box[2]-box[0])
                  and h['bbox'][1] <= cy]
        competing=[b for b in barriers if b.get('source')=='uncertain'
                   and b['bbox'][1] <= cy and _overlap(b['bbox'],box) >= .65*(box[2]-box[0])]
        eligible=[pair for pair in eligible if not any(b['bbox'][1] >= pair[0]['bbox'][1] for b in competing)]
        contained=[pair for pair in eligible if pair[0]['bbox'][3] >= cy]
        inline_head, beside_slot = _inline_answer_head(line, heads, barriers, visible) if inline else (None,False)
        if beside_slot:
            if inline_head is not None and not contained:
                next(items for head, items in groups if head is inline_head).append(line)
            continue
        if len(contained)==1:
            contained[0][1].append(line)
        elif not contained:
            # Older output often boxes only the printed heading. Within its own
            # column, attach a following work row until the next printed heading.
            candidates=[]
            for h,items in eligible:
                rect=h['bbox']
                intervening=any(other is not h and rect[1] <= other['bbox'][1] <= cy
                    and _overlap(rect,other['bbox']) >= .5*min(rect[2]-rect[0],other['bbox'][2]-other['bbox'][0]) for other in barriers)
                if not intervening:
                    candidates.append(items)
            if len(candidates)==1:
                candidates[0].append(line)
    return groups


def measure_local_ink(image, polygon):
    """Two local stroke-contrast quantiles on a small rectified cutout; never retain pixels."""
    import cv2
    import numpy as np
    try:
        points = np.asarray(polygon, dtype=np.float32)
    except (TypeError, ValueError, OverflowError):
        return None
    if (not isinstance(image,np.ndarray) or image.ndim!=3 or image.shape[2]!=3
            or points.shape!=(4,2) or not np.isfinite(points).all() or not cv2.isContourConvex(points)
            or np.any(points<0) or np.any(points>=np.asarray(image.shape[:2][::-1]))):
        return None
    width = np.linalg.norm(points[1]-points[0])
    height = np.linalg.norm(points[3]-points[0])
    if min(width,height)<12:
        return None
    h = min(80,round(float(height)))
    w = min(1200,max(20,round(float(h*width/height))))
    dest=np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    cut=cv2.warpPerspective(image,cv2.getPerspectiveTransform(points,dest),(w,h))
    field=cv2.morphologyEx(cut,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(15,15)))
    strength=np.maximum(0,(field.astype('float32')-cut)/(field.astype('float32')+1)).max(2)
    marks=strength[strength>max(.12,float(np.quantile(strength,.85))*.70)]
    return [round(float(n),3) for n in np.quantile(marks,[.35,.60])] if len(marks)>=20 else None


def _geometry_rows(result, key):
    original = result.get('lines') or []
    if not 0 < len(original) <= 300:
        return []
    rows = []
    for index, item in enumerate(original):
        quad = item.get('box') if isinstance(item, dict) else None
        if (not isinstance(quad, (tuple, list)) or len(quad) != 4
                or any(not isinstance(point, (tuple, list)) or len(point) != 2 or
                       not all(type(value) in (float, int) and math.isfinite(value) for value in point)
                       for point in quad)):
            continue
        top_left, top_right, _, bottom_left = quad
        dx, dy = top_right[0] - top_left[0], top_right[1] - top_left[1]
        if dx <= 0 or abs(dy) > .33 * dx:
            continue
        text = item.get('text', '')
        score = item.get('confidence')
        if not isinstance(text, str) or type(score) not in (int, float) or not 0 <= score <= 1:
            continue
        xs, ys = zip(*quad)
        left, top = int(min(xs)), int(min(ys))
        rows.append(dict(
            i=index, t=key(text), raw=text, quad=quad, score=score, profile=item.get('paper_ink_contrast'),
            # Preserve the precise quadrilateral as well as the original
            # integer-pixel envelope used by older capture clients.
            precise=(min(xs), min(ys), max(xs)-min(xs), max(ys)-min(ys)),
            orig=(left, top, int(max(xs)) - left, int(max(ys)) - top),
            h=math.hypot(bottom_left[0] - top_left[0], bottom_left[1] - top_left[1]),
            angle=math.degrees(math.atan2(dy, dx)), slope=dy / dx,
        ))
    slopes = [row['slope'] for row in rows if row['score'] >= .90 and sum(ch.isalpha() for ch in row['raw']) >= 8]
    if not slopes:
        return []
    slope = median(slopes)
    for row in rows:
        deskewed = [(x + slope * y, y - slope * x) for x, y in row['quad']]
        xs, ys = zip(*deskewed)
        row['b'] = (min(xs), min(ys), max(xs), max(ys))
    return rows


def locate_review_work(result, source_id, work, questions, *, confirmed_page, key, strip_heading,
                       printed_number=None, review_slots=()):
    """Locate reviewable work on this source alone. Each question needs a later printed boundary.

    A parent can confirm physical sheet identity. That never supplies missing words
    or pixel coordinates. The current photo must still show the question's distinctive
    givens/ending and a separate next question in the same lane.
    """
    if not work or len(questions) > 100:
        return
    rows = _geometry_rows(result, key)
    def linguistic(row): return sum(c.isalpha() for c in row['t'])>=5
    stems=[(q,key(strip_heading(q['question_text']))) for q in questions if isinstance(q.get('number'),int)]
    witnesses={}
    for q,stem in stems:
        matches=[]
        for r in rows:
            text=key(strip_heading(r['raw']))
            if (r['score']<.90 or len(text)<8 or not linguistic(r) or stem.count(text)!=1
                    or any(text in other for qq,other in stems if qq is not q)): continue
            if printed_number and printed_number(r['raw']) not in (None,q['number']):
                matches=[]
                break
            matches.append((stem.index(text),len(text),r))
        matches.sort(key=lambda p:(p[0],p[2]['b'][0]))
        if not matches or any(a[0]+a[1]>b[0] for a,b in zip(matches,matches[1:])): continue
        witnesses[(q['section'],q['number'])]=(matches,stem)
    solution=re.compile(r'参考(?:答案|解答)|答案(?:解析|要点|示例)|(?:示范|示例|范例|样例|例解|解题步骤|解题过程|题解|解析)|(?:解答|解法)\s*[:：]|worked\s+example|answer\s+key',re.I)
    def overlap(b,c):
        return max(0,min(b[2],c[2])-max(b[0],c[0]))
    def evidence(r):
        p=r['profile']
        return isinstance(p,list) and len(p)==2 and all(type(x) in (int,float) and 0<=x<=1 for x in p)
    offers={}
    for q,stem in stems:
        numbered=(q['section'],q['number'])
        allow_clipped = confirmed_page is True or numbered in review_slots
        if numbered not in witnesses or (q['section'],q['number']+1) not in witnesses: continue
        matched,_=witnesses[numbered]
        own=[r for _,_,r in matched]
        covered=sum(n for _,n,_ in matched)
        share=covered/max(len(stem),1)
        complete=covered==len(stem)
        if (not complete and (not allow_clipped or len(own)<2 or share<.85 or covered<36 or matched[0][0]>3)
                or matched[-1][0]+matched[-1][1]!=len(stem) or not re.search(r'[？?][”」]?$' ,stem)
                or (source_id not in q['source_ids'] and not allow_clipped)
                or any(not evidence(r) for r in own)): continue
        top=min(r['b'][1] for r in own); left=min(r['b'][0] for r in own); right=max(r['b'][2] for r in own)
        end=max(r['b'][3] for r in own); height=median(r['h'] for r in own)
        if height<1:continue
        continuous=True
        for a,b in zip(own,own[1:]):
            ra,rb=a['b'],b['b']
            dy=(rb[1]+rb[3]-ra[1]-ra[3])/2
            if dy < -.55*height or dy>2.6*height:
                continuous=False
            elif abs(dy)<=.55*height:
                continuous &= -.30*height<=rb[0]-ra[2]<=1.5*height
            else:
                continuous &= overlap(ra,rb)>=.30*min(ra[2]-ra[0],rb[2]-rb[0])
        if not continuous:continue
        lane=(left,top,right,end)
        next_rows,_=witnesses[(q['section'],q['number']+1)]
        boundary=[r for _,n,r in next_rows if n>=12 and r['b'][1]>end and overlap(lane,r['b'])>=.55*min(right-left,r['b'][2]-r['b'][0])]
        if not boundary:continue
        below=min(boundary,key=lambda r:r['b'][1]); stop=below['b'][1]
        if stop-end>14*height: continue
        near=[r for r in rows if top-height*.4 <= (r['b'][1]+r['b'][3])/2 < stop and
              overlap(lane,r['b'])>=.4*(r['b'][2]-r['b'][0])]
        # An additional unseen prompt, a conflicting condition, or printed solution
        # anywhere in this lane invalidates its possible ownership.
        if any(solution.search(r['raw']) for r in near):continue
        if any(r not in own and (linguistic(r) or re.search(r'[？?]|^\s*(?:例(?:题)?\s*\d|\d+[.、．])',r['raw'])
                    or (top < (r['b'][1]+r['b'][3])/2 < end and any(ch.isdigit() for ch in r['t']))) for r in near):
            continue
        for index, candidate in enumerate(work):
            if candidate.get('_prompt') or candidate['binding'] != 'page_only' or candidate['confidence'] < .80:
                continue
            disputed = candidate.get('reading_conflict') and candidate.get('region_scope') == 'entire_ocr_line'
            if disputed:
                readings = {(entry['text'], entry['line_index']) for entry in candidate.get('source_line_readings', [])}
                hits = [row for row in near if evidence(row) and (row['raw'], row['i']) in readings]
            else:
                if candidate.get('reading_conflict') or candidate.get('notation_uncertain') or candidate['region_scope'] != 'ocr_line':
                    continue
                region = tuple(candidate['region'][axis] for axis in ('x', 'y', 'width', 'height'))
                hits = [row for row in near if row['raw'] == candidate['text'] and region in (row['orig'], row['precise']) and evidence(row)]
            if len(hits) != 1:
                continue
            line = hits[0]
            box = line['b']
            width = box[2] - box[0]
            # A joined line may tilt above the prompt's last corner. Its
            # midpoint locates a review hint only if no other column intrudes.
            if disputed:
                center_y = (box[1] + box[3]) / 2
                competing_column = any(
                    row not in own and row['b'][0] >= right - height and row['b'][1] < stop
                    and row['b'][3] >= top and linguistic(row) and overlap(row['b'], box) > .10 * width for row in rows
                )
                if (not end + .5 * height < center_y < stop - .4 * height or box[1] < end - .35 * height
                        or overlap(lane, box) < .80 * width or competing_column):
                    continue
            elif box[1] < end - .2 * height or overlap(lane, box) < .85 * width:
                continue
            if (width <= 0 or box[3] > stop + .2 * height or box[1] - end > 6 * height
                    or overlap(below['b'], box) < .70 * width):
                continue
            # Finely printed worked examples can be perfectly legible equations.
            # Require a separate, visibly larger, differently aligned and lighter
            # mark than the local printed witnesses (strong colour alone is insufficient).
            if (not 1.45*height<=line['h']<=3.4*height or abs(line['angle']-median(r['angle'] for r in own))<1.6
                    or any(median(r['profile'][k] for r in own)-line['profile'][k]<level
                           for k,level in enumerate((.22,.17)))): continue
            offers.setdefault(index, []).append((q, own, below))
    for idx,choices in offers.items():
        if len(choices)!=1:continue
        q,own,below=choices[0]
        if work[idx].get('reading_conflict'):
            work[idx].update(region_question=dict(number=q['number'],section=q['section']),
                             prompt_line_indices=[r['i'] for r in own],next_prompt_line_index=below['i'])
            continue
        work[idx].update(binding='question',number=q['number'],section=q['section'],
                         binding_basis='same_frame_print_and_work_region',authorship='unverified',
                         prompt_line_indices=[r['i'] for r in own],next_prompt_line_index=below['i'])


def _forms_single_column(printed, height):
    line_left, _, line_right, _ = printed[0]['b']
    for previous, current in zip(printed, printed[1:]):
        previous_box, box = previous['b'], current['b']
        baseline_offset = (box[1] + box[3] - previous_box[1] - previous_box[3]) / 2
        if not -.6 * height <= baseline_offset <= 2.6 * height:
            return False
        if abs(baseline_offset) < .6 * height:
            gap = box[0] - previous_box[2]
            if not -.8 * height < gap < 1.6 * height:
                return False
            line_left = min(line_left, box[0])
            line_right = max(line_right, box[2])
        else:
            overlap = min(line_right, box[2]) - max(line_left, box[0])
            if overlap < .25 * min(line_right - line_left, box[2] - box[0]):
                return False
            line_left, line_right = box[0], box[2]
    return True


@dataclass
class _AnswerLane:
    printed: list
    next_prompt: dict
    rows: list
    height: float
    left: float
    right: float

    def relative_position(self, row):
        """Use the terminal printed character as origin even when a hand covers the left margin."""
        box = row['b']
        end = self.printed[-1]['b']
        overlap = min(self.right, box[2]) - max(self.left, box[0])
        if (overlap < .85 * (box[2] - box[0]) or box[1] < end[3] - .2 * self.height
                or box[3] > self.next_prompt['b'][1] + .2 * self.height):
            return None
        center_x = (box[0] + box[2]) / 2
        center_y = (box[1] + box[3]) / 2
        return ((center_x - end[2]) / self.height, (center_y - end[3]) / self.height)


_WORKED_EXAMPLE = re.compile(
    r'参考|示范|示例|范例|答案|解析|例题|解题过程|解法|题解|解答|workedexample|answerkey|[？?]|^\d+[.、．]', re.I
)


def _printed_lane(rows, stem, following, others, key, strip_heading, *, clipped, number, printed_number):
    """Locate both boundaries from this photograph's printed text."""
    if not stem.endswith(('?', '？')) or not following:
        return None
    matches = []
    next_rows = []
    for row in rows:
        text = key(strip_heading(row['raw']))
        if len(text) < 5 or row['score'] < .90 or sum(ch.isalpha() for ch in text) < 3:
            continue
        observed_number = printed_number(row['raw'])
        if stem.count(text) == 1 and all(text not in other for other in [following, *others]):
            if observed_number not in (None, number):
                return None
            matches.append((stem.index(text), len(text), row))
        # A clipped leading glyph is acceptable only for locating the next
        # boundary. Its remaining run must be exact and unique to that prompt.
        fragments = (text, text[1:]) if len(text) >= 20 else (text,)
        if observed_number in (None, number + 1) and any(
                len(part) >= 10 and following.count(part) == 1
                and all(part not in other for other in [stem, *others]) for part in fragments):
            next_rows.append(row)

    matches.sort(key=lambda match: match[0])
    if len(matches) < 2 or matches[-1][0] + matches[-1][1] != len(stem):
        return None
    if any(start + length > following_match[0]
           for (start, length, _), following_match in zip(matches, matches[1:])):
        return None
    printed = [row for _, _, row in matches]
    covered = sum(length for _, length, _ in matches)
    if covered < max(24, len(stem) * .55):
        return None
    if not clipped and (covered != len(stem) or printed_number(printed[0]['raw']) != number):
        return None

    height = median(row['h'] for row in printed)
    if height < 1 or not _forms_single_column(printed, height):
        return None
    top = min(row['b'][1] for row in printed)
    end = printed[-1]['b'][3]
    left = min(row['b'][0] for row in printed)
    right = max(row['b'][2] for row in printed)
    boundaries = []
    for row in next_rows:
        box = row['b']
        overlap = min(right, box[2]) - max(left, box[0])
        if (1.5 * height < box[1] - end <= 14 * height
                and overlap >= .55 * min(right - left, box[2] - box[0])):
            boundaries.append(row)
    if not boundaries:
        return None

    next_prompt = min(boundaries, key=lambda row: row['b'][1])
    inner_rows = []
    for row in rows:
        box = row['b']
        center_y = (box[1] + box[3]) / 2
        overlap = min(right, box[2]) - max(left, box[0])
        if (row in printed or not top - .4 * height <= center_y < next_prompt['b'][1]
                or overlap < .5 * (box[2] - box[0])):
            continue
        text = row['t']
        if (_WORKED_EXAMPLE.search(text) or (center_y < end - .1 * height and re.search(r'\d', text))
                or (sum(ch.isalpha() for ch in text) >= 5 and not re.match(r'^假?设.{0,35}\d', text))):
            return None
        inner_rows.append(row)
    return _AnswerLane(printed, next_prompt, inner_rows, height, left, right)


def _valid_profile(profile):
    return (isinstance(profile, list) and len(profile) == 2
            and all(type(value) in (int, float) and 0 <= value <= 1 for value in profile))


def _lighter_than_print(row, printed_contrast, minimum_difference):
    profile = row['profile']
    return _valid_profile(profile) and all(
        background - stroke >= minimum
        for background, stroke, minimum in zip(printed_contrast, profile, minimum_difference)
    )


def _observed_work(lane, work):
    region = tuple(work['region'][axis] for axis in ('x', 'y', 'width', 'height'))
    hits = [row for row in lane.rows if region in (row['orig'], row['precise']) and row['raw'] == work['text']]
    if len(hits) != 1 or not 1.25 * lane.height <= hits[0]['h'] <= 3.4 * lane.height:
        return None
    if not all(_valid_profile(row['profile']) for row in lane.printed):
        return None
    printed_contrast = [median(row['profile'][i] for row in lane.printed) for i in (0, 1)]
    if not _lighter_than_print(hits[0], printed_contrast, (.22, .17)):
        return None
    # A printed setup below a question may introduce a publisher's solution.
    for row in lane.rows:
        if sum(ch.isalpha() for ch in row['t']) >= 5 and not _lighter_than_print(row, printed_contrast, (.15, .06)):
            return None
    return lane.relative_position(hits[0])


_ARITHMETIC_TYPOGRAPHY = str.maketrans({'×': '*', '（': '(', '）': ')'})


def _formula_reading(text, key):
    return re.sub(r'(?<=\d)[xX](?=\d)', '*', key(text)).translate(_ARITHMETIC_TYPOGRAPHY)


def hold_answer_reading(work, reason):
    """Keep the original transcript and its physical location, never pick an answer by vote."""
    work.update(reading_conflict=True, review_required=True)
    work.setdefault('reading_review_reason', reason)
    if work.get('binding') == 'question':
        if type(work.get('number')) is int:
            work['region_question'] = dict(number=work['number'], section=work.get('section', ''))
        work.update(binding='page_only', number=None, section='')
        work.pop('binding_basis', None)


def hold_changed_answer_rows(works, sources, *, key):
    """Two whole readings of the same numbered answer slot may reflect editing or OCR drift.

    This veto does not transfer an answer between frames, including frames where
    the printed question is occluded. Separate exercises and rows stay separate.
    """
    slots = {}
    for work in works:
        if (work.get('binding') != 'question' or type(work.get('number')) is not int
                or work.get('region_scope') != 'ocr_line' or not work.get('_location')):
            continue
        sha = sources[work['source_id']].get('frame_sha256')
        if isinstance(sha, str) and re.fullmatch('[a-fA-F0-9]{64}', sha):
            slot = work.get('section', ''), work['number']
            slots.setdefault(slot, []).append((sha.lower(), work, _formula_reading(work['text'], key)))
    for rows in slots.values():
        for i, (sha, work, reading) in enumerate(rows):
            x, y, w, h = work['_location']
            for other_sha, other, other_reading in rows[:i]:
                if sha == other_sha or reading == other_reading:
                    continue
                a, b, u, v = other['_location']
                overlap = max(0, min(x+w, a+u)-max(x, a)) * max(0, min(y+h, b+v)-max(y, b))
                if overlap >= .75 * max(w*h, u*v):
                    hold_answer_reading(work, 'changed_between_frames')
                    hold_answer_reading(other, 'changed_between_frames')


def _compare_independent_frames(source_id, reading, position, reference_lanes, sources, key):
    image_hash = sources[source_id]['frame_sha256'].lower()
    agreeing_by_image_hash = {}
    conflicting_by_reading = {}
    for reference_id, lane in reference_lanes.items():
        reference_hash = sources[reference_id]['frame_sha256'].lower()
        if reference_hash == image_hash:
            continue
        nearby = []
        for row in lane.rows:
            if row['score'] < .80 or '=' not in row['t']:
                continue
            other_position = lane.relative_position(row)
            if (other_position and abs(position[0] - other_position[0]) <= .90
                    and abs(position[1] - other_position[1]) <= .65):
                nearby.append(row['raw'])
        if len(nearby) > 1:
            return None  # Cannot tell which of the two lines is the corresponding one.
        if nearby:
            if _formula_reading(nearby[0], key) == reading:
                agreeing_by_image_hash[reference_hash] = reference_id
            else:
                conflicting_by_reading.setdefault(nearby[0], set()).add(reference_id)
    if len(agreeing_by_image_hash) < 2:
        return None
    return sorted(agreeing_by_image_hash.values()), conflicting_by_reading


def _boundary_position(lane, row):
    # Describe an overlapping *line box*. This position cannot identify
    # authorship or assign the reading to either neighbouring question.
    left, top, right, bottom = row['b']
    x, next_top, far, next_bottom = lane.next_prompt['b']
    height = lane.height
    if (not 1.2 * height <= row['h'] <= 3 * height
            or min(right, far) - max(left, x) < .70 * (right-left)
            or not top < next_top < bottom < next_bottom or not .18*height <= bottom-next_top <= .80*height
            or (top+bottom)/2 >= next_top or top <= lane.printed[-1]['b'][3]):
        return None
    end = lane.printed[-1]['b']
    return ((left+right-2*end[2])/(2*height), (top+bottom-2*end[3])/(2*height))


def _boundary_witnesses(work, source_id, lane, references, sources, key):
    region = tuple(work['region'][axis] for axis in ('x', 'y', 'width', 'height'))
    hits = [row for row in lane.rows if row['raw'] == work['text'] and region in (row['orig'], row['precise'])]
    position = _boundary_position(lane, hits[0]) if len(hits) == 1 else None
    if not position:
        return []
    readings = {_formula_reading(text, key) for text in (work['text'], work['notation_reread']['text'])}
    images = {}
    for other_id, other_lane in references.items():
        digest = sources[other_id]['frame_sha256'].lower()
        if digest == sources[source_id]['frame_sha256'].lower():
            continue
        nearby = []
        for row in other_lane.rows:
            if row['score'] < .80 or '=' not in row['t']:
                continue
            other = _boundary_position(other_lane, row)
            if other and abs(other[0]-position[0]) <= .90 and abs(other[1]-position[1]) <= .65:
                nearby.append(row)
        if len(nearby) > 1:
            return []
        if nearby and _formula_reading(nearby[0]['raw'], key) in readings:
            images[digest] = other_id
    return sorted(images.values()) if len(images) >= 2 else []


_WRITTEN_OPERATION = re.compile(r'([0-9]+)[+*/÷−-][0-9()+*/÷−.\-]+=(\d+)\(([\u3400-\u9fff]{1,4}1?)\)')
_ASKED_UNIT = re.compile(r'(?:多少|几)([\u3400-\u9fff]{1,4})[?？]?$')


def _visible_chain(lane, rows, last_readings, printed_units, following, key):
    """A boundary-crossing line must extend two aligned operations on the paper."""
    unit, next_unit = printed_units
    terminal = [r for r in rows if r['score'] >= .90 and len(r['t'].rstrip('?？')) >= 6
                and r['t'].rstrip('?？').endswith(next_unit.group(0).rstrip('?？'))
                and following.rstrip('?？').endswith(r['t'].rstrip('?？'))
                and lane.next_prompt['b'][1] <= r['b'][1] <= lane.next_prompt['b'][3] + 3 * lane.height
                and min(lane.right,r['b'][2])-max(lane.left,r['b'][0]) >= .7*(r['b'][2]-r['b'][0])]
    if len(terminal) != 1 or not lane.printed[-1]['t'].rstrip('?？').endswith(unit.group(0).rstrip('?？')):
        return None
    observed = sorted(lane.rows, key=lambda r: (r['b'][1]+r['b'][3])/2)
    matching = [i for i,r in enumerate(observed) if _formula_reading(r['raw'],key) in last_readings]
    if len(matching) != 1 or matching[0] < 2:
        return None
    end = matching[0]
    chain = observed[end-2:end+1]
    forms = [_WRITTEN_OPERATION.fullmatch(_formula_reading(row['raw'],key)) for row in chain]
    if not all(forms) or min(row['score'] for row in chain)<.80 or not _boundary_position(lane,chain[-1]):
        return None
    successes = [form.group(2) for form in forms[:2]]
    if (min(map(len,successes)) < 2 or successes[0]==successes[1]
            or successes != [form.group(1) for form in forms[1:]] or forms[-1].group(3)!=unit.group(1)
            or any(form.group(3) not in (unit.group(1),unit.group(1)+'1') for form in forms[:2])):
        return None
    gaps = []
    for a,b in zip(chain,chain[1:]):
        first, second, h = a['b'], b['b'], lane.height
        gap=(second[1]+second[3]-first[1]-first[3])/(2*h)
        if (abs(first[0]-second[0])>.65*h or not .85<=gap<=2.1
                or abs(a['angle']-b['angle'])>3 or not lane.relative_position(a)):
            return None
        gaps.append(gap)
    if abs(gaps[1]-gaps[0])>.45:
        return None
    return chain


def _sequence_assignment(work, observation, works, lane, references, geometry, stems, key):
    identity = (observation['section'],observation['preceding_number'])
    following = stems[identity[0],identity[1]+1]
    units = [_ASKED_UNIT.search(stems[identity]), _ASKED_UNIT.search(following)]
    if not all(units) or units[0].group(1)==units[1].group(1):
        return False
    readings = {_formula_reading(t,key) for t in (work['text'],work['notation_reread']['text'])}
    sid = work['source_id']
    chain = _visible_chain(lane,geometry[sid],readings,units,following,key)
    if not chain:
        return False
    witnesses = observation['corroborating_source_ids']
    for row in chain[:2]:
        anchors = [other for other in works if (other['source_id'],other.get('section',''),other.get('number')) == (sid,*identity)
                   and other.get('binding_basis')=='corroborated_print_and_work_region' and other['text']==row['raw']
                   and tuple(other['region'][axis] for axis in ('x','y','width','height')) in (row['orig'], row['precise'])]
        if len(anchors)!=1:
            return False
    for ref in witnesses:
        other = _visible_chain(references[ref],geometry[ref],readings,units,following,key)
        if not other or any(_formula_reading(a['raw'],key).rsplit('(',1)[0] != _formula_reading(b['raw'],key).rsplit('(',1)[0]
                            for a,b in zip(chain[:2],other[:2])):
            return False
    position = _boundary_position(lane,chain[-1])
    rivals = {r.rsplit('(',1)[0]+'('+units[1].group(1)+')' for r in readings}
    for ref,other_lane in references.items():
        if ref in witnesses:
            continue
        for row in other_lane.rows:
            if row['score'] >= .80 and _formula_reading(row['raw'],key) in rivals:
                other_position = _boundary_position(other_lane,row)
                if other_position and abs(position[0]-other_position[0]) <= .90 and abs(position[1]-other_position[1]) <= .65:
                    return False
    work.update(binding='question',binding_basis='corroborated_work_sequence',authorship='unverified',
                number=identity[1],section=identity[0],corroborating_source_ids=witnesses,
                preceding_work_line_indices=[row['i'] for row in chain[:2]],next_prompt_line_index=lane.next_prompt['i'])
    return True


def corroborate_answer_locations(works, questions, sources, *, key, strip_heading, printed_number):
    """Locate work against fully observed, numbered problems in two different photographs."""
    candidates = {}
    for index, work in enumerate(works):
        boundary_review = (work.get('notation_uncertain') and work.get('notation_reread')
                           and (work.get('_review_focus') or {}).get('component') == 'closing_parenthesis')
        if (work['binding'] == 'page_only' and not work.get('reading_conflict')
                and (not work.get('notation_uncertain') or boundary_review) and work['region_scope'] == 'ocr_line' and work['confidence'] >= .80):
            candidates.setdefault(work['source_id'], []).append((index, work))
    if not candidates or len(questions) > 100 or not 3 <= len(sources) <= 100:
        return
    geometry = {
        source_id: _geometry_rows(source['result'], key) for source_id, source in sources.items()
        if isinstance(source.get('frame_sha256'), str) and re.fullmatch(r'[a-fA-F0-9]{64}', source['frame_sha256'])
    }
    stems = {(question['section'], question['number']): key(strip_heading(question['question_text']))
             for question in questions if isinstance(question.get('number'), int)}
    offers = {}
    boundary_offers = {}
    for question in questions:
        number = question.get('number')
        section = question.get('section')
        if not isinstance(number, int) or (section, number + 1) not in stems:
            continue
        stem = stems[section, number]
        following = stems[section, number + 1]
        others = [text for identity, text in stems.items() if identity not in ((section, number), (section, number + 1))]
        lane_options = dict(key=key, strip_heading=strip_heading, number=number, printed_number=printed_number)
        references = {}
        for source_id in question['source_ids']:
            if source_id in geometry:
                lane = _printed_lane(geometry[source_id], stem, following, others, clipped=False, **lane_options)
                if lane:
                    references[source_id] = lane
        if len(references) < 2:
            continue
        boundary_references = None
        for source_id in candidates.keys() & geometry.keys():
            lane = _printed_lane(geometry[source_id], stem, following, others, clipped=True, **lane_options)
            if not lane:
                continue
            for index, work in candidates[source_id]:
                if work.get('notation_uncertain'):
                    if boundary_references is None:
                        # A repeated copy of a complete printed question can be
                        # grouped separately in the inventory. Recheck its own
                        # numbered stem and following prompt in that frame.
                        boundary_references = dict(references)
                        for other_id in geometry.keys() - references.keys():
                            other = _printed_lane(geometry[other_id], stem, following, others, clipped=False, **lane_options)
                            if other:
                                boundary_references[other_id] = other
                    evidence = _boundary_witnesses(work, source_id, lane, boundary_references, sources, key)
                    if evidence:
                        boundary_offers.setdefault(index, []).append((dict(preceding_number=number,
                            following_number=number+1, section=section, basis='overlapping_printed_boundary',
                            corroborating_source_ids=evidence),lane,boundary_references))
                    continue
                position = _observed_work(lane, work)
                if position:
                    reading = _formula_reading(work['text'], key)
                    comparison = _compare_independent_frames(source_id, reading, position, references, sources, key)
                    if comparison:
                        offers.setdefault(index, []).append((question, lane, *comparison))

    for index, placements in offers.items():
        if len(placements) != 1:
            continue
        question, lane, source_ids, conflicts = placements[0]
        work = works[index]
        work.update(corroborating_source_ids=source_ids, prompt_line_indices=[row['i'] for row in lane.printed],
                    next_prompt_line_index=lane.next_prompt['i'])
        identity = dict(number=question['number'], section=question['section'])
        if conflicts:
            # Preserve a shared expression separately when *only* its bracketed
            # unit differs. Never choose a unit by vote, or evaluate the equation.
            readings = [work['text'], *conflicts]
            units = [re.fullmatch(r'([0-9.]+(?:[+*/÷−-][0-9.]+)+=[0-9.]+)\(([^()]{1,8})\)',
                                  _formula_reading(t,key)) for t in readings]
            if (all(units) and len({m.group(1) for m in units}) == 1
                    and len({m.group(2) for m in units}) > 1
                    and all(re.search(r'[\u3400-\u9fff]',m.group(2)) for m in units)):
                work.update(agreed_equation=re.split('[（(]', work['text'], 1)[0], disputed_component='unit')
                current = units[0].group(2)
                alternatives = {m.group(2) for m in units[1:]}
                focus = work.get('_review_focus') or {}
                if (focus.get('stroke_observation') == 'shorter_than_same_line_digit'
                        and re.fullmatch(r'[\u3400-\u9fff]{1,4}1', current) and alternatives == {current[:-1]}):
                    # The alternative exists on other registered ink; no
                    # numeral is supplied or removed from the source transcript.
                    focus['supported_unit'] = current[:-1]
                    # A unit disagreement affects the transcription. The
                    # registered arithmetic body and its question location agree.
                    work.update(binding='question',binding_basis='corroborated_print_and_work_region',
                                authorship='unverified',**identity)
            work.update(reading_conflict=True, region_question=identity, alternative_readings=[
                dict(text=text, source_ids=sorted(frame_ids)) for text, frame_ids in sorted(conflicts.items())
            ])
        else:
            work.update(binding='question', binding_basis='corroborated_print_and_work_region',
                        authorship='unverified', **identity)

    for index, observations in boundary_offers.items():
        if len(observations) == 1:
            evidence,lane,references = observations[0]
            if not _sequence_assignment(works[index],evidence,works,lane,references,geometry,stems,key):
                works[index]['boundary_review'] = evidence


def verified_focus_geometry(source):
    """A review crop can refer to the camera photo only after verifying its recorded transformation."""
    from .local_ocr.text_geometry import validate

    result = source['result']
    lines = result.get('lines') or []
    if not any(isinstance(row, dict) and row.get('arithmetic_focus') for row in lines):
        return None
    try:
        return validate(result.get('text_geometry'), lines, frame_sha256=source['frame_sha256'],
                        text='\n'.join(row['text'] for row in lines))
    except (KeyError, TypeError, ValueError):
        return None


def registered_review_focus(row, component, geometry):
    import cv2
    import numpy as np
    from .local_ocr.text_geometry import polygon

    evidence = row.get('arithmetic_focus')
    if (component not in ('unit','operator','closing_parenthesis') or not geometry or not isinstance(evidence, dict) or evidence.get('component') != component
            or evidence.get('basis') != 'bounded_character_alignment'):
        return None
    size = geometry['prepared_size']
    if geometry['orientation_degrees'] in (90, 270):
        size = size[::-1]
    try:
        corners = np.float32(polygon(evidence.get('box'), np.eye(3), size))
        line = np.float32(row['box'])
        if any(cv2.pointPolygonTest(line, (float(x), float(y)), True) < -1.5 for x, y in corners):
            return None
        if cv2.contourArea(corners) > .62 * cv2.contourArea(line):
            return None
        frame_size = geometry['frame_size']
        projected = polygon(corners, np.linalg.inv(geometry['frame_to_ocr']), frame_size)
    except (ValueError, TypeError, KeyError, np.linalg.LinAlgError, cv2.error):
        return None

    def bounds(points):
        left, top = np.min(points, axis=0)
        right, bottom = np.max(points, axis=0)
        return dict(x=float(left), y=float(top), width=float(right-left), height=float(bottom-top))

    result = dict(component=component, basis=evidence['basis'], region=bounds(corners),
                  frame_region=bounds(np.asarray(projected) / frame_size))
    observations = {'unit':'shorter_than_same_line_digit', 'closing_parenthesis':'same_line_closing_parenthesis',
                    'operator':'separate_lower_mark'}
    if evidence.get('stroke_observation') == observations[component]:
        result['stroke_observation'] = observations[component]
        from .local_ocr.arithmetic_focus import validated_pixel_reading
        witness = validated_pixel_reading(row['text'], evidence)
        if witness:
            result['pixel_reading'] = witness
    return result
