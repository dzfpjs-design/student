"""Locate untranscribed ink between two verified printed lines of the same column."""
from math import ceil, floor

import cv2
import numpy as np

from .local_ocr.text_geometry import polygon

MAX_NEW_ROWS = 2
# Work at one font scale so the component and baseline tolerances do not depend
# on the resolution of the camera or the size of the child's handwriting.
FONT = 28


def _bounds(points):
    xy = np.asarray(points)
    return (*xy.min(axis=0), *xy.max(axis=0))


def _anchors(geo, lines, current_rows, private):
    anchors = []
    for row in current_rows:
        index = row['line_index']
        if row['role'] != 'printed' or index in private or lines[index].get('confidence', 0) < .90:
            continue
        points = np.asarray(geo['lines'][index]['ocr_polygon'])
        left, top, right, bottom = _bounds(points)
        height = (np.linalg.norm(points[3]-points[0]) + np.linalg.norm(points[2]-points[1])) / 2
        if (height >= 8 and right-left >= 6*height and bottom-top <= 1.8*height
                and sum(c.isalnum() for c in lines[index]['text']) >= 5):
            anchors.append((left, top, right, bottom, height))
    combined = []
    for a in sorted(anchors, key=lambda v: (v[1]+v[3], v[0])):
        if combined:
            b = combined[-1]
            # OCR sometimes splits a printed line into two contiguous groups.
            # Keep separate columns separated by a gutter.
            height = min(a[4], b[4])
            gap = max(a[0],b[0])-min(a[2],b[2])
            if -height*.1 <= gap < height*.55 and abs((a[1]+a[3])-(b[1]+b[3])) < height*.65:
                combined[-1] = (min(a[0],b[0]),min(a[1],b[1]),max(a[2],b[2]),max(a[3],b[3]),height)
                continue
        combined.append(a)
    return combined


def _text_runs(glyphs, short_strokes, height):
    # Separate baselines before examining x positions. A lone dark spot
    # between two rows must not merge their vertical projections.
    votes = np.zeros(height, np.float32)
    for _, y, w, h, _ in glyphs:
        votes[int(y+h*.5)] += min(w,FONT)/FONT
    scores = np.convolve(votes, np.exp(-.5*(np.arange(-9,10)/4.5)**2), mode='same')
    peaks = []
    for center in np.argsort(-scores):
        if scores[center] < 1.25 or len(peaks) >= 20:
            break
        if all(abs(center-p) > .52*FONT for p in peaks):
            peaks.append(int(center))
    for center in sorted(peaks):
        glyph_line = [g for g in glyphs if abs(g[1]+g[3]/2-center) <= .34*FONT]
        strokes = [g for g in short_strokes if abs(g[1]+g[3]/2-center) <= .35*FONT]
        group, end = [], 0
        for g in sorted(glyph_line+strokes):
            if group and g[0]-end > 1.25*FONT:
                yield group
                group = []
            group.append(g)
            end = max(end,g[0]+g[2])
        if group:
            yield group


def _ink_bands(tile):
    # Subtract local paper colour. A smooth illumination gradient will vanish;
    # dark, wide objects such as a finger are rejected separately below.
    background = cv2.morphologyEx(tile, cv2.MORPH_CLOSE,
                                  cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15)))
    residual = background.astype(np.float32)-tile
    mask = np.uint8(residual >= np.maximum(17, background.astype(np.float32)*.14))
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
    if count > 1400:
        return
    glyphs = []
    short_strokes = []
    obstacles = []
    for index, (x, y, w, h, area) in enumerate(stats[1:], 1):
        if h >= .24*FONT and h <= 1.25*FONT and 2 <= w <= 1.5*FONT and area >= 7:
            glyphs.append((int(x), int(y), int(w), int(h), index))
        elif 2 <= h < .24*FONT and .16*FONT <= w <= FONT and area >= 7:
            short_strokes.append((int(x), int(y), int(w), int(h), index))
        elif (.4*FONT <= h <= 1.2*FONT and 1.5*FONT < w < 4.5*FONT
              and .1 <= area/(w*h) <= .72):
            # Blurred neighbouring characters can join. A sequence of ink
            # columns with multiple valleys separates them from a solid bar.
            projection = mask[y:y+h,x:x+w].sum(axis=0)
            valleys = projection <= np.quantile(projection,.65)*.53
            if np.count_nonzero(np.diff(np.r_[False,valleys,False])) >= 6:
                glyphs.append((int(x),int(y),int(w),int(h),index))
            else:
                obstacles.append((x,y,x+w,y+h))
        elif h > 1.4*FONT or w > 1.8*FONT:
            obstacles.append((x, y, x+w, y+h))
    # A shaded palm or photograph can contain fine incidental edges. Treat
    # any adjacent thick dark mass as a barrier even when the outline itself
    # vanished during local background subtraction.
    dark = np.uint8(tile < max(38, np.quantile(tile,.8)*.55))
    dense = cv2.morphologyEx(dark,cv2.MORPH_OPEN,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(11,11)))
    for x,y,w,h,area in cv2.connectedComponentsWithStats(dense)[2][1:]:
        if min(w,h) > .52*FONT and area > .5*FONT*FONT:
            obstacles.append((x,y,x+w,y+h))
    for group in _text_runs(glyphs,short_strokes,len(tile)):
        if sum(g[3] >= .24*FONT for g in group) < 4:
            continue
        top, bottom = min(g[1] for g in group), max(g[1]+g[3] for g in group)
        if not .35*FONT <= bottom-top <= 1.42*FONT:
            continue
        left = group[0][0]
        right = max(x+w for x,_,w,_,_ in group)
        if (right-left < 2.2*FONT or left <= 1 or right >= tile.shape[1]-1
                or top <= 1 or bottom >= len(tile)-1):
            continue
        if any(l < right+7 and r > left-7 and t < bottom+5 and b > top-5 for l,t,r,b in obstacles):
            continue
        src = tile[top:bottom, left:right]
        # Pictorial textures, baseline-incoherent shapes, and large dark fills
        # are poor candidates for a single line of writing.
        height = bottom-top
        cores = [g for g in group if g[3] >= height*.47]
        if len(cores) < 3 or np.std([y+h*.55 for _,y,_,h,_ in cores]) > .21*FONT:
            continue
        ink = mask[top:bottom, left:right]
        if (not .035 <= ink.mean() <= .47 or np.quantile(src, .85) < 64
                or (src < max(38, np.quantile(background, .75)*.57)).mean() > .49):
            continue
        strong = residual[top:bottom, left:right] > np.maximum(23, background[top:bottom,left:right]*.19)
        if strong.sum() < .22*ink.sum():
            continue
        # Include nearby small accents, punctuation and decimal points. Do not
        # split a longer line at the edge of the photographed evidence.
        y0, y1 = max(0,top-4), min(len(tile),bottom+4)
        x0, x1 = max(0,left-10), min(tile.shape[1],right+10)
        ys,xs = np.nonzero(mask[y0:y1, x0:x1])
        left, right = int(xs.min()+x0), int(xs.max()+x0+1)
        top, bottom = int(ys.min()+y0), int(ys.max()+y0+1)
        if left < 2 or top < 2 or right+2 > tile.shape[1] or bottom+2 > len(tile):
            continue
        # A range, not a glyph count: disconnected radicals and connected
        # cursive make an exact character count unjustified.
        yield (left-2, top-2, right+2, bottom+2,
               max(1, floor((right-left)/(2.3*FONT))), min(120, ceil((right-left)/(.19*FONT))))


def find_missing_rows(frame, geo, lines, current_rows, private, detect=None):
    """Return unassigned photo slots; exclusively inspect the interior of the known paper lane."""
    anchors = _anchors(geo, lines, current_rows, private)
    if len(anchors) < 2:
        return []
    matrix = np.asarray(geo['frame_to_ocr'], dtype=float)
    inverse = np.linalg.inv(matrix)
    known = [(_bounds(line['ocr_polygon']), i in private) for i,line in enumerate(geo['lines'])]
    found = []
    seen_bounds = []
    if detect is not None:
        for row in _detected_gaps(frame,geo,lines,current_rows,private,detect):
            region=row['prepared_region']
            l,t,w,h=(region[k] for k in ('x','y','width','height'))
            if any(min(l+w,r)>max(l,x) and min(t+h,b)-max(t,y)>.3*min(h,b-y)
                   for x,y,r,b in seen_bounds):
                continue
            row['line_index']=len(lines)+len(found)
            found.append(row)
            seen_bounds.append((l,t,l+w,t+h))
            if len(found)==MAX_NEW_ROWS:
                return found
    probes = 0
    for upper, lower in zip(anchors, anchors[1:]):
        a,_,b,y0,h0 = upper
        c,y1,d,_,h1 = lower
        height = (h0+h1)/2
        x0, x1 = max(a,c), min(b,d)
        if (min(h0,h1)/max(h0,h1) < .67 or (abs(a-c) > 2.4*height and abs(b-d) > 1.2*height)
                or x1-x0 < max(6*height, .68*min(b-a,d-c))
                or not .82*height < y1-y0 <= 15*height):
            continue
        # Printed lines end at different words. A small extension is justified
        # only where a third main-column anchor also covers the extension.
        nearby = [row for row in anchors if row not in (upper,lower)
                  and row[1] <= y1+4*height and row[3] >= y0-4*height
                  and min(x1,row[2])-max(x0,row[0]) >= .60*min(x1-x0,row[2]-row[0])]
        if nearby:
            x0 = min(x0, max(min(a,c), x0-.8*height, min(row[0] for row in nearby)-.25*height))
            x1 = max(x1, min(max(b,d), x1+.8*height, max(row[2] for row in nearby)+.25*height))
        # A private line can extend further than its recognised text polygon.
        # Exclude this whole gap if its neighbourhood touches an identity line.
        if any(deny and x0 < r+2*height and x1 > l-2*height
               and y0 < bot+1.75*height and y1 > t-1.75*height
               for (l,t,r,bot),deny in known):
            continue
        scale = FONT/height
        # Inspect a narrow margin outside the lane locally. A row arriving
        # from an adjacent sheet can cross the lane edge in inter-word space.
        # Only marks completely inside the lane may become an output slot.
        probe_left = x0-1.75*height
        width, tile_height = round((x1+1.75*height-probe_left)*scale), round((y1-y0)*scale)
        if width > 2100 or probes >= 36:
            continue
        probes += 1
        # Transform only the bounded gap; avoid allocating a second copy of a
        # multi-megapixel camera frame at OCR resolution.
        to_tile = np.asarray([[scale,0,-probe_left*scale],[0,scale,-y0*scale],[0,0,1]]) @ matrix
        tile = cv2.warpPerspective(frame,to_tile,(width,tile_height),
                                   borderMode=cv2.BORDER_CONSTANT,borderValue=255)
        for l,t,r,b,low,high in _ink_bands(tile):
            left,top,right,bottom = probe_left+l/scale,y0+t/scale,probe_left+r/scale,y0+b/scale
            # Strip padding and a slanted final stroke may project just past
            # a verified margin. The crop itself stays strictly within it.
            if left < x0-.18*height or right > x1+.18*height:
                continue
            left, right = max(x0,left), min(x1,right)
            if any(left < kr+.4*height and right > kl-.4*height
                   and top < kb+.15*height and bottom > kt-.15*height
                   for (kl,kt,kr,kb),_ in known):
                continue
            if any(min(right,r) > max(left,l) and min(bottom,b)-max(top,t) > .3*min(b-t,bottom-top)
                   for l,t,r,b in seen_bounds):
                continue
            points = [[left,top],[right,top],[right,bottom],[left,bottom]]
            try:
                frame_points = polygon(points,inverse,geo['frame_size'])
            except ValueError:
                continue
            found.append(dict(line_index=len(lines)+len(found), role='unread', local_text='',
                              local_disputed=True, partial=True, question_number=None,
                              prepared_region=dict(x=left,y=top,width=right-left,height=bottom-top),
                              frame_polygon=frame_points, glyph_count_min=low, glyph_count_max=high))
            seen_bounds.append((left,top,right,bottom))
            if len(found) == MAX_NEW_ROWS:
                return found
    return found


def _writing_visible(strip):
    """A detector proposal still needs recognisable fine marks on actual paper."""
    h,w=strip.shape
    if min(w,h)<7 or w/h<2.05:
        return False
    ink_image=cv2.resize(strip,(min(1450,round(w*30/h)),30),interpolation=cv2.INTER_AREA)
    paper=np.quantile(ink_image,.82)
    if paper<66:
        return False
    background=cv2.morphologyEx(ink_image,cv2.MORPH_CLOSE,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(13,11)))
    ink=np.uint8(background.astype(float)-ink_image > np.maximum(16,background*.13))
    if not .045<=ink.mean()<=.51:
        return False
    interior=float(ink[8:-8].mean())
    if min(ink[:4].mean(),ink[-4:].mean()) > max(.13,.70*interior):
        return False
    thick=cv2.morphologyEx(np.uint8(ink_image<.57*paper),cv2.MORPH_OPEN,np.ones((8,8),np.uint8))
    if thick.mean()>.085:
        return False
    projection=ink.sum(axis=0)
    # A ruler or rectangle has a nearly constant column projection. Printed
    # and handwritten strokes have repeated narrow gaps within/between glyphs.
    valleys=projection < max(2.0,np.quantile(projection,.7)*.5)
    if np.count_nonzero(np.diff(np.r_[False,valleys,False])) < 6:
        return False
    vertical=ink.sum(axis=1)
    if np.count_nonzero(vertical>ink.shape[1]*.035)<9:
        return False
    # Random photographic texture/runaway binarisation typically fills the
    # entire crop with unstructured isolated pixels rather than connected ink.
    stats=cv2.connectedComponentsWithStats(ink)[2][1:]
    substantial=[s for s in stats if s[3]>=7 and s[2]>=2 and s[4]>=10]
    return bool(len(substantial)>=2 and sum(s[4] for s in substantial)>=.48*ink.sum())


def _uncovered(proposals, scale, left, top, geo, private, font):
    """Separate a detected baseline's unseen span from already transcribed spans."""
    known=[np.asarray(item['ocr_polygon'],np.float32) for item in geo['lines']]
    origin=np.float32([left,top])
    unit=np.float32([[0,0],[1,0],[1,1],[0,1]])
    for points in proposals:
        q=np.asarray(points,np.float32)
        if q.shape!=(4,2) or not np.isfinite(q).all() or not cv2.isContourConvex(q):
            continue
        upright=np.float32(q/scale+origin)
        a,b,c,d=_bounds(upright)
        height=d-b
        if not .38*font<height<2.8*font or not 2.05<(c-a)/height<56:
            continue
        to_unit=cv2.getPerspectiveTransform(upright,unit)
        spans=[(0.,1.)]
        for index,other in enumerate(known):
            x,y,r,s=_bounds(other)
            if index in private:
                if a<r+1.3*font and c>x-1.3*font and b<s+1.45*font and d>y-1.45*font:
                    spans=[]
                    break
            if min(c,r)<=max(a,x) or min(d,s)<=max(b,y):
                continue
            rel=cv2.perspectiveTransform(other[None],to_unit)[0]
            x0,y0,x1,y1=_bounds(rel)
            if min(1.,y1)-max(0.,y0)<.28*min(1.,y1-y0) or abs((y0+y1)/2-.5)>.48*max(1.,y1-y0):
                # The separate baseline can overlap the top/bottom of the
                # proposal slightly. Also remove those exact pixels in render.
                continue
            margin=.08*height/(c-a)
            spans=[piece for l,r in spans for piece in ((l,min(r,x0-margin)),(max(l,x1+margin),r))
                   if piece[1]-piece[0]>.01]
            if not spans:
                break
        back=cv2.getPerspectiveTransform(unit,q)
        for l,r in spans:
            if (r-l)*(c-a)/height>2.05:
                sub=np.float32([[l,0],[r,0],[r,1],[l,1]])
                yield cv2.perspectiveTransform(sub[None],back)[0]


def mask_known_ink(strip, transform, polygons, *, fill=255):
    for polygon_points in polygons:
        p=cv2.perspectiveTransform(np.asarray(polygon_points,np.float32)[None],transform)[0]
        x,y,r,b=_bounds(p)
        if x<strip.shape[1] and y<strip.shape[0] and r>0 and b>0:
            cv2.fillConvexPoly(strip,np.rint(p).astype(np.int32),fill)


def _detected_gaps(frame, geo, lines, current_rows, private, detect):
    printed=_anchors(geo,lines,current_rows,private)
    if len(printed)<2:
        return []
    positioned=[]
    for row in current_rows:
        i=row['line_index']
        if i not in private:
            positioned.append(_bounds(geo['lines'][i]['ocr_polygon']))
    font=float(np.median([a[4] for a in printed]))
    left=min(a[0] for a in positioned)-1.7*font
    top=min(a[1] for a in positioned)-.7*font
    right=max(a[2] for a in positioned)+1.7*font
    bottom=max(a[3] for a in positioned)+.7*font
    # One bounded secondary detection pass on a rectified, locally lit column.
    # Neighbouring pages never establish this area's geometry.
    scale=min(1.,1050/(right-left),1550/(bottom-top),38/font)
    matrix=np.array([[scale,0,-left*scale],[0,scale,-top*scale],[0,0,1.]]) @ geo['frame_to_ocr']
    tile=cv2.warpPerspective(frame,matrix,(round((right-left)*scale),round((bottom-top)*scale)),
                             borderMode=cv2.BORDER_CONSTANT,borderValue=255)
    if min(tile.shape)<80:
        return []
    bg=cv2.morphologyEx(tile,cv2.MORPH_CLOSE,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(25,17)))
    lit=np.clip(tile.astype(np.float32)*230/np.maximum(48,cv2.GaussianBlur(bg,(0,0),4)),0,255).astype(np.uint8)
    try:
        proposals=detect(cv2.cvtColor(lit,cv2.COLOR_GRAY2BGR))
    except Exception:
        # The ink-band detector remains available if the optional packaged
        # model is unavailable. This code never downloads model assets.
        return []
    if proposals is None or len(proposals)>200:
        return []
    projected=[(np.float32(item['ocr_polygon'])-[left,top])*scale for item in geo['lines']]
    inverse=np.linalg.inv(np.asarray(geo['frame_to_ocr']))
    matches=[]
    for q in _uncovered(proposals,scale,left,top,geo,private,font):
        a,b,c,d=_bounds(q/scale+np.array([left,top]))
        width,height=c-a,d-b
        if not .38*font<height<2.8*font or not 2.05<width/height<56:
            continue
        center=(b+d)/2
        neighbours=[box for box in positioned if min(c,box[2])-max(a,box[0]) >= .58*min(width,box[2]-box[0])
                    and max(a-box[2],box[0]-c) <= 0]
        above=[box for box in neighbours if .50*height<center-(box[1]+box[3])/2<=10*font]
        below=[box for box in neighbours if .50*height<(box[1]+box[3])/2-center<=10*font]
        if not above or not below:
            continue
        upper=max(above,key=lambda v:v[1]+v[3])
        lower=min(below,key=lambda v:v[1]+v[3])
        # No extending past the text envelope. Slight variation in indentation
        # is supported by a separate printed row intersecting the same area.
        support=[pa for pa in printed if pa[1]<d+7*font and pa[3]>b-7*font
                 and min(c,pa[2])-max(a,pa[0])>.50*min(width,pa[2]-pa[0])]
        if not support:
            continue
        lane_left=max(min(upper[0],lower[0]),min(pa[0] for pa in support))
        lane_right=min(max(upper[2],lower[2]),max(pa[2] for pa in support))
        if a<lane_left-.5*font or c>lane_right+.5*font:
            continue
        crop_w=round(np.linalg.norm(q[1]-q[0]));crop_h=round(np.linalg.norm(q[3]-q[0]))
        if min(crop_w,crop_h)<7:
            continue
        rect=np.float32([[0,0],[crop_w-1,0],[crop_w-1,crop_h-1],[0,crop_h-1]])
        to_strip=cv2.getPerspectiveTransform(q,rect)
        strip=cv2.warpPerspective(tile,to_strip,(crop_w,crop_h))
        # Excluded neighbours need to blend with the actual paper while
        # measuring pencil contrast. Artificial bright white would label a
        # large fraction of a naturally dim sheet as a dark object.
        mask_known_ink(strip,to_strip,projected,fill=int(np.quantile(strip,.82)))
        if not _writing_visible(strip):
            continue
        upright=q/scale+np.array([left,top])
        try:
            frame_points=polygon(upright,inverse,geo['frame_size'])
        except ValueError:
            continue
        matches.append(dict(role='unread',local_text='',local_disputed=True,partial=True,question_number=None,
                            prepared_region=dict(x=a,y=b,width=width,height=height),frame_polygon=frame_points,
                            glyph_count_min=max(1,floor(crop_w/(2.4*crop_h))),
                            glyph_count_max=min(120,ceil(crop_w/(.16*crop_h)))))
    return sorted(matches,key=lambda row:(row['prepared_region']['y'],row['prepared_region']['x']))
