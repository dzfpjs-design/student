"""Attach stored, source-bound regional vision readings to the parent paper receipt."""
from hashlib import sha256
import json
import math
import re
from .worksheet_photo import GATE as PHOTO_GATE, readback as photo_readback
from .worksheet_photo_consent import photo_consent_signature
from .document_vision_regions import transcription_key


def _review_figures(capture, job, receipt, revision, model):
    """Project only the reviewable fields of a source-bound worksheet photo."""
    cloud = json.loads(receipt['result_json'])
    privacy, review = cloud['privacy'], cloud['region_review']
    if (cloud['request_id'] != receipt['request_id'] or cloud['model'] != model
            or cloud['status'] != 'needs_review' or cloud['can_judge_correctness'] is not False
            or cloud['can_update_mastery'] is not False or not review.get('geometry')
            or privacy['gate_version'] != PHOTO_GATE or privacy['uploaded'] != 'worksheet_photo_regions'
            or privacy['consent_revision'] != revision or privacy['original_frame_uploaded'] is not False
            or privacy['raw_image_stored'] is not False or privacy['video_uploaded'] is not False
            or privacy['transmission_attempted'] is not True or privacy['provider_response_received'] is not True
            or not re.fullmatch('[a-f0-9]{64}', receipt['photo_material'] or '')):
        return []
    frame = capture['frame_sha256']
    if (not isinstance(frame, str) or len(frame) != 64 or review['source_frame_sha256'] != frame
            or job['image_hash'] != frame or job['monitor_generation'] != capture['monitor_generation']
            or job['artifact_id'] != capture['artifact_id']):
        return []
    # A preview signs its exact stored JSON; a published OCR signs sorted JSON.
    encoded = job['result_json']
    source = json.loads(encoded)
    if capture['artifact_id']:
        encoded = json.dumps(source, sort_keys=True)
    if (sha256(encoded.encode()).hexdigest() != review['source_ocr_sha256']
            or source['text_geometry']['frame_sha256'] != frame):
        return []
    figures = photo_readback(cloud)['region_review'].get('geometry', [])
    out = []
    for figure in figures:
        slot = figure['printed_slot']
        if type(slot) is not int or not 1 <= slot <= len(review['rows']):
            return []
        row = review['rows'][slot-1]
        index = row['line_index']
        if (row['role'] != 'printed' or type(index) is not int or not 0 <= index < len(source['lines'])
                or source['lines'][index]['text'].strip() != row['local_text']
                or row['frame_polygon'] != source['text_geometry']['lines'][index]['frame_polygon']):
            return []
        out.append({key: figure[key] for key in
                    ('figure_label', 'question_number', 'printed_conditions', 'visibility', 'status')})
        out[-1]['marks'] = [{'kind': m['kind'], 'origin': m['origin']} for m in figure['marks']]
    return out


def add_page_geometry(db, child, session, captures, items, vision):
    """Batch lookup only displayed captures; geometry remains outside grading and card creation."""
    if not vision or not captures:
        return
    revision = photo_consent_signature(db, child, vision)
    if not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{32}', revision):
        return
    # Drive lookups from the current page, using the child/request and OCR
    # request indexes. Two successful attempts for one source are ambiguous.
    roots = {}
    for capture, item in zip(captures, items):
        if (capture['phase'] == 'homework_capture' and capture['frame_sha256']
                and isinstance(capture['id'], str) and isinstance(capture['client_action_id'], str)
                and type(capture['monitor_generation']) is int):
            root = ('preview:' if capture['preview_id'] else 'artifact:') + capture['id']
            roots[root] = (capture, item) if root not in roots else None
    if not roots:
        return
    receipts = {}
    for r in db.execute("""SELECT k.value AS root, v.request_id,v.photo_material,v.result_json
            FROM json_each(?) k CROSS JOIN document_vision_request v
            WHERE v.child_id=? AND v.request_id IN (k.value,k.value||':retry1',k.value||':retry2')
            AND v.status='succeeded'""", (json.dumps(list(roots)), child)):
        receipts[r['root']] = r if r['root'] not in receipts else None
    wanted = {}
    for root, receipt in receipts.items():
        if receipt is not None and roots[root]:
            capture, item = roots[root]
            key = ('document-preview:' if capture['preview_id'] else 'pipeline:') + capture['client_action_id']
            wanted[key] = (capture, item, receipt) if key not in wanted else None
    if not wanted:
        return
    for job in db.execute("""SELECT j.request_id,j.artifact_id,j.monitor_generation,j.image_hash,j.result_json
            FROM json_each(?) k CROSS JOIN ocr_job j WHERE j.request_id=k.value
            AND j.child_id=? AND j.session_id=? AND j.status='completed'
            AND EXISTS (SELECT 1 FROM daily_session s WHERE s.session_id=j.session_id AND s.child_id=j.child_id)
            AND (j.artifact_id IS NULL OR NOT EXISTS (
                SELECT 1 FROM ocr_job rival WHERE rival.child_id=j.child_id AND rival.artifact_id=j.artifact_id
                AND rival.status='completed' AND rival.job_id<>j.job_id))""",
            (json.dumps(list(wanted)), child, session)):
        target = wanted[job['request_id']]
        if not target:
            continue
        capture, item, receipt = target
        try:
            figures = _review_figures(capture, job, receipt, revision, vision.settings.document_vision_model)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, RecursionError):
            # A corrupt optional receipt must not hide the local page history.
            continue
        if figures:
            item['geometry'] = figures


def _covers(outer, inner):
    keys = ('x', 'y', 'width', 'height')
    try:
        x, y, w, h = (outer[k] for k in keys)
        a, b, u, v = (inner[k] for k in keys)
        if not all(type(n) in (float, int) and math.isfinite(n) for n in (x, y, w, h, a, b, u, v)):
            return False
        if min(w, h, u, v) <= 0:
            return False
        overlap = max(0, min(x+w, a+u)-max(x, a)) * max(0, min(y+h, b+v)-max(y, b))
        return overlap >= .85 * u*v
    except (KeyError, TypeError):
        return False


def _line_matches(item, row, role):
    local = ''.join(row['local_text'].split())
    region, observed = item.get('region'), row.get('prepared_region')
    if not local or not region or not observed:
        return False
    if role == 'printed':
        return local in ''.join(item['observed_text'].split()) and _covers(region, observed)
    return (transcription_key(row['local_text']) == transcription_key(item['text'])
            and _covers(observed, region) and _covers(region, observed))


def _source_region(item, result):
    """Return only geometry actually saved for this source, never a nearby box."""
    if item.get('region_source_id') == result['id']:
        return item
    if result['id'] not in item.get('source_ids', []):
        return None
    regions = [r for r in item.get('additional_regions', []) if isinstance(r, dict)
               and r.get('source_id') == result['id'] and r.get('frame_sha256') == result['sha']]
    if len(regions) != 1 or not regions[0].get('region'):
        return None
    region = regions[0]
    return {**item, 'region': region['region'], 'source_line_region': region.get('source_line_region'),
            'source_line_readings': region.get('source_line_readings', [])}


def _mixed_source_matches(item, row):
    kind = item.get('region_scope')
    if kind not in ('entire_ocr_line', 'equation_crop') or type(row.get('line_index')) is not int:
        return False
    source = item.get('source_line_region') if kind == 'equation_crop' else item.get('region')
    observed = row.get('prepared_region')
    return (_covers(source,observed) and _covers(observed,source) and _covers(source,item['region'])
            and any(w.get('line_index')==row['line_index'] and transcription_key(w['text'])==transcription_key(row['local_text'])
                    for w in item.get('source_line_readings',[])))


def _confirmed_prefix(item, row):
    # Match both sides of the boundary to prevent a second, similar exercise
    # in the same row from being mistaken for the precisely located prefix.
    if (item.get('region_scope') != 'equation_crop' or item.get('binding_basis') != 'same_frame_reread_segment'
            or row['status'] not in ('agrees','conflicts') or not row['reading']):
        return None
    source, segment = item['source_line_region'], item['region']
    if (abs(segment['x']-source['x']) > 5 or not .15*source['width'] <= segment['width'] <= .92*source['width']
            or segment['height'] < .45*source['height']):
        return None
    from .local_ocr.arithmetic_region import _UNIT_DELIMITED, _form
    local,cloud = (_UNIT_DELIMITED.match(t) for t in (row['local_text'],row['reading']))
    if not local or not cloud or _form(local[0]) != _form(item['text']) or _form(cloud[0]) != _form(local[0]):
        return None
    tail = _form(row['local_text'][local.end():])
    if (not tail or tail != _form(row['reading'][cloud.end():]) or _form(local[0]) in tail):
        return None
    return {'status':'agrees','reading':cloud[0].strip()}


def _append_once(item, field, value):
    if value not in item.setdefault(field, []):
        item[field].append(value)


def _photo_dimensions(db, child, session, result, review):
    """Require the same stored OCR that authorized these otherwise unanchored marks."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='ocr_job'").fetchone():
        return None
    if result['request'].startswith('preview:'):
        from .document_vision import _preview_job
        job = _preview_job(db, child, result['id'])
        if not job or job['session_id'] != session or job['frame_sha256'] != result['sha']:
            return None
        encoded = job['result_json']
        if sha256(encoded.encode()).hexdigest() != review.get('source_ocr_sha256'):
            return None
        try:
            source = json.loads(encoded)
        except (TypeError, ValueError):
            return None
    else:
        jobs = db.execute("""SELECT result_json FROM ocr_job WHERE child_id=? AND session_id=?
            AND artifact_id=? AND image_hash=? AND status='completed' AND json_valid(result_json) LIMIT 2""",
            (child, session, result['id'], result['sha'])).fetchall()
        if len(jobs) != 1:
            return None
        source = json.loads(jobs[0][0])
        if sha256(json.dumps(source,sort_keys=True).encode()).hexdigest() != review.get('source_ocr_sha256'):
            return None
    geometry = source.get('text_geometry') if isinstance(source,dict) else None
    if not isinstance(geometry,dict) or geometry.get('frame_sha256') != result['sha']:
        return None
    size, degrees = geometry.get('prepared_size'), geometry.get('orientation_degrees')
    if (not isinstance(size,list) or len(size)!=2 or not all(type(n) is int and 0<n<=32768 for n in size)
            or degrees not in (0,90,180,270)):
        return None
    return size[::-1] if degrees in (90,270) else size


def add_paper_vision_readings(db, child, session, selected, artifact_id, readings):
    """Never promote a readback into the child's answer, a grade, or a question assignment."""
    if not selected and not artifact_id:
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_vision_request'").fetchone():
        return
    results = db.execute("""WITH sources AS (
        SELECT preview_id id, 'preview:' || preview_id request, frame_sha256 sha FROM document_ocr_preview
        WHERE child_id=? AND session_id=? AND preview_id IN (SELECT value FROM json_each(?))
        UNION ALL SELECT artifact_id, 'artifact:' || artifact_id, json_extract(details_json,'$.local_pipeline.image_sha256')
        FROM capture_artifact WHERE child_id=? AND session_id=? AND artifact_id=? AND status='completed'
          AND artifact_type='document_ocr')
        SELECT s.id,s.sha,s.request,v.result_json FROM sources s JOIN document_vision_request v ON v.request_id IN (s.request, s.request||':retry1', s.request||':retry2')
        WHERE v.child_id=? AND v.status='succeeded' AND length(s.sha)=64 AND json_valid(v.result_json)""",
        (child, session, json.dumps(selected), child, session, artifact_id, child))
    disputed = {}
    for result in results:
        payload = json.loads(result['result_json'] or '{}')
        review = payload.get('region_review') if isinstance(payload, dict) else None
        if not isinstance(review, dict) or not isinstance(review.get('rows'), list) or review.get('source_frame_sha256') != result['sha']:
            continue
        privacy = payload.get('privacy') or {}
        dims = None
        if (isinstance(privacy,dict) and privacy.get('gate_version') == PHOTO_GATE
                and privacy.get('uploaded') == 'worksheet_photo_regions'
                and any(isinstance(r,dict) and r.get('role')=='unread' for r in review['rows'])):
            dims = _photo_dimensions(db, child, session, result, review)
        unmatched_work = 0
        for row in review['rows']:
            if not isinstance(row, dict):
                continue
            role, status = row.get('role'), row.get('status')
            if role == 'unread':
                region = row.get('prepared_region')
                if (not dims or status not in ('cloud_only', 'unreadable') or row.get('local_text') != ''
                        or not isinstance(region, dict)):
                    continue
                coords = [region.get(k) for k in ('x','y','width','height')]
                if not all(type(v) in (int,float) and math.isfinite(v) for v in coords):
                    continue
                x,y,w,h = coords
                if min(x,y)<0 or min(w,h)<=0 or x+w>dims[0] or y+h>dims[1]:
                    continue
                evidence = dict(source_id=result['id'], prepared_region=dict(x=x,y=y,width=w,height=h))
                text = row.get('reading')
                if (status == 'cloud_only' and row.get('reading_basis') == 'isolated_photo_and_local_ink'
                        and isinstance(text,str) and 0 < len(text.strip()) <= 240 and not any(ord(c)<32 for c in text)):
                    _append_once(readings,'cloud_only_candidates',dict(**evidence,reading=text.strip()))
                else:
                    zone = min(2, int(3 * (y + h/2) / dims[1]))
                    _append_once(readings,'unread_ink_regions',dict(**evidence,zone=['上部','中部','下部'][zone]))
                continue
            if (role not in ('work','printed') or status not in ('agrees','conflicts','partial','unreadable')
                    or not isinstance(row.get('local_text'), str) or not isinstance(row.get('reading'), (str, type(None)))):
                continue
            key = 'written_response_candidates' if role == 'work' else 'partial_questions'
            candidates = [(item, region) for item in readings.get(key, [])
                          if (region := _source_region(item, result)) is not None]
            matches = [item for item, region in candidates if _line_matches(region, row, role)]
            entry = {'status': status, 'reading': (row.get('reading') or '')[:500]}
            mixed = [(item, region) for item, region in candidates if role=='work' and _mixed_source_matches(region,row)]
            if len(matches)==1 and not mixed:
                _append_once(matches[0], 'cloud_readings', entry)
                if role == 'work' and status == 'conflicts':
                    disputed[id(matches[0])] = matches[0]
            elif not matches and len(mixed)==1:
                item, region = mixed[0]
                _append_once(item, 'source_line_cloud_readings', entry)
                prefix = _confirmed_prefix(region, row)
                if prefix:
                    _append_once(item, 'cloud_readings', prefix)
                elif status == 'conflicts':
                    disputed[id(item)] = item
            elif role == 'work':
                unmatched_work += 1
        if unmatched_work:
            readings.setdefault('unmatched_cloud_work', []).append({'source_id': result['id'], 'count': unmatched_work})
    # A later agreement or retry is not independent evidence that can resolve
    # a competing transcription. Leave the parent a durable correction path.
    if disputed:
        from .document_answer_regions import hold_answer_reading
        for item in disputed.values():
            hold_answer_reading(item, 'cloud_disagreement')
