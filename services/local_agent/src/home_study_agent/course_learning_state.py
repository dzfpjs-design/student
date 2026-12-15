"""Select teaching and paper-practice moves for approved goals in one course day."""
from datetime import datetime, timezone
from .learner_teaching_policy import strategy

# Only authored teaching instructions and approved curriculum labels leave the
# device. A learner's quotes, paper, note contents and source IDs stay local.
MOVES = {
    'scaffold': ('先示范卡住的一步，换一道让孩子自己试。', '用清楚的表示呈现条件，由学生自己选择并写出关键一步。', '基础题'),
    'probe': ('用一个短问题看清卡在哪一步，再决定怎样讲。', '设计一个能区分两种思路的判断，让孩子的一个作答显出所选思路。', '基础题'),
    'vary': ('换一种情境，请孩子独立选择方法。', '教师给出完整的新情境和要解决的问题，由学生独立选择方法；不把编题或仿写已解示例当作迁移。', '变式题'),
    'delayed_review': ('隔一段时间后换题复测，先听孩子自己怎么想。', '教师给出换了情境的独立迁移题，由学生自行解决，不交给学生依据给定答案编题。', '变式题'),
}
PRIORITY = ('scaffold', 'probe', 'delayed_review', 'vary')
OPENING = {
    'scaffold': '先给一个已知条件清楚的小例子，说出并板书第一步为什么这样做。再换条件，只留一个相近步骤由孩子自己尝试。',
    'probe': '用带足条件的一道短题把两种可能的想法区分开，只等孩子作一个关键判断，再决定教哪一步。',
    'vary': '这轮直接给一道不同情境的新题，请孩子独立作一个关键决定。讲述和板书只给条件和这个任务，等孩子先尝试。',
    'delayed_review': '这轮直接给一道隔后复测的新题，换情境，请孩子独立作一个关键决定。讲述和板书都将方法和答案留给孩子。',
}


_PROMPTS = {
    'reconstruct': '先换一个更短的情境，只问第一步，题干里先不给公式或方法。',
    'isolate_step': '拆开容易混在一起的两个环节，只核对先做的那一步。',
    'check_prerequisite': '先用一个小问题检查本题需要的前置关系，先不把困难归因到它。',
    'contrast_steps': '换一对只有一个条件不同的例子，请孩子判断第一步有什么变化。',
    'concrete_example': '换一个生活中的具体例子，只保留要判断的那一步。',
    'show_relationship': '改用对应关系表，在需要孩子判断的位置留空。',
}


def instruction(row):
    return _PROMPTS.get(row.get('strategy'), MOVES[row['action']][0])


def choices(c, *, child_id, subject, goals, as_of=None):
    """An exact goal match; never route an entire subject from one result."""
    eligible = {g['node_id']: g for g in goals if g.get('cloud_eligible')}
    if not eligible or as_of == 'legacy':
        return []
    from .learner_state import project_learner_state
    state = project_learner_state(c, child_id=child_id, subject=subject, as_of=as_of)
    matched = {}
    for skill in state['skills']:
        if skill['subject'] != subject or skill['state'] == 'observed_only' or not skill.get('evidence_refs'):
            continue
        ident = skill.get('node_id')
        if not ident:
            alternatives = [key for key, g in eligible.items() if g['title'] == skill['topic']]
            ident = alternatives[0] if len(alternatives) == 1 else None
        if ident not in eligible:
            continue
        action = skill['next_action']
        if action not in MOVES:
            continue
        if action == 'delayed_review' and skill.get('next_review_at'):
            due = datetime.fromisoformat(skill['next_review_at'].replace('Z', '+00:00'))
            now = datetime.fromisoformat(as_of.replace('Z', '+00:00')) if as_of else datetime.now(timezone.utc)
            if due > now:
                continue
        if ident not in matched or skill['last_at'] > matched[ident]['at']:
            adaptation = strategy(skill)
            matched[ident] = {'node_id': ident, 'title': eligible[ident]['title'],
                              'evidence_version': skill['source_version'],
                              **({'strategy': adaptation} if adaptation in _PROMPTS else {}),
                              'action': action, 'at': skill['last_at'], 'basis': skill['summary']}
    selected = sorted(matched.values(), key=lambda item: (
        item.get('strategy') not in {'reconstruct', 'isolate_step', 'check_prerequisite'}, PRIORITY.index(item['action'])))
    # One or two focused decisions fit a real lesson. Extra goals retain their ordinary coverage.
    return [{k:v for k,v in row.items() if k != 'at'} for row in selected[:2]]


def family_view(focus):
    return [{'title': row['title'], 'basis': row['basis'], 'instruction': instruction(row)} for row in focus]
