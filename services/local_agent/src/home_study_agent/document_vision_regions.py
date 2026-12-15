"""Cloud second reading of selected, source-bound worksheet lines."""
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from hashlib import sha256
from io import BytesIO
import json
import re
from threading import Lock
from time import monotonic
from unicodedata import normalize

import cv2
import numpy as np
from PIL import Image

from .document_page_question_inventory import _printed_number
from .local_ocr import text_geometry
from .local_ocr.written_responses import verified_prompt

GATE = 'source_bound_worksheet_line_ink.v1'
SUBJECTS = ('数学', '物理', '化学', '生物', '地理', '语文', '英语', '历史', '道德与法治', '科学')
PROMPT = """独立试读这张学习纸的若干可见行。每行左侧独立印有系统添加的行序号（从1开始），仅供对应图像。
逐行读取序号右侧的实际笔画，优先区分运算符、括号、单位，不要据算式结果纠错。每行如有右侧竖线，其后只展示同一行局部放大，不要重复抄入。看见截断文字只返回可见部分。
不可辨、空白或遮挡的行请 abstain，绝不补全题目或猜测答案归属、学科或学生是否正确。
返回 JSON {"rows":[{"slot":1,"reading":"原样可见文字","visibility":"readable"}]}。
visibility 只能为 readable、partial、unreadable。unreadable 的 reading 是空字符串。每行只返回一次。"""

def compact(text):
    return ''.join(normalize('NFC', text).translate(str.maketrans('（）＝＋－．','()=+-.')).split())


def transcription_key(text):
    # A gap between two digit groups can be the boundary between answers.
    # Preserve it for comparison even though the approximate crop search uses
    # a whitespace-free form.
    return tuple(compact(part) for part in re.split(r'(?<=\d)\s+(?=\d)', text))



def _subject_headings(text):
    return [subject for subject in SUBJECTS if re.search(
        r'(?:学科|科目)\s*[:：]\s*' + subject + r'|^\s*' + subject + r'\s*(?:练习|试卷|作业|教材|课本|测验|$)',text)]


def has_focal_dispute(result):
    candidates = list(result.get('written_response_candidates') or [])
    for block in result.get('question_blocks') or []:
        if not isinstance(block,dict):
            continue
        if 'conflicting_local_transcription' in (block.get('boundary_review_reasons') or []):
            return True
        candidates.extend(block.get('written_response_candidates') or [])
    return any(isinstance(item,dict) and (item.get('reading_conflict') or item.get('notation_uncertain'))
               for item in candidates)

def select_rows(result, *, all_targets=False):
    """Select local disputes and visible printed fragments without guessing ownership."""
    lines = result.get('lines') or []
    blocks = result.get('question_blocks') or []
    candidates = result.get('written_response_candidates') or []
    work, owners, printed, fragments = {}, {}, set(), set()
    for item in candidates:
        if isinstance(item, dict) and item.get('review_required') is True:
            work[item.get('text')] = item
    for block in blocks:
        if not isinstance(block, dict):
            continue
        text = block.get('text') or ''
        number = _printed_number(text)
        prompt = verified_prompt(block)
        if prompt and number and block.get('needs_manual_boundary_check') is False:
            for item in block['written_response_candidates']:
                owners.setdefault(item['text'], []).append(number)
                work[item['text']] = item
        for line in (prompt or text).splitlines():
            if (block.get('block_kind') == 'fragment' or
                    {'missing_question_start','malformed_question_start','conflicting_local_transcription'}
                    .intersection(block.get('boundary_review_reasons') or ())):
                fragments.add(line)
            elif prompt or _printed_number(line) or any(s in line for s in SUBJECTS):
                printed.add(line)
    from .worksheet_geometry import caption, without_figure_numbers
    counts = Counter(line.get('text') for line in lines)
    targets, context, headings = [], [], []
    for i, line in enumerate(lines):
        text = line.get('text') or ''
        if caption(text):
            continue
        math_text = without_figure_numbers(text) if '图' in text else text
        is_equation = bool(re.search(r'\d', math_text) and re.search(r'[=＝+÷×−]', math_text))
        candidate = work.get(text, {})
        dispute = any(line.get(key) for key in ('local_reread_conflict', 'notation_reread', 'operator_reread','arithmetic_focus'))
        if is_equation and (dispute or candidate.get('reading_conflict') or candidate.get('notation_uncertain')
                            or candidate.get('binding') == 'page_only'):
            owner = owners.get(text, [])
            number = owner[0] if counts[text] == 1 and len(owner) == 1 else None
            targets.append((i, 'work', number, False))
        elif len(text.strip())<=36 and _subject_headings(text) and not is_equation:
            headings.append((i,'printed',None,False))
        elif text in fragments and len(text.strip()) >= 5 and not is_equation:
            targets.append((i, 'printed', _printed_number(text), True))
        elif text in printed and len(text.strip()) >= 4 and not is_equation:
            context.append((i, 'printed', _printed_number(text), False))
    if not targets:
        return []
    # Prioritize located glyph disputes over ordinarily unassigned work. When
    # both ink and a cropped printed stem need review, retain room for each.
    def priority(row):
        line = lines[row[0]]
        return (row[1]!='work', not bool(line.get('arithmetic_focus')),
                not bool(line.get('local_reread_conflict')), row[0])
    targets.sort(key=priority)
    if all_targets:
        return targets
    chosen = targets[:4]
    if len(chosen)==4 and all(row[1]=='work' for row in chosen):
        fragment = next((row for row in targets if row[3]),None)
        if fragment is not None:
            chosen[-1] = fragment
    if context:
        nearest = min(context, key=lambda row: (min(abs(row[0]-r[0]) for r in chosen), row[0]))
        chosen.append(nearest)
    if len(headings)==1:
        chosen.append(headings[0])
    return sorted(chosen)


@dataclass(frozen=True)
class RegionSheet:
    png: bytes = field(repr=False)
    width: int
    height: int
    rows: tuple = field(repr=False)
    frame_sha256: str
    skipped_regions: int
    source_ocr_sha256: str = ''
    gate_version: str = GATE


class RecentRegionSheets:
    """Brief in-memory retention of approved binary strips only, purged on privacy cleanup."""
    def __init__(self):
        self._items = OrderedDict()
        self._lock = Lock()

    def clear(self, child_id=None):
        with self._lock:
            for key in list(self._items):
                if child_id is None or key[0] == child_id:
                    del self._items[key]

    def access(self, child_id, preview_id, sheet=None):
        now = monotonic()
        key = (child_id, preview_id)
        with self._lock:
            while self._items and next(iter(self._items.values()))[0] < now - 300:
                self._items.popitem(last=False)
            if sheet is not None:
                self._items.pop(key, None)
                self._items[key] = (now, sheet)
                while len(self._items) > 12:
                    self._items.popitem(last=False)
            item = self._items.get(key)
            return item[1] if item else None



def _paper_chroma(pixels):
    if len(pixels)<48:
        return None
    level=pixels.mean(axis=1)
    lo,hi=np.percentile(level,(62,90))
    background=pixels[(level>=lo)&(level<=hi)]
    if len(background)<32 or np.median(background[:,0])<24:
        return None
    ratios=background.astype(float)/np.maximum(1,background[:,0,None])
    return np.median(ratios,axis=0)


def _blue_paper_reference(frame,lines,geometry,private):
    # A camera can tint the paper blue. Establish its color from independent
    # printed rows outside private locations before interpreting target ink.
    samples=[]
    centers=[]
    for i,line in enumerate(lines[:180]):
        if (i in private or len(line['text'].strip())<6 or line.get('confidence',0)<.75
                or not re.search(r'[\u3400-\u9fffA-Za-z]{2}',line['text']) or _only_arithmetic(line['text'])):
            continue
        poly=np.asarray(geometry['lines'][i]['frame_polygon'],np.int32)
        x,y,w,h=cv2.boundingRect(poly)
        if min(w,h)<4:
            continue
        step=max(1,int(np.sqrt(w*h/1500)))
        crop=frame[y:y+h:step,x:x+w:step]
        mask=np.zeros(crop.shape[:2],np.uint8)
        cv2.fillConvexPoly(mask,((poly-[x,y])/step).astype(np.int32),1)
        pixels=crop[mask>0]
        if len(pixels)<48:
            continue
        luminance=pixels.mean(axis=1)
        if np.percentile(luminance,90)-np.percentile(luminance,3)<10:
            continue
        tone=_paper_chroma(pixels)
        if tone is not None:
            samples.append(tone)
            centers.append(poly.mean(axis=0))
    if len(samples)<3:
        return None
    reference=np.median(samples,axis=0)
    near=np.max(np.abs(np.asarray(samples)-reference),axis=1)<=.10
    if (near.sum()<3 or near.mean()<.65 or np.linalg.norm(np.ptp(np.asarray(centers)[near],axis=0))
            < .12*min(frame.shape[:2]) or not (.64<=reference[2]<=.89 and .70<=reference[1]<=1.03)):
        return None
    return reference

def _strip(image, polygon, detectors, corrected=None, excluded_polygons=(), paper_reference=None, ink_threshold=.18):
    points = np.asarray(polygon, dtype=np.float32)
    width = round(max(np.linalg.norm(points[1]-points[0]), np.linalg.norm(points[2]-points[3])))
    height = round(max(np.linalg.norm(points[3]-points[0]), np.linalg.norm(points[2]-points[1])))
    if not 8 <= height <= 230 or not .75 <= width / height <= 100 or width < 12:
        return None
    factor = min(1., 168 / height, 1200 / width) if excluded_polygons else min(2., 64 / height, 1024 / width)
    w, h = max(2,round(width * factor)), max(2,round(height * factor))
    dest = np.float32([[0,0],[w-1,0],[w-1,h-1],[0,h-1]])
    transform = cv2.getPerspectiveTransform(points,dest)
    crop = cv2.warpPerspective(image,transform,(w,h))
    gray_face = cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY)
    if any(len(det.detectMultiScale(view,scaleFactor=1.1,minNeighbors=3,minSize=(20,20)))
           for det in detectors for view in (gray_face,cv2.flip(gray_face,1),cv2.rotate(gray_face,cv2.ROTATE_180))):
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    colored = hsv[:,:,1] > 55
    hue = hsv[:,:,0]
    # Ink may be graphite, black, blue or red. Reject skin, broad marks and pictures.
    color_ok = (hue <= 8) | (hue >= 165) | ((hue >= 92) & (hue <= 145))
    if (colored & ~color_ok).mean() > .006:
        return None
    neutralized = False
    if colored.mean()>.45 and paper_reference is not None:
        tone=_paper_chroma(crop.reshape(-1,3))
        if (tone is not None and .60<=tone[2]<=.91 and .66<=tone[1]<=1.04
                and np.max(np.abs(tone-paper_reference))<=.12):
            neutralized = True
            balanced=np.uint8(np.clip(crop.astype(float)/tone[None,None,:],0,255))
            hsv=cv2.cvtColor(balanced,cv2.COLOR_BGR2HSV)
            colored=hsv[:,:,1]>55
            hue=hsv[:,:,0]
            color_ok=(hue<=8)|(hue>=165)|((hue>=92)&(hue<=145))
    if (colored & ~color_ok).mean()>.006 or colored.mean()>.45:
        return None
    gray = cv2.cvtColor(crop,cv2.COLOR_BGR2GRAY) if neutralized else crop.min(axis=2)
    minimum_level = 45 if neutralized else 125
    if np.percentile(gray,65)<minimum_level and corrected is not None:
        gray = cv2.warpPerspective(corrected,transform,(w,h))
    # A dim gray patch may carry real pencil strokes. Require contrast above
    # the local noise, aligned components and an independent same-strip read.
    noise = np.median(cv2.absdiff(gray,cv2.medianBlur(gray,3)))
    if np.percentile(gray,65)<42 or np.percentile(gray,90)-np.percentile(gray,3)<max(9,5*noise):
        return None
    k = 17 if excluded_polygons else max(5, min(23, h//2*2+1))
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(k,k)))
    contrast = cv2.subtract(background,gray)
    ink = np.uint8(contrast >= max(7,round(np.median(background)*.05)))
    if ink.mean()>.44 or excluded_polygons and neutralized:
        # Requiring darker strokes may recover a textured sheet while reducing
        # released pixels. Density, stroke shape and the optical reread still apply.
        ink = np.uint8(contrast >= np.maximum(max(6,4*noise+3),background.astype(float)*ink_threshold))
    if not .007 <= ink.mean() <= .44:
        return None
    if colored.any():
        # Saturation must follow the narrow dark strokes, not the body of an
        # object. Binarization must not turn a flat colored patch into an outline.
        dilation = cv2.dilate(ink,np.ones((3,3),np.uint8))>0
        if np.count_nonzero(colored & ~dilation)>max(3,.015*colored.sum()):
            return None
        thickness = cv2.distanceTransform(np.pad(np.uint8(colored),1),cv2.DIST_L2,5)
        if thickness.max()>max(3.5,.14*h):
            return None
    n, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    if n < 3 or any(area > .2*w*h or (sw>.8*w and sh>.8*h) for _,_,sw,sh,area in stats[1:]):
        return None
    if excluded_polygons:
        # OCR rectangles of nearby ordinary rows can overlap slightly even when
        # their inks are distinct. Remove all intersecting neighboring pixels
        # before independent OCR; a readable equation must survive the mask.
        mask = np.zeros_like(ink)
        for poly in excluded_polygons:
            peer = np.asarray(poly,np.float32)
            if np.any(peer.min(axis=0)>points.max(axis=0)+2) or np.any(points.min(axis=0)>peer.max(axis=0)+2):
                continue
            mapped = cv2.perspectiveTransform(peer[None],transform)[0]
            cv2.fillConvexPoly(mask,np.rint(mapped).astype(np.int32),1)
        ink[cv2.dilate(mask,np.ones((5,5),np.uint8))>0] = 0
        if np.count_nonzero(ink)<16:
            return None
    return cv2.copyMakeBorder(np.where(ink,0,255).astype('uint8'),6,6,6,6,cv2.BORDER_CONSTANT,value=255)



def _focused_strip(strip, line, points):
    """Magnify only existing released pixels inside the OCR-aligned component."""
    focus = line.get('arithmetic_focus') or {}
    component = focus.get('component')
    if focus.get('basis') != 'bounded_character_alignment' or component not in ('unit','closing_parenthesis','operator'):
        return strip, None
    polygon = np.asarray(focus.get('box'),np.float32)
    if polygon.shape != (4,2) or not np.isfinite(polygon).all():
        return strip, None
    h,w = strip.shape
    target = np.float32([[6,6],[w-7,6],[w-7,h-7],[6,h-7]])
    transform = cv2.getPerspectiveTransform(np.asarray(points,np.float32),target)
    bounds = cv2.perspectiveTransform(polygon[None],transform)[0]
    x,y = np.floor(bounds.min(axis=0)).astype(int)
    right,bottom = np.ceil(bounds.max(axis=0)).astype(int)+1
    if not (2<=x<right<=w-2 and 2<=y<bottom<=h-2 and 3<=right-x<=.68*w and bottom-y>=4):
        return strip, None
    cut = strip[y:bottom,x:right]
    if not (cut==0).any():
        return strip, None
    scale = min(3., 110/cut.shape[0],180/cut.shape[1])
    zoom = cv2.resize(cut,None,fx=scale,fy=scale,interpolation=cv2.INTER_NEAREST)
    panel = np.full((max(h,zoom.shape[0])+8,w+zoom.shape[1]+30),255,np.uint8)
    top = (panel.shape[0]-h)//2
    panel[top:top+h,:w] = strip
    top = (panel.shape[0]-zoom.shape[0])//2
    panel[top:top+zoom.shape[0],w+24:w+24+zoom.shape[1]] = zoom
    panel[5:-5,w+10] = 0
    return panel, component


_UNITS = re.compile(
    r'平方(?:千米|厘米|分米|毫米|米)|立方(?:厘米|分米|米)|(?:毫|千)克|(?:千|毫|分|厘)米|'
    r'摄氏度|分钟|小时|公顷|(?:毫|公)升|kg|km|cm|mm|mg|m[Ll]|m[23]?|g|[Ll]|'
    r'[岁度°元角分米秒时天吨克升个人辆张本页次份支件盒组棵袋朵筐只台根条块双瓶包桶班排套匹种]')
_ARITHMETIC_STROKES = re.compile(r'[0-9.()+×÷*/=%\-~]+')


def _only_arithmetic(text):
    # Units are vocabulary, not arbitrary Han/alphabetic text. Reject long
    # numbers even when whitespace separates them, and non-mathematical scraps.
    value = ''.join(normalize('NFKC',text).split()).replace('−','-')
    value = re.sub(r'(?<=[0-9)])[xX·](?=[(0-9])','×',value)
    if not 4 <= len(value) <= 84 or '~' in value or re.search(r'[0-9]{6,}',value):
        return False
    masked = _UNITS.sub('~',value)
    sides = masked.split('=')
    if (not 2 <= len(sides) <= 3 or not _ARITHMETIC_STROKES.fullmatch(masked)
            or any(not re.search('[0-9]',side) for side in sides)
            or not re.search(r'[0-9)][+×÷*/\-][(0-9]',sides[0])):
        return False
    return all(m.start()>0 and masked[m.start()-1] in '0123456789)(' for m in re.finditer('~',masked))


def _private_line_indices(lines, names):
    from .cloud_privacy import sanitize_cloud_text, SENSITIVE_DISCLOSURE_PATTERNS
    from .document_vision import _reject_private_text, _PRIVATE_DOCUMENT_LABEL, DocumentVisionError
    texts = [line['text'] for line in lines]
    page_text = '\n'.join(texts)
    try:
        _reject_private_text(page_text,names)
        return set()
    except DocumentVisionError:
        pass
    private = set()
    for index,text in enumerate(texts):
        try:
            _reject_private_text(text,names)
        except DocumentVisionError:
            private.add(index)
    # The same sanitizer applied line-by-line must produce exactly the full
    # result. A label/disclosure straddling rows has no isolated safe location.
    if (not private or sanitize_cloud_text(page_text,names).text !=
            '\n'.join(sanitize_cloud_text(text,names).text for text in texts)
            or any('\n' in m[0] for pattern in (_PRIVATE_DOCUMENT_LABEL,*SENSITIVE_DISCLOSURE_PATTERNS.values())
                   for m in pattern.finditer(page_text))):
        raise DocumentVisionError('DOCUMENT_VISION_PII_DETECTED')
    return private


def _isolated_from_private(index, lines, geometry, private):
    # Long printed rows can be slanted. Their axis-aligned enclosing boxes
    # often cover a completely separate handwritten row on the same page.
    def polygon(i):
        return np.asarray(geometry['lines'][i]['ocr_polygon'],np.float32)
    def row_height(poly):
        return min(np.linalg.norm(poly[3]-poly[0]),np.linalg.norm(poly[2]-poly[1]))
    target = polygon(index)
    for i,line in enumerate(lines):
        if i==index:
            continue
        content = ''.join(normalize('NFKC',line['text']).split())
        fragment = (re.search(r'@|[0-9]{4,}',content)
                    or re.fullmatch(r'[A-Za-z]{2,30}|[\u3400-\u9fff]{2,4}|[+0-9()\-]{2,}',content))
        if i not in private and (not fragment or _only_arithmetic(content)):
            continue
        other = polygon(i)
        overlap,_ = cv2.intersectConvexConvex(target,other)
        if overlap>0:
            return False
        margin = max(8.,row_height(target),row_height(other))
        gap = min(-cv2.pointPolygonTest(a,tuple(map(float,point)),True)
                  for a,b in ((target,other),(other,target)) for point in b)
        if gap<=margin:
            return False
    return True



def _aligned_ink_coverage(strip, transcript, columns, column_count):
    if (not transcript or len(columns)!=len(transcript) or not np.isfinite(column_count) or column_count<=0
            or not all(np.isfinite(col) and 0<=col<column_count for col in columns)
            or any(a>=b for a,b in zip(columns,columns[1:]))):
        return False
    ink=strip==0
    h,w=ink.shape
    centers=(np.asarray(columns)+.5)*w/column_count
    gaps=np.diff(centers)
    radius=min(h*.7,max(3.,1.1*float(np.median(gaps))))
    xs=np.arange(w)
    covered=np.zeros(w,bool)
    for char,center in zip(transcript,centers):
        if char.isspace():
            continue
        window=np.abs(xs-center)<=radius
        if not ink[:,window].any():
            return False
        covered |= window
    if ink[:,~covered].sum()>max(2,.003*ink.sum()):
        return False
    # A second row of ink under an otherwise valid equation isn't part of its
    # character alignment. Keep isolated marks visible to the local reviewer.
    active=np.flatnonzero(ink.sum(axis=1)>=max(2,.01*w))
    if not len(active):
        return False
    bands=np.split(active,np.where(np.diff(active)>max(3,.20*h))[0]+1)
    return sum(group.size>=max(3,.09*h) for group in bands)==1


def _checked_math(strip,local,detected,aligned):
    def agrees(t):
        return _only_arithmetic(t) and SequenceMatcher(None,compact(local),compact(t),autojunk=False).ratio()>=.78
    ink=strip==0
    rows=[row for row in detected if str(row.get('text','')).strip()]
    if any(not _only_arithmetic(str(row['text'])) for row in rows):
        return False
    if aligned:
        reading,confidence,cols,total=aligned
        if not _only_arithmetic(reading):
            return False
        if confidence>=.88 and not agrees(reading):
            return False
        if confidence>=.88 and _aligned_ink_coverage(strip,reading,cols,total):
            return len(rows)<=1 and all(agrees(row['text']) for row in rows)
    # Some OCR engines only offer the detector route. Its single actual box
    # must account for the released foreground, as well as a confident reading.
    if len(rows)!=1 or rows[0].get('confidence',0)<.90 or not agrees(rows[0]['text']):
        return False
    box=np.asarray(rows[0].get('box'),np.float32)
    if (box.shape!=(4,2) or not np.isfinite(box).all() or not cv2.isContourConvex(box)
            or np.any(box<0) or np.any(box>[strip.shape[1]-1,strip.shape[0]-1])):
        return False
    covered=np.zeros(strip.shape,np.uint8)
    cv2.fillConvexPoly(covered,np.rint(box).astype(np.int32),1)
    covered=cv2.dilate(covered,np.ones((3,3),np.uint8))
    return np.count_nonzero(ink & (covered==0))<=max(2,.003*ink.sum())


def _screen_strip(strip,local,names,engine,restrict):
    from .document_vision import _reject_private_text
    crop=cv2.cvtColor(strip,cv2.COLOR_GRAY2BGR)
    checked=engine.recognize(crop,'cpu')
    detected=' '.join(str(line.get('text','')) for line in checked).strip()
    _reject_private_text(detected,names)
    read_line=getattr(engine,'read_rectified_line',None)
    aligned=read_line(crop) if read_line else None
    if aligned:
        _reject_private_text(aligned[0],names)
    if restrict:
        if ((detected and any(not _only_arithmetic(str(row.get('text',''))) for row in checked if row.get('text')))
                or aligned and not _only_arithmetic(aligned[0])):
            return None
        return _checked_math(strip,local,checked,aligned)
    readings=[detected] if detected else []
    if aligned:
        value,score,columns,count=aligned
        if score>=.88 and count>0 and len(columns)==len(value) and all(0<=n<count for n in columns):
            readings.append(value)
    return any(SequenceMatcher(None,compact(local),compact(t),autojunk=False).ratio()>=.55 for t in readings)

def prepare(frame_bytes, result, names, engine):
    from .document_vision import DocumentVisionError, MAX_FRAME_BYTES, MAX_FRAME_PIXELS, MAX_UPLOAD_PIXELS
    selections = select_rows(result)
    fail = 'DOCUMENT_VISION_REGIONS_UNPROVEN'
    if not selections:
        if has_focal_dispute(result):
            raise DocumentVisionError(fail)
        return None
    if result.get('quality',{}).get('orientation_evidence',{}).get('ambiguous') is not False:
        raise DocumentVisionError(fail, diagnostic_stage='page_direction')
    if not 0 < len(frame_bytes) <= MAX_FRAME_BYTES:
        raise DocumentVisionError(fail)
    digest = sha256(frame_bytes).hexdigest()
    lines = result['lines']
    text = '\n'.join(line['text'] for line in lines)
    targets = select_rows(result, all_targets=True)
    # A rejected crop must not spend a slot. Consider at most four additional
    # candidates from this exact OCR result. Preserve the original per-role
    # budget and never substitute context or prose for an arithmetic row.
    slots = Counter((role, partial) for _, role, _, partial in selections)
    primary = {s[0] for s in selections}
    reserves = [t for t in targets if t[0] not in primary and (t[1], t[3]) in slots]
    reserves.sort(key=lambda t: (t[1] != 'work', -float(lines[t[0]].get('confidence') or 0), t[0]))
    private = _private_line_indices(lines,names)
    if private:
        reserves = [s for s in reserves if s[1] == 'work' and s[0] not in private
                    and _only_arithmetic(lines[s[0]]['text'])]
        if not any(role=='work' and i not in private and _only_arithmetic(lines[i]['text'])
                   for i,role,_,_ in selections + reserves):
            raise DocumentVisionError('DOCUMENT_VISION_PII_DETECTED')
    try:
        geo = text_geometry.validate(result.get('text_geometry'), lines, frame_sha256=digest, text=text)
        with Image.open(BytesIO(frame_bytes)) as image:
            if (image.format not in ('JPEG','PNG') or getattr(image,'n_frames',1) != 1
                    or list(image.size) != geo['frame_size'] or image.width*image.height > MAX_FRAME_PIXELS):
                raise ValueError(fail)
            frame = cv2.cvtColor(np.asarray(image.convert('RGB')),cv2.COLOR_RGB2BGR)
    except (ValueError,TypeError,KeyError,OSError):
        raise DocumentVisionError(fail) from None
    detectors = [cv2.CascadeClassifier(cv2.data.haarcascades + filename)
                 for filename in ('haarcascade_frontalface_default.xml','haarcascade_profileface.xml')]
    if any(det.empty() for det in detectors):
        raise DocumentVisionError('DOCUMENT_VISION_PRIVACY_CHECK_UNAVAILABLE')
    from .document_lighting import estimate_page_lighting, compensate_lighting
    corrected = None
    if (frame[::16,::16].min(axis=2)<125).mean()>.05:
        channel = frame.min(axis=2)
        lighting = estimate_page_lighting(channel)
        if lighting is not None:
            corrected = compensate_lighting(channel,lighting)
    paper_reference=_blue_paper_reference(frame,lines,geo,private)
    strips, rows = [], []
    target_screened = False
    reserve_deadline = None
    for index, role, number, partial in selections + reserves[:4]:
        if slots[(role, partial)] <= 0:
            continue
        # A secondary local check must not queue multiple slow OCR calls
        # behind the page. Always finish the current check before using it.
        if index not in primary:
            if reserve_deadline is None:
                reserve_deadline = monotonic() + 2.
            if monotonic() >= reserve_deadline:
                break
        local = lines[index]['text']
        polygon = geo['lines'][index]['frame_polygon']
        if len(local)>240:
            continue
        if private and (role!='work' or index in private or not _only_arithmetic(local)
                        or not _isolated_from_private(index,lines,geo,private)):
            continue
        excluded = ([r['frame_polygon'] for j,r in enumerate(geo['lines']) if j!=index] if private else ())
        strip = _strip(frame, polygon, detectors, corrected, excluded, paper_reference)
        if strip is None:
            continue
        if role == 'work' or partial:
            target_screened = True
        # Check the exact outbound derivative for private text and an independent
        # recognizable worksheet reading. An arbitrary user-supplied crop never qualifies.
        allowed = _screen_strip(strip,local,names,engine,bool(private))
        if allowed is False and private and index in primary:
            # Faint and dark stroke cuts preserve the same region and exclusion
            # mask. Only a newly screened derivative may leave the computer.
            for threshold in (.14,.24):
                variant = _strip(frame,polygon,detectors,corrected,excluded,paper_reference,threshold)
                if variant is None or np.array_equal(variant,strip):
                    continue
                allowed = _screen_strip(variant,local,names,engine,True)
                if allowed is not False:
                    strip=variant
                    break
        if not allowed:
            continue
        out, component = _focused_strip(strip,lines[index],geo['lines'][index]['ocr_polygon'])
        if ((max([out.shape[1], *(view.shape[1] for view in strips)])+64)
                * (out.shape[0]+16+sum(view.shape[0]+16 for view in strips))>MAX_UPLOAD_PIXELS):
            continue
        slots[(role, partial)] -= 1
        strips.append(out)
        points = np.asarray(geo['lines'][index]['ocr_polygon'])
        x,y = points.min(axis=0).tolist()
        w,h = (points.max(axis=0)-points.min(axis=0)).tolist()
        rows.append(dict(focus_component=component, local_disputed=bool(lines[index].get('local_reread_conflict')
                         or lines[index].get('operator_reread') or lines[index].get('notation_reread')), prepared_region=dict(x=x,y=y,width=w,height=h),line_index=index, role=role, local_text=local, frame_polygon=polygon,
                         question_number=number, partial=partial))
    if not rows or all(not row['partial'] and row['role']=='printed' for row in rows):
        if private:
            raise DocumentVisionError('DOCUMENT_VISION_PII_DETECTED')
        raise DocumentVisionError(fail, diagnostic_stage='line_readback' if target_screened else 'line_isolation')
    # The numbered strip and its provenance must always share the same order.
    ordered = sorted(zip(rows, strips), key=lambda pair: pair[0]['line_index'])
    rows, strips = zip(*ordered)
    width = max(strip.shape[1] for strip in strips)+64
    height = sum(strip.shape[0]+16 for strip in strips)
    sheet = np.full((height,width),255,dtype='uint8')
    y = 0
    for index, strip in enumerate(strips,1):
        h,w = strip.shape
        sheet[y+8:y+8+h,56:56+w] = strip
        cv2.putText(sheet,str(index),(8,y+8+h//2+6),cv2.FONT_HERSHEY_SIMPLEX,.7,0,2,cv2.LINE_8)
        y += h+16
    ok, encoded = cv2.imencode('.png',sheet)
    if not ok:
        raise DocumentVisionError(fail)
    total_targets = len(targets)
    sent_targets = sum(row['role']=='work' or row['partial'] for row in rows)
    return RegionSheet(encoded.tobytes(),width,height,tuple(rows),digest,total_targets-sent_targets)


def parse(body, sheet, names, *, isolated_gap=False):
    from .document_vision import DocumentVisionError, SCHEMA_VERSION, _reject_private_text
    try:
        choice = body['choices'][0]
        if choice['finish_reason'] == 'length':
            raise DocumentVisionError('DOCUMENT_VISION_RESPONSE_TRUNCATED',diagnostic_stage='truncated')
        if choice['finish_reason'] != 'stop':
            raise ValueError()
        raw = choice['message']['content']
        if isinstance(raw,list):
            raw = ''.join(t['text'] for t in raw if t.get('type') in ('text','output_text'))
        raw = raw.strip()
        fenced = re.fullmatch(r'```(?:json)?\s*(\{.*\})\s*```', raw,re.I|re.S)
        data = json.loads(fenced[1] if fenced else raw)
        panels = getattr(sheet, 'diagrams', ()) if not isolated_gap else ()
        geometry = data.pop('geometry', []) if panels and isinstance(data, dict) else []
        if set(data) != {'rows'} or not isinstance(data['rows'],list) or len(data['rows'])>len(sheet.rows):
            raise ValueError()
        by_slot = {}
        for item in data['rows']:
            if set(item)!= {'slot','visibility','reading'}:
                raise ValueError()
            slot, vis, reading = item['slot'],item['visibility'],item['reading']
            if (type(slot) is not int or not 1<=slot<=len(sheet.rows) or slot in by_slot
                    or vis not in ('readable','partial','unreadable') or not isinstance(reading,str)
                    or len(reading)>300 or '\n' in reading or (vis=='unreadable') != (not reading.strip())):
                raise ValueError()
            if sheet.rows[slot-1]['role']=='unread' and not isolated_gap:
                # The area is blank on the composite. Only retain a result inferred
                # from the independent, isolated crop and verified local ink.
                by_slot[slot] = ('unreadable','')
            else:
                _reject_private_text(reading,names)
                by_slot[slot] = (vis,reading.strip())
        tokens = (body.get('usage') or {}).get('total_tokens')
        if tokens is not None and (type(tokens) is not int or not 0<=tokens<=10000000):
            raise ValueError()
    except (KeyError,IndexError,TypeError,ValueError,AttributeError):
        raise DocumentVisionError('DOCUMENT_VISION_INVALID_RESPONSE',diagnostic_stage='region_rows') from None
    from .worksheet_photo import WorksheetPhoto
    photo = isinstance(sheet, WorksheetPhoto)
    local_readings = Counter(compact(row['local_text']) for row in sheet.rows if row['local_text'])
    rows = []
    for slot, source in enumerate(sheet.rows,1):
        row = dict(source)
        partial = row.pop('partial')
        vis, reading = by_slot.get(slot,('unreadable',''))
        local, rival = compact(row['local_text']), compact(reading)
        # Reject expansion into unseen text and cross-row swaps. A close rival
        # remains a conflict, including units, punctuation or operators.
        similar = SequenceMatcher(None,local,rival,autojunk=False).ratio()
        if row['role'] == 'unread':
            # Only the optical gap detector can supply a source for a reading
            # without local text. It conveys neither an owner nor a grade.
            minimum = row.get('glyph_count_min')
            maximum = row.get('glyph_count_max')
            valid = (isolated_gap and len(sheet.rows)==1 and photo and not local and vis != 'unreadable' and bool(rival)
                     and isinstance(row.get('frame_polygon'), (list, tuple)) and len(row['frame_polygon']) == 4
                     and type(minimum) is int and type(maximum) is int
                     and 1 <= minimum <= maximum and len(rival) <= min(maximum, 240)
                     and (vis == 'partial' or len(rival) >= minimum)
                     and rival not in local_readings)
            row.update(reading=reading if valid else '', status='cloud_only' if valid else 'unreadable',
                       visibility=vis if valid else 'unreadable', local_disputed=True,
                       question_number=None, subject=None)
            rows.append(row)
            continue
        repeated_from_other_row = rival != local and rival in local_readings
        if repeated_from_other_row or vis=='unreadable' or similar<.55 or len(rival)>len(local)+max(2,len(local)//5):
            reading, status = '', 'unreadable'
        elif partial or vis=='partial':
            # A single visible fragment cannot supply the missing prefix or suffix,
            # even if the model proposes a grammatically convincing completion.
            if row['role']=='printed' and rival not in local:
                reading, status = '', 'unreadable'
            else:
                status = 'partial'
        else:
            status = 'agrees' if transcription_key(row['local_text']) == transcription_key(reading) else 'conflicts'
        subjects = set(_subject_headings(row['local_text'])).intersection(_subject_headings(reading))
        if row['role']=='work' and (status != 'agrees' or row.get('local_disputed')):
            row['question_number'] = None
        if row['role']=='printed' and _printed_number(reading)!=row['question_number']:
            row['question_number'] = None
        row.update(reading=reading,status=status,subject=next(iter(subjects)) if row['role']=='printed' and len(subjects)==1 else None)
        rows.append(row)
    result = dict(schema_version=SCHEMA_VERSION,status='needs_review',review_required=True,evidence_type='ocr_guess',
                can_judge_correctness=False,can_update_mastery=False,blocks=[], total_tokens=tokens,
                privacy=dict(gate_version=GATE,original_frame_uploaded=False,raw_image_stored=False,
                             video_uploaded=False,uploaded='selected_line_binary_ink'),
                region_review=dict(source_frame_sha256=sheet.frame_sha256,source_ocr_sha256=sheet.source_ocr_sha256,rows=rows,
                                   skipped_regions=sheet.skipped_regions,needs_recapture=bool(sheet.skipped_regions) or any(r['local_disputed'] or r['status'] in ('unreadable','partial','conflicts') for r in rows)))
    if panels:
        from .worksheet_geometry import interpret
        review = result['region_review']
        review['geometry'] = interpret(geometry, panels, rows)
        if any(g['visibility'] != 'readable' for g in review['geometry']):
            review['needs_recapture'] = True
    return result
