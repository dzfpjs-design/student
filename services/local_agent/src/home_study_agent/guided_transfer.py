"""Optional next exercise in a guided assessment. A proposal is never a reviewed exercise."""
import json

VERSION = 'guided_transfer_v1'


def extend_request(messages, goal):
    instruction = (
        '先按上述规则完成评阅。只根据题目和本次回答判断，待核目标不增加本次作答的要求。'
        '本次有两个连续步骤。评阅结果为correct且confidence为high时，必须同时出题，'
        '用完整JSON格式 {"task":"题目编号","answer":"回答编号","verdict":"correct",'
        '"confidence":"high","independent_check":{"given":"新题已知事实","task":"一个动作"}}。'
        '这是撤掉提示后让孩子独立试的新题。换一组数据或新情境，保留原卡点和所求，'
        '优先检查刚才未核对的选择。需要确定两个量的顺序时，请孩子只列式求某个量。'
        '只查一个动作，不另要理由、计算或说明。不预先指出运算、数量关系、解法或答案。'
        '只用孩子年级的知识。given只放陈述句，task只交一项，两者合计不超过70字。'
        '其他情况不要出题。')
    data = json.loads(messages[1]['content'])
    return ({'role': 'system', 'content': messages[0]['content'] + instruction},
            {'role': 'user', 'content': json.dumps({**data, '新题参考资料': goal}, ensure_ascii=False)})


def assessment_only(content):
    try:
        payload = json.loads(content)
    except (ValueError, TypeError):
        return content
    if isinstance(payload, dict) and 'independent_check' in payload:
        payload.pop('independent_check')
        return json.dumps(payload, ensure_ascii=False)
    return content


def proposal(request, result, subject, hint_level):
    """Called only after a positive high-confidence decision survived the local checks."""
    from .tutor_blackboard import interactive_presentation

    if (not request or not result or request.prompt_version != VERSION or result.provider != 'deepseek'
            or result.fallback_used):
        return None
    try:
        payload = json.loads(result.content)
    except (ValueError, TypeError):
        return None
    candidate = payload.get('independent_check') if isinstance(payload, dict) else None
    if not isinstance(candidate, dict):
        return None
    # Never expose the assessment or use the provider's freeform presentation.
    content = json.dumps({'independent_check': candidate}, ensure_ascii=False)
    turn = interactive_presentation(content, subject, hint_level, require_attempt=True)
    return turn if turn[3] else None


def reviewed_transfer(c, tutor, model, env):
    """A grader can supply a new task only with a distinct, still valid dual review."""
    from .model_gateway import TUTOR_INDEPENDENT_REPLY

    receipt, quality = env.get('guided_practice_result'), env.get('example_quality')
    if (model['purpose'] != TUTOR_INDEPENDENT_REPLY or model['prompt_version'] != VERSION
            or model['verification_status'] != 'formative_task_answer_checked'
            or model['safety_status'] != 'passed' or model['provider'] != 'deepseek'
            or tutor['subject'] != '数学' or tutor['safety_status'] != 'passed'
            or env.get('teaching_move') != 'independent_attempt' or 'presentation_origin' in env
            or not isinstance(receipt, dict) or receipt.get('assessment_request_id') != model['call_id']
            or not isinstance(quality, dict) or quality.get('status') != 'not_needed'
            or quality.get('reason') != 'independent_attempt' or not quality.get('math_ref')
            or not isinstance(quality.get('review_request_id'), str)
            or quality.get('math_verification') != 'same_provider_method_reviewed'
            or tutor['verification_status'] != quality['math_verification']):
        return False
    review = c.execute("""SELECT context_manifest_json FROM model_call WHERE call_id=? AND child_id=?
        AND session_id=? AND status='completed' AND purpose='tutor_math_verification'
        AND prompt_version='tutor_math_quality_v1' AND policy_version='math_verification_v1'
        AND safety_status='passed' AND verification_status='same_provider_method_reviewed' AND provider=?""",
        (quality['review_request_id'], tutor['child_id'], tutor['session_id'], model['provider'])).fetchone()
    try:
        audit = json.loads(review[0]) if review else {}
    except (TypeError, ValueError):
        return False
    return (isinstance(audit, dict) and audit.get('candidate_request_id') == model['call_id']
            and audit.get('reviews') == ['math_method', 'teaching_quality']
            and audit.get('answer_provider') == model['provider'])
