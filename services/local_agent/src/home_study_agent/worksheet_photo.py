"""Render source-bound worksheet rows as a single upright, locally lit photograph."""
from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
import json
import math
import re

import cv2
import numpy as np
from PIL import Image

from . import document_vision_regions as regions, worksheet_geometry
from .document_page_question_inventory import inventory_page_questions
from .local_ocr import text_geometry
from .worksheet_photo_gaps import find_missing_rows, mask_known_ink

GATE = 'worksheet_photo_rows_v1'
PROMPT = """这些是同一张作业的正向照片行，依纸面自上而下排列，横向缩进保留。左栏的方括号数字是系统给照片行加的标签，不是题号。逐个标签读出右侧原始笔迹或印刷字，严禁计算、纠错、补齐被挡住的题首或另猜题号。包括同一行的副算式。字迹只能读到一部分时用partial，完全看不清用unreadable和空字符串。返回 JSON {"rows":[{"slot":1,"reading":"纸上可见的文字","visibility":"readable"}]}，只用 readable/partial/unreadable。"""

@dataclass(frozen=True)
class IsolatedGap:
    slot: int
    jpeg: bytes = field(repr=False)


@dataclass(frozen=True)
class WorksheetPhoto:
    jpeg: bytes = field(repr=False)
    rows: tuple = field(repr=False)
    frame_sha256: str
    source_ocr_sha256: str
    skipped_regions: int
    material_key: str
    gate_version: str = GATE
    isolated_gaps: tuple = field(default_factory=tuple, repr=False)
    diagrams: tuple = field(default_factory=tuple, repr=False)


def has_geometry_candidate(review_result: dict) -> bool:
    return worksheet_geometry.has_geometry_candidate(review_result)


def readback(result):
    """Prepare a decoded receipt for display without changing the archived response."""
    if (result.get('privacy') or {}).get('gate_version') == GATE:
        worksheet_geometry.clean_receipt(result)
        for row in (result.get('region_review') or {}).get('rows', []):
            if (isinstance(row, dict) and row.get('role') == 'unread'
                    and row.get('reading_basis') != 'isolated_photo_and_local_ink'):
                row.update(reading='', status='unreadable', visibility='unreadable')
    elif isinstance(result.get('region_review'), dict):
        result['region_review'].pop('geometry', None)
    return result


def _targets(lines, geometry, works, printed, private):
    def bounds(region):
        return (region['x'], region['y'], region['x']+region['width'], region['y']+region['height'])

    # Inline review is a substring of an OCR row, never a crop authorization.
    work = [(v,bounds(v['region'])) for v in works if v.get('region') and not v.get('inline_kind')]
    printed_spans = []
    for item in printed:
        text = item.get('question_text') or item.get('observed_text')
        if not item.get('region') or not text:
            continue
        number = item.get('number')
        anchored = (number is not None and bool(item.get('question_text')) and not item.get('missing')
                    and regions._printed_number(text) == number)
        printed_spans.append((bounds(item['region']), regions.compact(text), number if anchored else None))
    paragraphs = [box for box, _, _ in printed_spans]
    if not paragraphs:
        return []
    centers = [(a+c)/2 for a,_,c,_ in paragraphs]
    axis = float(np.median(centers))
    # The page column has to be supported at separate heights. An adjacent
    # notebook, a lone title or an isolated scribble is not a worksheet.
    lane = [box for box in paragraphs if box[0] <= axis <= box[2]]
    if len(lane) < 2 and not work:
        return []
    if not lane:
        return []
    left = min(box[0] for box in lane)
    right = max(box[2] for box in lane)
    candidates = []
    for i,(line,mapping) in enumerate(zip(lines,geometry['lines'])):
        if i in private:
            continue
        value = line['text'].strip()
        if worksheet_geometry.caption(value):
            continue
        poly = np.asarray(mapping['ocr_polygon'])
        x,y = np.min(poly,axis=0).tolist()
        u,v = np.max(poly,axis=0).tolist()
        if u-x < 8 or v-y < 6 or not left <= (x+u)/2 <= right or not 3 <= len(value) <= 240:
            continue
        def same_box(box):
            a,b,c,d=box
            area=max(0,min(u,c)-max(x,a))*max(0,min(v,d)-max(y,b))
            return area >= .8*(u-x)*(v-y) and area >= .8*(c-a)*(d-b)
        is_work = any(same_box(box) for _,box in work)
        # A question's bounding rectangle often includes empty paper or
        # neighboring notes. Its text and its position must identify this row.
        word = regions.compact(value)
        matches = [number for (a,b,c,d), text, number in printed_spans
                   if word in text and min(v,d)-max(y,b) >= .80*(v-y)
                   and min(u,c)-max(x,a) >= .80*(u-x)]
        # An unnumbered fragment or an overlapping rival cannot confer the
        # completeness of a different question on this photographed line.
        anchor = matches[0] if len(matches) == 1 else None
        printed_number = regions._printed_number(value)
        numbered_expression = (anchor is not None and printed_number == anchor
                               and re.search(r'\d\s*[-−＋+×÷*/＝=<>≤≥]\s*[(（]?\s*[-−]?\s*\d',value))
        if not is_work and not (matches and (numbered_expression or re.search(r'[\u3400-\u9fffA-Za-z]{2}',value))):
            continue
        candidates.append(dict(line_index=i,role='work' if is_work else 'printed',
            local_text=value,local_disputed=bool(line.get('arithmetic_focus') or line.get('local_reread_conflict')),
            partial=not is_work and anchor is None,
            question_number=anchor if not is_work and printed_number==anchor else None,
            prepared_region=dict(x=x,y=y,width=u-x,height=v-y),frame_polygon=mapping['frame_polygon']))
    return sorted(candidates,key=lambda row:(row['prepared_region']['y'],row['prepared_region']['x']))


def prepare(raw, result, names, result_hash, *, detect=None, diagram_gate=None):
    from .document_vision import MAX_FRAME_PIXELS, MAX_FRAME_BYTES, DocumentVisionError
    if (not 0<len(raw)<=MAX_FRAME_BYTES or
            result.get('quality',{}).get('orientation_evidence',{}).get('ambiguous') is not False):
        return None
    digest=sha256(raw).hexdigest()
    lines=result.get('lines',[])
    try:
        geo=text_geometry.validate(result.get('text_geometry'),lines,frame_sha256=digest,
                                   text='\n'.join(line['text'] for line in lines))
        with Image.open(BytesIO(raw)) as original:
            if (original.format not in ('PNG','JPEG') or getattr(original,'n_frames',1)!=1
                    or list(original.size)!=geo['frame_size'] or original.width*original.height>MAX_FRAME_PIXELS):
                return None
            frame=np.asarray(original.convert('L'))
    except (KeyError, TypeError, ValueError, OSError):
        return None
    try:
        private=regions._private_line_indices(lines,names)
    except DocumentVisionError:
        return None
    source=dict(source_id='frame',source_kind='preview',frame_sha256=digest,result=result)
    inventory=inventory_page_questions([source])
    rows=_targets(lines,geo,inventory['written_response_candidates'],
                  inventory['questions']+inventory['partial_questions'],private)
    if len(rows)<2 or not any(r['role']=='printed' for r in rows):
        return None
    # Privacy masking happens in camera coordinates, including a margin around identity fields.
    if private:
        deny=np.zeros(frame.shape,np.uint8)
        for i in private:
            cv2.fillConvexPoly(deny,np.rint(geo['lines'][i]['frame_polygon']).astype(np.int32),255)
        frame=np.where(cv2.dilate(deny,np.ones((13,13),np.uint8))!=0,255,frame).astype(np.uint8)
    # Rectify individual photographed rows. Background and all other pixels
    # are removed; nothing is re-typeset from the local OCR transcript.
    extra=find_missing_rows(frame,geo,lines,rows,private,detect=detect) if len(rows)<32 else []
    rows_total=len(rows)+len(extra)
    if len(rows)>32:
        keep={r['line_index'] for r in sorted(rows,key=lambda r:(r['role']!='work',not r['local_disputed']))[:32]}
        rows=[r for r in rows if r['line_index'] in keep]
    if extra:
        rows=sorted(rows+extra[:32-len(rows)],key=lambda r:(r['prepared_region']['y'],r['prepared_region']['x']))
    panels = ()
    if diagram_gate is not None and has_geometry_candidate(result):
        panels = worksheet_geometry.locate(raw, frame, geo, lines, private, rows, names, diagram_gate)
    strips=[]
    isolated_gaps=[]
    for slot, r in enumerate(rows, 1):
        # frame_polygon order belongs to the proven upright OCR quadrilateral.
        pts=np.asarray(r['frame_polygon'],np.float32)
        width=max(2,int(np.linalg.norm(pts[1]-pts[0])))
        height=max(2,int(np.linalg.norm(pts[3]-pts[0])))
        if width*height>MAX_FRAME_PIXELS or height<5:
            return None
        to=np.asarray([[0,0],[width-1,0],[width-1,height-1],[0,height-1]],np.float32)
        to_strip=cv2.getPerspectiveTransform(pts,to)
        strip=cv2.warpPerspective(frame,to_strip,(width,height),
                                  borderMode=cv2.BORDER_CONSTANT,borderValue=255)
        if r['role']=='unread':
            mask_known_ink(strip,to_strip,(item['frame_polygon'] for item in geo['lines']))
        # Normalise against the paper locally, retaining pencil and wrong symbols.
        bg=cv2.morphologyEx(strip,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(25,15)))
        strip=np.clip(strip.astype(np.float32)*232/np.maximum(40,cv2.GaussianBlur(bg,(0,0),3)),0,255).astype(np.uint8)
        scale=min(1.0,1430/width,92/height)
        resized=cv2.resize(strip,(max(1,round(width*scale)),max(1,round(height*scale))),interpolation=cv2.INTER_AREA)
        strips.append(resized)
        if r['role'] == 'unread':
            # Give each untranscribed band its own unlabelled field of view.
            # A model shown an adjacent word problem can solve it in place of
            # reading the marks in this band.
            zoom = min(128/height, 1800/width, 3.0)
            enlarged = cv2.resize(strip, (max(1, round(width*zoom)), max(1, round(height*zoom))),
                                  interpolation=cv2.INTER_CUBIC if zoom>1 else cv2.INTER_AREA)
            border = max(5, enlarged.shape[0]//5)
            lone = cv2.copyMakeBorder(enlarged,border,border,border,border,cv2.BORDER_CONSTANT,value=255)
            ok, lone_jpeg = cv2.imencode('.jpg',lone,[cv2.IMWRITE_JPEG_QUALITY,97])
            if not ok:
                return None
            isolated_gaps.append(IsolatedGap(slot, lone_jpeg.tobytes()))
    left=min(r['prepared_region']['x'] for r in rows)
    offsets=[int(min(95,max(0,r['prepared_region']['x']-left)*.10)) for r in rows]
    width=95+max(dx+s.shape[1] for dx,s in zip(offsets,strips))
    height=sum(max(33,s.shape[0])+8 for s in strips)
    canvas=np.full((height,width),255,np.uint8)
    y=0
    for slot,(dx,s) in enumerate(zip(offsets,strips),1):
        h,v=s.shape
        rowheight=max(h,33)
        top=y+(rowheight-h)//2
        if rows[slot-1]['role'] != 'unread':
            canvas[top:top+h,82+dx:82+dx+v]=s
        cv2.putText(canvas,f'[{slot}]',(3,y+rowheight//2+8),cv2.FONT_HERSHEY_SIMPLEX,.78,0,2,cv2.LINE_AA)
        y+=rowheight+8
    canvas=worksheet_geometry.append_panels(canvas,panels)
    scale=min(1.,math.sqrt(3_200_000/canvas.size))
    if scale<1:
        canvas=cv2.resize(canvas,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
    ok,jpeg=cv2.imencode('.jpg',cv2.cvtColor(canvas,cv2.COLOR_GRAY2BGR),[cv2.IMWRITE_JPEG_QUALITY,94])
    if not ok:
        return None
    signature=sha256(json.dumps([(r['role'],regions.compact(r['local_text'])) for r in rows],
                                ensure_ascii=False).encode())
    for strip in strips:
        height,width=strip.shape
        small=cv2.resize(strip,(max(8,min(640,round(width*32/height))),32),interpolation=cv2.INTER_AREA)
        _,ink=cv2.threshold(small,0,255,cv2.THRESH_BINARY_INV|cv2.THRESH_OTSU)
        signature.update(small.shape[1].to_bytes(2,'big'))
        signature.update(np.packbits(ink>0).tobytes())
    for panel in panels:
        signature.update(panel.digest.encode('ascii'))
    material=signature.hexdigest()
    return WorksheetPhoto(jpeg.tobytes(),tuple(rows),digest,result_hash,rows_total-len(rows),material,isolated_gaps=tuple(isolated_gaps),diagrams=panels)
