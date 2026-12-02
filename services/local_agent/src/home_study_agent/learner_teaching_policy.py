"""Select a teaching move from evidence for the step already bound to this lesson."""


# These are teaching directions. Neither private answers nor cross-session
# timestamps, child identifiers, confidence estimates or diagnosis go to the model.
INSTRUCTIONS = {
    'scaffold': '先用一个图示、分组或具体例子示范卡住的那一步，再让孩子自己完成其中一个小步骤。',
    'probe': '先让孩子解释一个能区分困难来源的小步骤。例如辨认所求量、选择关系或核对计算，一次只选一个。',
    'vary': '保留这一步要检验的知识，换情境或换一种题目表示，让孩子自己完成，再决定是否需要提示。',
    'delayed_review': '用不同数据和一个可独立完成的任务复测这一步。先让孩子做，再决定是否重新示范。',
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
    return {'action': action, 'basis': skill['source_version']}


def direction(policy):
    return (INSTRUCTIONS[policy['action']] + '如果孩子这次明确要求自己试或已经在回答，就接住她的选择。')
