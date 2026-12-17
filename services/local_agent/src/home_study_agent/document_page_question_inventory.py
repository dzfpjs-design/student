"""Extract observed questions from a caller-verified set of same-page OCR receipts.

No model or database access. Never combine the text of different photographs.
An unnumbered reading is only eligible if its full prompt independently recurs.
"""
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from hashlib import sha256
from math import isfinite
import re
from unicodedata import normalize

from .proactive_practice import _MARKER, _MARKER_CHARS

_MAIN = re.compile(r'^\s*(?:(?:[（(]\s*[A-Fa-f]?\s*[）)]\s*)?(\d{1,3})\s*[.．、)）](?!\d)|第\s*(\d{1,3})\s*题)')
_PART = re.compile(r'^\s*[（(](\d{1,2})[）)]')
_SECTION = re.compile(r'^\s*([一二三四五六七八九十百]+)[、.．]')
_ASK = re.compile(r'多少|几(?:个|本|页|人|元|米|千|公|时|分|天|倍|箱|组|辆|支|只|袋|次|种|克)|怎样计算|需要几|能否装下|是否够|够不够|相差几|能装满吗')
_VALUE = re.compile(r'(?:\d+(?:[./]\d+)?|[一二三四五六七八九十百千万两]+)(?:\s*(?:千米|平方|小时|分钟|每|元|米|克|人|个|箱|袋|支|升|页|天|本|倍|辆|只|组|份|张))')
_CALC = re.compile(r'^\s*(?:请)?(?:计算|口算|用竖式计算|直接写出得数|求(?:下列)?算式的值)\s*[:：]?\s*[（(]?[\d.]+\s*[-+×÷*/＋－]\s*[\d.]+(?:\s*[-+×÷*/＋－]\s*[\d.]+)*[）)]?\s*[=＝]?\s*[。？?]?\s*$')
_DEPENDENT = re.compile(r'^(?:根据(?:上|下|图|表)|由图|如图|见图|观察图|如上|剩下的|这些|那些|上述|接上题|上题|然后|接着|答[:：]|解[:：]|[（(]\d+[）)])')
_EMBEDDED = re.compile(r'(?:如图(?:所示)?|见下图|根据(?:上|下)(?:图|表)|如下图|如表所示)')
_TERMINAL = re.compile(r'[?？。.!！]\s*$')
_TASK = re.compile(r'请|计算|口算|简算|列式|解方程|求(?:出|解|值|下列)|写出|说明|解释|比较|选出|选择|填(?:写|空|入)|画出|判断|证明|翻译|改写|回答|读出|多少|几(?:个|本|人|元|米)|_{2,}|[（(]\s*[）)]|\b(?:find|solve|choose|calculate|explain|write|fill|describe)\b', re.I)
_SOLUTION = re.compile(r'(?:^|[。；;\s])(?:答|解|答案|解析)\s*[:：]')
_NEXT_NUMBER = re.compile(r'(?:^|\n)\s*(?:\d{1,3}[.．、](?!\d)|第\s*\d+\s*题)')
_QEND = re.compile(r'[?？]')
_UNIT_END = re.compile(r'(?:多少|几)(?:千米|公里|小时|分钟|平方(?:米|分米|厘米)|千克|厘米|米|元|人|个|本|只|袋|箱|组|次)(?:呢)?$')
_NUMBERED_SUM = re.compile(r'[（(]?[\d.]+(?:\s*[-+×÷*/＋－]\s*[\d.]+)+[）)]?\s*[=＝]\s*$')
_OPTIONS = re.compile(r'(?:^|\s)([A-F])[.．、)）]\s*\S', re.M)
_CN_NUMBER = '一二三四五六七八九十'
_EXAMPLE = re.compile(
    rf'^\s*[【〔\[(（]?\s*例(?:\s*[题題])?\s*'
    rf'([0-9０-９]{{1,3}}|[{_CN_NUMBER}]{{1,3}})(?![0-9０-９])'
    r'\s*(?:[】〕\])）、.．：:]\s*)?'
)
_QUANTIFIED_START = re.compile(rf'[{_CN_NUMBER}]+[个位份件册列台只名周场块套天家年幅座张所支本条杯架枝棵段班盒种箱组辆艘袋队项]')
_DIGITS = '零一二三四五六七八九'


def printed_example_heading(text):
    """Locate an actual leading publisher label and return (number, original offset)."""
    if not isinstance(text,str):
        return None
    match = _EXAMPLE.match(text)
    if not match or re.match(r'^(?:个|种|项|本|名|人)(?:符合|说明|苹果|参加|不同|[，。])',text[match.end():]):
        return None
    token=match[1]
    rest=text[match.end(1):]
    # OCR may drop the space between a decimal label and a quantified noun.
    # Keep the noun's numeral, and reject mixed or unbounded numeral labels.
    if rest and rest[0] in _CN_NUMBER and not (token.isdecimal() and _QUANTIFIED_START.match(rest)):
        return None
    if token.isdecimal():
        n=int(token)
    elif '十' in token:
        tens,ones=token.split('十',1)
        if (tens and tens not in _DIGITS) or (ones and ones not in _DIGITS):
            return None
        n=(_DIGITS.index(tens) if tens else 1)*10+(_DIGITS.index(ones) if ones else 0)
    elif token in _DIGITS and len(token)==1:
        n=_DIGITS.index(token)
    else:
        return None
    return (n,match.end()) if 0<n<=999 else None


def _printed_number(text):
    example = printed_example_heading(text)
    if example:
        return example[0]
    numbered = _MAIN.match(text)
    return int(numbered.group(1) or numbered.group(2)) if numbered else None


def _strip_head(text):
    heading=printed_example_heading(text)
    return text[heading[1]:] if heading else _MAIN.sub('',text,count=1)


def _example_problem(body):
    """A bound publisher example supplies a start, never a missing premise or an answer."""
    clean = _key(body)
    if (not 12<=len(clean)<=_MAX_PROMPT or not _QEND.search(clean[-1:]) or len(_QEND.findall(clean))!=1
            or _EMBEDDED.search(clean) or _SOLUTION.search(body) or re.search(r'…|\.{3,}|未识别|看不清|□',clean)
            or _DEPENDENT.match(clean)):
        return False
    # Source numbers may be bare data (such as three averages), not quantities
    # suffixed with a hard-coded unit. Only observed quantities before the
    # final ask count as givens.
    clauses=re.split(r'[。；;，,]',clean)
    ask=clauses[-1]
    givens='，'.join(clauses[:-1])
    facts=re.findall(r'\d+(?:\.\d+)?|[一二三四五六七八九十两百千]+(?=个|名|人|件|条|项|次|米|本)',givens)
    return bool(len(facts)>=2 and re.search(r'多少|几|如何|哪|求|是否|能否',ask))


def _example_band_order(ordered, source_rows, trace=None):
    """Measure text baselines in the oriented OCR image; identify unique same-row neighbours.

    A rotated long bounding rectangle can be taller than the newline itself.
    Its axis-aligned centre cannot tell whether a continuaton belongs to the
    top printed row or to working written below it.
    """
    from statistics import median
    from math import hypot
    indexed=defaultdict(list)
    slopes=[]
    for row in source_rows:
        if not isinstance(row,dict) or not isinstance(row.get('text'),str) or not _line_box(row):
            continue
        quad=row['box']
        indexed[row['text'].strip()].append(row)
        top=(quad[0],quad[1])
        bottom=(quad[3],quad[2])
        dx=sum(b[0]-a[0] for a,b in (top,bottom))/2
        dy=sum(b[1]-a[1] for a,b in (top,bottom))/2
        if dx>60 and abs(dy)<.32*dx:
            slopes.append(dy/dx)
    slope=median(slopes) if slopes else 0.
    cosine=1/hypot(1.,slope)
    def projection(row):
        coords=[((x+slope*y)*cosine,(y-slope*x)*cosine) for x,y in row['box']]
        xs,ys=zip(*coords)
        return min(xs),min(ys),max(xs)-min(xs),max(ys)-min(ys)
    entries=[]
    original_ids={id(row): index for index,row in enumerate(source_rows)} if trace is not None else {}
    row_ids=[]
    assigned=set()
    for raw,box,clear in ordered:
        hits=[row for row in indexed.get(raw.strip(),[]) if _line_box(row)==box]
        row=hits[0] if len(hits)==1 else None
        if trace is not None:
            row_ids.append(original_ids.get(id(row)))
        if row:
            assigned.add(id(row))
        entries.append((raw,box,clear,projection(row) if row else None))
    uncertain=set()
    def mark(index, reason, related):
        uncertain.add(index)
        if trace is not None:
            trace['reasons'][(entries[index][0].strip(),entries[index][1])].add((reason,related))
    def counterpart(index):
        return row_ids[index] if trace is not None else None
    def follows(a,b):
        if not a or not b:
            return False
        x,y,w,h=a
        u,v,i,j=b
        gap=u-x-w
        overlap=max(0,min(y+h,v+j)-max(y,v))
        baseline_error=abs(y+h/2-v-j/2)
        # Long OCR boxes can extend around half a glyph past their ink.
        # Admit a slight horizontal overlap only when both are distinct
        # phrases and their vertical bands almost coincide. Duplicate boxes,
        # neighbouring baselines and overlapping alternatives stay separate.
        same_phrase_band=(min(w,i)>=3*max(h,j) and overlap>=.83*min(h,j)
                          and baseline_error<=.20*min(h,j)
                          and -gap<=min(.12*min(w,i),.85*min(h,j)))
        return (u>x and gap<=2.2*max(h,j) and (gap>=-.38*min(h,j) or same_phrase_band)
                and overlap>=.55*min(h,j) and baseline_error<=.45*max(h,j))
    rects=[e[3] for e in entries]
    right=[[j for j,b in enumerate(rects) if i!=j and follows(a,b)
            and not printed_example_heading(entries[j][0])] for i,a in enumerate(rects)]
    left=defaultdict(list)
    for i,group in enumerate(right):
        for j in group:
            left[j].append(i)
    successors={}
    for i,group in enumerate(right):
        if len(group)==1 and len(left[group[0]])==1:
            successors[i]=group[0]
        elif group:
            for j in group:
                mark(i,'competing_successor',counterpart(j))
                mark(j,'competing_predecessor',counterpart(i))
    # If a same-baseline continuation is plausible but cannot be placed
    # uniquely, neither side may form a supposedly complete shorter example.
    # This affects the negative decision only and does not add any text.
    for i,a in enumerate(rects):
        if not a:
            continue
        for j,b in enumerate(rects):
            if i==j or not b or j in right[i] or printed_example_heading(entries[j][0]):
                continue
            x,y,w,h=a
            u,v,bw,bh=b
            if (u>x and -.35*min(w,bw)<=u-x-w<=2.8*max(h,bh)
                    and abs(y+h/2-v-bh/2)<=.30*min(h,bh)
                    and min(y+h,v+bh)-max(y,v)>=.70*min(h,bh)):
                mark(i,'possible_continuation',counterpart(j))
                mark(j,'possible_predecessor',counterpart(i))
    # An omitted or competing text observation in the same original ink
    # region invalidates this ordering. Never claim a clean cut at the edge
    # of an old OCR block when another same-baseline span is visible there.
    for group in indexed.values():
        for row in group:
            if id(row) in assigned:
                continue
            other=projection(row)
            for i,rect in enumerate(rects):
                if rect and (follows(rect,other) or _near(rect,other)):
                    mark(i,'external_continuation' if follows(rect,other) else 'external_overlap',
                         original_ids.get(id(row)))
    roots=[i for i in range(len(entries)) if i not in successors.values()]
    roots.sort(key=lambda i: (rects[i][1]+rects[i][3]/2,rects[i][0]) if rects[i] else (float('inf'),i))
    ranked=[]
    metadata={}
    for root in roots:
        group=[root]
        while group[-1] in successors:
            group.append(successors[group[-1]])
        for i in group:
            raw,box,clear,rect=entries[i]
            ranked.append((raw,box,clear))
            metadata[(raw.strip(),box)]=(root,rect,box is None or i in uncertain)
    return ranked,metadata


def _local_printed_lane(selected, all_rows):
    """Prove two or more consecutive measured baselines from the original OCR polygons.

    A page-level missing gutter applies outside this local envelope. Never
    override it using only a question mark, row order, or plausible wording.
    """
    from statistics import median
    if not 2 <= len(selected) <= 14 or any(not row for row in selected):
        return None
    polygons=[row['box'] for row in selected]
    slopes=[]
    for quad in polygons:
        dx=quad[1][0]-quad[0][0]+quad[2][0]-quad[3][0]
        dy=quad[1][1]-quad[0][1]+quad[2][1]-quad[3][1]
        if dx<=0 or abs(dy)>.28*dx:
            return None
        slopes.append(dy/dx)
    slope=median(slopes)
    if max(abs(a-slope) for a in slopes)>.07:
        return None
    # Shear vertical coordinates around local printed baselines. All x/y
    # differences below are in original pixel units, including test margins.
    def deskew(row):
        points=[(x,y-slope*x) for x,y in row['box']]
        xs,ys=zip(*points)
        return min(xs),min(ys),max(xs)-min(xs),max(ys)-min(ys)
    rects=[deskew(row) for row in selected]
    h=median(rect[3] for rect in rects)
    if h<=0 or any(not .6*h<=rect[3]<=1.55*h for rect in rects):
        return None
    bands=[]
    for x,y,w,hh in rects:
        cy=y+hh/2
        if bands and abs(cy-bands[-1][1])<=.40*h:
            previous_end=bands[-1][0][-1][2]
            if not -.85*h<=x-previous_end<=.78*h or x<=bands[-1][0][-1][0]:
                return None
            bands[-1][0].append((x,cy,x+w))
        else:
            if bands and not .65*h<=cy-bands[-1][1]<=1.75*h:
                return None
            bands.append(([(x,cy,x+w)],cy))
    if len(bands)<2:
        return None
    lefts=[row[0][0][0] for row in bands]
    margin=median(lefts[1:])
    if any(abs(left-margin)>1.1*h for left in lefts[1:]) or not -1.1*h<=lefts[0]-margin<=4.2*h:
        return None
    # Repeated aligned gaps in separate rows identify possible narrow
    # adjoining columns even when each line gap alone resembles word spacing.
    gaps=[]
    for segments,_ in bands:
        local=[(a[2],b[0]) for a,b in zip(segments,segments[1:]) if b[0]-a[2]>.28*h]
        if any(min(v,b)-max(u,a)>.22*h for a,b in gaps for u,v in local):
            return None
        gaps.extend(local)
    left=min(lefts);right=max(rect[0]+rect[2] for rect in rects)
    if right-left<3*h:
        return None
    ymin=bands[0][1];ymax=bands[-1][1]
    previous=None
    selected_ids={id(row) for row in selected}
    for row in all_rows:
        if not isinstance(row,dict) or not str(row.get('text','')).strip() or id(row) in selected_ids:
            continue
        if not _line_box(row):
            return None
        x,y,w,hh=deskew(row)
        if x>=right+1.4*h or x+w<=left-1.4*h:
            continue
        cy=y+hh/2
        covers_band=(min(x+w,right)-max(x,left)>.25*min(w,right-left)
                     and any(y+.1*hh<baseline<y+.9*hh for _,baseline in bands))
        if ymin-.46*h<=cy<=ymax+.46*h or covers_band:
            return None
        if cy<ymin and min(x+w,right)-max(x,left)>.18*min(w,right-left):
            previous=max(previous if previous is not None else float('-inf'), y+hh)
    return dict(first_offset=(lefts[0]-margin)/h,
                separated_before=previous is None or ymin-.5*h-previous>=1.7*h)


def _match_rows(rows, by_text):
    selected=[]
    for raw,box in rows:
        matches=[row for row in by_text.get(raw.strip(),()) if box is not None and _line_box(row)==box]
        if len(matches)!=1:
            return []
        selected.append(matches[0])
    return selected


def _split_isolated_prompt(block, rows, by_text):
    """Recover a distinct unnumbered paragraph swallowed by a historical page-wide fragment."""
    text=block['text'].strip()
    pos=_fragment_rows(text,by_text,block)
    if not 3<=len(pos)<=200:
        return [block]
    groups=[]
    opened=0
    for stop,(l,r,_,_) in enumerate(pos,1):
        if not _QEND.search(text[l:r].strip()[-1:]):
            continue
        # Prefer the longest physical paragraph supported by all its rows.
        for start in range(max(opened,stop-14),stop-1):
            if start==opened:
                continue
            begin=pos[start][0]
            body=text[begin:r].strip()
            if len(_QEND.findall(body))!=1 or not _word_problem(body):
                continue
            portion=pos[start:stop]
            if not all(good for _,_,_,good in portion):
                continue
            selected=_match_rows([(text[a:b],box) for a,b,box,_ in portion],by_text)
            lane=_local_printed_lane(selected,rows)
            if not lane or not lane['separated_before']:
                continue
            groups.append({**block,'text':text[pos[opened][0]:pos[start-1][1]].strip()})
            groups.append({**block,'text':body})
            opened=stop
            break
    if opened<len(pos):
        groups.append({**block,'text':text[pos[opened][0]:].strip()})
    return groups or [block]


def _example_blocks(source, blocks):
    """Replay numbered examples using the measured order of actual rows in this OCR block."""
    rows=source['result'].get('lines') or []
    by_text=defaultdict(list)
    for row in rows:
        if isinstance(row,dict) and isinstance(row.get('text'),str):
            by_text[row['text'].strip()].append(row)
    output=[]
    for block in blocks:
        text=block['text'].strip()
        if block.get('block_kind') not in ('fragment','question') or not any(printed_example_heading(r) for r in text.splitlines()):
            parts=_split_isolated_prompt(block,rows,by_text) if block.get('block_kind')=='fragment' else [block]
            output.extend((part,False) for part in parts)
            continue
        pos=_fragment_rows(text,by_text,block)
        ordered=[(text[l:r],box,clear) for l,r,box,clear in pos if text[l:r].strip()]
        # Sort only inside a measured single reading column. A point of
        # uncertain ownership or a second lane may not be fitted into a gap.
        ordered,measurements=_example_band_order(ordered,rows,source.get('_example_layout_trace'))
        grouping=[]
        has_example=False
        def flush():
            if grouping:
                output.append(({**block,'text':'\n'.join(r[0] for r in grouping),'_example_measurements':measurements},has_example))
        for raw,box,clear in ordered:
            label=printed_example_heading(raw)
            if label and (not grouping or not grouping[-1][0].rstrip().endswith(('举','舉'))):
                flush()
                grouping=[]
                has_example=True
            grouping.append((raw,box,clear))
        flush()
    return output


def _choice_complete(text):
    options = _OPTIONS.findall(text)
    if not options and not re.search(r'选项|下列.{0,18}(?:正确|有误|错误|哪一)', text):
        return None
    count = 2 if re.search(r'(?:两个|两项|二选一|two options)', text, re.I) else 3 if re.search(r'三个选项|三项中',text) else 4
    return options == list('ABCDEF'[:count])

_MAX_PROMPT = 4000


def _key(text):
    # NFC leaves decimal points, operands, units, and superscripts distinct.
    return re.sub(r'\s+', '', normalize('NFC', text))


def _box(value):
    if (isinstance(value, (list, tuple)) and len(value) == 4
            and all(type(v) in (int, float) and isfinite(v) for v in value)):
        x, y, w, h = value
        if min(x, y) >= 0 and min(w, h) > 0:
            return (x, y, w, h)


def _line_box(line):
    points = line.get('box')
    if (not isinstance(points, list) or len(points) != 4
            or not all(isinstance(p, (list, tuple)) and len(p) == 2
                       and all(type(v) in (int,float) and isfinite(v) for v in p) for p in points)):
        return None
    xs, ys = zip(*points)
    return _box((min(xs),min(ys),max(xs)-min(xs),max(ys)-min(ys)))


def _union(boxes):
    if not boxes or any(b is None for b in boxes):
        return None
    x, y = min(b[0] for b in boxes), min(b[1] for b in boxes)
    return x, y, max(b[0]+b[2] for b in boxes)-x, max(b[1]+b[3] for b in boxes)-y


def _confidence(value):
    return type(value) in (int,float) and isfinite(value) and .80 <= value <= 1


def _near(a,b):
    if a is None or b is None:
        return False
    x,y,w,h=a
    u,v,i,j=b
    intersection=max(0,min(x+w,u+i)-max(x,u))*max(0,min(y+h,v+j)-max(y,v))
    return intersection >= .50 * min(w*h,i*j)


def _frame_size(result):
    geometry = result.get('text_geometry') or {}
    size = geometry.get('prepared_size') or (result.get('quality') or {}).get('transforms',{}).get('prepared_size')
    if not isinstance(size,(tuple,list)) or len(size)!=2 or not all(type(v) in (int,float) and isfinite(v) and v>0 for v in size):
        return None
    return size[::-1] if geometry.get('orientation_degrees') in (90,270) else size


def _make(source, section, number, text, box, mode, ref=None):
    size = _frame_size(source['result'])
    normalized = tuple(v/size[i%2] for i,v in enumerate(box)) if box and size else None
    return dict(source_id=source['source_id'], sha=source.get('frame_sha256'), section=section, number=number,
                question_text=text, box=box, normalized=normalized, mode=mode, worksheet_ref=ref)


def _word_problem(text):
    clean = _key(text)
    if len(clean) > _MAX_PROMPT or re.search(r'…|\.{3,}|未识别|看不清|□', clean) or _DEPENDENT.match(clean) or _EMBEDDED.search(clean) or _SOLUTION.search(text):
        return False
    if _CALC.fullmatch(text):
        return True
    if not (12 <= len(clean) and (_QEND.search(clean[-1:]) or _UNIT_END.search(clean)) and len(_QEND.findall(clean)) <= 1):
        return False
    # Require actual quantities and a request, not a copied fragment such as
    # “这些苹果一共有多少个？”, or an ordinary sentence ending in a question.
    given = clean[:max(clean.rfind('，'), clean.rfind(','), clean.rfind('。'), clean.rfind('；'))+1]
    ask = re.split('[，,。；;]', clean)[-1]
    return bool(len(_VALUE.findall(clean)) >= 2 and _ASK.search(ask) and _VALUE.search(given or clean))


def _work_row(source, candidate, rows, size, focus_geometry=None):
    if not size or not isinstance(candidate, dict) or candidate.get('review_required') is not True:
        return None
    text = candidate.get('text')
    bounds = candidate.get('bbox')
    basis = candidate.get('basis')
    score = candidate.get('confidence')
    if (not isinstance(text, str) or not text.strip() or basis not in ('response_layout','separate_ink')
            or type(score) not in (int,float) or not .70 <= score <= 1
            or not isinstance(bounds, (list,tuple)) or len(bounds) != 4
            or not all(type(v) in (int,float) and isfinite(v) and 0 <= v <= 1 for v in bounds)):
        return None
    x, y, right, bottom = bounds
    if right <= x or bottom <= y:
        return None
    expected = (x * size[0], y * size[1], (right-x)*size[0], (bottom-y)*size[1])
    matching = [(b,row) for row in rows.get(text, []) if (b := _line_box(row))
                and max(abs(v-w) for v,w in zip(expected,b)) <= 2.5]
    if len(matching) != 1:
        return None
    sid = source['source_id']
    box,row = matching[0]
    conflict = candidate.get('reading_conflict') is True or row.get('local_reread_conflict') is True
    alternative = row.get('notation_reread')
    if (not candidate.get('notation_uncertain') or not isinstance(alternative,dict)
            or alternative.get('basis') != 'two_same_frame_group_crops' or alternative.get('review_required') is not True
            or not isinstance(alternative.get('text'),str) or type(alternative.get('index')) is not int):
        alternative = None
    if alternative:
        original = ''.join(normalize('NFKC',text).split())
        i = alternative['index']
        if (not 0 <= i < len(original)-1 or original[i:i+2] != str(alternative.get('original_symbol'))+'='
                or alternative.get('alternate_symbol') != ')' or alternative['text'] != original[:i]+')'+original[i+1:]):
            alternative = None
    operator = row.get('operator_reread')
    if isinstance(operator,dict):
        raw = ''.join(normalize('NFKC',text).split())
        index = operator.get('index')
        symbols = operator.get('alternate_symbols')
        if (type(index) is not int or not 0 <= index < len(raw) or raw[index] != '÷'
                or operator.get('original_symbol') != '÷' or operator.get('basis') != 'same_frame_operator_crops'
                or operator.get('review_required') is not True or not isinstance(symbols,list)
                or not 1 <= len(symbols) <= 2 or not all(isinstance(s,str) and s in ('+','×','*','/','−','#','-') for s in symbols)):
            operator = None
    else:
        operator = None
    work = dict(text=text, basis=basis, reading_conflict=conflict, region_scope=row.get('_region_scope','ocr_line'),
                confidence=score, binding='page_only', number=None, section='', review_required=True,
                source_id=sid, source_ids=[sid], region_source_id=sid, _location=(x,y,right-x,bottom-y),
                region=dict(zip(('x','y','width','height'),box)))
    if row.get('equation_crop'):
        work['_segment'] = row['equation_crop']
    if candidate.get('notation_uncertain') is True:
        work['notation_uncertain'] = True
    if alternative:
        work['notation_reread'] = alternative
    if operator:
        work['operator_reread'] = operator
    if row.get('ink_reading') and not conflict and not alternative and not operator:
        from .local_ocr.arithmetic_ink import valid_operator_reading
        if valid_operator_reading(text, row['ink_reading']):
            # Keep the transcript and the ink observation side by side. No
            # corrected expression is promoted to scoring or to a new prompt.
            work['same_frame_reread'] = dict(text=row['ink_reading'],region=work['region'],basis='operator_ink')
    if focus_geometry:
        from .document_answer_regions import registered_review_focus
        component = None
        if alternative:
            component = 'closing_parenthesis'
        elif operator:
            component = 'operator'
        elif re.search(r'\([\u3400-\u9fff]{1,4}\d{1,2}\)$', normalize('NFKC', text)):
            component = 'unit'
        if component:
            focus = registered_review_focus(row, component, focus_geometry)
            if focus:
                work['_review_focus'] = focus
    return work


def _original_line_reading(region, lines):
    """Find the unique original line covering the same pixels as a local prefix reread."""
    left, top, width, height = (region[axis] for axis in ('x', 'y', 'width', 'height'))
    matches = []
    for index, row in enumerate(lines):
        box = _line_box(row) if isinstance(row, dict) else None
        if not box or not isinstance(row.get('text'), str) or not 0 < len(row['text']) <= 220:
            continue
        row_left, row_top, row_width, row_height = box
        overlap_x = max(0, min(left + width, row_left + row_width) - max(left, row_left))
        overlap_y = max(0, min(top + height, row_top + row_height) - max(top, row_top))
        if overlap_x * overlap_y >= .80 * max(width * height, row_width * row_height):
            matches.append(dict(text=row['text'], line_index=index))
    return matches[0] if len(matches) == 1 else None


def _pair_same_frame_readings(result, seen):
    """One physical line, one review. Never prefer a reading based on the arithmetic."""
    lines = result.get('lines') or []
    local = result.get('local_arithmetic_reread')
    if not isinstance(local, dict) or not isinstance(local.get('lines'), list):
        return
    pairs = defaultdict(list)
    for row in local['lines']:
        if (not isinstance(row, dict) or row.get('review_only') is not True
                or row.get('local_reread_conflict') is not True or not isinstance(row.get('text'), str)
                or not (box := _line_box(row))):
            continue
        region = dict(zip(('x','y','width','height'), box))
        witness = _original_line_reading(region, lines)
        if witness:
            pairs[witness['line_index']].append((row['text'], tuple(box)))
    for index, matches in pairs.items():
        if len(matches) != 1 or lines[index].get('local_reread_conflict') is not True:
            continue
        whole = seen.get((lines[index]['text'], tuple(_line_box(lines[index]))))
        local_row = seen.get(matches[0])
        if (not whole or not local_row or whole['text'] == local_row['text']
                or not all(w['reading_conflict'] and w['binding'] == 'page_only'
                           and w['region_scope'] == 'ocr_line' and not w.get('_prompt')
                           and not w.get('_segment') for w in (whole, local_row))):
            continue
        whole['same_frame_reread'] = {k: local_row[k] for k in ('text','region','confidence')}
        del seen[matches[0]]


def _append_inline_reviews(source, seen, size, rows):
    """Offer a locally cross-read expression without granting question or upload authority."""
    if not size:
        return
    from .local_ocr.arithmetic_region import verified_inline_pair
    result = source['result']
    lines = result.get('lines') or []
    labels = set()
    examples = {text for block in result.get('question_blocks') or [] if isinstance(block,dict)
                and isinstance(block.get('text'),str)
                and re.search(r'示例|参考答案|答案解析|举例|例题|例如|样例|示范',block['text'])
                for text in block['text'].splitlines()}
    for index, line in enumerate(lines):
        if (not isinstance(line,dict) or not line.get('inline_equation_review')
                or not isinstance(line.get('text'),str) or line['text'] in examples
                or not _confidence(line.get('confidence')) or not (box:=_line_box(line))):
            continue
        pair = verified_inline_pair(lines,index,labels)
        if not pair:
            continue
        x,y,w,h = box
        key = line['text'],tuple(box)
        if any(k!=key and _near(k[1],box) for k in seen):
            continue
        candidate = dict(text=line['text'],confidence=line['confidence'],basis='response_layout',
                         bbox=[x/size[0],y/size[1],(x+w)/size[0],(y+h)/size[1]],review_required=True)
        work = _work_row(source,candidate,rows,size)
        if not work or (key in seen and (seen[key].get('_prompt') or seen[key].get('same_frame_reread'))):
            continue
        kind, original, alternative = pair
        if kind=='label':
            labels.add(index)
        work.update(text=original,inline_kind=kind,region_scope='inline_review',reading_conflict=True)
        if original!=alternative:
            work['same_frame_reread'] = dict(text=alternative,region=work['region'],
                                            confidence=line['inline_equation_review']['confidence'])
        seen[key]=work


def _separate_responses(source):
    """Require the actual same-frame, individually located OCR rows behind each ink claim."""
    result = source['result']
    from .document_answer_regions import verified_focus_geometry
    focus_geometry = verified_focus_geometry(source)
    size = _frame_size(result)
    rows = defaultdict(list)
    for row in result.get('lines') or []:
        if isinstance(row,dict) and isinstance(row.get('text'),str):
            rows[row['text']].append(row)
    seen = {}
    def add(work):
        key = (work['text'],tuple(work['region'].values()))
        if key not in seen or work.get('_prompt') or work.get('reading_conflict'):
            seen[key] = work

    # A disputed local pixel reread may corroborate a page-only handwritten
    # candidate. Its words must never enter the printed OCR row map or a
    # per-exercise binding, even when the competing full-page text is absent.
    page_rows = {k: list(v) for k,v in rows.items()}
    local = result.get('local_arithmetic_reread') or {}
    for row in local.get('lines', []) if isinstance(local, dict) else []:
        if (isinstance(row,dict) and isinstance(row.get('text'),str) and row.get('review_only') is True
                and row.get('local_reread_conflict') is True):
            page_rows.setdefault(row['text'],[]).append(row)
            prefix=row.get('observed_equation_prefix')
            if (isinstance(prefix,dict) and prefix.get('region_scope')=='entire_ocr_line'
                    and type(prefix.get('start')) is int and prefix['start']==0 and type(prefix.get('end')) is int
                    and 0<prefix['end']<len(row['text']) and prefix.get('text')==row['text'][:prefix['end']]
                    and re.fullmatch(r'[0-9０-９\s.,．+＋\-−－×x*÷/()（）]+[=＝]\s*[-−－]?[0-9０-９.．]+',prefix['text'].strip())):
                page_rows.setdefault(prefix['text'],[]).append({**row,'_region_scope':'entire_ocr_line'})
    for candidate in result.get('written_response_candidates') or []:
        work = _work_row(source,candidate,page_rows,size,focus_geometry)
        if work:
            if work.get('reading_conflict') and work.get('region_scope') == 'entire_ocr_line':
                witness = _original_line_reading(work['region'], result.get('lines') or [])
                if witness:
                    work['source_line_readings'] = [witness]
            add(work)
    blocks=[]
    for original in result.get('question_blocks') or []:
        if not isinstance(original,dict) or not isinstance(original.get('text'),str):
            continue
        block = original
        parts = block['text'].splitlines()
        prefix = block.get('printed_question_text')
        tail = block.get('written_response_candidates')
        if prefix is not None or tail:
            head = prefix.splitlines() if isinstance(prefix,str) else []
            works = [_work_row(source,c,rows,size,focus_geometry) for c in tail] if isinstance(tail,list) else []
            checked = (bool(head and works and all(works))
                       and block.get('block_kind') == 'question' and block.get('needs_manual_boundary_check') is False
                       and parts[:len(head)] == head and parts[len(head):] == [w['text'] for w in works]
                       and all(isinstance(c,dict) and c.get('binding')=='question' for c in tail)
                       and not any(w.get('reading_conflict') for w in works)
                       and (_QEND.search(head[-1]) or _TASK.search(head[-1])))
            if checked:
                # Only the printed prefix contributes to the question rectangle.
                bound = _box(block.get('bbox_xywh'))
                boxes = []
                for line in head:
                    candidates = [box for row in rows.get(line, []) if (box:=_line_box(row)) and _near(box,bound)]
                    boxes.append(candidates[0] if len(candidates)==1 else None)
                prefix_box = _union(boxes)
                if prefix_box:
                    block = {**block,'text':prefix,'bbox_xywh':list(prefix_box)}
                    for work in works:
                        add({**work,'_prompt':_key(prefix)})
                else:
                    checked = False
            if not checked:
                block = {**block,'needs_manual_boundary_check':True}
        if block.get('block_kind') == 'fragment' and seen:
            # A handwritten response is a hard boundary; joining the material
            # on its two sides could manufacture a problem no frame contained.
            run=[]
            for line in block['text'].splitlines():
                candidates=rows.get(line, [])
                located = (len(candidates)==1 and (box:=_line_box(candidates[0])) is not None
                           and (line, tuple(box)) in seen)
                if not located:
                    run.append(line)
                    continue
                if run:
                    blocks.append({**block,'text':'\n'.join(run)})
                    run=[]
            if run:
                blocks.append({**block,'text':'\n'.join(run)})
        else:
            blocks.append(block)
    _pair_same_frame_readings(result, seen)
    _append_inline_reviews(source,seen,size,rows)
    ordered = list(seen.values())
    if any('inline_kind' in w for w in ordered):
        ordered.sort(key=lambda w:(w['region']['y'],w['region']['x']))
    return {**source,'result':{**result,'question_blocks':blocks}},ordered


def _bind_reread_segment(work, segment):
    """A whole-row disagreement may be confined to writing beyond this precise crop."""
    from .local_ocr.arithmetic_region import _UNIT_DELIMITED, _form
    if (not isinstance(segment,dict) or segment.get('basis') != 'rectified_line_and_two_bounded_reads'
            or not _confidence(segment.get('confidence')) or not isinstance(segment.get('text'),str)):
        return
    span = _UNIT_DELIMITED.fullmatch(segment['text'])
    full = _UNIT_DELIMITED.match(work['source_line_readings'][0]['text'])
    if (not span or not full or _form(span.group('expr')) != _form(work['text'])
            or _form(span.group()) != _form(full.group())):
        return
    observed = _line_box(segment)
    line = work['region']
    if not observed:
        return
    x,y,w,h = observed
    # Limit the localized prefix to the same left-to-right original line.
    if (abs(x-line['x']) > 5 or y < line['y']-5 or y+h > line['y']+line['height']+5
            or not .15*line['width'] <= w <= .92*line['width'] or h < .45*line['height']):
        return
    identity = work.pop('region_question')
    work.update(binding='question', binding_basis='same_frame_reread_segment', authorship='unverified',
                **identity, text=segment['text'], confidence=min(work['confidence'],segment['confidence']),
                reading_conflict=False, region_scope='equation_crop', source_line_region=line,
                region=dict(zip(('x','y','width','height'), observed)))


def _bind_response_rows(works, questions, sources, confirmed_page, *, review_slots=None):
    for work in works:
        prompt = work.pop('_prompt',None)
        matches = [q for q in questions if prompt and work['source_id'] in q['source_ids']
                   and _key(q['question_text']) == prompt]
        if len(matches)==1:
            work.update(binding='question',number=matches[0]['number'],section=matches[0]['section'])
    from .document_answer_regions import corroborate_answer_locations, hold_changed_answer_rows, locate_review_work
    for sid, source in sources.items():
        local_work = [w for w in works if w['source_id']==sid and not w.get('inline_kind')]
        locate_review_work(source['result'], sid, local_work, questions, confirmed_page=confirmed_page,
                           review_slots=(review_slots or {}).get(sid, ()),
                           key=_key, strip_heading=_strip_head, printed_number=_printed_number)
    for work in works:
        segment = work.pop('_segment', None)
        if segment and work.get('region_question') and work.get('source_line_readings'):
            _bind_reread_segment(work, segment)
    if confirmed_page is True or review_slots:
        corroborate_answer_locations(works, questions, sources, key=_key, strip_heading=_strip_head, printed_number=_printed_number)
    hold_changed_answer_rows(works, sources, key=_key)
    for work in works:
        focus = work.pop('_review_focus', None)
        if focus and (focus['component'] != 'unit' or work.get('disputed_component') == 'unit'
                      or focus.get('stroke_observation') == 'shorter_than_same_line_digit'):
            work['review_focus'] = focus
    return _group_observations(works, lambda p: (
        p['region_source_id'] if 'review_focus' in p or 'same_frame_reread' in p or 'inline_kind' in p else None,
        p['text'], p['number'], p['section'], p['basis'], p['binding'], p['region_scope'],
        p.get('binding_basis'), p.get('authorship'), p.get('reading_conflict'),
        p.get('notation_uncertain', False), tuple((p.get('region_question') or {}).items()),
        tuple(e['text'] for e in p.get('source_line_readings', [])),
        tuple(e['text'] for e in p.get('alternative_readings', [])),
        (p.get('notation_reread') or {}).get('text'), tuple((p.get('operator_reread') or {}).get('alternate_symbols', [])),
    ), sources=sources)


def _group_observations(rows, key_for, *, sources=None):
    # Only coalesce unique same-position readings. Repeated answers on two
    # different exercises must remain associated with their own observations.
    grouped = defaultdict(list)
    ordered = []
    for row in rows:
        candidates = grouped[key_for(row)]
        same = [r for r in candidates if row['source_ids'][0] not in r['source_ids']
                and _near(row.get('_location'), r.get('_location'))]
        if len(same) == 1:
            same[0]['source_ids'].extend(row['source_ids'])
            if sources is not None:
                # Each cloud crop is prepared in its own frame's coordinates.
                # Never project a different frame's readback onto the first box.
                sid = row['region_source_id']
                same[0].setdefault('additional_regions', []).append({
                    'source_id': sid, 'frame_sha256': sources[sid].get('frame_sha256'),
                    **{k: row[k] for k in ('region', 'source_line_region', 'source_line_readings') if k in row},
                })
        else:
            candidates.append(row)
            ordered.append(row)
    for item in ordered:
        item.pop('_location', None)
    return ordered


def _fragment_rows(text, by_text, block):
    """Bind each block row to a real OCR row; repeated short lines need local support."""
    bounds = _box(block.get('bbox_xywh'))
    candidates = []
    offsets = []
    offset = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip('\r\n')
        hits = by_text.get(content.strip(), [])
        if len(hits)>1 and bounds and all(_line_box(row) for row in hits):
            x, y, w, h = bounds
            hits = [row for row in hits if (box:=_line_box(row)) and
                    x-1 <= box[0]+box[2]/2 <= x+w+1 and y-1 <= box[1]+box[3]/2 <= y+h+1]
        candidates.append(hits)
        offsets.append((offset, offset+len(content)))
        offset += len(raw)
    fixed = [_line_box(hits[0]) if len(hits)==1 else None for hits in candidates]
    positioned = []
    for i,hits in enumerate(candidates):
        if (len(hits)>1 and 0<i<len(fixed)-1 and fixed[i-1] and fixed[i+1]
                and all(_line_box(row) for row in hits)):
            # Trust only one candidate physically bracketed by *independently*
            # located neighbours. No nearest-match heuristic or chain filling.
            hits = [row for row in hits if _wrapped_rows([fixed[i-1],_line_box(row),fixed[i+1]])]
        row = hits[0] if len(hits)==1 else {}
        positioned.append((*offsets[i],_line_box(row),_confidence(row.get('confidence'))))
    return positioned


def _wrapped_rows(boxes):
    """No diagram labels, column jumps, reversed baselines or unexplained vertical gaps."""
    for a, b in zip(boxes, boxes[1:]):
        x, y, w, h = a
        u, v, i, j = b
        overlap = max(0, min(x+w, u+i) - max(x,u))
        gap = v+j/2 - (y+h/2)
        if overlap < .22 * min(w,i) or gap < .25 * min(h,j) or gap > 3.3 * max(h,j):
            return False
    return True


def _record_partial(partials, source, section, number, text, box, missing, start, end):
    if not text.strip():
        return
    sid = source['source_id']
    # IDs identify a particular observed span. No OCR text leaks through them.
    identity = sha256(repr((sid, section, number, start, end, box, text)).encode()).hexdigest()
    size = _frame_size(source['result']) if source.get('result') else None
    location = tuple(v/size[i%2] for i,v in enumerate(box)) if size and box else source.get('normalized')
    partials.append(dict(_location=location,partial_id=identity, number=number, section=section, observed_text=text.strip(),
                         missing=sorted(set(missing)), source_ids=[sid], region_source_id=sid,
                         region=dict(zip(('x','y','width','height'),box)) if box else None))


def _record_orphan_prompt(partials, source, section, text, block, by_text):
    """Keep the visible subquestion, not the answer, or a guessed parent number."""
    first = text.splitlines()[0]
    end = _QEND.search(first)
    if not end or end.end() > _MAX_PROMPT or _SOLUTION.search(first[:end.end()]):
        return False
    _, _, box, clear = _fragment_rows(first, by_text, block)[0]
    if not box or not clear or not _near(box, _box(block.get('bbox_xywh'))):
        return False
    if any(r.get('local_reread_conflict') for r in by_text.get(first, [])):
        return False
    # Do not claim the whole rectangle if the detector also saw the answer.
    crop = None if first[end.end():].strip() else box
    _record_partial(partials, source, section, None, first[:end.end()], crop,
                    ['orphan_subquestion'], 0, end.end())
    return True


def _orphan_already_seen(part, questions, sources):
    """A separate, complete exercise can explain an earlier clipped view.

    Never manufacture a numbered exercise by joining a stem to an orphan.
    Require the full exercise to contain the same unique printed line at
    the same position. A matching phrase on a neighbouring exercise is not enough.
    """
    text = part['observed_text']
    matches = [q for q in questions if q['number'] is not None and q['section'] == part['section']
               and text in q['question_text'].splitlines()]
    if len(matches) != 1 or not part.get('_location'):
        return False
    for sid in matches[0]['source_ids']:
        if sid in part['source_ids']:
            continue
        source = sources[sid]['result']
        size = _frame_size(source)
        rows = [row for row in source.get('lines') or [] if isinstance(row,dict) and row.get('text') == text]
        if size and len(rows) == 1 and (box := _line_box(rows[0])):
            if _near(part['_location'], tuple(v / size[i%2] for i,v in enumerate(box))):
                return True
    return False


def _layout_breaks(contained, all_boxes, size):
    """Detect truly separated text bands, without interpreting missing OCR as blank ink."""
    from statistics import median

    boxes = [row[2] for row in contained]
    heights = [b[3] for b in boxes if b]
    metrics = dict(source_rows=len(contained), located_rows=len(heights), tested_gaps=0,
                   widest_gap_per_1000_line_heights=0, interposed_rows=0, applied_breaks=0)
    if len(heights)<3 or not size:
        return [], metrics
    line_height = median(heights)
    adjacent = [b[1]-a[1]-a[3] for a,b in zip(boxes,boxes[1:]) if a and b]
    ordinary = [v for v in adjacent if 0<=v<=1.3*line_height]
    # With no ordinary neighbouring lines there is no local spacing baseline.
    threshold = max(1.6*line_height, 3*median(ordinary), .012*size[1]) if ordinary else float('inf')
    breaks=[]
    for i,(a,b) in enumerate(zip(boxes,boxes[1:]),1):
        if not a or not b:
            continue
        left, right = max(a[0],b[0]), min(a[0]+a[2],b[0]+b[2])
        if right-left < .3*min(a[2],b[2]):
            continue
        gap = b[1] - a[1] - a[3]
        metrics['tested_gaps'] += 1
        metrics['widest_gap_per_1000_line_heights'] = max(metrics['widest_gap_per_1000_line_heights'],
                                                          round(max(0,gap)*1000/line_height))
        if gap < threshold:
            continue
        occupied = sum(a[1]+a[3]<v+h/2<b[1] and min(right,u+w)>max(left,u)
                       for u,v,w,h in all_boxes)
        metrics['interposed_rows'] += occupied
        if not occupied:
            breaks.append(i)
    metrics['applied_breaks']=len(breaks)
    return breaks,metrics


def _partial_spans(partials, source, section, number, text, begin, end, contained, breaks, metrics, missing):
    group = sha256(repr((source['source_id'],section,number,text[begin:end],begin,end)).encode()).hexdigest()
    diagnostics = {**metrics,'observed_characters':len(text[begin:end].strip())}
    offsets = [0,*breaks,len(contained)]
    if not contained:
        _record_partial(partials,source,section,number,text[begin:end],None,missing,begin,end)
        partials[-1]['_layout'] = diagnostics
        return
    for k,(a,b) in enumerate(zip(offsets,offsets[1:]),1):
        piece = contained[a:b]
        s,e = max(begin,piece[0][0]),min(end,piece[-1][1])
        if not text[s:e].strip():
            continue
        shared_line = any(text[l:min(s,r)].strip() or text[max(e,l):r].strip() for l,r,_,_ in piece)
        box = None if shared_line else _union([row[2] for row in piece])
        _record_partial(partials,source,section,number if k==1 else None,text[s:e],box,missing,s,e)
        partials[-1]['_layout'] = diagnostics if k==1 else None
        if breaks:
            partials[-1].update(layout_group_id=group,layout_part=k,layout_parts=len(offsets)-1)


def _fragment_readings(source, section, block, by_text, partials, explicit_example=False):
    """Evaluate actual contiguous spans separately; an OCR block may cover several exercises."""
    text = block['text'].strip()
    if len(text)>12000 or not text or _MARKER.search(text.translate(_MARKER_CHARS)):
        return []
    positions = _fragment_rows(text, by_text, block)
    page_boxes = [box for rows in by_text.values() for row in rows if (box:=_line_box(row))]
    size = _frame_size(source['result'])
    accepted = []
    start = 0
    for end_match in re.finditer(r'[?？]|(?=\n|$)', text):
        end = end_match.end()
        if end <= start:
            continue
        chunk = text[start:end]
        # “多少本” at the end of an OCR row may continue as “故事书？” on
        # the very next row. Only a true block end may supply missing punctuation.
        closed = bool(_QEND.search(chunk[-1:]) or (end == len(text) and _UNIT_END.search(chunk.strip()))
                      or _CALC.fullmatch(chunk.strip()))
        if not closed and (end != len(text) or not (_VALUE.search(_key(chunk)) or _MAIN.match(chunk.strip()))):
            continue
        begin = start
        ambiguous_start = False
        for boundary in re.finditer(r'[。！!]|\n', chunk):
            piece = text[begin:start+boundary.end()].strip()
            header = re.fullmatch(r'(?:作业本|练习本|数学练习|应用题|解决问题|四年级数学|练习题|计算题)[。:：]?',piece)
            remaining = text[start + boundary.end():end].strip()
            if header or (piece.endswith(('。','！','!')) and not _VALUE.search(piece) and _word_problem(remaining)):
                begin = start + boundary.end()
            elif piece.endswith(('。','！','!')) and _VALUE.search(piece) and _word_problem(remaining):
                begin = start + boundary.end()
                ambiguous_start = True
                break
        raw_question = text[begin:end].strip()
        start = end
        if not raw_question:
            continue
        head = _MAIN.match(raw_question)
        printed = printed_example_heading(raw_question) if explicit_example else None
        num = printed[0] if printed else int(head[1] or head[2]) if head else None
        body = _strip_head(raw_question).strip() if head or printed else raw_question
        contained=[(left,right,box,clear) for left,right,box,clear in positions if min(end,right)>max(begin,left)
                   and text[max(begin,left):min(end,right)].strip()]
        boxes=[box for _,_,box,_ in contained]
        shared = any(text[left:min(begin,right)].strip() or text[max(end,left):right].strip()
                     for left,right,_,_ in contained)
        support = _union(boxes)
        crop = None if shared else support
        missing = []
        if not closed:
            missing.append('question_end_not_seen')
        elif not (_word_problem(body) or printed and _example_problem(body)):
            if len(_VALUE.findall(_key(body))) < 2 or _DEPENDENT.match(body) or _EMBEDDED.search(body):
                missing.append('missing_givens')
            else:
                missing.append('question_structure_unconfirmed')
        if ambiguous_start or _PART.match(raw_question) or _NEXT_NUMBER.search(body) or num == 0:
            missing.append('ambiguous_boundary')
        layout_boxes=boxes
        measured=block.get('_example_measurements',{}) if printed else {}
        uncertain=False
        if measured:
            bands=[]
            for left,right,box,_ in contained:
                band,rect,doubt=measured.get((text[left:right].strip(),box),(None,None,True))
                if doubt or not rect:
                    uncertain=True
                if bands and bands[-1][0]==band:
                    bands[-1][1].append(rect)
                else:
                    bands.append((band,[rect]))
            layout_boxes=[_union(rects) for _,rects in bands]
        historic_warning='page_layout_unresolved' in (block.get('boundary_review_reasons') or [])
        local_lane=None
        if not shared and not uncertain and len(contained)>=2 and all(b and c for _,_,b,c in contained):
            if (historic_warning and printed) or (not num and closed and _word_problem(body)):
                originals=_match_rows([(text[l:r],box) for l,r,box,_ in contained],by_text)
                local_lane=_local_printed_lane(originals,source['result'].get('lines') or [])
        if local_lane and not num and local_lane['first_offset']>2.5:
            missing.append('question_start_unconfirmed')
        local_warning_resolved=local_lane and (printed or local_lane['separated_before'])
        if (not size or support is None or uncertain or not all(layout_boxes) or not _wrapped_rows(layout_boxes)
                or historic_warning and not local_warning_resolved):
            missing.append('layout_unresolved')
        if any(any(row.get('local_reread_conflict') for row in by_text.get(text[left:right].strip(),[]))
               for left,right,_,_ in contained):
            missing.append('conflicting_readings')
        if any(not clear for _,_,_,clear in contained):
            missing.append('low_ocr_confidence')
        if size and any(box and (box[0]<=2 or box[1]<=2 or box[0]+box[2]>=size[0]-2
                                 or box[1]+box[3]>=size[1]-2) for box in boxes):
            missing.append('frame_edge')
        # A long source is admissible only when its row structure supports
        # the additional text; a giant OCR line cannot stand in for a page.
        if len(_key(raw_question)) > 220 and len(boxes) < 3:
            missing.append('layout_unresolved')
        tracing=source.get('_example_layout_trace')
        if tracing is not None and printed and num==tracing['number']:
            trace_rows=[]
            for l,r,box,_ in contained:
                key=(text[l:r].strip(),box)
                trace_rows.append(dict(
                    lines=tracing['indices'].get(key,[]),
                    reasons=sorted(tracing['reasons'][key],key=str),
                    has_measured_box=bool(measured.get(key,(None,None,None))[1])))
            tracing['items'].append(dict(
                rows=trace_rows, size_present=bool(size), support_present=support is not None,
                band_rectangles=[[round(v,1) for v in b] if b else None for b in layout_boxes],
                wrapped_ok=bool(all(layout_boxes) and _wrapped_rows(layout_boxes)),
                historic_warning='page_layout_unresolved' in (block.get('boundary_review_reasons') or []),
                long_single_line=len(_key(raw_question))>220 and len(boxes)<3))
        breaks, metrics = _layout_breaks(contained,page_boxes,size)
        if breaks:
            missing.append('layout_gap_unconfirmed')
        if missing:
            _partial_spans(partials,source,section,num,text,begin,end,contained,breaks,metrics,missing)
            continue
        # A measured printed example (visible title, actual quantified
        # conditions and closed question in its own rows) is a structured
        # exercise, even when the historical generic splitter called it prose.
        structured = bool(printed and closed and not shared and _example_problem(body)
                          and not any(re.fullmatch(r'[\d.,、，＋+×÷=＝\s]+',text[l:r].strip())
                                      for l,r,_,_ in contained))
        item = _make(source,section,num,raw_question,support,'example' if structured else 'fragment')
        # OCR offsets distinguish multiple prompts on a common line. Do not
        # invent pixel coordinates for the boundary between two characters.
        item['box'] = crop
        item['span'] = (begin,end)
        accepted.append(item)
    return accepted


def _course_readings(source, text, course, events):
    translated = text.translate(_MARKER_CHARS)
    matches = list(_MARKER.finditer(translated))
    items = []
    for index,match in enumerate(matches):
        ref='XZ-'+match[1].upper()
        entry=course.get(ref)
        tail=text[match.end():matches[index+1].start() if index+1<len(matches) else None]
        if sum(m[1].upper()==match[1].upper() for m in matches)!=1:
            events.add(('ambiguous_course_reference',None,''))
            continue
        if not entry or not isinstance(entry.get('question'),str) or type(entry.get('position')) is not int:
            events.add(('unverified_course_reference',None,''))
            continue
        # A printed item position and stable per-exercise reference must agree.
        header = translated[matches[index-1].end() if index else 0:match.start()]
        numbered = re.findall(r'第\s*(\d{1,3})\s*题', header)
        if numbered and int(numbered[-1]) != entry['position']:
            events.add(('unverified_course_reference',entry['position'],''))
            continue
        observed = _key(tail)
        expected = _key(entry['question'])
        if not expected or observed.count(expected)!=1 or not observed.startswith(expected):
            events.add(('incomplete_course_question',entry['position'],''))
            continue
        # Use the observed spelling, spaces and line breaks from this receipt.
        start = next((i for i,c in enumerate(tail) if not c.isspace()),len(tail))
        end=start
        amount=0
        while end<len(tail) and amount<len(expected):
            amount+=not tail[end].isspace()
            end+=1
        original=tail[start:end]
        if _key(original)==expected:
            items.append(_make(source,'',entry['position'],original,None,'course',ref))
    return items


def _shared_stem(blocks, start, by_text):
    """Read contiguous, same-column subquestions with a measured common stem.

    No numbering is inferred. A single view remains a review fragment. A
    second original must independently contain the stem and *all* its parts.
    """
    stem, example = blocks[start]
    text = stem["text"].strip()
    if (example or stem.get("block_kind") != "fragment"
            or set(stem.get("boundary_review_reasons") or ()) - {"missing_question_start"}
            or not re.search(r"问\s*[:：]$", text) or len(_VALUE.findall(_key(text))) < 2
            or _MAIN.match(text) or _DEPENDENT.match(text) or _SECTION.match(text)
            or _QEND.search(text) or _NEXT_NUMBER.search(text)):
        return None
    column = stem.get("page_index", 0)
    parts = [text]
    for idx in range(start + 1, len(blocks)):
        block, example = blocks[idx]
        part = block["text"].strip()
        match = _PART.match(part)
        if not match:
            break
        if (example or int(match[1]) != len(parts) or block.get("page_index", 0) != column
                or block.get("block_kind") != "question" or block.get("needs_manual_boundary_check") is not False
                or block.get("boundary_review_reasons") or len(_QEND.findall(part)) != 1
                or not _QEND.search(part[-1:]) or _NEXT_NUMBER.search(part)):
            return None
        parts.append(part)
    full = '\n'.join(parts)
    if (len(parts) < 3 or len(full) > _MAX_PROMPT or _EMBEDDED.search(full) or _SOLUTION.search(full)
            or re.search(r'[=＝□…]|\.{3}|参考答案|答案解析|看不清|未识别', full)):
        return None
    boxes = []
    selected = set()
    for j, part in enumerate(parts):
        block = blocks[start + j][0]
        for raw in part.splitlines():
            hits = by_text.get(raw.strip(), ())
            if len(hits) != 1:
                return None
            row = hits[0]
            box = _line_box(row)
            if (row.get("local_reread_conflict") or not _confidence(row.get("confidence"))
                    or row["confidence"] < .90 or not _near(box, _box(block.get("bbox_xywh")))):
                return None
            boxes.append(box)
            selected.add(id(row))
    if not _wrapped_rows(boxes):
        return None
    x, y, w, h = region = _union(boxes)
    for rows in by_text.values():
        for row in rows:
            if id(row) in selected:
                continue
            other = _line_box(row)
            if other is None:
                return None
            u, v, a, b = other
            if x <= u+a/2 <= x+w and y <= v+b/2 <= y+h:
                return None
    return full, region, len(parts)


def _read_source(source, course, events, partials):
    result=source['result']
    blocks=result.get('question_blocks')
    rows=result.get('lines')
    if not isinstance(blocks,list) or not isinstance(rows,list):
        events.add(('structured_reading_unavailable',None,''))
        return []
    rows=[r for r in rows if isinstance(r,dict) and isinstance(r.get('text'),str)]
    by_text=defaultdict(list)
    for r in rows:
        by_text[r['text'].strip()].append(r)
    blocks=[b for b in blocks if isinstance(b,dict) and isinstance(b.get('text'),str)]
    page_text='\n'.join(b['text'] for b in blocks)
    if _MARKER.search(page_text.translate(_MARKER_CHARS)):
        return _course_readings(source,page_text,course,events)
    sections={}
    items=[]
    current=None
    current_column=None
    def finish():
        nonlocal current
        if current:
            number,section,parts,boxes,flags=current
            text='\n'.join(parts)
            body = _MAIN.sub('', parts[0], count=1).strip()
            answered_task = (len(parts)>1 or '?' in body or '？' in body or _TASK.search(body)
                             or _NUMBERED_SUM.fullmatch(body)) and _choice_complete(text) is not False
            if not flags and answered_task and len(text)<=_MAX_PROMPT:
                items.append(_make(source,section,number,text,_union(boxes),'numbered'))
            else:
                items.append(_make(source,section,number,text,_union(boxes),'incomplete'))
        current=None

    observations = _example_blocks(source,blocks)
    skip_until = 0
    for index, (block,explicit_example) in enumerate(observations):
        if index < skip_until:
            continue
        text=block['text'].strip()
        column=block.get('page_index',0)
        section=sections.get(column,'')
        shared = _shared_stem(observations, index, by_text)
        if shared:
            finish()
            body, region, count = shared
            items.append(_make(source, section, None, body, region, 'fragment'))
            skip_until = index + count
            continue
        kind=block.get('block_kind')
        part=_PART.match(text)
        head=_MAIN.match(text)
        box=_box(block.get('bbox_xywh'))
        good=(kind=='question' and block.get('needs_manual_boundary_check') is False
              and not block.get('boundary_review_reasons') and _confidence(block.get('confidence')) and box is not None
              and not _EMBEDDED.search(text) and not _SOLUTION.search(text)
              and all(row.strip() in by_text and not any(r.get('local_reread_conflict') for r in by_text[row.strip()])
                      for row in text.splitlines() if row.strip()))
        if part:
            if current is not None and column != current_column:
                finish()
            if current is None:
                if not _record_orphan_prompt(partials, source, section, text, block, by_text):
                    events.add(('orphan_subquestion',None,section))
            else:
                _,_,parts,boxes,flags=current
                if int(part[1])!=len(parts) or not good or not _TERMINAL.search(text):
                    flags.append('part_boundary')
                parts.append(text)
                boxes.append(box)
            continue
        finish()
        if kind in ('section','matching_exercise') or _SECTION.match(text):
            matched=_SECTION.match(text)
            if matched:
                sections[column]=matched[1]
            if kind=='matching_exercise':
                events.add(('shared_exercise_boundary',None,sections.get(column,'')))
            continue
        if head and kind != 'fragment':
            num=int(head[1] or head[2])
            body=text[head.end():].strip()
            flags=[] if (good and 0<num<=999 and len(body)>=2 and
                         (_TERMINAL.search(body) or _CALC.fullmatch(body) or _NUMBERED_SUM.fullmatch(body) or _choice_complete(body))
                         and not _NEXT_NUMBER.search(body)) else ['boundary']
            current_column=column
            current=(num,section,[text],[box],flags)
        elif (kind=='fragment' or explicit_example
              or (kind=='question' and good and not head and _QEND.search(text)
                  and not re.search(r'[=＝]', text))):
            fragment_items=_fragment_readings(source,section,block,by_text,partials,explicit_example)
            items.extend(fragment_items)
            handled = sum(len(_QEND.findall(r['question_text'])) for r in fragment_items)
            if len(_QEND.findall(text))>handled or (not fragment_items and _NEXT_NUMBER.search(text)):
                events.add(('unresolved_fragment',None,section))
    finish()
    return items


def inventory_page_questions(sources, *, expected_count=None, expected_question_numbers=None, course_items=None, _layout_metrics=None, parent_confirmed_physical_page=False):
    """Numbered items may use one checked block; unnumbered items need distinct images."""
    events=set()
    partials=[]
    works=[]
    work_sources={}
    groups=defaultdict(list)
    for src in sources:
        if not isinstance(src,dict) or not isinstance(src.get('source_id'),str) or not isinstance(src.get('result'),dict):
            events.add(('structured_reading_unavailable',None,''))
            continue
        src, source_work = _separate_responses(src)
        works.extend(source_work)
        work_sources[src['source_id']]=src
        for item in _read_source(src,course_items or {},events,partials):
            identity=(item['section'],item['number'],_key(item['question_text']) if item['number'] is None else '')
            groups[identity].append(item)

    # Join a lost number only to one observed numbered prompt, using the
    # exact original words AND compatible positions. A numeral from another
    # exercise, area or column cannot fill a missing number.
    disputed=set()
    numbered=[key for key in groups if key[1] is not None]
    unnumbered=[key for key in groups if key[1] is None]
    for key in unnumbered:
        matches=[]
        for known in numbered:
            if key[0] and known[0] and key[0]!=known[0]:
                continue
            options=[r for r in groups[known] if r['mode']!='incomplete']
            for r in options:
                if not any(_near(r['normalized'],u['normalized']) for u in groups[key] if r['source_id']!=u['source_id']):
                    continue
                numbered_body=_key(_strip_head(r['question_text']))
                if key[2] == numbered_body:
                    matches.append(known)
                    break
                if SequenceMatcher(None,key[2],numbered_body,autojunk=False).ratio()>=.75:
                    disputed.update([key,known])
        if len(matches)==1 and key not in disputed:
            groups[matches[0]].extend(groups.pop(key))
        elif len(matches)>1:
            disputed.update([key,*matches])

    unnumbered=[key for key in groups if key[1] is None]
    for i,old in enumerate(unnumbered):
        for new in unnumbered[i+1:]:
            if old[0]!=new[0] or not any(_near(a['normalized'],b['normalized'])
                for a in groups[old] for b in groups[new] if a['source_id']!=b['source_id']):
                continue
            if SequenceMatcher(None,old[2],new[2],autojunk=False).ratio()>=.65:
                disputed.update([old,new])

    questions=[]
    for identity,readings in groups.items():
        section,number,_=identity
        full=[r for r in readings if r['mode']!='incomplete']
        if not full:
            for r in readings:
                _record_partial(partials,r,section,number,r['question_text'],r['box'],['incomplete_question'],0,len(r['question_text']))
            events.add(('incomplete_question',number,section))
            continue
        # Prefer the source that actually displayed the printed number for
        # both the shown original and its bounding rectangle.
        best=next((r for r in full if r['number'] is not None),full[0])
        body=_key(_strip_head(best['question_text'])) if best['number'] is not None else _key(best['question_text'])
        disagreement=any(_key(_strip_head(r['question_text']))!=body for r in full)
        for r in readings:
            if r['mode']=='incomplete':
                partial=_key(_strip_head(r['question_text']))
                if partial and partial not in body:
                    disagreement=True
        if identity in disputed or disagreement or max(Counter(r['source_id'] for r in readings).values())>1:
            for r in readings:
                _record_partial(partials,r,section,r['number'],r['question_text'],r['box'],['conflicting_readings'],*r.get('span',(0,len(r['question_text']))))
            events.add(('conflicting_readings',number,section))
            continue
        if all(r['mode']=='fragment' for r in full):
            hashes={r['sha'] for r in full if isinstance(r['sha'],str) and re.fullmatch(r'[a-fA-F0-9]{64}',r['sha'])}
            if len(hashes)<2 or not all(_near(best['normalized'],r['normalized']) for r in full):
                for r in full:
                    reason = 'independent_frame_needed' if len(hashes)<2 else 'layout_unresolved'
                    _record_partial(partials,r,section,r['number'],r['question_text'],r['box'],[reason],*r.get('span',(0,len(r['question_text']))))
                events.add(('unconfirmed_fragment',number,section))
                continue
        region=dict(zip(('x','y','width','height'),best['box'])) if best['box'] else None
        questions.append({key:best[key] for key in ('number','section','question_text','worksheet_ref')}|
                         {'region':region,'region_source_id':best['source_id'],
                          'source_ids':sorted({r['source_id'] for r in readings})})
    numbers={q['number'] for q in questions if q['number'] is not None}
    expected=set(expected_question_numbers or [])
    for n in expected-numbers:
        events.add(('expected_question_unresolved',n,''))
    if expected_count is not None and expected_count!=len(questions):
        events.add(('expected_count_mismatch',None,''))
    if expected and (numbers!=expected or len(numbers)!=len(questions)):
        events.add(('expected_numbers_mismatch',None,''))
    if parent_confirmed_physical_page is True:
        partials = [p for p in partials if 'orphan_subquestion' not in p['missing']
                    or not _orphan_already_seen(p,questions,work_sources)]
    for part in partials:
        if 'orphan_subquestion' in part['missing']:
            events.add(('orphan_subquestion',None,part['section']))
    pending=[dict(reason=r,number=n,section=s) for r,n,s in sorted(events,key=lambda e:(e[0],e[1] or 0,e[2]))]
    for part in partials:
        measures = part.pop('_layout',None)
        if _layout_metrics is not None and measures is not None:
            _layout_metrics.append(measures)
    partials = _group_observations(partials, lambda p: (p['number'],p['section'],_key(p['observed_text']),tuple(p['missing']),p.get('layout_group_id')))
    if partials and not pending:
        pending.append(dict(reason='unresolved_fragment',number=None,section=''))
    return dict(questions=questions,partial_questions=partials,written_response_candidates=_bind_response_rows(works,questions,work_sources,parent_confirmed_physical_page),pending=pending,recognized_count=len(questions),expected_count=expected_count,
                complete=bool(questions and (expected or expected_count is not None) and not pending))


def diagnose_page_question_inventory(sources):
    """Return local counts only. No OCR strings, coordinates, identities or digests."""
    sources = list(sources)
    counts = Counter()
    for src in sources:
        if not isinstance(src, dict) or not isinstance(src.get('result'), dict):
            continue
        result = src['result']
        rows = result.get('lines') or []
        blocks = result.get('question_blocks') or []
        lookup = defaultdict(list)
        for row in rows:
            if isinstance(row, dict) and isinstance(row.get('text'), str):
                lookup[row['text'].strip()].append(row)
                counts['ocr_lines'] += 1
                counts['ocr_lines_with_geometry'] += _line_box(row) is not None
                counts['ocr_high_confidence_lines'] += _confidence(row.get('confidence'))
        counts['frames'] += 1
        for block in blocks:
            if not isinstance(block, dict) or not isinstance(block.get('text'), str):
                continue
            counts['question_blocks'] += block.get('block_kind') == 'question'
            if block.get('block_kind') != 'fragment':
                continue
            counts['fragment_blocks'] += 1
            counts['layout_warning_blocks'] += 'page_layout_unresolved' in (block.get('boundary_review_reasons') or [])
            text = block['text']
            counts['question_marks'] += len(_QEND.findall(text))
            counts['fragment_rows'] += len(text.splitlines())
            counts['rows_with_quantity_units'] += sum(bool(_VALUE.search(_key(r))) for r in text.splitlines())
            counts['rows_with_multiple_question_marks'] += sum(len(_QEND.findall(r))>1 for r in text.splitlines())
            counts['question_ends_inside_row'] += sum(bool(r[m.end():].strip())
                for r in text.splitlines() for m in _QEND.finditer(r))
            positions = _fragment_rows(text,lookup,block)
            for i,raw in enumerate(text.splitlines()):
                hits = lookup.get(raw.strip(), [])
                if len(hits) != 1:
                    counts['rows_without_unique_layout'] += 1
                    counts['repeated_text_rows' if hits else 'missing_text_rows'] += 1
                    if i<len(positions) and positions[i][2] is not None:
                        counts['ambiguous_text_rows_located_by_geometry'] += 1
                elif not _line_box(hits[0]):
                    counts['rows_without_geometry'] += 1
    inventory = inventory_page_questions(sources)
    counts['accepted_questions'] = len(inventory['questions'])
    partials = inventory.get('partial_questions', [])
    counts['readable_partial_entries'] = len(partials)
    works = inventory.get('written_response_candidates', [])
    counts['page_only_work_rows'] = sum(w['binding']=='page_only' for w in works)
    counts['question_bound_work_rows'] = sum(w['binding']=='question' for w in works)
    for p in partials:
        for reason in p['missing']:
            counts['partial_' + reason] += 1
    return dict(sorted(counts.items()))


def diagnose_page_question_layout(sources):
    """Per-span numeric spacing evidence. No text, row locations or identities leave the device."""
    measurements = []
    inventory_page_questions(sources, _layout_metrics=measurements)
    return measurements


def diagnose_printed_examples(sources):
    """Per-receipt publisher numbers and reason counts only; no recognized words leave the machine."""
    reports = []
    for i,src in enumerate(sources):
        rows = (src.get('result') or {}).get('lines') or []
        headings = sorted({match[0] for row in rows if isinstance(row,dict)
                           and (match:=printed_example_heading(row.get('text')))})
        inventory = inventory_page_questions([src])
        reports.append(dict(frame_index=i, observed_heading_numbers=headings, accepted_numbers=[
            q['number'] for q in inventory['questions'] if q['number'] is not None],
            residuals=[dict(number=p['number'], chars=len(p['observed_text']), missing=p['missing'])
                       for p in inventory['partial_questions'] if p['number'] is not None]))
    return reports


def diagnose_example_layout_rejections(source, number):
    """Read-only replay. Report zero-based original row indices, geometry and vetoes without OCR text."""
    by_key=defaultdict(list)
    for index,row in enumerate((source.get('result') or {}).get('lines') or []):
        if isinstance(row,dict) and isinstance(row.get('text'),str):
            by_key[(row['text'].strip(),_line_box(row))].append(index)
    trace=dict(number=number, indices=by_key, reasons=defaultdict(set),items=[])
    inventory_page_questions([{**source,'_example_layout_trace':trace}])
    return trace['items']
