"""Same-frame evidence for observed, ungraded questions in stable document revisions."""
import json
import re
from hashlib import sha256

from .document_page_question_inventory import inventory_page_questions
from .local_ocr.text_geometry import validate


def locally_restricted(details):
    """A tilted page is readable locally but cannot establish row ownership."""
    from .document_vision import _local_review_only
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except ValueError:
            return False
    return isinstance(details, dict) and _local_review_only(details.get('local_pipeline'))


def ensure_schema(c):
    c.executescript('''
        CREATE TABLE IF NOT EXISTS observed_question_source_region(
            occurrence_id TEXT PRIMARY KEY REFERENCES observed_question_occurrence(occurrence_id) ON DELETE CASCADE,
            receipt_json TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS observed_page_inventory_revision(
            revision_id TEXT PRIMARY KEY REFERENCES document_page_revision(revision_id) ON DELETE CASCADE);
    ''')


def _local_source(c, revision_id, artifact_id, child_id):
    row=c.execute('''SELECT r.content_sha256,a.session_id,a.client_action_id,a.extracted_text,a.details_json
        FROM document_page_revision r JOIN capture_artifact a ON a.artifact_id=r.artifact_id
          AND a.child_id=r.child_id AND a.session_id=r.session_id
        JOIN document_monitor_session m ON m.monitor_id=r.monitor_id AND m.child_id=r.child_id AND m.session_id=r.session_id
        WHERE r.revision_id=? AND r.child_id=? AND a.artifact_id=? AND a.artifact_type='document_ocr'
          AND a.status IN ('completed','quality_warning')''',(revision_id,child_id,artifact_id)).fetchone()
    if not row:
        return None
    details=json.loads(row['details_json'] or '{}')
    if (not isinstance(details,dict) or details.get('monitor_capture_kind','single_frame')!='single_frame'
            or locally_restricted(details)):
        return None
    pipeline=details.get('local_pipeline') or {}
    frame=details.get('monitor_frame_sha256')
    if not isinstance(pipeline,dict) or not isinstance(frame,str) or not re.fullmatch('[0-9a-f]{64}',frame) or pipeline.get('image_sha256')!=frame:
        return None
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ocr_job'").fetchone():
        return None
    required={'request_id','artifact_id','child_id','session_id','status','owner_key','parent_artifact_id',
              'publication_started','monitor_generation','image_hash','result_json'}
    if not required<={r[1] for r in c.execute('PRAGMA table_info(ocr_job)')}:
        return None
    jobs=c.execute('''SELECT result_json FROM ocr_job WHERE request_id=? AND artifact_id=? AND child_id=?
        AND session_id=? AND status='completed' AND owner_key!='isolated' AND parent_artifact_id IS NULL
        AND publication_started=1 AND monitor_generation=? AND image_hash=?''',
        ('pipeline:'+row['client_action_id'],artifact_id,child_id,row['session_id'],details.get('monitor_generation'),frame)).fetchall()
    if len(jobs)!=1:
        return None
    result=json.loads(jobs[0]['result_json'] or '{}')
    from .document_vision import _local_review_only
    if not isinstance(result,dict) or _local_review_only(result) or result.get('question_blocks')!=pipeline.get('question_blocks'):
        return None
    lines=result.get('lines')
    geometry=result.get('text_geometry')
    if not isinstance(lines,list) or not lines or lines!=details.get('lines') or geometry!=pipeline.get('text_geometry'):
        return None
    text=row['extracted_text']
    if not isinstance(text,str) or text!='\n'.join(x['text'] for x in lines):
        return None
    normalized='\n'.join(line.strip() for line in text.splitlines() if line.strip())[:12000]
    if sha256(normalized.encode()).hexdigest()!=row['content_sha256']:
        return None
    validate(geometry,lines,frame_sha256=frame,text=text)
    return dict(result=result,source_id=artifact_id,frame_sha256=frame)


def _question_receipts(source, inventory=None):
    if inventory is None:
        inventory=inventory_page_questions([source])
    result=source['result']
    lines=result['lines']
    geometry=result['text_geometry']
    found={}
    for question in inventory['questions']:
        region=question.get('region')
        if not region:
            continue
        left,top,width,height=(region[k] for k in ('x','y','width','height'))
        indices=[]
        for original in question['question_text'].splitlines():
            hits=[i for i,line in enumerate(lines) if line['text'].strip()==original.strip()
                  and all(left<=x<=left+width and top<=y<=top+height for x,y in line['box'])]
            if len(hits)!=1 or hits[0] in indices:
                break
            indices.append(hits[0])
        else:
            polygons=[geometry['lines'][i]['frame_polygon'] for i in indices]
            if not polygons:
                continue
            xs,ys=zip(*(p for polygon in polygons for p in polygon))
            text='\n'.join(lines[i]['text'].strip() for i in indices)
            found[text]=dict(number=question['number'],section=question['section'],
                line_indices=indices,confidence=min(float(lines[i]['confidence']) for i in indices),
                region=dict(coordinate_space='original_frame_pixels',frame_size=geometry['frame_size'],
                            frame_sha256=source['frame_sha256'],geometry_sha256=geometry['geometry_sha256'],
                            xyxy=[min(xs),min(ys),max(xs),max(ys)],line_polygons=polygons))
    return found


def _project(c, revision_id, artifact_id, child_id):
    try:
        source=_local_source(c,revision_id,artifact_id,child_id)
        if not source:
            return {}, [], None
        inventory = inventory_page_questions([source])
        return (_question_receipts(source, inventory), inventory['written_response_candidates'],
                len(inventory['partial_questions']))
    except (TypeError,ValueError,KeyError,IndexError,OverflowError):
        # Malformed/legacy receipts cannot grant a new projection. Existing
        # independently observed blocks retain their original read rules.
        return {}, [], None


def projected_questions(c, revision_id, artifact_id, child_id):
    return _project(c, revision_id, artifact_id, child_id)[0]


def printed_word_key(text):
    # Chinese headings may have a layout space (例 2), and line endings
    # change between photographs. Retain case and spaces inside Latin
    # identifiers/numbers, e.g. '1 2' cannot turn into '12'.
    return re.sub(r'(?<![A-Za-z0-9])[ \t]+|[ \t]+(?![A-Za-z0-9])','',text.replace('\n',''))


def verified_occurrences(c, revision_id, artifact_id, child_id):
    """Return bound IDs and independently valid same-revision observations."""
    return verified_sheet(c, revision_id, artifact_id, child_id, include_pending=False)[:2]


def verified_sheet(c, revision_id, artifact_id, child_id, *, include_pending=True):
    """Keep inconclusive work visible only as counts, never as an answer attempt."""
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observed_question_source_region'").fetchone():
        return set(),{},[],None
    rows=c.execute('''SELECT o.occurrence_id,q.canonical_text,q.question_fingerprint,s.receipt_json
        FROM observed_question_occurrence o JOIN observed_question q ON q.question_id=o.question_id AND q.child_id=o.child_id
        JOIN observed_question_source_region s ON s.occurrence_id=o.occurrence_id
        WHERE o.revision_id=? AND o.artifact_id=? AND o.child_id=?''',(revision_id,artifact_id,child_id)).fetchall()
    # An obscured heading can leave no occurrence rows at all. A completed
    # same-frame OCR job still has useful, recoverable review candidates.
    expected,work,fragments=(_project(c,revision_id,artifact_id,child_id)
                             if rows or include_pending else ({},[],None))
    valid={}
    verified_keys=set()
    for row in rows:
        text=row['canonical_text']
        # Different observations of the same wording can wrap the printed
        # lines differently. Match only soft line breaks; number, units,
        # negations, case and punctuation remain significant.
        candidates=[(raw,proof) for raw,proof in expected.items()
                    if printed_word_key(raw)==printed_word_key(text)]
        if len(candidates)!=1:
            continue
        raw,proof=candidates[0]
        try:
            recorded=json.loads(row['receipt_json'])
        except (TypeError,ValueError):
            continue
        if (proof and proof==recorded and sha256(re.sub(r'\s+','',text).casefold().encode()).hexdigest()==row['question_fingerprint']):
            verified_keys.add((proof['section'],proof['number']))
            valid[row['occurrence_id']]=dict(number=proof['number'],question_text=raw,
                occurrence_id=row['occurrence_id'],region=proof['region'])
    # Never join by position alone. A duplicated number (including another
    # section) or an unverified source cannot identify a unique printed stem.
    from collections import Counter
    counts = Counter(p['number'] for p in expected.values())
    readings=[]
    pending = 0
    for item in work:
        if (item.get('review_required') is not True or item.get('region_source_id') != artifact_id
                or item.get('source_ids') != [artifact_id] or not item.get('region')):
            continue
        number=item.get('number')
        if (type(number) is not int or counts[number] != 1
                or (item.get('section'),number) not in verified_keys
                or item.get('binding')!='question'
                or item.get('reading_conflict') or item.get('notation_uncertain')
                or item.get('basis')!='separate_ink' or item.get('region_scope')!='ocr_line'
                or not isinstance(item.get('text'),str) or not 0<len(item['text'])<=160):
            pending += 1
            continue
        reading=dict(number=number,text=item['text'],review_required=True)
        extra=item.get('same_frame_reread')
        if extra and extra.get('basis')=='operator_ink':
            reading['ink_reading']=extra['text']
        readings.append(reading)
    review = None if fragments is None else dict(partial_fragments=fragments, pending_work=pending)
    return {row['occurrence_id'] for row in rows},valid,readings,review


def occurrence_supported(c, cache, child_id, revision_id, artifact_id, occurrence_id, question, page_text):
    """Modern region proofs must still verify; legacy contiguous evidence keeps its original rule."""
    key=(child_id,revision_id,artifact_id)
    if key not in cache:
        row = c.execute('SELECT details_json FROM capture_artifact WHERE child_id=? AND artifact_id=?',
                        (child_id,artifact_id)).fetchone()
        cache[key] = (verified_occurrences(c,revision_id,artifact_id,child_id)
                      if row and not locally_restricted(row[0]) else None)
    if cache[key] is None:
        return False
    bound,valid=cache[key]
    if occurrence_id in bound:
        return occurrence_id in valid and printed_word_key(valid[occurrence_id]['question_text'])==printed_word_key(question)
    return re.sub(r'\s+','',question).casefold() in re.sub(r'\s+','',page_text).casefold()


_DIAGRAM = re.compile(
    r'(?:如|见|[上下左右]|看|根据|观察)图(?!书)|图中|图示|图所示|'
    r'\b(?:diagram|figure)\s+(?:below|above|shows)\b', re.IGNORECASE)


def _numbered_headings(source, number):
    from .document_page_question_inventory import _printed_number
    return [line['text'] for line in source['result']['lines'] if _printed_number(line['text']) == number]


def select_for_review(c, child_id, revision_id, artifact_id, transcript):
    from .document_page_question_inventory import printed_example_heading
    from .document_voice_question import locate
    target = locate(transcript)
    if target.scope not in {'pointed', 'numbered'}:
        return target.scope, None
    numbers = {target.number} if target.number else set()
    _,valid=verified_occurrences(c,revision_id,artifact_id,child_id)
    rows=[row for row in valid.values() if not numbers or row['number'] in numbers]
    if not numbers:
        # "This question" cannot choose a surviving fragment on a mixed page.
        if len(rows)==1:
            source=_local_source(c,revision_id,artifact_id,child_id)
            if not source:
                return 'unavailable',None
            observed=inventory_page_questions([source])
            if observed['partial_questions'] or any(p['reason']!='question_total_unconfirmed' for p in observed['pending']):
                return 'ambiguous',None
            located=set(verified_line for proof in _question_receipts(source).values() for verified_line in proof['line_indices'])
            for index,line in enumerate(source['result']['lines']):
                other=line['text'].strip()
                if index not in located and (printed_example_heading(other) or re.search(r'[？?]|^第.{1,4}题|^\d+[.、）)]',other)):
                    return 'ambiguous',None
    if len(rows)!=1:
        return ('ambiguous' if rows else 'unavailable'),None
    if _DIAGRAM.search(rows[0]['question_text']):
        # The verified text region proves no relationship to a nearby diagram.
        return 'unavailable', None
    if target.number:
        source = _local_source(c, revision_id, artifact_id, child_id)
        if not source:
            return 'unavailable', None
        if len(_numbered_headings(source, target.number)) > 1:
            return 'ambiguous', None
    return 'selected',{k:rows[0][k] for k in ('number','question_text','occurrence_id')}


def clarification_for_review(c, child_id, revision_id, artifact_id, transcript, *, blocked):
    """Hints for a refused selection. Neither OCR text nor an image leaves the reader."""
    from .document_voice_question import locate
    target = locate(transcript)
    if not target.number:
        return None
    hint = dict(number=target.number, example=target.example, reason='incomplete')
    if target.part:
        hint['part'] = target.part
    if blocked:
        return {**hint, 'reason': 'blocked'}
    try:
        source = _local_source(c, revision_id, artifact_id, child_id)
        if not source:
            return hint
        page = inventory_page_questions([source])
        observed = [q['question_text'] for q in page['questions'] if q['number'] == target.number]
        observed += [p['observed_text'] for p in page['partial_questions'] if p['number'] == target.number]
        headings = _numbered_headings(source, target.number)
        if len(observed) > 1 or len(headings) > 1:
            hint['reason'] = 'multiple'
        elif any(_DIAGRAM.search(text) for text in observed or headings):
            hint['reason'] = 'diagram'
    except (TypeError, ValueError, KeyError, IndexError, OverflowError):
        # A damaged or legacy OCR receipt cannot establish a missing diagram.
        pass
    return hint


def cloud_blocks_selected_review(c, fallback, selected, child_id, session_id):
    """A transport failure alone need not hide an already proved local question."""
    if not isinstance(fallback,dict):
        return True
    status=fallback.get('status') or fallback.get('state')
    if status!='blocked':
        return bool(fallback and status not in {'not_needed','completed','skipped','needs_review'})
    if not selected or fallback.get('reason') not in {
            'DOCUMENT_VISION_NETWORK_ERROR','DOCUMENT_VISION_TIMEOUT','DOCUMENT_VISION_RATE_LIMITED'}:
        return True
    from .document_vision import BLUE_DIGIT_GATE_VERSION, PRIVACY_GATE_VERSION, VISION_SOURCES
    privacy=fallback.get('privacy')
    provenance=fallback.get('provenance')
    if (not isinstance(privacy,dict) or set(privacy)!={
            'gate_version','original_frame_uploaded','raw_image_stored','video_uploaded',
            'transmission_attempted','provider_response_received','uploaded'}
            or privacy.get('gate_version') not in (PRIVACY_GATE_VERSION, BLUE_DIGIT_GATE_VERSION)
            or any(privacy.get(k) is not False for k in ('original_frame_uploaded','raw_image_stored','video_uploaded'))
            or any(type(privacy.get(k)) is not bool for k in ('transmission_attempted','provider_response_received'))
            or privacy['uploaded']!=('page_region_binary_ink' if privacy['provider_response_received'] else None)
            or not isinstance(provenance,dict) or provenance.get('source') not in VISION_SOURCES.values()
            or provenance.get('local_text_preserved') is not True):
        return True
    authorized=c.execute("""SELECT 1 FROM daily_session ds JOIN privacy_preference p ON p.singleton_id=1
        WHERE ds.session_id=? AND ds.child_id=? AND ds.status='active' AND ds.state='study'
        AND ds.ended_at IS NULL AND p.cloud_model_text_allowed=1""",(session_id,child_id)).fetchone()
    return not bool(authorized)
