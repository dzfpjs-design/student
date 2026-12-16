"""Graph grounding for the wrong-question study workflow."""

import json
import hashlib

from .cloud_privacy import sanitize_cloud_text
from .tutor_independent_reply import _current_help_disclosure


def reviewed_graph_subject(graph):
    """Only an approved matched node may supply an inferred subject."""
    if not isinstance(graph,dict) or graph.get('status') != 'matched':
        return None
    primary=graph.get('primary')
    if not isinstance(primary,dict) or primary.get('review_status') != 'approved':
        return None
    subject=graph.get('subject')
    return subject.strip() if isinstance(subject,str) and subject.strip() else None


def study_targets(graph):
    if not graph or graph['status'] != 'matched' or not graph.get('primary'):
        return []
    primary = graph['primary']
    # Matching is not a review decision. Unreviewed graph content remains
    # visible as a hypothesis, but must not drive practice or review.
    if primary.get('review_status') != 'approved':
        return []
    seen = {primary['key']}
    targets = []
    for point in graph['prerequisites']:
        if (point['key'] in seen or point.get('review_status') != 'approved'
                or point.get('relation_review_status') != 'approved'):
            continue
        seen.add(point['key'])
        targets.append({
            'ref': f'P{len(targets) + 1}', 'key': point['key'], 'title': point['title'],
            'kind': 'prerequisite', 'reviewed': point['review_status'] == 'approved'
            and point['relation_review_status'] == 'approved',
        })
        if len(targets) == 3:
            break
    return targets + [{'ref': 'MAIN', 'key': primary['key'], 'title': primary['title'],
                       'kind': 'primary', 'reviewed': primary['review_status'] == 'approved'}]


def cloud_targets(targets, names):
    return [{'ref': target['ref'], 'title': sanitize_cloud_text(target['title'], names).text[:180],
             'kind': target['kind'], 'reviewed': target['reviewed']} for target in targets]


def prerequisite_checks(value, targets, source):
    points = {target['ref']: target for target in targets if target['kind'] == 'prerequisite'}
    if not points:
        return []
    supplied = value.get('prerequisite_checks', [])
    if not isinstance(supplied, list) or len(supplied) > len(points):
        raise ValueError()
    checks = {}
    # The current source can contain the child's answer in the original spoken question.
    evidence = (source['original_answer'], source['question'])
    for entry in supplied:
        if not isinstance(entry, dict):
            raise ValueError()
        ref, question = entry.get('checkpoint_ref'), entry.get('question')
        if ref not in points or ref in checks or not isinstance(question, str) or not 3 <= len(question.strip()) <= 240:
            raise ValueError()
        check = {'title': points[ref]['title'], 'question': question.strip()}
        quote = entry.get('evidence_quote')
        if isinstance(quote, str) and 3 <= len(quote.strip()) <= 180 and any(quote.strip() in text for text in evidence):
            check['evidence_quote'] = quote.strip()
        checks[ref] = check
    return sorted(checks.values(), key=lambda check: 'evidence_quote' not in check)


def practice_answer_proof(item, action, session_id, response, feedback, attempts):
    """Bind the accepted answer to one question, grading, graph target and support history."""
    fields = [item[k] for k in ('child_id', 'mistake_id', 'source_revision', 'practice_item_id',
                                'batch_id', 'position', 'question', 'expected_json', 'help_count', 'validation_json')]
    fields.extend([action, session_id, response, feedback, attempts])
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _matches_legacy_answer(c, item, feedback):
    # Pre-proof versions already froze the exact turns and feedback in the action receipt.
    receipt = c.execute("SELECT result_json FROM mistake_learning_action WHERE client_action_id=?",
                        (item['client_action_id'],)).fetchone()
    saved = json.loads(receipt[0])
    items = [*saved['practice_items'], saved.get('coach_variant')]
    return (any(v and v.get('feedback') == feedback and all(v.get(k) == item[k] for k in
                ('practice_item_id', 'question', 'attempts', 'help_count')) for v in items)
            and any(turn['turn_id'] == item['answer_turn'] and turn['text'] == item['response']
                    and turn['practice_item_id'] == item['practice_item_id'] for turn in saved['turns']))


def practice_answers(c, child_id, *, session_id=None, mistake_id=None, batch_id=None, item_id=None,
                     allow_standalone=False):
    """One final, locally verified answer per item. Never reuse an earlier uncertain turn."""
    clauses = ["i.child_id=?", "i.answered_at IS NOT NULL"]
    # The standalone notebook can space its own reviews without an active class.
    # Never credit those answers to a lesson, or accept a vanished session as one.
    clauses.append("(s.session_id IS NOT NULL OR a.session_id IS NULL)" if allow_standalone else "s.session_id IS NOT NULL")
    params = [child_id]
    for field, value in (('a.session_id', session_id), ('i.mistake_id', mistake_id), ('i.batch_id', batch_id),
                         ('i.practice_item_id', item_id)):
        if value is not None:
            clauses.append(field+'=?')
            params.append(value)
    sql = """SELECT i.*,t.session_id,a.client_action_id,a.provider_json,m.graph_json,u.text AS response,
          u.turn_id AS answer_turn, t.text AS feedback_text FROM mistake_learning_item i
          JOIN mistake_learning_state m ON m.mistake_id=i.mistake_id AND m.child_id=i.child_id AND m.source_revision=i.source_revision
          JOIN mistake_learning_turn t ON t.practice_item_id=i.practice_item_id AND t.child_id=i.child_id
          AND t.source_revision=i.source_revision AND t.mistake_id=i.mistake_id AND t.role='assistant' AND t.kind='feedback'
          AND t.created_at=i.answered_at
          JOIN mistake_learning_turn u ON u.client_action_id=t.client_action_id AND u.role='user' AND u.kind='answer'
          AND u.child_id=i.child_id AND u.session_id IS t.session_id AND u.practice_item_id=i.practice_item_id
          AND u.mistake_id=i.mistake_id AND u.source_revision=i.source_revision
          JOIN mistake_learning_action a ON a.client_action_id=t.client_action_id AND a.session_id IS t.session_id
          AND a.child_id=i.child_id AND a.mistake_id=i.mistake_id AND a.source_revision=i.source_revision
          AND a.status='completed' AND a.operation='answer' LEFT JOIN daily_session s ON s.session_id=a.session_id
          AND s.child_id=i.child_id WHERE """ + " AND ".join(clauses) + " ORDER BY i.answered_at,i.rowid"
    for item in c.execute(sql, params):
        try:
            feedback = json.loads(item['feedback_json'])
            if (feedback['judgement'] not in ('correct', 'partly_correct', 'partial', 'incorrect')
                    or item['feedback_text'] != feedback['feedback']+'\n'+feedback['explanation']):
                continue
            metadata = json.loads(item['provider_json'])
            if 'practice_answer_proof' in metadata:
                if metadata['practice_answer_proof'] != practice_answer_proof(item, item['client_action_id'],
                        item['session_id'], item['response'], feedback, item['attempts']):
                    continue
            elif not _matches_legacy_answer(c, item, feedback):
                continue
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            continue
        yield item


def independent_correct(item):
    return (item['attempts'] == 1 and item['help_count'] == 0
            and json.loads(item['feedback_json'])['judgement'] == 'correct'
            and not _current_help_disclosure({'1': item['response']}))


def review_targets(c, row, graph, graph_sha, analysis):
    targets = study_targets(graph)
    if not targets:
        return [], set()
    checks = {check['title']: i for i, check in enumerate((analysis or {}).get('prerequisite_checks', []))}
    targets.sort(key=lambda target: (target['kind'] == 'primary', checks.get(target['title'], len(checks))))
    results = {}
    for item in practice_answers(c, row['child_id'], mistake_id=row['mistake_id'], allow_standalone=True):
        if item['source_revision'] == row['source_revision'] and practice_graph_target(item, graph_sha, graph):
            binding = json.loads(item['validation_json'])['graph_target']
            results[binding['key']] = independent_correct(item)
    checked = {key for key, passed in results.items() if passed}
    pending = [target for target in targets if target['key'] not in checked or target['kind'] == 'primary']
    return pending, checked


def practice_graph_target(item, graph_sha, graph=None):
    try:
        target = json.loads(item['validation_json']).get('graph_target')
        if not isinstance(target,dict) or not graph_sha or target.get('graph_sha') != graph_sha:
            return None
        for current in study_targets(graph):
            if all(target.get(key) == current.get(key) for key in ('key','title','kind')):
                return {key:target[key] for key in ('title','kind')}
    except (TypeError, ValueError, KeyError, AttributeError):
        return None
    return None


def independent_practice_proof(child_id, mistake_id, source_revision, question, expected, explanation):
    """Bind a server-recorded graph-free generation to its exact source and content."""
    value=['graph_free_practice_v1',child_id,mistake_id,source_revision,question,expected,explanation]
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def independently_sourced_practice(item):
    try:
        value=json.loads(item['validation_json'])
        proof=value.get('graph_free_origin') if isinstance(value,dict) else None
        if not isinstance(proof,dict) or set(proof)!={'version','digest'} or proof['version']!='source_and_child_input_v1': return False
        expected=independent_practice_proof(item['child_id'],item['mistake_id'],item['source_revision'],
            item['question'],json.loads(item['expected_json']),item['explanation'])
        return isinstance(proof['digest'],str) and proof['digest']==expected
    except (TypeError, ValueError, KeyError, IndexError):
        return False


def reviewed_coach_practice(item, graph_sha, graph):
    try:
        proof=json.loads(item['validation_json']).get('reviewed_coach_origin')
        if not isinstance(proof,dict) or set(proof)!={'version','graph_sha','digest'} or proof['version']!='reviewed_graph_v1': return False
        if not graph_sha or proof['graph_sha']!=graph_sha or not study_targets(graph): return False
        expected=independent_practice_proof(item['child_id'],item['mistake_id'],item['source_revision'],
            item['question'],json.loads(item['expected_json']),item['explanation'])
        return isinstance(proof['digest'],str) and proof['digest']==expected
    except (TypeError, ValueError, KeyError, IndexError, AttributeError):
        return False


def practice_graph_is_stale(item, graph_sha, graph=None):
    try:
        value=json.loads(item['validation_json'])
        if not isinstance(value,dict): return True
        if 'graph_target' not in value:
            return not (independently_sourced_practice(item) or reviewed_coach_practice(item,graph_sha,graph))
        return practice_graph_target(item,graph_sha,graph) is None
    except (TypeError, ValueError, KeyError, IndexError):
        return True
