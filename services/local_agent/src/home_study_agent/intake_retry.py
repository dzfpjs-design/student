"""Retry only a proven local rollback of the immediately preceding school intake."""
import hashlib
import json
import re

from .agent_runtime import AgentRuntimeStore

RETRY = 'school_intake_retry_v1'
ROLLED_BACK = 'school_intake_rollback_v1'
STATES = ('check_in', 'classroom_recall', 'homework_capture')
UNAVAILABLE = '没找到刚才可以安全重试的录入，这次没有再写入。可以先核对刚才请求。'
CHANGED = '刚才的录入回执和当前记录不一致，我没有重写。请先核对现在的记录。'
ACKNOWLEDGED = 'school_intake_receipt_v1'


def request_kind(text):
    words = re.sub(r'[\s，,。！!、]', '', text)
    match = re.fullmatch(
        r'(?:请)?(?:帮我|替我)?(?:再试(?:一次|一下|一遍)?|重试(?:一下|一次)?|重新(?:保存|录入|记下)|再保存(?:一次|一下)?)'
        r'(?:刚才|上一条|上次)?(?:的)?(作业|课堂回顾|课堂内容|课堂记录|录入|请求)?(?:吧)?', words)
    if match:
        return {'作业': 'homework', '课堂回顾': 'recall', '课堂内容': 'recall', '课堂记录': 'recall'}.get(match[1], 'either')


def _row(c, turn):
    return c.execute("""SELECT t.agent_turn_id, t.child_id, t.session_id, t.transcript, t.client_action_id,
        t.intent,t.action_json,t.tool_status,t.tool_error_code,p.plan_id,p.status AS plan_status,p.context_manifest_json,
        s.step_id, s.status AS step_status, s.capability_name, s.idempotency_key, s.arguments_json,
        s.result_json, s.error_code, a.snapshot_json, a.pending_json, a.arrival_id
        FROM agent_turn t JOIN agent_plan p ON p.agent_turn_id=t.agent_turn_id
        AND p.child_id=t.child_id AND p.session_id=t.session_id
        JOIN agent_step s ON s.plan_id=p.plan_id AND s.step_index=0 AND s.execution_location='server'
        JOIN learning_input_arrival a ON a.child_id=t.child_id AND a.session_id=t.session_id
        AND a.client_action_id=t.client_action_id AND a.utterance=t.transcript
        WHERE t.agent_turn_id=? AND t.intent!='runtime_continuation'""", (turn,)).fetchone()


def _fingerprint(c, row):
    # No copy of the utterance or school material goes into the retry token.
    session = row['session_id']
    context = c.execute("""SELECT ds.status,ds.state,ds.homework_declared_empty,ds.recall_declared_empty,
        cp.status,cp.grade FROM daily_session ds JOIN child_profile cp USING(child_id)
        WHERE ds.child_id=? AND ds.session_id=?""", (row['child_id'],session)).fetchone()
    if not context or context[0] != 'active' or context[1] not in STATES or context[4] != 'active':
        return None
    source = [row[k] for k in ('agent_turn_id','child_id','session_id','transcript','client_action_id',
              'intent','action_json','plan_id','step_id','capability_name','idempotency_key','arguments_json',
              'snapshot_json','arrival_id')]
    source.extend((tuple(context), json.loads(row['context_manifest_json']).get(RETRY)))
    for table in ('homework_item','classroom_recall','daily_plan'):
        source.append([tuple(v) for v in c.execute(f'SELECT * FROM {table} WHERE session_id=? ORDER BY rowid', (session,))])
    return hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def mark_rollback(c, turn):
    """Called inside the same write lock, after rollback to the intake savepoint."""
    source = _row(c, turn)
    if source and source['capability_name'] in AgentRuntimeStore.INTAKE_CAPABILITIES:
        proof = _fingerprint(c, source)
        if proof:
            c.execute("""UPDATE agent_plan SET context_manifest_json=json_set(context_manifest_json,?,?)
                         WHERE plan_id=?""", ('$.'+ROLLED_BACK, proof, source['plan_id']))


def _failed(c, row):
    if (not row or row['capability_name'] not in AgentRuntimeStore.INTAKE_CAPABILITIES
            or row['tool_status'] != 'failed' or row['plan_status'] != 'failed' or row['step_status'] != 'failed'
            or not row['error_code'] or row['error_code'] != row['tool_error_code'] or row['result_json'] is not None
            or json.loads(row['pending_json'] or 'null')):
        return False
    action = json.loads(row['action_json'])
    if action.get('voice_input_id'):
        try:
            capture = AgentRuntimeStore.resolve_captured_voice(c, session_id=row['session_id'], child_id=row['child_id'],
                voice_input_id=action['voice_input_id'], transcript=row['transcript'])
            if (AgentRuntimeStore.voice_capture_snapshot(capture) != action.get('voice_input_binding')
                    or AgentRuntimeStore.captured_question(capture) or capture.get('activity_reference')
                    or capture.get('task_choice_reference') or capture.get('pending_evaluation_turn_id')):
                return False
        except (TypeError, ValueError, KeyError):
            return False
    proof = json.loads(row['context_manifest_json']).get(ROLLED_BACK)
    return bool(proof and proof == _fingerprint(c, row))


def _recent(c, session_id):
    turns = [r[0] for r in c.execute('SELECT agent_turn_id FROM agent_turn WHERE session_id=? ORDER BY rowid DESC LIMIT 2',
                                   (session_id,))]
    arrivals = list(c.execute("""SELECT arrival_id, snapshot_json FROM learning_input_arrival
        WHERE session_id=? ORDER BY rowid DESC LIMIT 2""", (session_id,)))
    return turns, arrivals


def _context(snapshot):
    # The speech itself has a fresh identity and a different task-search query.
    # Compare the underlying task, paper and pending controls, not those two fields.
    entries = json.loads(snapshot)
    for entry in entries:
        if entry.get('kind') == 'task_navigation_arrival':
            entry['snapshot'].pop('requested_filter', None)
        elif entry.get('kind') == 'unplaced_voice_arrival':
            entry['record'].pop('arrival_id', None)
    return entries


def _latest_commands(c, row, *ids):
    # A transcript commits before its /agent-turn request. A later command
    # can already supersede this retry while its planner is still pending.
    expected = [value for value in ids if value]
    if not expected:
        return True
    actual = c.execute("""SELECT voice_input_id FROM voice_input
        WHERE session_id=? AND child_id=? AND purpose='agent_command' AND status='completed'
        ORDER BY rowid DESC LIMIT ?""", (row['session_id'], row['child_id'], len(expected)))
    return [item[0] for item in actual] == expected


def _receipt_key(c, row):
    # Spoken retries use the first request's idempotency keys. All links
    # must describe one completed write for this child and session.
    seen = set()
    while row['intent'] == 'school_intake_retry':
        source_id = json.loads(row['context_manifest_json']).get(RETRY)
        if not source_id or source_id in seen:
            return None
        seen.add(source_id)
        source = _row(c, source_id)
        if (not source or source['step_status'] != 'completed' or source['plan_status'] != 'completed'
                or any(source[k] != row[k] for k in ('session_id', 'child_id', 'capability_name',
                                                      'arguments_json', 'result_json'))):
            return None
        row = source
    return row['idempotency_key']


def receipt_matches(c, row, saved):
    """Only report a saved intake while every original item is still present.

    Compare intake fields, not the later progress of a homework task or a
    separately inferred knowledge candidate. Never reinsert or undo edits.
    """
    try:
        key = _receipt_key(c, row)
        if not key:
            return False
        args = json.loads(row['arguments_json'])
        result = saved['result']
        batch = row['capability_name'].endswith('.add_batch')
        items = args['items'] if batch else [args]
        receipts = result['items'] if batch else [result]
        if (not isinstance(items, list) or not items or not isinstance(receipts, list)
                or len(items) != len(receipts) or batch and (
                    result['status'] != 'saved' or result['count'] != len(items))):
            return False
        for i, (item, receipt) in enumerate(zip(items, receipts)):
            item_key = f'{key}:item:{i}' if batch else key
            if row['capability_name'].startswith('recall.'):
                record = c.execute("""SELECT * FROM classroom_recall
                    WHERE recall_id=? AND session_id=? AND client_action_id=?""",
                    (receipt['recall_id'], row['session_id'], item_key)).fetchone()
                fields = dict(subject=item['subject'], summary=item['summary'], record_kind='child_statement',
                              confirmation_status='child_confirmed')
            else:
                record = c.execute("""SELECT * FROM homework_item WHERE homework_id=? AND session_id=?
                    AND child_id=? AND client_action_id=? AND status!='cancelled'""",
                    (receipt['homework_id'], row['session_id'], row['child_id'], item_key)).fetchone()
                fields = dict(subject=item['subject'], title=item['title'], expected_minutes=int(item.get('expected_minutes', 20)),
                              task_type=item.get('task_type', 'written'), due_at=item.get('due_at') or None,
                              range_text=(item.get('range_text') or '').strip() or None,
                              special_requirements=(item.get('special_requirements') or '').strip() or None,
                              source_artifact_id=None, ocr_confidence=None, confirmation_status='child_confirmed')
            if not record or any(record[k] != value or receipt[k] != value for k, value in fields.items()):
                return False
        return True
    except (TypeError, ValueError, KeyError, AttributeError):
        return False


def acknowledgement_current(c, turn_id):
    row = c.execute("""SELECT p.session_id,p.child_id,p.context_manifest_json FROM agent_plan p
        JOIN agent_turn t ON p.agent_turn_id=t.agent_turn_id AND p.session_id=t.session_id AND p.child_id=t.child_id
        JOIN daily_session d ON d.session_id=p.session_id AND d.child_id=p.child_id
        WHERE t.agent_turn_id=? AND t.intent='school_intake_retry'""", (turn_id,)).fetchone()
    if not row:
        return False
    manifest = json.loads(row['context_manifest_json'])
    if ACKNOWLEDGED not in manifest:
        return True
    source = _row(c, manifest[ACKNOWLEDGED])
    if not source or source['child_id'] != row['child_id'] or source['session_id'] != row['session_id']:
        return False
    receipt = AgentRuntimeStore.learning_input_execution_receipt(c, source['agent_turn_id'])
    return bool(receipt and receipt['result'])


def select(c, session_id, child_id, state, arrival_id, kind, *, voice_id=None, manifest=None):
    turns, arrivals = _recent(c, session_id)
    source = _row(c, turns[0]) if turns else None
    if not source or source['capability_name'] not in AgentRuntimeStore.INTAKE_CAPABILITIES:
        # Do not steal a retry intended for another activity.
        if state in STATES and (not turns or kind != 'either' or (source and source['intent']=='school_intake_retry')):
            return None, UNAVAILABLE
        return None, None
    if (source['child_id'] != child_id or len(arrivals)!=2 or arrivals[0][0]!=arrival_id
            or arrivals[1][0]!=source['arrival_id'] or state not in STATES
            or kind not in ('either',source['capability_name'].split('.')[0])):
        return None, UNAVAILABLE
    if not _latest_commands(c, source, voice_id, json.loads(source['action_json']).get('voice_input_id')):
        return None, UNAVAILABLE
    if source['step_status'] == source['plan_status'] == 'completed':
        receipt = AgentRuntimeStore.learning_input_execution_receipt(c, source['agent_turn_id'])
        if receipt and receipt['result']:
            if manifest is not None:
                manifest[ACKNOWLEDGED] = source['agent_turn_id']
            return None, '刚才的录入已经保存了，不用再记一次。'
        return None, CHANGED
    if _context(arrivals[0][1]) != _context(source['snapshot_json']) or not _failed(c, source):
        return None, UNAVAILABLE
    return source, '我来重试刚才没有保存的录入。'


def retry_sources(c, step):
    """Recheck under the executor's write lock. Reuse the first idempotency key."""
    from .agent_capability_executor import AgentExecutionConflict
    turn = step['agent_turn_id']
    manifest = json.loads(c.execute('SELECT context_manifest_json FROM agent_plan WHERE plan_id=?',
                                    (step['plan_id'],)).fetchone()[0])
    if step['turn_intent']=='school_intake_retry' and RETRY not in manifest:
        raise AgentExecutionConflict('INTAKE_RETRY_SOURCE_CHANGED')
    if RETRY not in manifest and ROLLED_BACK not in manifest:
        return []
    current = _row(c, turn)
    turns, arrivals = _recent(c, step['session_id'])
    if (not current or not turns or turns[0]!=turn or not arrivals or arrivals[0][0]!=current['arrival_id']
            or current['arguments_json']!=step['arguments_json'] or current['intent']!=step['turn_intent']
            or not _latest_commands(c, current, json.loads(current['action_json']).get('voice_input_id'))
            or (ROLLED_BACK in manifest and not _failed(c,current))):
        raise AgentExecutionConflict('INTAKE_RETRY_SOURCE_CHANGED')
    if RETRY not in manifest:
        return []
    if (len(turns)!=2 or len(arrivals)!=2 or turns[1]!=manifest[RETRY]
            or request_kind(current['transcript']) not in ('either', current['capability_name'].split('.')[0])):
        raise AgentExecutionConflict('INTAKE_RETRY_SOURCE_CHANGED')
    chain = []
    seen = {turn}
    while RETRY in manifest:
        source = _row(c, manifest[RETRY])
        if (not source or source['agent_turn_id'] in seen or not _failed(c,source)
                or any(current[k]!=source[k] for k in ('child_id','session_id','capability_name','arguments_json'))
                or _context(current['snapshot_json']) != _context(source['snapshot_json'])
                or not chain and source['arrival_id']!=arrivals[1][0]):
            raise AgentExecutionConflict('INTAKE_RETRY_SOURCE_CHANGED')
        seen.add(source['agent_turn_id'])
        chain.append(source)
        manifest = json.loads(source['context_manifest_json'])
    return chain
