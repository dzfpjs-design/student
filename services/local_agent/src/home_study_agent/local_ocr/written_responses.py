"""Visible work beside a problem. OCR confidence describes the reading, not who wrote it."""
from collections import defaultdict
import re
from unicodedata import normalize

import cv2
import numpy as np


_EXPLICIT = re.compile(r'^(?:答(?:案)?|答曰)\s*[:：]\s*\S')
_WORK = re.compile(r'^(?:列式|解|算式)\s*[:：]\s*')
_NUMBER = r'\d+(?:[.,．]\d+)?'
_MATH = re.compile(r'[\d\s.,，．()（）=＝+＋\-－−×xX*·÷/:：%％²³元角分米千厘毫克吨斤升时秒天日个朵本支枝双件辆人棵张组座盒包筐瓶杯只页台条份块班次岁圆平方立方余…]+')
_ROW = re.compile(r'([+＋\-−－×*÷/])?\s*(\d{1,8}(?:[.．]\d+)?)')
_UNCLEAR_OPERATOR = re.compile(
    r'(?=[^=]*[+×÷*/−-])'
    r'[0-9.+×÷*/−()-]{1,45}(?<=\d)#(?=\d)[0-9.+×÷*/−()-]{1,45}=[0-9]+(?:\.\d+)?(?:\([\u3400-\u9fff]{1,4}\))?')
_COMPLETE = re.compile(r'[？?][”」）)]?$|(?:求出|求|计算|列式计算|算出)[^。；;？?]{2,50}[。！!]$')
_MODEL = re.compile(r'参考答案|(?:示例|例题|答案解析|解题示范|参考解答|例如)\s*[:：]?')
_SHORT = re.compile(r'^(?=.{2,40}$)(?=.*[\d一二三四五六七八九十])[^？?：:；;]*(?:米|秒|元|吨|克|人|辆|个|本|次|升|千克|分钟|小时|件|棵|张|台|支|天|条)[。.!！]?$')


def _equation(text):
    expression = _WORK.sub('', text.strip())
    if '#' in normalize('NFKC', expression):
        return bool(_UNCLEAR_OPERATOR.fullmatch(''.join(normalize('NFKC', expression).split())))
    if not _MATH.fullmatch(expression) or not re.search(r'\d', expression):
        return False
    sides = re.split('[=＝]', expression)
    return len(sides) >= 2 and all(re.search(_NUMBER, s) for s in sides)


def _uncertain_notation(text):
    # A broken parenthesis can obscure a divisor or a unit. Preserve the
    # transcript for page review while withholding assignment to the prompt.
    normalized = normalize('NFKC', text)
    # A gap inside digits can hide a pencil operator. Do not turn two
    # numbers into one or treat a missing operand as an observed answer.
    if ('#' in normalized or re.search(r'\d\s+\d|[+\-−×xX*÷/:·]\s*=|=\s*[×xX*÷/:·]', normalized)):
        return True
    for side in normalized.split('='):
        depth = 0
        for ch in side:
            depth += (ch == '(') - (ch == ')')
            if depth < 0:
                return True
        if depth or re.search(r'\(\s*\)|[+\-−×xX*÷/:·]\s*$', side):
            return True
    return False


def _joined_answers(text):
    normalized = normalize('NFKC', text)
    return normalized.count('=') > 1 and re.search(r'\([^()]*[\u3400-\u9fff][^()]*\)\s*\d', normalized) is not None


def _ink(image, rect):
    x, y, w, h = rect
    roi = image[y:y+h, x:x+w]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    # The background varies over the paper in a shadow; compare each stroke to its
    # own nearby paper. A dark flat patch cannot by itself substantiate a reading.
    k = max(3, min(15, h//3*2+1))
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k,k)))
    ink = cv2.subtract(background, gray) >= max(5, int(np.percentile(gray, 85)*.045))
    count = np.count_nonzero(ink)
    if count < max(9, roi.shape[0]*roi.shape[1]*.003):
        return None
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    blue = (hsv[:,:,0] >= 92) & (hsv[:,:,0] <= 143) & (hsv[:,:,1] >= 65)
    return 'blue' if np.count_nonzero(blue & ink) >= max(12, count*.55) else 'neutral'


def _inside(a, b):
    x,y,w,h = a
    bx,by,bw,bh = b
    return x >= bx-1 and y >= by-1 and x+w <= bx+bw+1 and y+h <= by+bh+1


def _same_ink_line(candidate_box, printed_box):
    x, y, w, h = candidate_box
    u, v, s, t = printed_box
    overlap = max(0, min(x+w, u+s)-max(x,u)) * max(0, min(y+h, v+t)-max(y,v))
    return overlap >= .65*w*h and overlap >= .17*s*t


def _vertical(first, op, last):
    tokens = [_ROW.fullmatch(r['text'].strip()) for r in (first,op,last)]
    if not all(tokens) or tokens[0][1] or not tokens[1][1] or tokens[2][1]:
        return False
    rects = [r['rect'] for r in (first,op,last)]
    return all(min(x+w, nx+nw)-max(x,nx) >= .5*min(w,nw)
               and y+h*.6 < ny <= y+h+2*max(h,nh) for (x,y,w,h),(nx,ny,nw,nh) in zip(rects,rects[1:]))


def verified_prompt(block):
    """Accept only a raw OCR prefix whose whole suffix is accounted for line-by-line."""
    prompt=block.get('printed_question_text')
    rows=block.get('written_response_candidates')
    if not isinstance(prompt,str) or not prompt.strip() or not isinstance(rows,list) or not rows:
        return None
    if not all(isinstance(r,dict) and r.get('binding')=='question' and r.get('review_required') is True
               and isinstance(r.get('text'),str) and r['text'].strip() for r in rows):
        return None
    return prompt if block.get('text') == '\n'.join([prompt,*(r['text'] for r in rows)]) else None


def attach_written_responses(prepared_bgr, blocks, lines):
    """Annotate trustworthy question blocks and return all located candidate rows.

    The BGR pixels and OCR quadrilaterals must have the same prepared coordinate
    system. Distinct ink and response layout are both reviewable evidence. Raw
    OCR, grading marks and independently scored answers remain the caller's data.
    """
    from .service import _line_bbox

    if not isinstance(prepared_bgr, np.ndarray) or prepared_bgr.ndim != 3 or prepared_bgr.shape[2] != 3:
        return []
    height,width = prepared_bgr.shape[:2]
    if min(width,height) < 2 or not isinstance(lines,list) or not isinstance(blocks,list):
        return []
    rows = []
    by_text = defaultdict(list)
    for i,line in enumerate(lines):
        if not isinstance(line,dict) or not isinstance(line.get('text'),str):
            continue
        rect = _line_bbox(line)
        confidence = line.get('confidence')
        if (not rect or not _inside(rect,(0,0,width,height)) or rect[0]<0 or rect[1]<0
                or rect[0]+rect[2]>width or rect[1]+rect[3]>height
                or type(confidence) not in (int,float) or not .70 <= confidence <= 1):
            continue
        x,y,w,h = rect
        if min(w,h)<2 or not line['text'].strip():
            continue
        ink = _ink(prepared_bgr,rect)
        if not ink:
            continue
        row=dict(index=i,text=line['text'],confidence=round(confidence,4),ink=ink,rect=rect,
                 conflict=line.get('local_reread_conflict') is True,
                 uncertain_notation=_uncertain_notation(line['text']) if _equation(line['text']) else False)
        rows.append(row)
        by_text[line['text']].append(row)

    # A second pass may report uncertainty only on the alternate row. The
    # first reading of the same ink must not retain ownership of the answer.
    disputed = [r for r in rows if r['conflict']]
    for row in rows:
        if any(other['text'] != row['text'] and _same_ink_line(other['rect'], row['rect'])
               for other in disputed):
            row['conflict'] = True

    def candidate(row, binding, distinct=False):
        x,y,w,h = row['rect']
        return dict(text=row['text'], confidence=row['confidence'], bbox=[round(n,6) for n in
                    (x/width,y/height,(x+w)/width,(y+h)/height)], basis='separate_ink' if distinct else 'response_layout',
                    binding=binding, review_required=True, **({'reading_conflict': True} if row['conflict'] else {}))

    # Keep clearly observed equations or labelled answers even when no reliable
    # question boundary exists. Do not invent a question number for these rows.
    found={}
    for row in rows:
        text = row['text']
        if _MODEL.search(text):
            continue
        line = lines[row['index']]
        if 'observed_equation_prefix' in line:
            prefix = line['observed_equation_prefix']
            if not (line.get('review_only') is True and row['conflict'] and isinstance(prefix, dict)
                    and prefix.get('region_scope') == 'entire_ocr_line' and type(prefix.get('start')) is int
                    and prefix['start'] == 0 and type(prefix.get('end')) is int and 0 < prefix['end'] < len(text)
                    and prefix.get('text') == text[:prefix['end']] and _equation(prefix['text'])):
                continue
            # The box locates the whole OCR line. No sub-line ink coordinates
            # or problem ownership have been established for this substring.
            item = dict(candidate(row, 'page_only'), text=prefix['text'], region_scope='entire_ocr_line')
            unit = prefix.get('unit')
            if isinstance(unit, str) and 0 < len(unit) <= 8 and re.match(
                    r'\s*[(（]\s*' + re.escape(unit) + r'\s*[)）]', text[prefix['end']:]):
                item['observed_unit'] = unit
            found[row['index']] = item
        elif not _joined_answers(text) and (_equation(text) or _EXPLICIT.match(text.strip())):
            item = candidate(row,'page_only')
            if row['uncertain_notation']:
                item['notation_uncertain'] = True
            found[row['index']] = item
    proposals=defaultdict(list)
    example_rows=set()
    for block in blocks:
        if not isinstance(block,dict) or block.get('block_kind') not in ('question','fragment'):
            continue
        box=block.get('bbox_xywh')
        if not isinstance(box,(list,tuple)) or len(box)!=4 or not all(type(n) in (int,float) and np.isfinite(n) for n in box):
            continue
        block.pop('printed_question_text',None)
        block.pop('written_response_candidates',None)
        texts=str(block.get('text') or '').splitlines()
        ordered=[]
        for t in texts:
            hits=[r for r in by_text[t] if _inside(r['rect'],box)]
            ordered.append(hits[0] if len(hits)==1 else None)
        if any(_MODEL.search(t) for t in texts):
            printed_rows = [r['rect'] for r in ordered if r]
            for r in rows:
                if r['rect'] in printed_rows or (r['conflict'] and any(
                        _same_ink_line(r['rect'], printed) for printed in printed_rows)):
                    example_rows.add(r['index'])
            continue
        vertical=set()
        for start in range(len(ordered)-2):
            triplet=ordered[start:start+3]
            if all(triplet) and _vertical(*triplet):
                for r in triplet:
                    vertical.add(r['index'])
                    found.setdefault(r['index'],candidate(r,'page_only'))
        # A fragment can be a collage of several printed questions and attempts.
        # Its rows survive on the page, but question ownership requires a single
        # sound boundary and a complete printed prompt.
        if block.get('block_kind')!='question' or block.get('needs_manual_boundary_check') is not False:
            continue
        ends=[i for i,t in enumerate(texts) if _COMPLETE.search(t.strip())]
        if len(ends)!=1 or ends[0]+1==len(texts) or any(r is None or r['conflict'] or r['uncertain_notation'] for r in ordered):
            continue
        k=ends[0]+1
        prompt,tail=ordered[:k],ordered[k:]
        if any(_equation(t['text']) or _EXPLICIT.match(t['text'].strip()) for t in prompt):
            continue
        last_prompt=prompt[-1]['rect']
        if any(r['rect'][1]<last_prompt[1]+last_prompt[3]*.65 for r in tail):
            continue
        # A page detector sometimes returns one box spanning both columns.
        # Keep work outside the printed lane on the page for parent review.
        left = min(p['rect'][0] for p in prompt)
        right = max(p['rect'][0]+p['rect'][2] for p in prompt)
        if any(x+w <= left-h or x >= right+h for x, _, w, h in (r['rect'] for r in tail)):
            continue
        work=[]
        for r in tail:
            text=r['text'].strip()
            distinct=all(p['ink']=='neutral' for p in prompt) and r['ink']=='blue'
            known=r['index'] in found or r['index'] in vertical
            if not known and not (_SHORT.fullmatch(text) and (work or distinct)):
                break
            work.append(candidate(r,'question',distinct))
        if len(work)==len(tail):
            for r in tail:
                proposals[r['index']].append(block)
            block['printed_question_text']='\n'.join(texts[:k])
            block['written_response_candidates']=work
    for block in blocks:
        if not isinstance(block,dict) or not block.get('written_response_candidates'):
            continue
        tail=block['written_response_candidates']
        indices=[k for k, owners in proposals.items() if any(b is block for b in owners)]
        if any(len(proposals[i])!=1 or i in example_rows for i in indices):
            block.pop('written_response_candidates',None);block.pop('printed_question_text',None)
            continue
        for i,c in zip(indices,tail):
            found[i]=c
    for i in example_rows:
        found.pop(i,None)
    if found and len(lines) <= 300:
        from ..document_answer_regions import measure_local_ink
        for line in lines:
            if isinstance(line,dict) and line.get('box') is not None:
                profile=measure_local_ink(prepared_bgr,line['box'])
                if profile is not None:
                    line['paper_ink_contrast']=profile
    return sorted(found.values(), key=lambda row: (row['bbox'][1],row['bbox'][0]))
