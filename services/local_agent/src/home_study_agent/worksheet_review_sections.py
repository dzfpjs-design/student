"""Local, read-only navigation through one OCR transcript.

A printed figure label is a locator, never a question number, a verified
diagram, an answer binding, or permission to send any part of an image.
"""
import re
from collections import defaultdict
from math import hypot

from .local_ocr.text_geometry import validate
from .worksheet_geometry import _FIGURE, _TOPIC, _text, caption


_PART = re.compile(r'^\s*[（(]\s*([1-9]\d?)\s*[)）]')
_BREAK = re.compile(r'^(?:解答|答案|解析|解|答|得)[：:]|^第\d+题|^\d+[、.．](?!\d)|^[一二三四五六七八九十]+[、.．]')
_END = re.compile(r'[？?。！!]$')
_CHINESE = re.compile('[\u3400-\u9fff]')


def _eligible(line):
    score = line.get('confidence')
    return (type(score) in (int, float) and .8 <= score <= 1 and
            line.get('kind') == 'printed' and not line.get('local_reread_conflict') and
            0 < len(line['text']) <= 240 and not any(c in line['text'] for c in '\r\n'))


def _lane(lines, head, label_index):
    """Project rows along this printed baseline, including a side caption."""
    (x, y), (ex, ey), _, (lx, ly) = lines[head]['box']
    width = hypot(ex-x, ey-y)
    height = hypot(lx-x, ly-y)
    if height < 3 or width < height*3 or ex <= x or abs(ey-y) > .35*(ex-x):
        return []
    u,v = (ex-x)/width, (ey-y)/width

    def project(line):
        points = line['box']
        # Deskew relative to the stem, not to a global order for both pages.
        a = [((px-x)*u + (py-y)*v)/height for px,py in points]
        b = [((py-y)*u - (px-x)*v)/height for px,py in points]
        return min(a), max(a), sum(b)/4, max(b)-min(b)

    span = width/height
    left, right, bottom, _ = project(lines[label_index])
    label_x = (left + right) / 2
    if not (.75 <= bottom <= 20 and -.5 <= label_x <= span + max(2, min(3.5, span * .26))):
        return []
    side_label = label_x > span + 2
    rows = []
    for i,line in enumerate(lines):
        if i in (head, label_index):
            continue
        start, end, center, tall = project(line)
        if (side_label and .2 < center <= bottom + .5 and span < start < label_x
                and (_FIGURE.search(line['text']) or _BREAK.match(_text(line['text'])))):
            return []
        if not .84 < center < min(bottom+3,12) or not -1.35 <= start <= 2.1:
            continue
        rows.append((center, i, end, tall))
    found = [lines[head]['text']]
    last = .5
    rows.sort()
    for index,(center,i,end,tall) in enumerate(rows):
        if center-last > 1.7:
            break
        if (index+1 < len(rows) and rows[index+1][0]-center < .4):
            break
        line = lines[i]
        text = line['text']
        clean = _text(text)
        if (not _eligible(line) or not .35 <= tall <= 2 or end > span+2.5
                or _BREAK.match(clean) or _FIGURE.search(clean) or not _CHINESE.search(clean)
                or '★' in clean or '☆' in clean or '=' in clean):
            break
        if _END.search(found[-1].strip()) and not _PART.match(text):
            break
        last = center
        found.append(text)
    if side_label:
        # Off to the right of a narrow stem, require the same left-aligned
        # sequence of subquestions before treating this as a side illustration.
        numbers = [int(m[1]) for row in found if (m := _PART.match(row))]
        if numbers[:2] != [1, 2]:
            return []
    return found


def _section(label, rows):
    main, parts = [], []
    for text in rows:
        marker = _PART.match(text)
        if marker:
            if int(marker[1]) != len(parts)+1:
                break
            parts.append({'number': int(marker[1]), 'lines': []})
        (parts[-1]['lines'] if parts else main).append(text)
    if not main:
        return None
    return dict(figure=label, lines=main, parts=parts)


def _group(lines):
    captions, references = defaultdict(list), defaultdict(list)
    for i,line in enumerate(lines):
        text = _text(line['text'])
        if caption(text):
            captions[text].append(i)
        else:
            for label in _FIGURE.findall(text):
                references[label].append(i)
    result = []
    for label, hits in references.items():
        if len(hits) != 1 or len(captions[label]) != 1:
            continue
        head, cap = hits[0], captions[label][0]
        if not (_eligible(lines[head]) and _eligible(lines[cap])):
            continue
        text = _text(lines[head]['text'])
        if (len(_FIGURE.findall(text)) != 1 or text.index(label) > 12 or
                not (_TOPIC.search(text) or re.search(r'(?:把|将|如|见|观察)图', text))
                or len(_CHINESE.findall(text)) < 4 or re.match('^(?:解答|答案|解析|解|答|得)[：:]',text)):
            continue
        item = _section(label, _lane(lines, head, cap))
        if item:
            result.append(item)
            if len(result) == 24:
                break
    return result


def review_sections(details, text):
    """On any evidence mismatch leave the existing plain text untouched."""
    try:
        frame = details['monitor_frame_sha256']
        pipeline = details['local_pipeline']
        lines = details['lines']
        if (details.get('monitor_capture_kind') != 'single_frame' or
                not isinstance(frame,str) or not re.fullmatch('[a-f0-9]{64}',frame)
                or frame != pipeline['image_sha256'] or
                pipeline['quality']['orientation_evidence']['ambiguous'] is not False
                or not isinstance(lines, list) or not 1 <= len(lines) <= 512
                or text != '\n'.join(line['text'] for line in lines) or '图' not in text):
            return []
        validate(pipeline['text_geometry'],lines,frame_sha256=frame,text=text)
        return _group(lines)
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, AttributeError):
        return []


def flag_numeric_differences(readings):
    """Point to another visible reading, never vote on or replace a digit.

    A figure number can be reused on another page. Compare only long printed
    stems with identical words from the same capture run. No subquestions or
    answers are copied. This is a warning, not evidence of page identity.
    """
    by_stem = defaultdict(list)
    for item, details in readings:
        generation = details.get('monitor_generation')
        phase = details.get('monitor_capture_phase')
        frame = details['monitor_frame_sha256']
        if type(generation) is not int or generation < 0 or not isinstance(phase, str) or not phase:
            continue
        for section in item['paper_sections']:
            label = section['figure']
            body = _text(''.join(section['lines'])).partition(label)[2]
            words = ''.join(re.findall(r'[a-zA-Z\u3400-\u9fff]', body))
            if len(words) < 12:
                continue
            values = re.findall(r'[0-9]+(?:\.[0-9]+)?|[+÷×−-]', body)
            key = generation, phase, label, words
            by_stem[key].append((item['artifact_id'], frame, section, values))
    for group in by_stem.values():
        for aid, frame, section, values in group:
            for other, digest, _, alternate in group:
                if other != aid and frame != digest and values != alternate:
                    section['numeric_conflict_with'] = other
                    break
