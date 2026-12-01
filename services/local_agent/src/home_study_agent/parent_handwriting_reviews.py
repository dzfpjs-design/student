"""Parents' original-paper transcriptions. These records have no path to scoring or child answers."""
from collections import Counter
import math

from .mistake_learning_intake import _digest, _now


SCHEMA = """
CREATE TABLE IF NOT EXISTS parent_handwriting_review(
  child_id TEXT NOT NULL REFERENCES child_profile ON DELETE CASCADE,
  page_id TEXT NOT NULL REFERENCES parent_assisted_page ON DELETE CASCADE,
  line_key TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision>=1),
  action TEXT NOT NULL CHECK(action IN ('save','revoke')), text TEXT, question_mistake_id TEXT,
  number INTEGER, section TEXT, updated_at TEXT NOT NULL,
  action_id TEXT NOT NULL UNIQUE, request_hash TEXT NOT NULL,
  PRIMARY KEY(child_id,page_id,line_key,revision)
);
"""


def _line_key(child, page, work, sources):
    if not isinstance(work, dict) or work.get('review_required') is not True:
        return None
    source = work.get('region_source_id', work.get('source_id'))
    provenance = work.get('source_ids', [work.get('source_id')])
    text = work.get('text')
    region = work.get('region')
    if (not isinstance(source,str) or source not in sources or not isinstance(provenance,list) or source not in provenance
            or not isinstance(text,str) or not text.strip() or not isinstance(region,dict)):
        return None
    coords = [region.get(k) for k in ('x','y','width','height')]
    if (any(type(n) not in (int,float) or not math.isfinite(n) or n < 0 for n in coords)
            or min(coords[2:]) <= 0):
        return None
    # Source records are immutable. Changes to OCR text/geometry create a
    # distinct observation; cloud readbacks, other rows and display order do not.
    return _digest(['parent_handwriting_line_v1',child,page,source,[float(n) for n in coords],text])


def add_handwriting_reviews(c, child, page, readings, sources):
    rows = c.execute("""SELECT r.* FROM parent_handwriting_review r JOIN (
        SELECT line_key,MAX(revision) AS revision FROM parent_handwriting_review
        WHERE child_id=? AND page_id=? GROUP BY line_key) latest USING(line_key,revision)
        WHERE r.child_id=? AND r.page_id=? ORDER BY r.updated_at,r.line_key""", (child,page,child,page))
    saved = {}
    for row in rows:
        review = None
        if row['action'] == 'save':
            review = {k:row[k] for k in ('text','question_mistake_id','number','section','updated_at')}
        saved[row['line_key']] = dict(line_key=row['line_key'], parent_review=review,
                                       parent_review_revision=row['revision'])
    work = readings.get('written_response_candidates', [])
    keys = [_line_key(child,page,item,sources) for item in work]
    counts = Counter(keys)
    for item, key in zip(work, keys):
        if key is not None and counts[key] == 1:
            item.update(saved.pop(key, dict(line_key=key,parent_review=None,parent_review_revision=0)))
    readings['detached_parent_reviews'] = [entry for entry in saved.values() if entry['parent_review'] is not None]


def write_handwriting_review(c, child, page_id, request, page):
    from .parent_assisted_pages import AssistedPageError
    key = request['line_key']
    mode = request['action']
    text = request.get('text')
    question_id = request.get('question_mistake_id')
    if mode == 'save':
        if (not isinstance(text,str) or not 1 <= len(text.strip()) <= 300
                or any(ord(ch) < 32 and ch not in ('\n','\t') for ch in text)):
            raise AssistedPageError('ASSISTED_HANDWRITING_TEXT_INVALID')
        text = text.strip()
    elif mode != 'revoke' or text is not None or question_id is not None:
        raise AssistedPageError('ASSISTED_HANDWRITING_ACTION_INVALID')
    signature = _digest([child,page_id,key,mode,text,question_id,request['expected_revision']])
    previous = c.execute('SELECT request_hash FROM parent_handwriting_review WHERE action_id=?',
                         (request['client_action_id'],)).fetchone()
    if previous:
        if previous['request_hash'] != signature:
            raise AssistedPageError('ASSISTED_HANDWRITING_ACTION_CONFLICT')
        return
    candidates = list(page.get('written_response_candidates', []))
    if mode == 'revoke':
        candidates.extend(page['detached_parent_reviews'])
    lines = [line for line in candidates if line.get('line_key') == key]
    if len(lines) != 1:
        raise AssistedPageError('ASSISTED_HANDWRITING_LINE_NOT_FOUND')
    line = lines[0]
    if line['parent_review_revision'] != request['expected_revision']:
        raise AssistedPageError('ASSISTED_HANDWRITING_REVISION_CONFLICT')
    if mode == 'revoke' and line['parent_review'] is None:
        raise AssistedPageError('ASSISTED_HANDWRITING_REVIEW_NOT_FOUND')
    number, section = None, None
    if question_id is not None:
        questions = [q for q in page['questions'] if q['mistake_id'] == question_id and type(q['number']) is int]
        if len(questions) != 1:
            raise AssistedPageError('ASSISTED_HANDWRITING_QUESTION_INVALID')
        number, section = questions[0]['number'], questions[0]['section']
    c.execute("""INSERT INTO parent_handwriting_review
        (child_id,page_id,line_key,revision,action,text,question_mistake_id,number,section,updated_at,action_id,request_hash)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (child,page_id,key,line['parent_review_revision']+1,mode,text,question_id,number,section,_now(),
         request['client_action_id'],signature))
