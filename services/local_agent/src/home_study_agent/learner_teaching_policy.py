"""Select a teaching move from evidence for the step already bound to this lesson."""


# These are teaching directions. Neither private answers nor cross-session
# timestamps, child identifiers, confidence estimates or diagnosis go to the model.
INSTRUCTIONS = {
    'scaffold': '先用一个图示、分组或具体例子示范卡住的那一步，再让孩子自己完成其中一个小步骤。',
    'probe': '先让孩子解释一个能区分困难来源的小步骤。例如辨认所求量、选择关系或核对计算，一次只选一个。',
    'vary': '保留这一步要检验的知识，换情境或换一种题目表示，让孩子自己完成，再决定是否需要提示。',
    'delayed_review': '用不同数据和一个可独立完成的任务复测这一步。先让孩子做，再决定是否重新示范。',
}


def strategy(skill):
    # Compare a specific teaching move with the next recorded attempt only.
    # There is no basis to call the previous method the cause of a result.
    if skill['next_action'] not in {'probe', 'scaffold'}:
        return None
    if skill.get('prerequisite_probes'):
        return 'check_prerequisite'
    if skill.get('signal') == 'delayed_difficulty':
        return 'reconstruct'
    if skill.get('signal') in {'unknown_support', 'mixed_together'}:
        return None
    history = skill.get('method_observations', [])
    if history and history[-1].get('ref') in skill.get('last_checked', ()) and history[-1]['subsequent_result'] in {
            'assisted', 'incorrect', 'partial'}:
        return 'concrete_example' if history[-1]['method'] in ('table','diagram') else 'show_relationship'
    if skill.get('signal') == 'repeated_difficulty':
        return 'isolate_step'
    if skill['state'] == 'mixed':
        return 'contrast_steps'
    if (not skill.get('last_checked') and history and
            history[-1]['subsequent_result'] in {'assisted', 'incorrect', 'partial'}):
        return 'switch_representation'
    return None


ADAPTATIONS = {
    'reconstruct': '先不给公式或提示，用更短的新情境让孩子自己找出第一步。只在她卡住后对照前一次正确思路，不断言她忘了。',
    'isolate_step': '把容易混淆的两个环节拆开。只核对最早一个尚不确定的决定，暂时去掉后面的计算或书写负担。',
    'concrete_example': '从图表换成一个熟悉的具体情境，用实物或生活中的动作说明这一步，只问一个问题。',
    'show_relationship': '换成标清对应关系的图表或对照板书，留出卡住的那一处让孩子自己补。',
    'switch_representation': '上次引导后仍需帮助或只完成了一部分。不要照搬上次讲法，换一种表示，只处理那一个卡点。',
    'contrast_steps': '同一能力曾有不同表现。让孩子比较两种情境里第一步的不同，不要重讲她已能完成的部分。',
    'check_prerequisite': '先把本题用到的一项前置关系单独拿出来核对，依据当前题和可用资料选取。不要预设孩子不会。',
}

_CHANGES = {
    'delayed_difficulty': '以前曾独立答对，隔后换题又遇到困难。还要区分记忆和新情境的影响。',
    'repeated_difficulty': '在不同题目或不同课次中反复需要帮助或未能答对，具体原因还待核对。',
    'independent_after_help': '前一次有帮助，这次已能独立答对。还要看隔天换题的表现。',
    'independent_after_error': '前一次没有完全答对，这次已能独立答对。',
    'guided_step': '跟着示范已经能做这一步，独立完成还需核对。',
    'mixed_together': '同一批作答表现不同，暂时无法判断先后变化。',
    'delayed_success': '到期换题时独立答对了。',
    'transfer_success': '在需要迁移的方法题中独立答对了。',
}

_PARENT = {
    'delayed_difficulty': '先遮住旧解法，请孩子说第一步。记下她需要哪一句提示才能继续。',
    'repeated_difficulty': '请孩子指出从哪一步开始需要帮忙，留住那一行原答，先别替她改。',
    'unknown_support': '确认这次哪些步骤是孩子自己完成的，哪些有提示。',
    'guided_step': '先收起示范，让孩子自己做一道不同数据的题，只观察第一步。',
    'needs_support': '请孩子说出自己能做的最后一步，下一步再给一个小提示。',
    'no_judgment': '这次还没有明确作答，等孩子自己试过再判断。',
    'mixed_together': '只挑一道有分歧的题，请孩子从第一步说起，先不提醒。',
}


def family_guidance(skill):
    """Only fixed, non-identifying text may enter an approved report."""
    signal = skill.get('signal')
    if not signal:
        return {}
    return {'parent_action': _PARENT.get(signal, '先让孩子独立尝试，下次换情境时听她说为什么选这个方法。'),
            **({'change': _CHANGES[signal]} if signal in _CHANGES else {})}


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
    choice = strategy(skill)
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
