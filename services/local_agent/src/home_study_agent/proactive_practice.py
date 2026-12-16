"""Course-owned formative worksheets. Prompts and reviewed manuscript are separate from formal mastery."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from uuid import uuid4

from .course_workload import LEVELS, answer_space, plan_worksheet
from . import course_exercise_quality as exercise_quality
from .mistake_learning import MistakeLearningService, MistakeLearningError
from .mistake_original_review import (REVIEW_PROMPT, VERIFY_PROMPT, RUBRIC_PROMPT, UncertainReview,
                                      _compare, read_assessment, read_rubric, reconcile_assessments)
from .model_gateway import ModelRequest, ModelNotConfiguredError, ModelResponseError
from .ordinary_learning_text_projection import _known_family_names, _plain, _privacy, TextProjectionBlocked
from .privacy_operation_receipt import generation
from .proactive_plan import PlanError, day_context, record_day_result, _now
from .course_learning_state import MOVES, instruction as focus_instruction
from .tutor_independent_reply import _current_help_disclosure, _passages

SCOPE = 'proactive_course_practice_v2'
SCHEMA = """
CREATE TABLE IF NOT EXISTS proactive_practice_batch (
 plan_id TEXT NOT NULL,day_number INTEGER NOT NULL,child_id TEXT NOT NULL,
 state TEXT NOT NULL,claim TEXT,lease_until REAL NOT NULL DEFAULT 0,scope_hash TEXT NOT NULL,
 PRIMARY KEY(plan_id,day_number), FOREIGN KEY(plan_id,day_number) REFERENCES proactive_plan_day(plan_id,day_number) ON DELETE CASCADE);
CREATE TABLE IF NOT EXISTS proactive_practice_item (
 item_id TEXT PRIMARY KEY,plan_id TEXT NOT NULL,day_number INTEGER NOT NULL,child_id TEXT NOT NULL,
 position INTEGER NOT NULL,level TEXT NOT NULL,node_id TEXT NOT NULL,question TEXT NOT NULL,
 reference_json TEXT NOT NULL,validation_json TEXT NOT NULL,answer TEXT,judgement TEXT,feedback TEXT,independent INTEGER,
 submit_session TEXT,submit_key TEXT,submit_hash TEXT,artifact_ref TEXT,answer_claim TEXT,answer_lease REAL,
 pending_answer TEXT,pending_artifact_ref TEXT,pending_assisted INTEGER,pending_session TEXT,
 UNIQUE(plan_id,day_number,position),UNIQUE(child_id,submit_key),
 FOREIGN KEY(plan_id,day_number) REFERENCES proactive_practice_batch(plan_id,day_number) ON DELETE CASCADE);
CREATE UNIQUE INDEX IF NOT EXISTS idx_course_worksheet_ref ON proactive_practice_item(substr(item_id,1,8));
CREATE TABLE IF NOT EXISTS proactive_practice_capture (
 artifact_id TEXT PRIMARY KEY REFERENCES capture_artifact(artifact_id) ON DELETE CASCADE,
 child_id TEXT NOT NULL,item_id TEXT NOT NULL REFERENCES proactive_practice_item(item_id) ON DELETE CASCADE,
 session_id TEXT NOT NULL,lease_id TEXT NOT NULL,revision INTEGER NOT NULL,generation TEXT NOT NULL,
 action_key TEXT NOT NULL,digest TEXT NOT NULL,UNIQUE(child_id,action_key));
"""


class ProactivePracticeError(ValueError):
    def __init__(self, code, status=409):
        super().__init__(code)
        self.code, self.status = code, status


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _answer_hash(fields, reported_assisted, independent):
    # Keep the original request distinct from evidence established during grading.
    return _hash([*fields, {'reported_assisted': reported_assisted, 'independent': independent}])


def _issued_material(row):
    return [row[k] for k in ('item_id', 'plan_id', 'day_number', 'child_id', 'position', 'level',
                             'node_id', 'question', 'reference_json')]


def _check_issued_material(row):
    validation = json.loads(row['validation_json'])
    if 'issued_digest' in validation and validation['issued_digest'] != _hash(_issued_material(row)):
        raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')


def saved_answer_hash(row, validation):
    fields = [row['child_id'], row['submit_session'], row['plan_id'], row['day_number'],
              row['item_id'], row['answer'], row['artifact_ref']]
    if 'reported_assisted' in validation:
        if validation.get('receipt_version') == 2:
            # A request fingerprint alone cannot attest to the level, task, score
            # or lesson time that future instruction will rely on.
            return _hash(['course_answer_v2', _issued_material(row), fields, row['submit_key'],
                          row['independent'], row['judgement'], row['feedback'], validation])
        return _answer_hash(fields, validation['reported_assisted'], row['independent'])
    return _hash([*fields, not bool(row['independent'])])


def valid_graded_item(c, row):
    # The submission hash freezes a session id, not its present owner after
    # restore. A child may legitimately resume a sheet from a closed session.
    if not c.execute("SELECT 1 FROM daily_session WHERE session_id=? AND child_id=?",
                     (row['submit_session'], row['child_id'])).fetchone():
        return False
    try:
        check = json.loads(row['validation_json'])['answer_check']
        return bool(row['submit_key'] and row['submit_hash'] and row['judgement'] in ('correct', 'incorrect', 'partial')
                    and check.get('method') in ('local_exact', 'two_assessments')
                    and row['submit_hash'] == saved_answer_hash(row, check))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def answer_independence(row):
    if not row['judgement']:
        return None
    if row['independent'] == 0 or _current_help_disclosure(_passages(row['answer'] or '')):
        return False
    check = json.loads(row['validation_json']).get('answer_check', {})
    # A historical 1 came from both unmarked and explicitly independent answers.
    if row['independent'] == 1 and check.get('reported_assisted') is False:
        return True
    return None


def _day(c, scope):
    return day_context(c, **scope)


def _sequence(day):
    reviews = {g['node_id']:g for g in day['review_goals']}
    goals = dict(reviews)
    for primary in day['goals']:
        goals.setdefault(primary['node_id'], primary)
    if not goals:
        raise ProactivePracticeError('PRACTICE_GOALS_MISSING')
    assignments = []
    for goal in goals.values():
        needed = {finding['level'] for finding in goal.get('weak_at', []) if finding.get('level') in LEVELS}
        assignments.extend((goal,level) for level in LEVELS if level in needed)
    assigned = {goal['node_id'] for goal,_ in assignments}
    def least_tested():
        return min(LEVELS, key=lambda level: sum(tier == level for _,tier in assignments))
    for goal in goals.values():
        if goal['node_id'] not in assigned:
            assignments.append((goal, least_tested()))
    tested = {level for _,level in assignments}
    for level in LEVELS:
        if level not in tested:
            goal = min(goals.values(), key=lambda g: sum(k['node_id'] == g['node_id'] for k,_ in assignments))
            assignments.append((goal,level))
    return sorted(assignments,key=lambda pair: LEVELS.index(pair[1]))


def _material(day):
    return _hash([day['grade'], day['subject'], day['semester'], day['edition'],
                  [(g['node_id'], g['title'], level, g.get('weak_at',[])) for g, level in _sequence(day)]])


def _usage(result):
    return {key:getattr(result,key,None) for key in ('provider','model','prompt_tokens','completion_tokens','latency_ms')}


def _receipt(c, scope, day, *, preparing=False):
    try:
        consent = _privacy(c)
        names = _known_family_names(c)
        for g, _ in _sequence(day):
            _plain(g['title'], names)
    except TextProjectionBlocked:
        raise ProactivePracticeError('PRACTICE_CLOUD_TEXT_UNAVAILABLE', 403) from None
    return (_material(day), consent, names, generation(c), day['minutes_per_lesson'],
            _hash(day['teaching_focus']) if preparing else None)


def _owner(c, child_id, session_id):
    if not c.execute("""SELECT 1 FROM daily_session s JOIN child_profile p USING(child_id)
            WHERE s.session_id=? AND s.child_id=? AND s.status='active' AND p.status='active'
            AND NOT EXISTS(SELECT 1 FROM deletion_job WHERE child_id=p.child_id AND target_type='child_scope'
            AND status!='completed' AND scope IN ('learning','tutor','knowledge','media','all_history'))""",
            (session_id, child_id)).fetchone():
        raise ProactivePracticeError('PRACTICE_SESSION_CHANGED', 403)


def _item(c, scope, item_id):
    row = c.execute("""SELECT * FROM proactive_practice_item WHERE item_id=? AND plan_id=? AND day_number=? AND child_id=?""",
                    (item_id, scope['plan_id'], scope['day_number'], scope['child_id'])).fetchone()
    if not row:
        raise ProactivePracticeError('PRACTICE_ITEM_NOT_FOUND', 404)
    return row


def _batch(c, scope):
    return c.execute('SELECT * FROM proactive_practice_batch WHERE plan_id=? AND day_number=? AND child_id=?',
                     (scope['plan_id'], scope['day_number'], scope['child_id'])).fetchone()


def _key(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 200:
        raise ProactivePracticeError('PRACTICE_ACTION_INVALID', 422)


def _sheet_ref(item_id):
    return 'XZ-' + item_id.split('-')[0].upper()


# OCR may join Chinese and Latin words or return full-width forms. Translate
# marker characters one-for-one so offsets still index the original transcript.
_MARKER_CHARS = str.maketrans({**{chr(i): chr(i-0xFEE0) for i in range(0xFF01, 0xFF5F)},
                               **{ch: '-' for ch in '‐‑‒–—−'}})
_MARKER = re.compile(r'(?i)(?<![A-Za-z])XZ(?:\s*-\s*|\s*)([0-9a-f]{8})(?![a-z0-9])')
_MARKER_PREFIX = re.compile(r'(?i)(?<![A-Za-z])XZ\s*-')
_PRINTED_HEADING = re.compile(r'第\s*\d+\s*题\s*(?:基础题|变式题|提高题)')


def _worksheet_excerpt(c, scope, item_id, text):
    normalized = text.translate(_MARKER_CHARS)
    matches = list(_MARKER.finditer(normalized))
    starts = {match.start() for match in matches}
    if any(prefix.start() not in starts for prefix in _MARKER_PREFIX.finditer(normalized)):
        raise ProactivePracticeError('PRACTICE_OCR_UNREADABLE', 422)
    if not matches:
        if not text.strip() or _PRINTED_HEADING.search(normalized):
            raise ProactivePracticeError('PRACTICE_OCR_UNREADABLE', 422)
        return text.strip()[:4000]
    marks = ['XZ-'+match[1].upper() for match in matches]
    current = _sheet_ref(item_id)
    if current not in marks:
        raise ProactivePracticeError('PRACTICE_DIFFERENT_WORKSHEET')
    if len(matches) > 1:
        owned = {_sheet_ref(row[0]) for row in c.execute(
            'SELECT item_id FROM proactive_practice_item WHERE child_id=? AND plan_id=? AND day_number=?',
            (scope['child_id'],scope['plan_id'],scope['day_number']))}
        if not set(marks) <= owned:
            raise ProactivePracticeError('PRACTICE_DIFFERENT_WORKSHEET')
    if len(set(marks)) != len(marks):
        raise ProactivePracticeError('PRACTICE_OCR_UNREADABLE',422)
    index = marks.index(current)
    end = matches[index+1].start() if index+1 < len(matches) else len(text)
    excerpt = text[matches[index].start():end].strip()
    # The printed header (第 N 题 + level + reference) may be one OCR line.
    next_heading = _PRINTED_HEADING.search(excerpt)
    if next_heading:
        excerpt = excerpt[:next_heading.start()].rstrip()
    if not excerpt[matches[index].end()-matches[index].start():].strip():
        raise ProactivePracticeError('PRACTICE_OCR_UNREADABLE',422)
    return excerpt[:4000]


def _image_scope(c, child_id, session_id, lease_id):
    try:
        return MistakeLearningService._document_review_scope(c, child_id, session_id, lease_id)
    except MistakeLearningError as exc:
        raise ProactivePracticeError('PRACTICE_CAMERA_LEASE_REQUIRED', exc.status) from exc


class ProactivePractice:
    def __init__(self, database, gateway):
        self.db, self.gateway = database, gateway
        with database.connect() as c:
            c.executescript(SCHEMA)

    def _guard(self, scope, receipt, claim=None):
        def validate(c):
            _owner(c, scope['child_id'], scope['session_id'])
            day = day_context(c, **scope, include_learning_state=bool(claim))
            batch = _batch(c, scope)
            if (not batch or batch['scope_hash'] != _material(day)
                    or claim and (batch['claim'] != claim or batch['state'] != 'working')
                    or receipt and _receipt(c, scope, day, preparing=bool(claim)) != receipt):
                raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')
        return validate

    def _before(self, validate):
        def check():
            with self.db.connect() as c:
                validate(c)
        return check

    async def _ask(self, scope, action, kind, system, material, check):
        check()
        try:
            result = await asyncio.wait_for(self.gateway.complete(ModelRequest(
                request_id=action, child_id=scope['child_id'], session_id=scope['session_id'], request_type=kind,
                risk_level='medium', provider_preference='primary', policy_version=SCOPE, prompt_version=SCOPE,
                context_manifest={'scope':SCOPE, 'raw_media':False, 'formal_mastery':False}, knowledge_version=None,
                output_type='diagnosis', evidence_refs=(), messages=({'role':'system','content':system},
                {'role':'user','content':_json(material)}), pre_dispatch=check)), timeout=65)
        except (ModelResponseError, ModelNotConfiguredError, asyncio.TimeoutError) as exc:
            raise ProactivePracticeError('PRACTICE_MODEL_UNAVAILABLE',503) from exc
        return result

    def list_items(self, *, child_id, session_id, plan_id, day_number):
        scope = dict(child_id=child_id,session_id=session_id,plan_id=plan_id,day_number=day_number)
        with self.db.connect() as c:
            _owner(c, child_id, session_id)
            batch = _batch(c, scope)
            time_budget = None
            if not batch or batch['state'] != 'done':
                day = _day(c, scope)
                if not batch or batch['state'] != 'ready':
                    time_budget, _ = plan_worksheet(day, _sequence(day))
            rows = c.execute("""SELECT * FROM proactive_practice_item WHERE plan_id=? AND day_number=? AND child_id=?
                               ORDER BY position""", (plan_id,day_number,child_id))
            items = []
            for row in rows:
                _check_issued_material(row)
                if row['judgement'] and not valid_graded_item(c, row):
                    raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')
                entry = {k:row[k] for k in ('item_id','position','level','node_id','question','judgement','feedback')}
                validation = json.loads(row['validation_json'])
                layout = validation.get('workload')
                if layout:
                    time_budget = layout['time_budget']
                    entry.update(estimated_minutes=layout['estimated_minutes'], answer_lines=layout['answer_lines'])
                if row['judgement']:
                    entry['reviewed_answer'] = row['answer']
                    entry['independent'] = answer_independence(row)
                    entry['answer_source'] = 'paper' if row['artifact_ref'] else 'typed'
                elif row['pending_answer'] and row['pending_session'] == session_id:
                    # A photographic transcript follows the media authorization of its bound artifact.
                    if not row['pending_artifact_ref'] or self._read_capture(c,scope,row['item_id'],row['pending_artifact_ref'],required=False):
                        entry['pending_answer'] = row['pending_answer']
                        entry['pending_assisted'] = (True if row['pending_assisted'] else
                            False if validation.get('pending_independent') is True else None)
                entry['worksheet_ref'] = _sheet_ref(row['item_id'])
                entry['status'] = 'answered' if row['judgement'] else 'ready'
                capture = c.execute("""SELECT artifact_id FROM proactive_practice_capture WHERE item_id=? AND session_id=?
                                    AND child_id=? ORDER BY rowid DESC LIMIT 1""",(row['item_id'],session_id,child_id)).fetchone()
                if capture and not row['judgement']:
                    entry['pending_capture'] = self._read_capture(c,scope,row['item_id'],capture[0], required=False)
                items.append(entry)
            return {'items':items, 'day_completed':bool(batch and batch['state']=='done'),
                    **({'time_budget':time_budget} if time_budget else {})}

    async def generate(self, *, child_id, session_id, plan_id, day_number, client_action_id):
        _key(client_action_id)
        scope = dict(child_id=child_id,session_id=session_id,plan_id=plan_id,day_number=day_number)
        claim = str(uuid4())
        with self.db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            _owner(c, child_id, session_id)
            batch = _batch(c, scope)
            if batch and batch['state'] in ('ready','done'):
                c.rollback()
                return self.list_items(**scope)
            day = day_context(c, **scope, freeze_learning_state=True)
            receipt = _receipt(c,scope,day,preparing=True)
            budget, slots = plan_worksheet(day, _sequence(day))
            if batch and batch['state']=='working' and batch['lease_until'] > time.time():
                raise ProactivePracticeError('PRACTICE_GENERATION_IN_PROGRESS')
            c.execute("""INSERT INTO proactive_practice_batch VALUES(?,?,?,'working',?,?,?)
                     ON CONFLICT(plan_id,day_number) DO UPDATE SET state='working',claim=excluded.claim,
                     lease_until=excluded.lease_until,scope_hash=excluded.scope_hash""",
                     (plan_id,day_number,child_id,claim,time.time()+360*((len(slots)+2)//3),receipt[0]))
            c.commit()
        validate = self._guard(scope, receipt, claim)
        check = self._before(validate)
        sequence = [(slot['goal'], slot['level']) for slot in slots]
        # Adapt a real allocated question. Keep the approved time, difficulty
        # distribution and all other worksheet slots unchanged.
        focus_at = {}
        for item in day['teaching_focus']:
            _, instruction, preferred = MOVES[item['action']]
            if item.get('strategy'):
                instruction = focus_instruction(item)
            positions = [idx for idx,(goal,_) in enumerate(sequence) if goal['node_id']==item['node_id']]
            if positions:
                idx = next((p for p in positions if sequence[p][1]==preferred), positions[0])
                focus_at[idx] = (instruction, item['action'])
        accepted = []
        try:
            # Only previously generated question text for this child's course may be reused as examples.
            with self.db.connect() as c:
                recent = c.execute('''SELECT question FROM proactive_practice_item WHERE child_id=? AND plan_id=?
                                   ORDER BY day_number DESC, position LIMIT 12''',(child_id,plan_id)).fetchall()
            previous_questions = []
            for row in recent:
                try:
                    previous_questions.append(_plain(row['question'],receipt[2]))
                except TextProjectionBlocked:
                    continue
            for start in range(0, len(sequence), 3):
                part = sequence[start:start+3]
                stages = [f'q{i+start+1}' for i in range(len(part))]
                request_id = 'course-worksheet:'+claim+':'+str(start)
                material = {'grade':day['grade'],'subject':day['subject'],'lesson_number':day_number,
                            'targets':[{'stage':stage,'知识点':g['title'],'层次':level, 'task_index':start+i+1,
                                         '预计分钟':slots[start+i]['estimated_minutes'], '书写行数':slots[start+i]['answer_lines'], '复测': [w['kind'] for w in g.get('weak_at',[]) if w.get('level')==level and w.get('kind') in ('incorrect','partial','needed_help','unconfirmed')]}
                                       for i,(stage,(g,level)) in enumerate(zip(stages,part))]}
                for i, target in enumerate(material['targets'], start):
                    if i in focus_at:
                        target['本课安排'], action = focus_at[i]
                        target['计分要求'] = '若要求写算式、过程或依据，用expected_answer.keywords填写至少两个本题具体要点。只交最终数字不能算展示了过程。'
                        if day['subject'] == '数学' and action in ('vary', 'delayed_review'):
                            target['独立应用'] = True
                earlier = previous_questions + [v['prompt'] for v,_ in accepted]
                material['previous_questions'] = earlier[-12:]
                correction = None
                rejected_draft = []
                calls = []
                for attempt in range(2):
                    attempt_id = request_id + ':' + str(attempt+1)
                    task = dict(material)
                    if correction:
                        task['revision_required'] = correction
                        if rejected_draft:
                            task['previous_attempt'] = rejected_draft
                    generated = await self._ask(scope, attempt_id,'mistake_learning_practice',
                                                exercise_quality.GENERATION_PROMPT,task,check)
                    calls.append({'generation':_usage(generated)})
                    try:
                        variants = exercise_quality.prepare_candidates(generated.content,material['targets'],earlier,receipt[2])
                        rejected_draft = [{'stage':v['stage'],'question':v['prompt']} for v in variants]
                        review = await self._ask(scope,attempt_id+':verify','mistake_learning_verify',
                                                 exercise_quality.REVIEW_PROMPT,
                                                 exercise_quality.review_material(material,variants),check)
                        calls[-1]['verification'] = _usage(review)
                        evidence = exercise_quality.read_review(review.content,material['targets'],variants,receipt[2])
                    except (ProactivePracticeError, PlanError):
                        raise
                    except TextProjectionBlocked as exc:
                        raise ProactivePracticeError('PRACTICE_QUESTIONS_UNVERIFIED',503) from exc
                    except (ValueError,TypeError,KeyError) as exc:
                        correction = (str(exc) if isinstance(exc,exercise_quality.ExerciseQualityError)
                                      else '按指定题数、层次和格式重写，并逐项独立演算。')
                        if attempt == 1:
                            raise ProactivePracticeError('PRACTICE_QUESTIONS_UNVERIFIED',503) from exc
                        continue
                    for variant, checked in zip(variants,evidence):
                        variant['validation'] = checked
                        accepted.append((variant,{**calls[-1],'attempts':calls}))
                    break
            def prompt_key(text):
                import unicodedata
                return re.sub(r'\s+', '', unicodedata.normalize('NFKC',text)).casefold()
            prompts = {prompt_key(v['prompt']) for v,_ in accepted}
            if len(prompts) != len(accepted):
                raise ProactivePracticeError('PRACTICE_QUESTIONS_UNVERIFIED',503)
            with self.db.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                validate(c)
                previous = c.execute('SELECT question FROM proactive_practice_item WHERE child_id=? AND plan_id=?',
                                     (child_id,plan_id))
                if any(prompt_key(row[0]) in prompts for row in previous):
                    raise ProactivePracticeError('PRACTICE_REPEATED_QUESTION',503)
                for pos, ((goal,level),(v,proof)) in enumerate(zip(sequence,accepted), 1):
                    item_id = str(uuid4())
                    while c.execute('SELECT 1 FROM proactive_practice_item WHERE substr(item_id,1,8)=?',(item_id[:8],)).fetchone():
                        item_id = str(uuid4())
                    material = [item_id,plan_id,day_number,child_id,pos,level,goal['node_id'],v['prompt'],
                                _json(v['expected_answer'])]
                    c.execute("""INSERT INTO proactive_practice_item(item_id,plan_id,day_number,child_id,position,level,
                        node_id,question,reference_json,validation_json) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                        (*material, _json({'issued_digest':_hash(material), 'validation':v['validation'],'check':proof, 'workload':{
                             'estimated_minutes': slots[pos-1]['estimated_minutes'], 'answer_lines': answer_space(slots[pos-1], v),
                             'time_budget':budget}})))
                c.execute("UPDATE proactive_practice_batch SET state='ready',claim=NULL WHERE claim=?", (claim,))
                c.commit()
        finally:
            with self.db.connect() as c:
                c.execute("UPDATE proactive_practice_batch SET state='retry',claim=NULL WHERE claim=? AND state='working'",(claim,))
                c.commit()
        return self.list_items(**scope)

    def _read_capture(self, c, scope, item_id, artifact_id, *, required):
        row = c.execute("""SELECT p.*,a.extracted_text,a.details_json,a.status,a.confidence,s.observation_revision,
                        s.observation_status FROM proactive_practice_capture p JOIN capture_artifact a
                        ON a.artifact_id=p.artifact_id AND a.child_id=p.child_id AND a.session_id=p.session_id
                        JOIN daily_session s ON p.session_id=s.session_id WHERE p.artifact_id=? AND p.item_id=?
                        AND p.child_id=? AND p.session_id=? AND a.artifact_type='course_practice_ocr' AND a.local_path IS NULL""",
                        (artifact_id,item_id,scope['child_id'],scope['session_id'])).fetchone()
        if (not row or str(generation(c)) != row['generation'] or row['observation_status'] != 'enabled'
                or row['revision'] != row['observation_revision'] or
                json.loads(row['details_json']).get('local_pipeline',{}).get('image_sha256') != row['digest']):
            if required:
                raise ProactivePracticeError('PRACTICE_CAPTURE_CHANGED')
            return None
        try:
            text = _worksheet_excerpt(c, scope, item_id, row['extracted_text'] or '')
        except ProactivePracticeError:
            if required:
                raise
            return None
        return {'artifact_id':artifact_id,'recognized_text':text,
                'needs_confirmation':True,'quality_warning':row['status'] != 'completed' or (row['confidence'] or 0) < .8}

    async def capture(self, ocr_workflow, *, child_id, session_id, plan_id, day_number, item_id,
                      lease_id, image_bytes, client_action_id):
        _key(client_action_id)
        scope = dict(child_id=child_id,session_id=session_id,plan_id=plan_id,day_number=day_number)
        digest = hashlib.sha256(image_bytes).hexdigest()
        pipeline_key = 'course-paper:'+_hash([child_id,session_id,plan_id,day_number,item_id,client_action_id])
        def validate(c):
            self._guard(scope,None)(c)
            if _item(c,scope,item_id)['judgement']:
                raise ProactivePracticeError('PRACTICE_ALREADY_ANSWERED')
            return (str(generation(c)), _image_scope(c,child_id,session_id,lease_id))
        def prior(c):
            row = c.execute('SELECT * FROM proactive_practice_capture WHERE child_id=? AND action_key=?',
                            (child_id,client_action_id)).fetchone()
            if row and (row['item_id'] != item_id or row['digest'] != digest or row['session_id'] != session_id):
                raise ProactivePracticeError('PRACTICE_CAPTURE_CONFLICT')
            return self._read_capture(c,scope,item_id,row['artifact_id'],required=True) if row else None
        with self.db.connect() as c:
            receipt = validate(c)
            existing = prior(c)
            if existing:
                return existing
        artifact = await asyncio.to_thread(ocr_workflow.process,session_id,image_bytes,pipeline_key,False)
        with self.db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            if validate(c) != receipt:
                raise ProactivePracticeError('PRACTICE_CAPTURE_CHANGED')
            existing = prior(c)
            if existing:
                return existing
            row = c.execute("""SELECT * FROM capture_artifact WHERE artifact_id=? AND child_id=? AND session_id=?
                           AND client_action_id=? AND local_path IS NULL AND artifact_type='document_ocr'""",
                           (artifact['artifact_id'],child_id,session_id,pipeline_key)).fetchone()
            if not row or json.loads(row['details_json']).get('local_pipeline',{}).get('image_sha256') != digest:
                raise ProactivePracticeError('PRACTICE_CAPTURE_CHANGED')
            text = (row['extracted_text'] or '').strip()
            try:
                _worksheet_excerpt(c, scope, item_id, text)
            except ProactivePracticeError:
                c.execute("UPDATE capture_artifact SET artifact_type='course_practice_rejected' WHERE artifact_id=?", (row['artifact_id'],))
                c.commit()
                raise
            c.execute("UPDATE capture_artifact SET artifact_type='course_practice_ocr' WHERE artifact_id=?", (row['artifact_id'],))
            c.execute('INSERT INTO proactive_practice_capture VALUES(?,?,?,?,?,?,?,?,?)',
                      (row['artifact_id'],child_id,item_id,session_id,lease_id,receipt[1],receipt[0],client_action_id,digest))
            out = self._read_capture(c,scope,item_id,row['artifact_id'],required=True)
            c.commit()
            return out

    async def answer(self, *, child_id, session_id, plan_id, day_number, item_id, answer, client_action_id,
                     artifact_id=None, assisted=None):
        _key(client_action_id)
        if (assisted is not None and type(assisted) is not bool) or not isinstance(answer,str) or not 1 <= len(answer.strip()) <= 4000:
            raise ProactivePracticeError('PRACTICE_ANSWER_INVALID',422)
        answer = answer.strip()
        scope = dict(child_id=child_id,session_id=session_id,plan_id=plan_id,day_number=day_number)
        claim = str(uuid4())
        with self.db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            _owner(c,child_id,session_id)
            row = _item(c,scope,item_id)
            # A lost response may be replayed, but cannot buy a different score.
            if not row['judgement']:
                if row['answer_claim'] and row['answer_lease'] > time.time():
                    raise ProactivePracticeError('PRACTICE_GRADING_IN_PROGRESS')
                c.execute('UPDATE proactive_practice_item SET answer_claim=?,answer_lease=? WHERE item_id=?',
                          (claim,time.time()+240,item_id))
            c.commit()
        try:
            return await self._evaluate(scope,item_id,answer,client_action_id,artifact_id,assisted,claim)
        finally:
            with self.db.connect() as c:
                c.execute('UPDATE proactive_practice_item SET answer_claim=NULL,answer_lease=NULL WHERE item_id=? AND answer_claim=?',
                          (item_id,claim))
                c.commit()

    async def _evaluate(self,scope,item_id,answer,client_action_id,artifact_id,assisted,claim):
        child_id,session_id,plan_id,day_number = (scope[k] for k in ('child_id','session_id','plan_id','day_number'))
        fields = [child_id,session_id,plan_id,day_number,item_id,answer,artifact_id]
        def replay(c):
            row = c.execute('SELECT * FROM proactive_practice_item WHERE child_id=? AND submit_key=?',
                            (child_id,client_action_id)).fetchone()
            if not row:
                return None
            saved = json.loads(row['validation_json']).get('answer_check', {})
            reported = saved.get('reported_assisted', not bool(row['independent']))
            # Replaying an earlier request with an omitted default is read-only.
            # It can never turn an unverified answer into an independent one.
            if (fields != [row['child_id'],row['submit_session'],row['plan_id'],row['day_number'],
                           row['item_id'],row['answer'],row['artifact_ref']]
                    or (assisted is not reported and not (assisted is None and reported is False))
                    or not valid_graded_item(c, row)):
                raise ProactivePracticeError('PRACTICE_ACTION_CONFLICT')
            return self._answer_view(c,scope,row)
        def source(c):
            row = _item(c,scope,item_id)
            if row['judgement']:
                raise ProactivePracticeError('PRACTICE_ALREADY_ANSWERED')
            _check_issued_material(row)
            if row['answer_claim'] != claim:
                raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')
            if artifact_id:
                captured = self._read_capture(c,scope,item_id,artifact_id,required=True)
                # A whole OCR worksheet is not an answer to its currently selected exercise.
                if (_MARKER.search(answer.translate(_MARKER_CHARS)) or row['question'] in answer or
                        ('\n' in captured['recognized_text'] and captured['recognized_text']==answer)):
                    raise ProactivePracticeError('PRACTICE_SELECT_CURRENT_RESPONSE',422)
            return row
        with self.db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            _owner(c,child_id,session_id)
            prior = replay(c)
            if prior:
                return prior
            self._guard(scope,None)(c)
            row = source(c)
            reference = json.loads(row['reference_json'])
            question = row['question']
            # Exact scalar/choice short answers can be judged on device. An arbitrary
            # differing text/paragraph may be an equivalent solution; send to the review path.
            exact = reference.get('exact_answers')
            local = _compare(answer,exact,question,'paper' if artifact_id else 'typed') if exact else None
            # Retrying with only the final number must not erase an earlier
            # disclosure of help on this same worksheet item.
            helped = bool(row['pending_assisted'] or assisted or _current_help_disclosure(_passages(answer)))
            independent = 0 if helped else 1 if assisted is False else None
            validation = json.loads(row['validation_json'])
            validation['pending_independent'] = independent == 1
            validation['pending_submitted_at'] = _now()
            pending_validation = _json(validation)
            c.execute('''UPDATE proactive_practice_item SET pending_answer=?,pending_artifact_ref=?,
                      pending_assisted=?,pending_session=?,validation_json=? WHERE item_id=?''',
                      (answer,artifact_id,True if helped else assisted,session_id,pending_validation,item_id))
            c.commit()
            receipt = _receipt(c,scope,day_context(c, **scope, include_learning_state=False)) if local is None else None
            material_hash = _hash([_issued_material(row),pending_validation])
        def fresh(c):
            self._guard(scope,receipt)(c)
            row = source(c)
            if _hash([_issued_material(row),row['validation_json']]) != material_hash:
                raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')
        checks = None
        model_calls = {}
        if local is None:
            check = self._before(fresh)
            try:
                _plain(answer,receipt[2])
            except TextProjectionBlocked:
                raise ProactivePracticeError('PRACTICE_ANSWER_PRIVATE',403) from None
            base = {'question':question,'reference_groups':[exact] if exact else [[v] for v in reference['keywords']]}
            async def ask(stage,system,material):
                key = 'course-grade:'+_hash([child_id,client_action_id,item_id,stage])
                result = await self._ask(scope,key,'mistake_learning_answer',system,material,check)
                model_calls[stage] = _usage(result)
                return result.content
            try:
                rubric = read_rubric(await ask('rubric',RUBRIC_PROMPT,base))
                context = dict(base,response=answer,rubric={'task_points':rubric,'rubric_dimensions':[]})
                first = read_assessment(context,await ask('assessment',REVIEW_PROMPT,context))
                second = read_assessment(context,await ask('verify',VERIFY_PROMPT,context))
                result = reconcile_assessments(first,second,receipt[2])
                judgement, feedback, checks = result.judgement,result.feedback+' '+result.hint,result.checks
                if judgement == 'incorrect' and any(check['status'] in ('supported','partial') for check in checks):
                    # Both independent readings recognized a real part of this
                    # answer. Preserve that distinction when planning the next lesson.
                    judgement = 'partial'
            except UncertainReview:
                # No conclusion and no schedule change. Leave the saved questions and OCR available.
                return dict(item_id=item_id,judgement='needs_review',pending_assisted=True if helped else assisted,
                            feedback='这次还不能可靠判读，请核对作答或补充解题步骤。',day_completed=False)
        else:
            judgement = 'correct' if local else 'incorrect'
            feedback = '这道题的结果正确。' if local else '这次结果和题目要求不一致。请核对列式与最后一步计算。'
        with self.db.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            _owner(c,child_id,session_id)
            previous = replay(c)
            if previous:
                return previous
            fresh(c)
            validation.pop('pending_independent')
            validation.pop('pending_submitted_at')
            validation['answer_check'] = {'method':'two_assessments' if local is None else 'local_exact','checks':checks,
                                          'calls':model_calls,'submitted_at':_now(), 'reported_assisted':assisted,
                                          'receipt_version':2}
            graded = dict(row, answer=answer, judgement=judgement, feedback=feedback, independent=independent,
                          submit_session=session_id, submit_key=client_action_id, artifact_ref=artifact_id)
            digest = saved_answer_hash(graded, validation['answer_check'])
            c.execute("""UPDATE proactive_practice_item SET answer=?,judgement=?,feedback=?,independent=?,
                      submit_session=?,submit_key=?,submit_hash=?,artifact_ref=?,validation_json=?,
                      pending_answer=NULL,pending_artifact_ref=NULL,pending_assisted=NULL,pending_session=NULL WHERE item_id=?""",
                      (answer,judgement,feedback,independent,session_id,client_action_id,digest,artifact_id,_json(validation),item_id))
            rows = list(c.execute("""SELECT * FROM proactive_practice_item
                      WHERE plan_id=? AND day_number=? AND child_id=? ORDER BY position""",(plan_id,day_number,child_id)))
            if any(r['judgement'] and not valid_graded_item(c, r) for r in rows):
                raise ProactivePracticeError('PRACTICE_SOURCE_CHANGED')
            if all(r['judgement'] for r in rows):
                record_day_result(c,**scope,results=[dict(node_id=r['node_id'],judgement=r['judgement'],
                    independent=answer_independence(r),level=r['level'],position=r['position']) for r in rows])
                c.execute("UPDATE proactive_practice_batch SET state='done' WHERE plan_id=? AND day_number=? AND child_id=?",
                          (plan_id,day_number,child_id))
            out = self._answer_view(c,scope,_item(c,scope,item_id))
            c.commit()
            return out

    @staticmethod
    def _answer_view(c, scope, row):
        return dict(item_id=row['item_id'],judgement=row['judgement'],feedback=row['feedback'],
                    independent=answer_independence(row),
                    day_completed=_batch(c,scope)['state']=='done')
