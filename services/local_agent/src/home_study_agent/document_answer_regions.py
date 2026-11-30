"""Bind existing model-labelled writing to a unique printed problem on the same page."""
import math


def _bounds(block):
    box = block.get('bbox')
    if (isinstance(box,list) and len(box)==4 and all(type(v) in (int,float) and math.isfinite(v) and 0<=v<=1 for v in box)
            and box[0]<box[2] and box[1]<box[3]):
        return box
    return None


def _overlap(a, b):
    return max(0., min(a[2], b[2])-max(a[0],b[0]))


def grouped_answer_regions(blocks, question_marker):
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


def locate_review_work(result, source_id, work, questions, *, confirmed_page, key, strip_heading):
    """Locate reviewable work on this source alone. Each question needs a later printed boundary.

    A parent can confirm physical sheet identity. That never supplies missing words
    or pixel coordinates. The current photo must still show the question's distinctive
    givens/ending and a separate next question in the same lane.
    """
    import re
    from statistics import median
    from math import atan2, degrees, hypot
    original=result.get('lines') or []
    if not work or not 0<len(original)<=300 or len(questions)>100:
        return
    rows=[]
    for index,raw in enumerate(original):
        quad=raw.get('box') if isinstance(raw,dict) else None
        if (not isinstance(quad,(tuple,list)) or len(quad)!=4
                or any(not isinstance(p,(tuple,list)) or len(p)!=2 or not all(type(v) in (float,int) and math.isfinite(v) for v in p) for p in quad)):
            continue
        p0,p1,_,p3=quad
        dx,dy=p1[0]-p0[0],p1[1]-p0[1]
        if dx<=0 or abs(dy)>.33*dx:
            continue
        text=raw.get('text','')
        score=raw.get('confidence')
        if not isinstance(text,str) or type(score) not in (int,float) or not 0<=score<=1:
            continue
        xs,ys=zip(*quad)
        rows.append(dict(i=index,t=key(text),raw=text,quad=quad,
                         score=score,profile=raw.get('paper_ink_contrast'),
                         orig=(int(min(xs)),int(min(ys)),int(max(xs))-int(min(xs)),int(max(ys))-int(min(ys))),
                         h=hypot(p3[0]-p0[0],p3[1]-p0[1]),angle=degrees(atan2(dy,dx)),slope=dy/dx))
    slopes=[r['slope'] for r in rows if r['score']>=.90 and sum(c.isalpha() for c in r['raw'])>=8]
    if not slopes: return
    slope=median(slopes)
    for r in rows:
        pts=[(x+slope*y,y-slope*x) for x,y in r['quad']]
        xs,ys=zip(*pts); r['b']=(min(xs),min(ys),max(xs),max(ys))
    def linguistic(row): return sum(c.isalpha() for c in row['t'])>=5
    stems=[(q,key(strip_heading(q['question_text']))) for q in questions if isinstance(q.get('number'),int)]
    witnesses={}
    for q,stem in stems:
        matches=[]
        for r in rows:
            text=key(strip_heading(r['raw']))
            if (r['score']<.90 or len(text)<8 or not linguistic(r) or stem.count(text)!=1
                    or any(text in other for qq,other in stems if qq is not q)): continue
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
        if numbered not in witnesses or (q['section'],q['number']+1) not in witnesses: continue
        matched,_=witnesses[numbered]
        own=[r for _,_,r in matched]
        covered=sum(n for _,n,_ in matched)
        share=covered/max(len(stem),1)
        complete=covered==len(stem)
        if (not complete and (confirmed_page is not True or len(own)<2 or share<.85 or covered<36 or matched[0][0]>3)
                or matched[-1][0]+matched[-1][1]!=len(stem) or not re.search(r'[？?][”」]?$' ,stem)
                or (source_id not in q['source_ids'] and confirmed_page is not True)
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
        for idx,w in enumerate(work):
            if (w.get('_prompt') or w['binding']!='page_only' or w.get('reading_conflict') or w.get('notation_uncertain')
                    or w['region_scope']!='ocr_line' or w['confidence']<.80):continue
            box=tuple(w['region'][k] for k in ('x','y','width','height'))
            hits=[r for r in near if r['raw']==w['text'] and r['orig']==box and evidence(r)]
            if len(hits)!=1:continue
            line=hits[0]; b=line['b']; width=b[2]-b[0]
            if (width<=0 or b[1]<end-.2*height or b[3]>stop+.2*height or b[1]-end>6*height
                    or overlap(lane,b)<.85*width or overlap(below['b'],b)<.70*width):continue
            # Finely printed worked examples can be perfectly legible equations.
            # Require a separate, visibly larger, differently aligned and lighter
            # mark than the local printed witnesses (strong colour alone is insufficient).
            if (not 1.45*height<=line['h']<=3.4*height or abs(line['angle']-median(r['angle'] for r in own))<1.6
                    or any(median(r['profile'][k] for r in own)-line['profile'][k]<level
                           for k,level in enumerate((.22,.17)))): continue
            offers.setdefault(idx,[]).append((q,own,below))
    for idx,choices in offers.items():
        if len(choices)!=1:continue
        q,own,below=choices[0]
        work[idx].update(binding='question',number=q['number'],section=q['section'],
                         binding_basis='same_frame_print_and_work_region',authorship='unverified',
                         prompt_line_indices=[r['i'] for r in own],next_prompt_line_index=below['i'])
