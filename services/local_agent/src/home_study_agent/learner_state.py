"""Local, revocable teaching decisions derived from real work; no mastery writes.

Each observation is tied to its child, subject, session, source revision and
task. A task checked twice is not two independent opportunities. The public
summary and action_summary never include quotes, family data or lesson text.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import unicodedata

from . import teaching_notes
from .family_clock import family_time
from .ordinary_learning_text_projection import TUTOR_KEY, _hash as source_hash, _material, _privacy, _tutor_call_matches, _tutor_version
from .tutor_independent_reply import _current_help_disclosure

VERSION = 'learner_state_v1'
ACTIONS = {
    'observe': '先留出独立思考的时间，等有明确作答或孩子求助再介入。',
    'probe': '请孩子判断或写出第一步，根据这一步再决定从哪里讲。',
    'scaffold': '把刚才需要帮助的步骤单独教一次，然后给一道能独立尝试的新题。',
    'vary': '换一个情境，请孩子独立试用同一种方法。',
    'delayed_review': '隔一段时间换一道新题，再看孩子能否自己完成。',
}


def _digest(value):
    material = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(material.encode()).hexdigest()


def _moment(value, *, stored=False):
    if not value:
        return None
    try:
        dt = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (TypeError, ValueError, AttributeError):
        if stored:
            return None
        raise ValueError('Invalid learner state observation time') from None
    if dt.tzinfo is None:
        if not stored:
            raise ValueError('Learner state bounds require an explicit time zone')
        dt = dt.replace(tzinfo=timezone.utc)  # SQLite CURRENT_TIMESTAMP is UTC.
    return dt.astimezone(timezone.utc)


def _identity(text):
    # Keep units and the order of operators. Only presentation whitespace and
    # width differences should ever collapse separate assessment opportunities.
    clean = unicodedata.normalize('NFKC', text or '')
    return _digest(' '.join(clean.split())) if clean.strip() else None


def _tutor_task_identity(text):
    """Do not count a new instruction or typographic change as a new task."""
    clean = unicodedata.normalize('NFKC', text or '').strip()
    body = re.sub(r'^(?:请你|请|你来)?(?:自己|独立)?(?:试一试|试试看|试试|做一做|算一算|再试一次)[:!,。 ]*', '', clean)
    body = re.sub(r'(?:[!?,。;:\s]+(?:请你|请|你来)?(?:自己|独立)?(?:列式计算|列式|算一算|完成|试试看|试一试|作答))?[!?,。;:\s]*$', '', body)
    body = re.sub(r'\s*([+÷×=−\-*/])\s*', r'\1', body)
    body = re.sub(r'(?<=[\u3400-\u9fff])\s+|\s+(?=[\u3400-\u9fff])', '', body)
    return _identity(body or clean)


def _mapping(value):
    return value if isinstance(value,dict) else {}


def _obj(value):
    try:
        decoded = json.loads(value or '{}')
    except (ValueError, TypeError):
        return {}
    return _mapping(decoded)


@dataclass
class _Event:
    subject: str
    topic: str
    node: str
    session: str
    at: str
    ref: str
    revision: str
    task: str
    result: str
    next_check: str = ''
    due: str = ''
    tested_after_due: bool = False
    correction_reported: bool = False
    linked_method: str = ''
    note_ids: tuple = ()
    qualified_transfer: bool = False
    judged: str = ''


def _reported_correction(words):
    # This describes what the learner *reported*. Never infer self-correction
    # from seeing an overwritten answer, or from the teacher's assessment.
    return bool(re.search(r'我自己(?:发现.{0,16}(?:改成|改了|改正)|(?:重新)?检查.{0,12}改|(?:把.{1,14})?改成)',
                          words or '') and not _current_help_disclosure({'1': words}))


def _child_call(c, row, call_id):
    if not isinstance(call_id, str) or not call_id:
        return None
    return c.execute("""SELECT * FROM model_call WHERE call_id=? AND child_id=? AND session_id=?
                        AND status='completed' AND (safety_status IS NULL OR safety_status='passed')
                        AND (verification_status IS NULL OR verification_status!='rejected')""",
                     (call_id, row['child_id'], row['session_id'])).fetchone()


def _review_calls_valid(c, row, env, model):
    """Check only actual recorded links. Never guess a legacy grader from call order."""
    from .guided_transfer import VERSION, reviewed_transfer
    from .model_gateway import TUTOR_INDEPENDENT_REPLY

    guided = 'guided_practice_result' in env
    receipt = _mapping(env.get('guided_practice_result' if guided else 'independent_practice_result'))
    if 'assessment_request_id' in receipt:
        grader = _child_call(c, row, receipt['assessment_request_id'])
        expected = 'bound_guided_task' if guided else 'bound_independent_task'
        transfer = bool(guided and grader and grader['prompt_version'] == VERSION)
        if (not grader or grader['purpose'] != TUTOR_INDEPENDENT_REPLY
                or grader['verification_status'] != 'formative_task_answer_checked' or grader['safety_status'] != 'passed'
                or not transfer and grader['prompt_version'] != ('guided_reply_v2' if guided else 'independent_reply_v4')
                or receipt.get('status') != 'correct' or receipt.get('confidence') != 'high'
                or receipt.get('mastery_update_allowed') is not False
                or receipt.get('source_turn_id') != _mapping(env.get('ordinary_followup_source')).get('turn_id')
                or (env.get('presentation_origin') and grader['call_id'] != model['call_id'])):
            return False
        audit = _obj(grader['context_manifest_json'])
        categories = [expected, 'sanitized_current_reply'] + (['guided_transfer_goal'] if transfer else [])
        if (audit.get('object_types') != categories
                or audit.get('raw_audio_or_video') is not False):
            return False
        if transfer and grader['call_id'] == model['call_id'] and not env.get('presentation_origin'):
            return reviewed_transfer(c, row, model, env)

    quality = _mapping(env.get('example_quality'))
    # The fallback keeps the guided result, never the rejected next exercise.
    if env.get('presentation_origin') == 'checked_guided_feedback':
        return True
    if {'math_verification', 'review_request_id', 'math_ref'}.isdisjoint(quality):
        return True
    review = _child_call(c, row, quality.get('review_request_id'))
    if (not review or review['purpose'] != 'tutor_math_verification'
            or review['prompt_version'] != 'tutor_math_quality_v1'
            or review['policy_version'] != 'math_verification_v1' or review['safety_status'] != 'passed'
            or not (review['verification_status'] == quality.get('math_verification')
                    == model['verification_status'] == row['verification_status'] == 'same_provider_method_reviewed')
            or quality.get('status') not in ('not_needed', 'evidence_present')):
        return False
    audit = _obj(review['context_manifest_json'])
    return (audit.get('candidate_request_id') == model['call_id']
            and audit.get('reviews') == ['math_method', 'teaching_quality']
            and audit.get('answer_provider') == model['provider'] == review['provider']
            and isinstance(quality.get('math_ref'), str) and bool(quality['math_ref']))


def _proof_valid(c, row, env, grant, *, observation=False):
    if (not grant or row['status'] != 'completed' or row['safety_status'] != 'passed'
            or row['ocr_confirmation_id'] or env.get('local_only')
            or env.get('cloud_transmission_allowed') is False):
        return False
    model = _child_call(c, row, env.get('request_id'))
    if not model or not _tutor_call_matches(c, row, model, env):
        return False
    manifest = _obj(model['context_manifest_json'])
    proof = _mapping(manifest.get(TUTOR_KEY))
    return (proof.get('policy') == 'actual_tutor_text_source_v1' and proof.get('version') == 1
            and proof.get('call_id') == model['call_id'] and proof.get('child_id') == row['child_id']
            and proof.get('session_id') == row['session_id'] and proof.get('subject') == row['subject']
            and proof.get('tutor_turn_id') == row['turn_id'] and proof.get('source_sha256') == _tutor_version(row)
            and proof.get('privacy') == grant
            and proof.get('model_identity') == {k:model[k] for k in ('purpose','prompt_version','policy_version','knowledge_version')}
            and proof.get('admitted_privacy_sha256') == source_hash(manifest.get('privacy_transform'))
            and _review_calls_valid(c, row, env, model)
            and (observation or (not manifest.get('knowledge_excerpt_count') and not manifest.get('recall_count')))
            and not _material({k:v for k,v in env.items() if k != 'local_teaching_control'}))


def _teaching(c, child_id, subject, tables, session_id):
    try:
        grant = _privacy(c)
    except ValueError:
        return
    # A truthful "helped" reply may produce no new note. The delivered task
    # and its child-scoped signed receipt still identify its target.
    replies = list(c.execute("""SELECT t.* FROM tutor_turn t JOIN daily_session s
        ON s.session_id=t.session_id AND s.child_id=t.child_id
        WHERE t.child_id=? AND (? IS NULL OR t.subject=?) AND (? IS NULL OR t.session_id=?)
        AND t.status='completed' AND t.safety_status='passed' AND t.ocr_confirmation_id IS NULL
        AND (t.output_envelope_json LIKE '%independent_practice_result%'
             OR t.output_envelope_json LIKE '%guided_practice_result%')""",
        (child_id,subject,subject,session_id,session_id)))
    def consulted(envelope):
        ids = envelope.get('consulted_teaching_notes', [])
        return ids if isinstance(ids,list) and len(ids)<=2 and all(isinstance(i,str) for i in ids) else [None]

    target_ids = set()
    if session_id:
        for reply in replies:
            env = _obj(reply['output_envelope_json'])
            target_ids.update(consulted(env))
            previous = _mapping(env.get('ordinary_followup_source')).get('turn_id')
            if not isinstance(previous, str):
                continue
            parent = c.execute("SELECT output_envelope_json FROM tutor_turn WHERE turn_id=? AND child_id=? AND session_id=?",
                               (previous,child_id,session_id)).fetchone()
            if parent:
                opening = _obj(parent[0])
                target_ids.update(consulted(opening))
                for key in ('practice_target_note','guided_target_note'):
                    if isinstance(opening.get(key),str):
                        target_ids.add(opening[key])
    valid, invalid = set(), set()
    # Classroom context is allowed for a local teaching observation, but
    # cannot establish that a subsequent answer was independent. Never share
    # that more permissive decision with the proof cache for graded replies.
    turn_checks = {False:(set(), set()), True:(set(), set())}

    def authorized(turn, *, observation=False):
        # Each earlier turn of this conversation can itself be the response to
        # a guided step. Validate all linked requests in the same read snapshot,
        # without recursion, and publish the cache only after reaching the root.
        trusted_turns, denied_turns = turn_checks[observation]
        path = set()
        while turn['turn_id'] not in trusted_turns:
            key = turn['turn_id']
            env = _obj(turn['output_envelope_json'])
            if key in path or key in denied_turns or not _proof_valid(c, turn, env, grant, observation=observation):
                denied_turns.update(path | {key})
                return False
            path.add(key)
            if 'ordinary_followup_source' not in env:
                break
            binding = _mapping(env['ordinary_followup_source'])
            prior_id = binding.get('turn_id')
            if not isinstance(prior_id, str):
                denied_turns.update(path)
                return False
            prior = c.execute("""SELECT * FROM tutor_turn WHERE turn_id=? AND child_id=?
                                  AND session_id=? AND subject=?""",
                              (prior_id, child_id, turn['session_id'], turn['subject'])).fetchone()
            if not prior or _tutor_version(prior) != binding.get('source_sha256'):
                denied_turns.update(path)
                return False
            turn = prior
        trusted_turns.update(path)
        return True

    def current(row):
        # The verifier grows its visited set before checking the entire chain.
        # Only publish a fully validated chain to this SQLite snapshot's cache.
        note_id = row['note_id']
        if note_id in valid:
            return True
        if note_id in invalid:
            return False
        try:
            parents = json.loads(row['consulted_json'])
            if not isinstance(parents,list) or any(not isinstance(p,str) or p in invalid for p in parents):
                invalid.add(note_id)
                return False
            # Most records follow their parents in insertion order. Seed only
            # direct verified parents instead of copying the entire history.
            checked = {p for p in parents if p in valid}
            if not teaching_notes._current(c, child_id, note_id, grant['consent_sha256'], checked):
                invalid.add(note_id)
                return False
            for key in checked - valid:
                source_note = row if key == note_id else teaching_notes._record(c, child_id, key)
                if source_note['source_kind'] != 'tutor':
                    continue
                source = c.execute('SELECT * FROM tutor_turn WHERE turn_id=? AND child_id=?',
                                   (source_note['source_id'], child_id)).fetchone()
                if not source:
                    return False
                env = _obj(source['output_envelope_json'])
                # Legacy note-only records have no linked request. They can
                # still supply an observation, never a signed attempt.
                if 'request_id' in env and not authorized(source, observation=True):
                    invalid.update((key, note_id))
                    return False
        except (ValueError, TypeError, KeyError):
            invalid.add(note_id)
            return False
        valid.update(checked)
        return True

    notes = {}
    own_notes = {}
    for row in c.execute("""SELECT n.* FROM lesson_teaching_note n JOIN daily_session s
        ON s.session_id=n.session_id AND s.child_id=n.child_id
        WHERE n.child_id=? AND (? IS NULL OR n.subject=?) AND (? IS NULL OR n.session_id=? OR
             n.note_id IN (SELECT value FROM json_each(?))) ORDER BY n.rowid""",
             (child_id, subject, subject,session_id,session_id,json.dumps(list(target_ids)))):
        try:
            if not row['is_pending'] or not current(row):
                continue
            view = teaching_notes._view(row, c)
            if row['source_kind'] == 'tutor':
                source = c.execute('SELECT question,created_at,output_envelope_json FROM tutor_turn WHERE turn_id=?',
                                   (row['source_id'],)).fetchone()
                at, words = source[1], source[0]
                has_receipt = not {'guided_practice_result', 'independent_practice_result'}.isdisjoint(_obj(source[2]))
            else:
                if 'mistake_learning_action' not in tables:
                    continue
                source = c.execute('SELECT updated_at FROM mistake_learning_action WHERE client_action_id=?',
                                   (row['source_id'],)).fetchone()
                at, words, has_receipt = source[0], view['observed'], False
            # Preserve legitimate observations after the learner subsequently
            # improves. A later correction of the original observation does
            # invalidate it, including when a frozen report is read again.
            if row['superseded_by']:
                successor = teaching_notes._record(c, child_id, row['superseded_by'])
                if not successor or not current(successor):
                    continue
                amended = teaching_notes._source(c,child_id,successor['session_id'],successor['subject'],
                                                 successor['source_kind'],successor['source_id'])
                changed_words = teaching_notes._student_words(c,successor['source_kind'],successor['source_id'],
                                                               child_id,successor['session_id'],amended[2])
                if (json.loads(successor['consulted_json']) == [row['note_id']]
                        and teaching_notes._corrected(changed_words)):
                    continue
            notes[row['note_id']] = (row,view)
            if row['tutor_turn_id']:
                own_notes[row['tutor_turn_id']] = (row,view)
            if not has_receipt:
                help_reported = bool(_current_help_disclosure({'1': words}))
                yield _Event(row['subject'], view['topic'], None, row['session_id'], at, 'note:'+row['note_id'],
                             _digest([row['source_hash'], view]), None, 'assisted' if help_reported else 'observed',
                             next_check=view['next_check'], correction_reported=_reported_correction(words), note_ids=(row['note_id'],))
        except (ValueError, TypeError, KeyError):
            continue
    for row in replies:
        env = _obj(row['output_envelope_json'])
        guided = 'guided_practice_result' in env
        if guided and 'independent_practice_result' in env:
            continue
        receipt = _mapping(env.get('guided_practice_result' if guided else 'independent_practice_result'))
        binding = _mapping(env.get('ordinary_followup_source'))
        prior_id = binding.get('turn_id')
        if (not isinstance(prior_id,str) or not prior_id or receipt.get('source_turn_id') != prior_id or receipt.get('mastery_update_allowed') is not False
                or not authorized(row)):
            continue
        prior = c.execute("""SELECT * FROM tutor_turn WHERE turn_id=? AND child_id=? AND session_id=? AND subject=?
            AND status='completed' AND safety_status='passed' AND ocr_confirmation_id IS NULL""",
                          (prior_id, child_id, row['session_id'], row['subject'])).fetchone()
        if not prior or _tutor_version(prior) != binding.get('source_sha256'):
            continue
        opening = _obj(prior['output_envelope_json'])
        target_id = opening.get('guided_target_note' if guided else 'practice_target_note')
        target = notes.get(target_id) if isinstance(target_id,str) else None
        own = own_notes.get(row['turn_id'])
        if guided and (not target or target_id not in consulted(opening) or target_id not in consulted(env)
                       or receipt.get('next_review_at')):
            continue
        if (not (target or own) or opening.get('teaching_move') != ('guided_attempt' if guided else 'independent_attempt')
                or not authorized(prior)):
            continue
        if any(key not in notes for key in [*consulted(env), *consulted(opening)]):
            continue
        note, view = target or own
        if note['subject'] != row['subject']:
            continue
        status = receipt.get('status')
        if status == 'no_attempt':
            continue
        if status == 'correct' and receipt.get('confidence') == 'high':
            result = 'assisted' if _current_help_disclosure({'1': row['question']}) else (
                'guided_correct' if guided else 'independent_correct')
        elif status in ('assisted', 'incorrect', 'partial') and receipt.get('confidence') in ('medium','high'):
            result = 'assisted' if _current_help_disclosure({'1': row['question']}) else status
        else:
            result = 'uncertain'
        delayed = False
        previous_due = None
        if not guided and target and target[0]['tutor_turn_id']:
            earlier = c.execute("SELECT * FROM tutor_turn WHERE turn_id=? AND child_id=? AND subject=?",
                                (target[0]['tutor_turn_id'],child_id,row['subject'])).fetchone()
            earlier_env = _obj(earlier['output_envelope_json']) if earlier else {}
            earlier_result = _mapping(earlier_env.get('independent_practice_result'))
            previous_due = _moment(earlier_result.get('next_review_at'),stored=True)
            if (earlier_result.get('status') == 'correct' and earlier_result.get('confidence') == 'high'
                    and isinstance(earlier_result.get('source_turn_id'),str) and previous_due
                    and not _current_help_disclosure({'1': earlier['question']})
                    and earlier_result.get('mastery_update_allowed') is False
                    and earlier_result['source_turn_id'] == _mapping(earlier_env.get('ordinary_followup_source')).get('turn_id')
                    and authorized(earlier)):
                old_task = c.execute("SELECT * FROM tutor_turn WHERE turn_id=? AND child_id=? AND session_id=? AND subject=?",
                    (earlier_result.get('source_turn_id'),child_id,earlier['session_id'],row['subject'])).fetchone()
                actual_at = _moment(row['created_at'],stored=True)
                delayed = bool(actual_at and previous_due <= actual_at and old_task and old_task['answer'] and
                    _obj(old_task['output_envelope_json']).get('teaching_move') == 'independent_attempt' and authorized(old_task) and
                    _tutor_version(old_task) == _mapping(earlier_env.get('ordinary_followup_source')).get('source_sha256')
                    and _tutor_task_identity(old_task['answer']) != _tutor_task_identity(prior['answer']))
        # Tie the outcome to the task actually shown, never an old note's
        # description of a different move. Expose no learner text here.
        method = ''
        if guided:
            board = _mapping(_mapping(opening.get('result')).get('blackboard'))
            kinds = {b['kind'] for s in board.get('segments') or [] if isinstance(s, dict)
                     for b in s.get('blocks') or [] if isinstance(b,dict) and isinstance(b.get('kind'),str)}
            method = next((k for k in ('table','relation','diagram','formula') if k in kinds), 'demonstration')
        yield _Event(row['subject'], view['topic'], None, row['session_id'], row['created_at'],
                     'tutor:'+row['turn_id'], _digest([_tutor_version(row), note['source_hash'], view]),
                     _tutor_task_identity(prior['answer']), result, view['next_check'],
                     receipt.get('next_review_at') if result == 'independent_correct' else '',
                     delayed, _reported_correction(row['question']),
                     method,
                     tuple(dict.fromkeys(n[0]['note_id'] for n in (target,own) if n)),
                     judged=status if receipt.get('confidence')=='high' and status in ('correct','incorrect','partial') else '')


def _formal(c, child, subject, ending, session_id, projections):
    from .learning_grade_scope import allows_learning_grade
    from .learning_obligations import NEW_TRANSFER_STAGES, project_child_mastery_evidence
    from .teaching_context import _source as approved_node
    # Fetch this session's actual prompts once. The grading service still checks
    # cross-session exposures, withdrawals and delayed antecedents for each score.
    rows = c.execute("""SELECT e.evidence_id,e.session_id,e.knowledge_node_id,i.prompt,i.diagnostic_item_id
        FROM learning_evidence e JOIN daily_session s ON s.session_id=e.session_id AND s.child_id=e.child_id
        JOIN knowledge_node n USING(knowledge_node_id)
        LEFT JOIN diagnostic_attempt d ON d.evidence_id=e.evidence_id AND d.child_id=e.child_id
        LEFT JOIN mistake_attempt m ON m.evidence_id=e.evidence_id AND m.child_id=e.child_id
        JOIN diagnostic_item i ON i.diagnostic_item_id=coalesce(d.diagnostic_item_id,m.diagnostic_item_id)
        WHERE e.child_id=? AND (? IS NULL OR e.session_id=?) AND (? IS NULL OR n.subject=?)""",
        (child['child_id'],session_id,session_id,subject,subject))
    scoped = {row['evidence_id']:row for row in rows}
    if not scoped:
        return
    nodes = {row['knowledge_node_id'] for row in scoped.values()}
    # Use the same scoring, question identity, retraction and exposure rules as
    # the mastery service instead of trusting denormalized mastery percentages.
    if projections is None:
        projections = project_child_mastery_evidence(c, child['child_id'], as_of=ending.isoformat())
    for key, projection in projections.items():
        if key not in nodes:
            continue
        node = c.execute("SELECT * FROM knowledge_node WHERE knowledge_node_id=? AND status='active'", (key,)).fetchone()
        if (not node or subject and node['subject'] != subject
                or not allows_learning_grade(child['grade'], node['grade_band'], node['track'])
                or not approved_node(c, child, node, datetime.now(timezone.utc))[0]):
            continue
        evidence = {e['evidence_id']: e for e in projection['effective_evidence']}
        for e in evidence.values():
            row = scoped.get(e['evidence_id'])
            if not row or e['diagnostic_item_id'] != row['diagnostic_item_id']:
                continue
            status = 'assisted' if e['hint_level'] or e.get('independence_reason') in {
                'reported_hint', 'tutor_assistance_within_24h'} else _result(e['correctness'], e['independent'])
            due = _moment(e['review_due_at'], stored=True)
            occurred = _moment(e['occurred_at'], stored=True)
            previous = evidence.get(e['review_source_evidence_id'])
            delayed = bool(due and occurred and due <= occurred and previous and previous['independent']
                           and previous['correctness']==1 and previous['question_identity']
                           and e['question_identity'] != previous['question_identity'])
            yield _Event(node['subject'], node['title'], key, row['session_id'], e['occurred_at'], 'formal:'+e['evidence_id'],
                         _digest([e, node['knowledge_version']]), _identity(row['prompt']), status,
                         due=projection['next_review_at'], tested_after_due=delayed,
                         qualified_transfer=e['stage'] in NEW_TRANSFER_STAGES,
                         judged=('correct' if e['correctness']==1 else 'incorrect' if e['correctness']==0 else
                                 'partial' if e['correctness'] is not None else ''))


def _result(score, independent):
    if score is None:
        return 'uncertain'
    if score < 1:
        return 'partial' if score > 0 else 'incorrect'
    return 'independent_correct' if independent else 'observed'


def _courses(c, child, subject, session_id):
    from . import proactive_plan as plans, proactive_practice as practice
    checked = {}
    for row in c.execute("""SELECT i.*,p.subject,p.grade,p.semester,p.edition,p.selection_version,p.source_hash,
             d.completed_at,d.review_json,d.goals_json FROM proactive_practice_item i
             JOIN proactive_plan p ON i.plan_id=p.plan_id AND p.child_id=i.child_id
             JOIN proactive_plan_day d ON d.plan_id=i.plan_id AND d.day_number=i.day_number
             JOIN daily_session s ON s.session_id=i.submit_session AND s.child_id=i.child_id
             WHERE i.child_id=? AND (? IS NULL OR p.subject=?) AND p.grade=? AND i.submit_key IS NOT NULL
             AND (? IS NULL OR i.submit_session=?) AND i.judgement IN ('correct','incorrect','partial','uncertain')
             AND (i.independent IN (0,1) OR i.independent IS NULL)""",
             (child['child_id'],subject,subject,child['grade'],session_id,session_id)):
        key = row['plan_id']
        if key not in checked:
            try:
                goals, _, revision = plans._inventory(c, child['child_id'],row['grade'],row['subject'],row['semester'],row['edition'])
                selection = plans._selection(c, child['child_id'],row['subject'],row['semester'],row['grade'])
                same_selection = row['selection_version'] is None or (
                    selection and selection[:2] == (row['edition'],row['selection_version']) and selection[2])
                selection_hash = selection[2] if row['selection_version'] is not None and selection else None
                checked[key] = {g['node_id']: g['title'] for g in goals if g['cloud_eligible']} if (
                    same_selection and plans._hash([revision,selection_hash]) == row['source_hash']) else {}
            except (ValueError, KeyError, TypeError):
                checked[key] = {}
        title = checked[key].get(row['node_id'])
        if not title or not row['answer'] or not row['submit_hash']:
            continue
        try:
            if not any(g.get('node_id') == row['node_id'] and g.get('title') == title
                       for g in json.loads(row['goals_json']) + json.loads(row['review_json'])):
                continue
        except (TypeError, ValueError, AttributeError):
            continue
        validation = _mapping(_obj(row['validation_json']).get('answer_check'))
        digest = practice.saved_answer_hash(row, validation)
        if digest != row['submit_hash'] or validation.get('method') not in ('local_exact', 'two_assessments'):
            continue
        if row['artifact_ref']:
            # Historical readback requires the captured exercise's own surviving
            # binding, never a fresh capture and never an unrelated whole page.
            capture = c.execute("""SELECT pc.digest,a.details_json FROM proactive_practice_capture pc
                   JOIN capture_artifact a ON a.artifact_id=pc.artifact_id AND a.child_id=pc.child_id
                   AND a.session_id=pc.session_id WHERE pc.artifact_id=? AND pc.item_id=? AND pc.session_id=?
                   AND pc.child_id=? AND a.artifact_type='course_practice_ocr' AND a.local_path IS NULL""",
                   (row['artifact_ref'],row['item_id'],row['submit_session'],row['child_id'])).fetchone()
            if not capture or _mapping(_obj(capture[1]).get('local_pipeline')).get('image_sha256') != capture[0]:
                continue
        independent = practice.answer_independence(row)
        result = 'assisted' if independent is False else row['judgement']
        if result == 'correct':
            result = 'independent_correct' if independent else 'correct_unconfirmed'
        at = validation.get('submitted_at') or row['completed_at']
        yield _Event(row['subject'], title, row['node_id'], row['submit_session'], at,
                     'course:'+row['item_id'], _digest([digest, validation, row['judgement'],row['source_hash']]),
                     _identity(row['question']), result, judged=row['judgement'])


def _notebook(c, child, subject, tables, session_id):
    from .mistake_graph_study import independently_sourced_practice, practice_graph_is_stale, practice_graph_target, study_targets
    from .mistake_learning import _source as notebook_source, _hash as graph_hash, graph_version_from_reader
    from .teaching_context import _source as approved_node
    child_id = child['child_id']
    version = None

    def live_graph(payload):
        nonlocal version
        graph = _obj(payload)
        if not graph or not graph.get('graph_version'):
            return {}
        if version is None:
            version = graph_version_from_reader(getattr(c,'learner_graph_version_reader',None), c) or ''
        if not version or graph.get('graph_version') != version or graph.get('status') != 'matched':
            return {}
        try:
            return graph if study_targets(graph) else {}
        except (TypeError, KeyError, AttributeError):
            return {}

    def node_identity(key, title, subject_name):
        if not isinstance(key, str) or not key or not isinstance(title, str):
            return None
        if 'kg_node' in tables:
            mapped = c.execute("""SELECT * FROM kg_node WHERE canonical_key=?""",(key,)).fetchone()
            if mapped:
                scope = _obj(mapped['scope_json'])
                if key.startswith('starter:'):
                    if not {'knowledge_node', 'knowledge_source'} <= tables:
                        return None
                    original = c.execute("""SELECT * FROM knowledge_node WHERE code=? AND grade_band=? AND subject=?
                            AND title=? AND track='school' AND status='active' AND source_ref=?""",
                            (key.removeprefix('starter:'), child['grade'], subject_name, title, mapped['source_ref'])).fetchone()
                    if not original or not approved_node(c, child, original, datetime.now(timezone.utc))[0]:
                        return None
                if (mapped['title'] == title and mapped['status'] == 'active' and mapped['node_type'] == 'knowledge_point'
                        and mapped['review_status'] == 'approved' and scope.get('subject') == subject_name
                        and mapped['license_boundary'] in ('official_standard', 'project_curated_local')
                        and scope.get('track') == 'school' and scope.get('child_id') in (None, child_id)
                        and scope.get('grade') == child['grade']):
                    return mapped['node_id']
                return None
        if key.startswith(('starter:', 'catalog-atom:')):
            return None
        return key

    if {'parent_assisted_page','parent_assisted_page_question','mistake_learning_card'} <= tables:
        for r in c.execute("""SELECT m.*,p.page_id,q.provenance FROM parent_assisted_page p
                JOIN parent_assisted_page_question q ON q.page_id=p.page_id AND q.child_id=p.child_id
                JOIN mistake_learning_card m ON m.mistake_id=q.mistake_id AND m.child_id=p.child_id
                AND m.session_id=p.session_id JOIN daily_session s ON s.session_id=p.session_id AND s.child_id=p.child_id
                WHERE p.child_id=? AND m.status='active' AND m.source_type='parent_assisted_page'
                AND p.subject=m.subject AND (? IS NULL OR m.subject=?) AND (? IS NULL OR p.session_id=?)""",
                (child_id,subject,subject,session_id,session_id)):
            title, node, graph = r['title'], None, {}
            if 'mistake_learning_state' in tables:
                learned = c.execute('SELECT source_revision,graph_json FROM mistake_learning_state WHERE child_id=? AND mistake_id=?',
                                    (child_id,r['mistake_id'])).fetchone()
                if learned and learned['source_revision'] == notebook_source(c,child_id,r['mistake_id'])[1]:
                    graph = live_graph(learned['graph_json'])
                    main = next((t for t in study_targets(graph) if t['kind']=='primary'),None)
                    if main:
                        title, node = main['title'], node_identity(main['key'],main['title'],r['subject'])
                        if not node:
                            continue
            yield _Event(r['subject'], title, node, r['session_id'], r['created_at'], 'paper:'+r['mistake_id'],
                         _digest([r['source_revision'],r['page_id'],r['provenance'],r['prompt_summary'],graph]),
                         _identity(r['prompt_summary']), 'assisted')
    if 'mistake_learning_item' not in tables:
        return
    for r in c.execute("""SELECT i.*,t.session_id,a.client_action_id,a.provider_json,m.graph_json,u.text AS response FROM mistake_learning_item i
          JOIN mistake_learning_state m ON m.mistake_id=i.mistake_id AND m.child_id=i.child_id AND m.source_revision=i.source_revision
          JOIN mistake_learning_turn t ON t.practice_item_id=i.practice_item_id AND t.child_id=i.child_id
          AND t.source_revision=i.source_revision AND t.mistake_id=i.mistake_id AND t.role='assistant' AND t.kind='feedback'
          JOIN mistake_learning_turn u ON u.client_action_id=t.client_action_id AND u.role='user' AND u.kind='answer'
          AND u.child_id=i.child_id AND u.session_id=t.session_id AND u.practice_item_id=i.practice_item_id
          AND u.mistake_id=i.mistake_id AND u.source_revision=i.source_revision
          JOIN mistake_learning_action a ON a.client_action_id=t.client_action_id AND a.session_id=t.session_id
          AND a.child_id=i.child_id AND a.mistake_id=i.mistake_id AND a.source_revision=i.source_revision
          AND a.status='completed' AND a.operation='answer' JOIN daily_session s ON s.session_id=a.session_id
          AND s.child_id=i.child_id WHERE i.child_id=? AND i.answered_at IS NOT NULL AND (? IS NULL OR t.session_id=?)""",
          (child_id,session_id,session_id)):
        try:
            source, revision = notebook_source(c, child_id, r['mistake_id'])
        except (ValueError, KeyError, TypeError):
            continue
        if revision != r['source_revision'] or subject and source['subject'] != subject:
            continue
        validation = _obj(r['validation_json'])
        title, node, graph_revision = source['title'], None, None
        if validation.get('graph_target') or not independently_sourced_practice(r):
            # The stored model match is not the current graph. The runtime
            # carries the same live graph-version reader as the notebook.
            graph = live_graph(r['graph_json'])
            if not graph:
                continue
            graph_revision = graph_hash(graph)
            if practice_graph_is_stale(r,graph_revision,graph):
                continue
            target = practice_graph_target(r, graph_revision, graph)
            if target:
                title = target['title']
                node = node_identity(validation['graph_target']['key'],title,source['subject'])
                if not node:
                    continue
        judgment = _obj(r['feedback_json']).get('judgement', 'uncertain')
        if judgment not in {'correct','incorrect','partial','uncertain'}:
            continue
        actual_grade = judgment
        if r['help_count'] or _current_help_disclosure({'1': r['response']}):
            judgment = 'assisted'
        elif judgment == 'correct':
            judgment = 'independent_correct' if r['attempts'] == 1 else 'observed'
        yield _Event(source['subject'], title, node, r['session_id'], r['answered_at'],
                     'notebook:'+r['practice_item_id'], _digest([revision,graph_revision,r['feedback_json'],r['attempts'],r['help_count']]),
                     _identity(r['question']), judgment, correction_reported=_reported_correction(r['response']), judged=actual_grade)


_DIFFICULT = frozenset(('incorrect', 'partial', 'assisted'))


def _change(checked, simultaneous):
    """Compare actual attempts. A late date alone says nothing about recall."""
    if not checked:
        return 'no_judgment'
    if len(simultaneous) > 1:
        return 'mixed_together'
    now = checked[-1]
    if now.result == 'correct_unconfirmed':
        return 'unknown_support'
    if now.result == 'guided_correct':
        return 'guided_step'
    day = family_time(_moment(now.at, stored=True)).date()
    # Do not establish sequence from the row order of one paper submission.
    prior = [e for e in checked if _moment(e.at, stored=True) < _moment(now.at, stored=True)
             and e.result not in ('correct_unconfirmed', 'guided_correct')]
    last = prior[-1] if prior else None
    if last and len({e.result for e in prior if _moment(e.at,stored=True)==_moment(last.at,stored=True)}) > 1:
        last = None
    different = bool(last and now.task and last.task and last.task != now.task)
    later_day = bool(last and family_time(_moment(last.at, stored=True)).date() < day)
    if now.result in _DIFFICULT:
        if now.tested_after_due or (different and later_day and last.result == 'independent_correct'):
            return 'delayed_difficulty'
        if last and last.result in _DIFFICULT and (different or last.session != now.session):
            return 'repeated_difficulty'
        return 'needs_support'
    if now.qualified_transfer:
        return 'transfer_success'
    if now.tested_after_due:
        return 'delayed_success'
    if last and last.result in _DIFFICULT:
        return 'independent_after_help' if last.result == 'assisted' else 'independent_after_error'
    return 'independent_now'


def _summarize(events):
    events = sorted(events, key=lambda e: (_moment(e.at, stored=True), e.ref))
    counts = Counter(e.result for e in events)
    last = events[-1]
    # A later observational note does not cancel a real reply to a task.
    checked = [e for e in events if e.result not in ('observed', 'uncertain')]
    decisive = checked[-1] if checked else last
    due_time = _moment(decisive.due,stored=True)
    positives = [e for e in checked if e.result == 'independent_correct']
    distinct = {e.task for e in positives if e.task}
    needs_help = any(e.result in {'assisted','incorrect','partial'} for e in checked)
    # A later setback reopens the question. Historical successes remain in
    # the counts but cannot keep the current retention/transfer badges lit.
    last_setback = max((_moment(e.at,stored=True) for e in checked if e.result in _DIFFICULT), default=None)
    current = [e for e in positives if not last_setback or _moment(e.at,stored=True) > last_setback]
    retained = any(e.tested_after_due for e in current)
    supported_or_wrong = [i for i,e in enumerate(checked) if e.result in {'assisted','incorrect','partial'}]
    new_independent = {e.task for e in checked[(supported_or_wrong[-1]+1 if supported_or_wrong else 0):]
                       if e.result == 'independent_correct' and e.task}
    if retained and decisive.result == 'independent_correct' and decisive.tested_after_due:
        state = 'delayed_correct'
    elif positives and needs_help and len(new_independent) < 2:
        state = 'mixed'
    elif len(distinct) >= 2:
        state = 'independent_repeated'
    elif positives:
        state = 'independent_once'
    elif decisive.result == 'assisted':
        state = 'assisted'
    elif decisive.result in ('incorrect','partial','correct_unconfirmed'):
        state = 'needs_probe'
    else:
        state = 'observed_only'
    if decisive.result == 'guided_correct':
        state, action = 'assisted', 'vary'
        due_time = None
    elif decisive.result == 'assisted':
        action = 'scaffold'
    elif decisive.result in ('incorrect','partial','correct_unconfirmed'):
        action = 'probe'
    elif decisive.result == 'independent_correct':
        action = 'delayed_review' if due_time or retained or len(distinct) > 1 else 'vary'
    else:
        action = 'probe' if last.next_check else 'observe'
    # Legacy course rows timestamp the whole submitted sheet together. If
    # outcomes disagree at that instant, their UUID order proves no sequence.
    simultaneous = {e.result for e in checked if _moment(e.at, stored=True) == _moment(decisive.at, stored=True)}
    if len(simultaneous) > 1:
        action = 'probe'
        if 'independent_correct' in simultaneous:
            state = 'mixed'
    signal = _change(checked, simultaneous)
    if signal in ('delayed_difficulty', 'repeated_difficulty'):
        action = 'probe'
    labels = [('independent_correct','独立答对'), ('guided_correct','跟着示范答对'), ('correct_unconfirmed','答对，独立性待核对'),
              ('assisted','在帮助下作答'), ('incorrect','作答有误'),
              ('partial','完成部分要求'), ('uncertain','尚不能判定'), ('observed','只记录到学习过程')]
    graded = Counter(e.judged for e in events)
    assisted_grades = Counter(e.judged for e in events if e.result == 'assisted')
    summary = '；'.join(f'{label} {counts[key]} 次' for key, label in labels if counts[key]) + '。'
    if assisted_grades['correct'] or assisted_grades['incorrect'] or assisted_grades['partial']:
        details = [('correct','答对'),('incorrect','答错'),('partial','部分答对')]
        summary += '受助作答中，'+'、'.join(f'{label} {assisted_grades[k]} 次' for k,label in details if assisted_grades[k])+'。'
    if state == 'mixed':
        summary += '不同任务或不同轮次的表现有差别，还要用新题核对。'
    if retained:
        summary += '隔后换题曾独立答对。'
    evidence_scope = ('mixed_observations' if state=='mixed' else
                      'due_retest' if retained else 'multiple_tasks' if len(distinct)>1 else
                      'single_independent_task' if positives else 'process_and_support_only')
    note_ids = list(dict.fromkeys(key for e in events for key in e.note_ids))
    strategies = [{'method': e.linked_method, 'subsequent_result': e.result, 'ref': e.ref}
                  for e in events if e.linked_method and e.result != 'observed']
    return {
        'subject': last.subject, 'topic': last.topic, 'node_id': next((e.node for e in events if e.node), None),
        'state': state, 'evidence_scope':evidence_scope, 'next_action': action, 'action_summary': ACTIONS[action],
        'summary': summary, 'next_probe': (decisive.next_check or ACTIONS[action]) if action in ('probe','scaffold')
                                         else ACTIONS[action],
        'counts': {**{k: counts[k] for k,_ in labels}, 'distinct_tasks':len({e.task for e in events if e.task}),
                   'distinct_days':len({family_time(_moment(e.at, stored=True)).date() for e in events}),
                   'independent_distinct_tasks':len(distinct), 'graded_correct':graded['correct'],
                   'graded_incorrect':graded['incorrect'], 'graded_partial':graded['partial'],
                   'assisted_correct':assisted_grades['correct'], 'assisted_incorrect':assisted_grades['incorrect'],
                   'assisted_partial':assisted_grades['partial'],
                   'reported_self_correction':sum(e.correction_reported for e in events)},
        'independence': 'observed' if positives else 'not_demonstrated',
        'retention': 'observed_on_due_new_task' if retained else 'unverified',
        'transfer': 'observed_on_qualified_transfer' if any(e.qualified_transfer for e in current) else 'unverified',
        'signal': signal, 'last_checked': [e.ref for e in checked if _moment(e.at, stored=True)==_moment(decisive.at,stored=True)],
        'difficulty_observed': bool(simultaneous & _DIFFICULT),
        'evidence_refs':[e.ref for e in events], 'note_ids':note_ids,
        'method_observations': strategies[-3:], 'causal_method_effect_verified':False,
        'last_at': _moment(last.at, stored=True).isoformat(),
        'next_review_at': due_time.isoformat() if due_time and len(simultaneous) < 2 else None, 'mastery_claim_allowed':False,
        'source_version': _digest([signal, action, [(e.ref,e.revision,e.result,e.task,e.due,e.at,e.session,
                                 e.tested_after_due,e.qualified_transfer) for e in events]]),
    }


def _prerequisites(c, child, skills, tables):
    """Suggest a prerequisite probe only when both relation and difficulties have evidence."""
    from .teaching_context import _source as approved_source

    by_node = {s['node_id']:s for s in skills if s['node_id']}
    for skill in skills:
        skill['prerequisite_probes'] = []
        if not skill['node_id'] or not skill['difficulty_observed'] or skill['next_action'] not in ('scaffold','probe'):
            continue
        candidates = []
        if 'knowledge_edge' in tables:
            for edge in c.execute("""SELECT * FROM knowledge_edge WHERE target_node_id=?
                    AND relation_type='prerequisite_of' AND status='active' ORDER BY edge_id""", (skill['node_id'],)):
                allowed, revision = approved_source(c, {'child_id':child}, edge, datetime.now(timezone.utc))
                if allowed:
                    candidates.append((edge['source_node_id'],edge['edge_id'],_digest(revision)))
        if 'kg_edge' in tables:
            candidates.extend(c.execute("""SELECT source_node_id,edge_id,version_label FROM kg_edge
                WHERE target_node_id=? AND relation_type='prerequisite_of' AND review_status='approved'
                ORDER BY edge_id""",(skill['node_id'],)))
        for parent, edge, revision in candidates:
            earlier = by_node.get(parent)
            if (earlier and earlier is not skill and earlier['difficulty_observed'] and
                    earlier['subject']==skill['subject'] and earlier['next_action'] in ('scaffold','probe')):
                skill['prerequisite_probes'].append({
                    'node_id':parent,'topic':earlier['topic'],'relation_ref':edge,'relation_version':revision,
                    'evidence_refs':earlier['evidence_refs'],'basis_version':earlier['source_version'],
                    'status':'hypothesis_to_check'})
        if skill['prerequisite_probes']:
            earlier = skill['prerequisite_probes'][0]
            skill['next_probe'] = f'先用一道短题单独核对「{earlier["topic"]}」，再回到当前任务查看是否仍卡住。'
            skill['source_version'] = _digest([skill['source_version'],skill['prerequisite_probes']])


def project_learner_state(c, *, child_id, subject=None, session_id=None, since=None, as_of=None,
                          _formal_projections=None, compare_history=False, _course_goals=()):
    """Read one coherent SQLite snapshot, without starting or changing a lesson.

    Bounds apply to actual observation times, including a historical report on
    closed sessions. Rights and withdrawals are always evaluated at read time.
    Callers may compare a single skill's source_version at dispatch and save.
    Internal dashboard callers can pass formal projections they just qualified
    for this child at the same as_of within their current read transaction.
    """
    begin = _moment(since)
    end = _moment(as_of) or datetime.now(timezone.utc)
    row_factory = c.row_factory
    if row_factory is None:
        c.row_factory = sqlite3.Row
    own_read = not c.in_transaction
    try:
        if own_read:
            c.execute('BEGIN')
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        events = []
        scoped = set()
        compare = bool(compare_history and session_id and begin)
        source_session = None if compare else session_id
        history_end = begin
        if compare and 'daily_session' in tables:
            requested = c.execute('SELECT started_at FROM daily_session WHERE session_id=? AND child_id=?',
                                  (session_id,child_id)).fetchone()
            started = _moment(requested[0],stored=True) if requested else None
            if started and started <= end:
                history_end = max(begin, started)
        child = None
        if {'child_profile','daily_session','deletion_job'} <= tables:
            child = c.execute("""SELECT * FROM child_profile p WHERE child_id=? AND status='active'
              AND NOT EXISTS(SELECT 1 FROM deletion_job d WHERE d.child_id=p.child_id AND target_type='child_scope'
              AND status!='completed' AND scope IN ('learning','tutor','knowledge','media','all_history'))""",
                              (child_id,)).fetchone()
        if child:
            sources = []
            if {'lesson_teaching_note','tutor_turn','model_call','privacy_preference','consent_record'} <= tables:
                sources.append(_teaching(c, child_id, subject, tables, source_session))
            if {'learning_evidence','knowledge_node','diagnostic_attempt','mistake_attempt'} <= tables:
                sources.append(_formal(c, child, subject, end, source_session, _formal_projections))
            if {'proactive_plan','proactive_plan_day','proactive_practice_item'} <= tables:
                sources.append(_courses(c, child, subject, source_session))
            sources.append(_notebook(c, child, subject, tables, source_session))
            for source in sources:
                for e in source:
                    at = _moment(e.at, stored=True)
                    if not at or at > end or not e.topic:
                        continue
                    if (not begin or begin <= at) and (session_id is None or e.session == session_id):
                        scoped.add(e.ref)
                        events.append(e)
                    elif compare and at < history_end:
                        events.append(e)
        from .learner_skill_identity import SkillIndex
        by_subject = defaultdict(list)
        for e in events:
            by_subject[e.subject].append(e)
        grouped = defaultdict(dict)
        routed = {}
        for name, observations in by_subject.items():
            index = SkillIndex(c, tables, child, name, observations, _course_goals if name == subject else ())
            for e in observations:
                key, goal, revision = index.bind(e)
                if revision:
                    e.revision = _digest([e.revision, revision])
                grouped[name, key][e.ref] = e
                routed[name, key] = goal
        skills = []
        for group_key, group in grouped.items():
            selected = [e for e in group.values() if e.ref in scoped]
            if not selected:
                continue
            skill = _summarize(selected)
            if _course_goals:
                skill['matched_course_goal'] = routed[group_key]
            # Compare the requested session to earlier work (including a
            # morning session on the same day). Never add it to today's count.
            if compare and len(group) > len(selected) and skill['last_checked']:
                timeline = _summarize(group.values())
                skill.update(signal=timeline['signal'], next_action=timeline['next_action'],
                             action_summary=timeline['action_summary'], next_probe=timeline['next_probe'],
                             source_version=_digest([skill['source_version'], timeline['source_version']]))
            skills.append(skill)
        skills.sort(key=lambda s: (s['last_at'],s['subject'],s['topic']), reverse=True)
        _prerequisites(c, child_id, skills, tables)
        if own_read:
            c.commit()  # Finish a read-only snapshot without invalidating the caller's open SELECT cursor.
        return {'version':VERSION, 'skills':skills,
                'source_version':_digest([VERSION, child_id, subject, session_id, skills]),
                'mastery_update_allowed':False, 'cloud_transmission_allowed':False}
    finally:
        if own_read and c.in_transaction:
            c.rollback()
        if row_factory is None:
            c.row_factory = None
