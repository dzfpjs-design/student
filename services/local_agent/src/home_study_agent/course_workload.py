"""Allocate independent pencil-and-paper practice within the time left after teaching."""
import re
from collections import Counter

LEVELS = ('基础题', '变式题', '提高题')


def lesson_budget(minutes):
    teaching = max(2, (minutes + 1) // 3)
    return {'lesson_minutes': minutes, 'teaching_minutes': teaching, 'practice_minutes': minutes - teaching}


def plan_worksheet(day, coverage):
    from .course_learning_state import MOVES
    budget = lesson_budget(day['minutes_per_lesson'])
    # Each time slot is a constraint on the question the model is asked to design.
    # Writing a passage or a lab explanation needs longer than a short calculation.
    extended = day['subject'] in ('语文', '物理', '化学', '历史', '道德与法治')
    costs = dict(zip(LEVELS, (2, 4, 7) if extended else (1, 3, 6)))
    lines = dict(zip(LEVELS, (3, 6, 10) if extended else (2, 5, 9)))
    remaining = budget['practice_minutes']
    priority = list(LEVELS)
    focus_levels = {item['node_id']: MOVES[item['action']][2] for item in day.get('teaching_focus', [])}
    if remaining < sum(costs.values()):
        weak = [level for goal, level in coverage if any(f.get('level') == level for f in goal.get('weak_at', []))]
        # In a short session, favour a known difficulty that still fits on paper.
        priority = list(dict.fromkeys([*weak, *focus_levels.values(), *LEVELS]))
    counts = Counter()
    for level in priority:
        if costs[level] <= remaining:
            counts[level] += 1
            remaining -= costs[level]

    weights = dict(zip(LEVELS, (0.24, 0.36, 0.40)))
    # Extend a balanced set as time grows. If the next planned exercise will not
    # fit, leave time to check work instead of adding several near-identical drills.
    while all(counts[level] for level in LEVELS):
        tier = min(LEVELS, key=lambda level: counts[level] * costs[level] / weights[level])
        if costs[tier] > remaining:
            break
        counts[tier] += 1
        remaining -= costs[tier]

    goals = {g['node_id']: g for g, _ in coverage}
    total_use, tier_use = Counter(), Counter()
    slots = []
    for level in LEVELS:
        assigned = {goal['node_id'] for goal, tier in coverage if tier == level}
        for _ in range(counts[level]):
            def ranking(goal):
                key = goal['node_id']
                weak = any(f.get('level') == level for f in goal.get('weak_at', []))
                return (tier_use[key, level], not weak, total_use[key], key not in assigned, focus_levels.get(key) != level)
            goal = min(goals.values(), key=ranking)
            key = goal['node_id']
            slots.append({'goal': goal, 'level': level, 'estimated_minutes': costs[level], 'answer_lines': lines[level]})
            total_use[key] += 1
            tier_use[key, level] += 1
    return budget | {'planned_minutes': budget['practice_minutes'] - remaining}, slots


def answer_space(slot, variant):
    """Leave room for the work actually requested, including on ready-to-print equations."""
    text = variant['prompt']
    lines = slot['answer_lines']
    if re.search(r'竖式|笔算|用图|画(?:出|图|一)|作图|绘制|draw|sketch', text, re.I):
        lines = max(lines, 6)
    if re.search(r'比较.{0,12}方案|说明.{0,8}(?:理由|原因)|写出.{0,8}(?:过程|依据)|justify|explain why', text, re.I):
        lines += 2
    if variant['expected_answer'].get('keywords'):
        lines = max(lines, 5)
    return min(14, lines)
