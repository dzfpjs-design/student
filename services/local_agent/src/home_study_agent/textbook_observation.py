"""Read textbook topics from retained paper sources, without granting page or grading authority."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import re
import unicodedata

from .textbook_content import textbook_content, _focus, is_category_summary


def _key(book):
    title = unicodedata.normalize('NFKC', book['title']).casefold()
    return book['subject'], re.sub(r'[\W_]+', '', title)


def _summary(book, source, at):
    return dict(subject=book['subject'], title=book['title'], topics=list(book['topics']),
                source=source, observed_at=at, observations=1, estimated_visible_ms=0,
                review_required=source != 'formal')


def reading_recap(books):
    """Describe the material once per subject, without counting topics as lessons."""
    groups = {}
    for book in books:
        subject = book.get('subject') or ''
        words = groups.setdefault(subject, {})
        # Adjacent crops can have different category names but the same
        # vocabulary. A named lesson, in contrast, should keep its title.
        labels = book['topics'] if is_category_summary(book) else [book['title']]
        for label in labels:
            key = unicodedata.normalize('NFKC', label).casefold().strip()
            if key:
                words.setdefault(key, label)
    parts = []
    for subject, words in groups.items():
        examples = []
        # Several examples of digit counts can otherwise crowd out the
        # operation the page asks about. Keep the original order within tiers.
        def example(word):
            return subject == '数学' and bool(re.fullmatch('[一二三四五六七八九十]位数', word))

        for word in sorted(words.values(), key=example):
            if len(examples) == 4 or (examples and sum(map(len, examples)) + len(word) > 26):
                break
            examples.append(word)
        if examples:
            parts.append((subject + '的' if subject else '') + '、'.join(examples))
        if len(parts) == 3:
            break
    return '，'.join(parts)


def formal_books(pages, timing, *, session_id=None):
    """Combine repetitions of one topic, counting only validated visibility segments."""
    books = {}
    proof = []
    for page in pages:
        book = page.get('textbook')
        if not book:
            continue
        for item in page['observations']:
            if session_id is not None and item['session_id'] != session_id:
                continue
            seen = item['observed_at']
            key = _key(book)
            if key not in books:
                books[key] = _summary(book, 'formal', seen)
            else:
                entry = books[key]
                entry['observations'] += 1
                if datetime.fromisoformat(seen.replace('Z', '+00:00')) < datetime.fromisoformat(entry['observed_at'].replace('Z', '+00:00')):
                    entry['observed_at'] = seen
                entry['topics'] = list(dict.fromkeys(entry['topics'] + book['topics']))[:6]
            segment = timing.get(item['revision_id'], {})
            books[key]['estimated_visible_ms'] += segment.get('estimated_visible_ms', 0)
            books[key]['review_required'] |= item['review_required']
            proof.append((page['source'], page['content_sha256'], item, segment))
    return list(books.values()), proof


def _preview_candidates(c, child_id, begin, end, *, report_session=None):
    """A local hint must recur on distinct frames in one uninterrupted reading window."""
    from .parent_assisted_pages import AssistedPageError, _preview_source
    # Read only lightweight fields here. Check the original receipt for each
    # supporting frame before counting it, including after a restore or deletion.
    scope_filter = ' AND p.session_id=?' if report_session else ''
    params = (child_id,begin.isoformat(),end.isoformat()) + ((report_session,) if report_session else ())
    rows = c.execute("""SELECT p.preview_id,p.session_id,p.lease_id,p.monitor_generation,p.page_token,
                      p.created_at,p.frame_sha256,p.history_reason,p.phase,p.inspection_turn_id,p.text
        FROM document_ocr_preview p JOIN daily_session s ON s.child_id=p.child_id AND s.session_id=p.session_id
        JOIN sensor_lease l ON l.lease_id=p.lease_id AND l.session_id=p.session_id AND l.device_type='document_camera'
        WHERE p.child_id=? AND julianday(p.created_at)>=julianday(?) AND julianday(p.created_at)<julianday(?)
        """ + scope_filter + ' ORDER BY p.rowid', params)
    last = None
    verified_id = None
    for row in rows:
        scope = row['session_id'],row['lease_id'],row['monitor_generation'],row['page_token']
        if (row['phase'] != 'homework_capture' or row['history_reason'] or row['inspection_turn_id']
                or not row['page_token'] or not row['frame_sha256']):
            last = None
            continue
        try:
            now = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
            if now.tzinfo is None or not begin <= now < end:
                last = None
                continue
            # Only vocabulary from the built-in topic list can enter this
            # separate summary. Never export a preview's OCR title or excerpt.
            book = _focus(row['text']) if report_session else textbook_content(row['text'])
            if not book:
                last = None
                continue
            ident = (scope, _key(book))
            if last is None or last[0] != ident or not 0 < (now - last[1]).total_seconds() <= 90:
                last = (ident, now, row, book)
                continue
            if last[2]['frame_sha256'] == row['frame_sha256']:
                continue
            previous = last[2]
            for src in (previous, row):
                if src['preview_id'] == verified_id:
                    continue
                _preview_source(c, child_id, src['session_id'], src['preview_id'])
                verified_id = src['preview_id']
        except (AssistedPageError, ValueError, TypeError, AttributeError, OverflowError):
            last = None
            continue
        # Never copy a topic seen only once into the multi-frame summary.
        shared = dict(book, topics=[t for t in book['topics'] if t in last[3]['topics']])
        if not report_session or len(shared['topics']) >= 2:
            yield shared, previous, row
        last = (ident, now, row, book)


def _can_read(c, tables):
    required = {'document_ocr_preview', 'daily_session', 'sensor_lease', 'ocr_job', 'ocr_cache_epoch',
                'ocr_request_tombstone'}
    return required <= tables and {'history_reason','page_token','inspection_turn_id'} <= {
        r[1] for r in c.execute('PRAGMA table_info(document_ocr_preview)')}


def local_books(c, child_id, begin, end, tables, known, *, session_ids=None):
    """Multi-frame excerpts are only visible locally. Never feed them to mail or model prompts."""
    if not _can_read(c, tables):
        return []
    existing = {_key(item) for item in known}
    books, frames = {}, {}
    for book, previous, current in _preview_candidates(c, child_id, begin, end):
        if session_ids is not None:
            session_ids.add(current['session_id'])
        key = _key(book)
        if key in existing:
            continue
        item = books.setdefault(key, _summary(book, 'preview', previous['created_at']))
        item['topics'] = list(dict.fromkeys(item['topics'] + book['topics']))[:6]
        frames.setdefault(key, set()).update((previous['frame_sha256'], current['frame_sha256']))
        item['observations'] = len(frames[key])
    return list(books.values())


def _repeated_topics(c, child, session, begin, formal, *, preview_ids=None):
    """Require three distinct, adjacent and verified captures for category statistics.

    This is not page identity. Never promote a preview into a revision or use
    its text, recording interval or page token as a learning outcome.
    """
    known = {_key(b) for b in formal}
    evidence, books = {}, {}
    prior = None
    last_id = None
    for book, first, next_row in _preview_candidates(c, child, begin, begin + timedelta(days=1),
                                                     report_session=session):
        key = _key(book)
        if prior is None or first['preview_id'] != last_id:
            prior, last_id = (book, first), next_row['preview_id']
            continue
        other, earliest = prior
        prior, last_id = (book, first), next_row['preview_id']
        if (key in known or _key(other) != key or earliest['frame_sha256'] == next_row['frame_sha256']):
            continue
        terms = [t for t in other['topics'] if t in book['topics']]
        if not is_category_summary(dict(book, topics=terms)):
            continue
        item = books.setdefault(key, _summary(dict(book,topics=terms), 'repeated_topic', earliest['created_at']))
        item['topics'] = list(dict.fromkeys(item['topics']+terms))[:6]
        proofs = evidence.setdefault(key, {})
        for src in (earliest,first,next_row):
            if preview_ids is not None:
                # The same image can recur under another receipt. Bind every
                # supporting receipt, but count distinct frames only.
                preview_ids.add(src['preview_id'])
            proofs[src['frame_sha256']] = [src['preview_id'], src['lease_id'], src['monitor_generation'],
                src['page_token'],src['created_at'],sha256(src['text'].encode()).hexdigest()]
        item['observations'] = len(proofs)
    return list(books.values()), list(evidence.values())


def daily_reading_topics(c, child, day, formal):
    """Build the observation draft by capture day, independently of session completion.

    A session's formal report owns its original day. Never route a pending
    formal report's topics around approval via the separate observation draft.
    """
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not _can_read(c, tables) or not {'daily_report', 'deletion_job'} <= tables:
        return {}
    if c.execute("SELECT 1 FROM deletion_job WHERE child_id=? AND status!='completed' LIMIT 1", (child,)).fetchone():
        return {}
    begin = datetime.fromisoformat(day + 'T00:00:00+08:00')
    sessions = c.execute("""
        SELECT DISTINCT p.session_id FROM document_ocr_preview p
        WHERE p.child_id=? AND julianday(p.created_at)>=julianday(?) AND julianday(p.created_at)<julianday(?)
          AND NOT EXISTS (SELECT 1 FROM daily_report d WHERE d.child_id=p.child_id
            AND d.session_id=p.session_id AND (d.report_date=? OR d.report_date IS NULL))
        ORDER BY p.session_id
    """, (child, begin.isoformat(), (begin + timedelta(days=1)).isoformat(), day))
    books, previews, proof = {}, set(), []
    for (session,) in sessions:
        if not session:
            continue
        labels, bindings = _repeated_topics(c, child, session, begin, formal, preview_ids=previews)
        for book, sources in zip(labels, bindings):
            key = _key(book)
            item, frames = books.setdefault(key, (book, set()))
            item['topics'] = list(dict.fromkeys(item['topics'] + book['topics']))[:6]
            frames.update(sources)
            item['observations'] = len(frames)
            item['observed_at'] = min(item['observed_at'], book['observed_at'],
                                      key=lambda t: datetime.fromisoformat(t.replace('Z', '+00:00')))
            proof.append((session, sources))
    if not books:
        return {}
    version = sha256(json.dumps(proof, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return {'items': [item for item, _ in books.values()], 'preview_ids': sorted(previews),
            'source_version': version}


def report_textbooks(connection, child_id, session_id):
    """Read isolated, verifiable sources for one session on its original study day."""
    from .agent_runtime import _RuntimeTransactionDatabase
    from .daily_visual_evidence import project_daily_visual_evidence
    from .report_calendar import study_day
    own = not connection.in_transaction
    if own:
        connection.execute('BEGIN')
    try:
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'document_page_revision','daily_session','capture_artifact','daily_plan','deletion_job',
                'observed_question','observed_question_occurrence'} <= tables:
            return {}
        if not connection.execute('SELECT 1 FROM daily_session WHERE child_id=? AND session_id=?',
                                  (child_id,session_id)).fetchone():
            return {}
        if connection.execute("""SELECT 1 FROM deletion_job WHERE child_id=?
                AND status!='completed' LIMIT 1""", (child_id,)).fetchone():
            return {}
        has_pages = connection.execute('SELECT 1 FROM document_page_revision WHERE child_id=? AND session_id=? LIMIT 1',
                                       (child_id,session_id)).fetchone()
        has_preview = _can_read(connection,tables) and connection.execute(
            'SELECT 1 FROM document_ocr_preview WHERE child_id=? AND session_id=? LIMIT 1',(child_id,session_id)).fetchone()
        if not (has_pages or has_preview):
            return {}
        day = study_day(connection, session_id)
        if 'daily_report' in tables and connection.execute("""SELECT 1 FROM daily_report
                WHERE child_id=? AND session_id=? AND report_date IS NOT ? LIMIT 1""",
                (child_id,session_id,day)).fetchone():
            return {}
        items,proof = [],[]
        if has_pages:
            view = _RuntimeTransactionDatabase(connection)
            timing = {}
            visual = project_daily_visual_evidence(view, child_id, day, timing_out=timing)
            if visual.get('textbooks'):
                items, proof = formal_books(visual['pages'], timing, session_id=session_id)
        if has_preview:
            begin = datetime.fromisoformat(day + 'T00:00:00+08:00')
            labels, bindings = _repeated_topics(connection, child_id, session_id, begin, items)
            items.extend(labels)
            proof.extend(bindings)
        if not items:
            return {}
        raw = json.dumps([child_id,session_id,day,items,proof],ensure_ascii=False,sort_keys=True,
                         separators=(',',':'),allow_nan=False).encode()
        return dict(items=items, source_version=sha256(raw).hexdigest())
    finally:
        if own and connection.in_transaction:
            connection.rollback()
