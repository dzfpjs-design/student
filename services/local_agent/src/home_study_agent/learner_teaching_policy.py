"""Select a teaching move from evidence for the step already bound to this lesson."""


# These are teaching directions. Neither private answers nor cross-session
# timestamps, child identifiers, confidence estimates or diagnosis go to the model.
INSTRUCTIONS = {
    'scaffold': '先用一个图示、分组或具体例子示范卡住的那一步，再让孩子自己完成其中一个小步骤。',
    'probe': '先让孩子解释一个能区分困难来源的小步骤。例如辨认所求量、选择关系或核对计算，一次只选一个。',
    'vary': '保留这一步要检验的知识，换情境或换一种题目表示，让孩子自己完成，再决定是否需要提示。',
    'delayed_review': '用不同数据和一个可独立完成的任务复测这一步。先让孩子做，再决定是否重新示范。',
}


def _strategy(skill):
    # Compare a specific teaching move with the next recorded attempt only.
    # There is no basis to call the previous method the cause of a result.
    if skill['next_action'] not in {'probe', 'scaffold'}:
        return None
    if skill['prerequisite_probes']:
        return 'check_prerequisite'
    if skill['state'] == 'mixed':
        return 'contrast_steps'
    history = skill['method_observations']
    if history and history[-1]['subsequent_result'] in {'assisted', 'incorrect', 'partial'}:
        return 'switch_representation'
    return None


ADAPTATIONS = {
    'switch_representation': '上次引导后仍需帮助或只完成了一部分。不要照搬上次讲法，换一种表示，只处理那一个卡点。',
    'contrast_steps': '同一能力曾有不同表现。让孩子比较两种情境里第一步的不同，不要重讲她已能完成的部分。',
    'check_prerequisite': '先把本题用到的一项前置关系单独拿出来核对，依据当前题和可用资料选取。不要预设孩子不会。',
}


def for_notes(c, child_id, subject, notes):
    from .learner_state import project_learner_state

    if not notes:
        return None
    selected = {n['note_id'] for n in notes}
    projection = project_learner_state(c, child_id=child_id, subject=subject)
    matches = [s for s in projection['skills'] if selected.intersection(s['note_ids'])]
    if len(matches) != 1:
        return None
    skill = matches[0]
    action = skill['next_action']
    if action not in INSTRUCTIONS or skill['state'] == 'observed_only':
        return None
    choice = _strategy(skill)
    return {'action': action, 'basis': skill['source_version'], **({'strategy': choice} if choice else {})}


def direction(policy, *, notebook=False):
    move = INSTRUCTIONS[policy['action']]
    if notebook:
        # The selected problem is authoritative. Do not replace it with a
        # different exercise, or spoil it before the child's first attempt.
        move = ('从本题原答中找到需要帮助的那一步，先用一个具体表示问一个短问题，先不代做。'
                if policy['action'] == 'scaffold' else
                '保留当前原题，给孩子独立说出第一步的机会。' if policy['action'] != 'probe' else move)
    return (move + ADAPTATIONS.get(policy.get('strategy'), '')
            + '如果孩子这次明确要求自己试或已经在回答，就接住她的选择。')
