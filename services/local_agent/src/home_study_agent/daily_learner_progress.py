"""Read the portion of the local learner state supported by this day's session."""
from collections import Counter
from datetime import date, datetime, time, timezone

from .family_clock import FAMILY_ZONE
from .report_calendar import study_day


_SUBJECTS = frozenset(('语文', '数学', '英语', '物理', '化学', '生物', '地理', '历史', '科学',
                       '道德与法治', '政治', '信息科技', '音乐', '美术', '体育'))


def report_progress(c, child_id, session_id):
    # Read the level and assistance of each course response in the same
    # snapshot as its learner evidence. Never commit the caller's changes.
    own = not c.in_transaction
    if own:
        c.execute('BEGIN')
    try:
        return _report_progress(c, child_id, session_id)
    finally:
        if own and c.in_transaction:
            c.rollback()


def _course_results(c, child_id, session_id, skills):
    """Only the checked exercise references retained by the session qualify."""
    refs = {ref for skill in skills for ref in skill.get('evidence_refs', ()) if ref.startswith('course:')}
    if not refs:
        return {}
    from .proactive_practice import answer_independence, LEVELS
    observations = {}
    rows = c.execute("""SELECT item_id, level, judgement, independent, answer, validation_json
        FROM proactive_practice_item WHERE child_id=? AND submit_session=?""", (child_id, session_id))
    names = [f[0] for f in rows.description]
    for row in rows:
        ref, level, judgement = 'course:' + row[0], row[1], row[2]
        if ref not in refs or level not in LEVELS:
            continue
        independent = answer_independence(dict(zip(names, row)))
        if judgement == 'correct':
            result = {True:'独立答对', False:'提示后答对', None:'答对但独立性待核对'}[independent]
        elif judgement == 'incorrect':
            result = '提示后仍有误' if independent is False else '作答有误'
        elif judgement == 'partial':
            result = '提示后部分答对' if independent is False else '部分答对'
        else:
            continue
        observations[ref] = (LEVELS.index(level), level + result)
    return observations


def _report_progress(c, child_id, session_id):
    from .learner_state import project_learner_state

    row = c.execute('SELECT ended_at FROM daily_session WHERE session_id=? AND child_id=? AND status=\'completed\'',
                    (session_id, child_id)).fetchone()
    if not row or not row[0]:
        return {}
    day = date.fromisoformat(study_day(c, session_id))
    start = datetime.combine(day, time.min, tzinfo=FAMILY_ZONE).astimezone(timezone.utc)
    end = datetime.combine(day, time.max, tzinfo=FAMILY_ZONE).astimezone(timezone.utc)
    closed = datetime.fromisoformat(row[0].replace('Z', '+00:00'))
    if closed.tzinfo is None:
        # SQLite's CURRENT_TIMESTAMP stores UTC.
        closed = closed.replace(tzinfo=timezone.utc)
    end = min(end, closed)
    if end < start:
        return {}
    from .learner_teaching_policy import family_guidance
    state = project_learner_state(c, child_id=child_id, session_id=session_id, since=start, as_of=end,
                                  compare_history=True)
    if not state['skills']:
        return {}
    from .learning_state import NODES, SPECIALIZED_NODES
    public_titles = {(node[0], node[2], node[5]) for node in (*NODES, *SPECIALIZED_NODES)}
    courses = _course_results(c, child_id, session_id, state['skills'])
    groups, detail = {}, []
    for skill in state['skills']:
        # Only fixed pedagogical summaries leave the machine via an approved
        # standard parent report. Source-derived titles and prompts stay local.
        subject = skill['subject'] if skill['subject'] in _SUBJECTS else '本次学习'
        entry = {'subject': subject, 'observation': skill['summary'], 'next_step': skill['action_summary'],
                 **family_guidance(skill)}
        counts = Counter(courses[r] for r in skill.get('evidence_refs', ()) if r in courses)
        if counts:
            entry['observation'] += '其中课程练习的' + '、'.join(
                f'{label} {count} 题' for (_, label), count in sorted(counts.items())) + '。'
        detail.append({**entry, 'topic': skill['topic'], 'probe': skill['next_probe']})
        if (skill['node_id'], subject, skill['topic']) in public_titles:
            entry['topic'] = skill['topic']
        group = groups.setdefault(tuple(entry.values()), {**entry, 'skill_count': 0})
        group['skill_count'] += 1
    version = state['source_version']
    if courses:
        from .proactive_plan import _hash
        version = _hash([version, sorted(courses.items())])
    return {'source_version': version, 'items': list(groups.values()), 'local_detail': detail}
