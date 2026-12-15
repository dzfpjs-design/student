"""Read the portion of the local learner state supported by this day's session."""
from datetime import date, datetime, time, timezone

from .family_clock import FAMILY_ZONE
from .report_calendar import study_day


_SUBJECTS = frozenset(('语文', '数学', '英语', '物理', '化学', '生物', '地理', '历史', '科学',
                       '道德与法治', '政治', '信息科技', '音乐', '美术', '体育'))


def report_progress(c, child_id, session_id):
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
    groups, detail = {}, []
    for skill in state['skills']:
        # Only fixed pedagogical summaries leave the machine via an approved
        # standard parent report. Source-derived titles and prompts stay local.
        subject = skill['subject'] if skill['subject'] in _SUBJECTS else '本次学习'
        entry = {'subject': subject, 'observation': skill['summary'], 'next_step': skill['action_summary'],
                 **family_guidance(skill)}
        detail.append({**entry, 'topic': skill['topic'], 'probe': skill['next_probe']})
        if (skill['node_id'], subject, skill['topic']) in public_titles:
            entry['topic'] = skill['topic']
        group = groups.setdefault(tuple(entry.values()), {**entry, 'skill_count': 0})
        group['skill_count'] += 1
    return {'source_version': state['source_version'], 'items': list(groups.values()), 'local_detail': detail}
