"""Local pacing for optional reminders. A duration never establishes a child's condition."""
from datetime import datetime, timedelta
from statistics import median


def active_item(c, child_id, session_id):
    return c.execute("""SELECT pi.* FROM plan_item pi JOIN daily_plan dp USING(plan_id)
        WHERE dp.child_id=? AND dp.session_id=? AND dp.status='active' AND pi.status='active'
        ORDER BY pi.position,pi.plan_item_id LIMIT 1""", (child_id, session_id)).fetchone()


def check_in_after(c, child_id, session_id, item, now):
    """Allow more working time when comparable tasks consistently took longer."""
    expected = max(1, item['expected_minutes']) * 60
    # Each earlier session contributes one typical ratio; a worksheet with a
    # dozen items must not get twelve votes in the child's baseline.
    rows = c.execute("""SELECT dp.session_id, pi.active_seconds, pi.expected_minutes
        FROM plan_item pi JOIN daily_plan dp USING(plan_id)
        JOIN daily_session ds ON ds.session_id=dp.session_id AND ds.child_id=dp.child_id
        WHERE dp.child_id=? AND dp.session_id<>? AND ds.status='completed'
          AND pi.status='completed' AND pi.subject=? AND pi.task_type=?
          AND pi.source_type=? AND pi.cognitive_load=? AND pi.expected_minutes BETWEEN ? AND ?
          AND pi.active_seconds>0 AND julianday(pi.completed_at) BETWEEN julianday(?) AND julianday(?)
        ORDER BY julianday(pi.completed_at) DESC,pi.plan_item_id LIMIT 100""",
        (child_id, session_id, item['subject'], item['task_type'], item['source_type'], item['cognitive_load'],
         max(1, item['expected_minutes'] / 2), max(1, item['expected_minutes'] * 2),
         (now - timedelta(weeks=6)).isoformat(), now.isoformat()))
    by_session = {}
    for session, seconds, minutes in rows:
        by_session.setdefault(session, []).append(seconds / (60 * minutes))
    ratio = median(median(r) for r in by_session.values()) if len(by_session) >= 3 else 1
    # An unstable timer cannot suppress the whole session. Timing only defers
    # unsolicited check-ins; the child can always request help immediately.
    return round(expected * max(1, min(2, ratio))) + 180


def time_for_check_in(c, child_id, session_id, item, now):
    if not item or not item['active_segment_started_at']:
        return False
    try:
        start = datetime.fromisoformat(item['active_segment_started_at'].replace('Z', '+00:00'))
        elapsed = max(0, int((now - start).total_seconds())) + int(item['active_seconds'] or 0)
    except (ValueError, TypeError):
        return False
    return elapsed >= check_in_after(c, child_id, session_id, item, now)


def independent_work_started(c, child_id, session_id, now):
    """Defer optional speech briefly after delivery of the current unsolved task."""
    from .tutor_playback import TutorPlaybackError, TutorPlaybackService

    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tutor_playback_checkpoint'").fetchone():
        return False
    row = c.execute("""SELECT p.turn_id,p.source_version,t.plan_item_id FROM tutor_playback_checkpoint p
        JOIN tutor_turn t ON t.turn_id=p.turn_id AND t.child_id=p.child_id AND t.session_id=p.session_id
        WHERE p.child_id=? AND p.session_id=? AND p.status='playback_finished'
          AND p.reason='all_segments_delivered' AND t.status='completed' AND t.safety_status='passed'
          AND json_extract(CASE WHEN json_valid(t.output_envelope_json) THEN t.output_envelope_json END,
                '$.teaching_move')='independent_attempt'
          AND julianday(p.updated_at) BETWEEN julianday(?) AND julianday(?)
          AND t.rowid=(SELECT MAX(last.rowid) FROM tutor_turn last WHERE last.session_id=? AND last.child_id=?)
          AND NOT EXISTS (SELECT 1 FROM plan_item pi JOIN daily_plan dp USING(plan_id)
            WHERE dp.session_id=p.session_id AND dp.child_id=p.child_id AND dp.status='active'
            AND pi.status='active' AND julianday(pi.started_at)>julianday(t.created_at))
        ORDER BY p.rowid DESC LIMIT 1""", (child_id, session_id, (now-timedelta(minutes=5)).isoformat(),
                                           now.isoformat(), session_id, child_id)).fetchone()
    if not row:
        return False
    if row['plan_item_id']:
        current = active_item(c, child_id, session_id)
        if not current or current['plan_item_id'] != row['plan_item_id']:
            return False
    try:
        version, _ = TutorPlaybackService._source(c, {'session_id': session_id, 'child_id': child_id}, row['turn_id'])
    except TutorPlaybackError:
        return False
    return version == row['source_version']
