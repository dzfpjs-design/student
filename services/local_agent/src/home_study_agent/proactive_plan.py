"""Local, edition-scoped teaching calendars. Only neutral catalogue labels leave day_context."""
from __future__ import annotations

import hashlib
import heapq
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from .knowledge_graph.official_catalog import CATALOGUES, _slug
from .ordinary_learning_text_projection import _known_family_names, _plain


class PlanError(ValueError):
    def __init__(self, code, message, status=409):
        super().__init__(message)
        self.code, self.status = code, status


def _need(condition, code, message, status=409):
    if not condition:
        raise PlanError(code, message, status)


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _today():
    return date.today()


def _date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError()
        return parsed
    except (TypeError, ValueError):
        raise PlanError('PLAN_DATE_INVALID', '请选择有效的年月日。', 422)


def _now():
    return datetime.now(timezone.utc).isoformat()


def _table(c, name):
    return c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def ensure_schema(c):
    # Never implicitly commit the caller's transaction.
    c.execute("""CREATE TABLE IF NOT EXISTS proactive_plan(
      plan_id TEXT PRIMARY KEY,child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
      title TEXT NOT NULL,subject TEXT NOT NULL,grade TEXT NOT NULL,semester TEXT NOT NULL,edition TEXT NOT NULL,
      selection_version INTEGER,source_hash TEXT NOT NULL,coverage_json TEXT NOT NULL,
      start_date TEXT NOT NULL,end_date TEXT NOT NULL,weekdays_json TEXT NOT NULL,minutes_per_lesson INTEGER NOT NULL,
      total_days INTEGER NOT NULL,current_day INTEGER NOT NULL,status TEXT NOT NULL,
      weak_json TEXT NOT NULL,version INTEGER NOT NULL,created_at TEXT NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS proactive_plan_day(
      plan_id TEXT NOT NULL REFERENCES proactive_plan(plan_id) ON DELETE CASCADE,day_number INTEGER NOT NULL,
      original_date TEXT NOT NULL,scheduled_date TEXT NOT NULL,goals_json TEXT NOT NULL,
      review_json TEXT NOT NULL,results_json TEXT,completed_at TEXT,completed_minutes_planned INTEGER,
      learner_state_cutoff TEXT,PRIMARY KEY(plan_id,day_number))""")
    if 'completed_minutes_planned' not in {row[1] for row in c.execute('PRAGMA table_info(proactive_plan_day)')}:
        c.execute('ALTER TABLE proactive_plan_day ADD COLUMN completed_minutes_planned INTEGER')
    if 'learner_state_cutoff' not in {row[1] for row in c.execute('PRAGMA table_info(proactive_plan_day)')}:
        c.execute('ALTER TABLE proactive_plan_day ADD COLUMN learner_state_cutoff TEXT')
        # A sheet or lesson delivered by an older release already has a fixed teaching contract.
        if _table(c, 'proactive_practice_batch'):
            c.execute("""UPDATE proactive_plan_day AS d SET learner_state_cutoff='legacy' WHERE EXISTS
                (SELECT 1 FROM proactive_practice_batch b WHERE b.plan_id=d.plan_id AND b.day_number=d.day_number)""")
        if _table(c, 'tutor_turn'):
            c.execute("""UPDATE proactive_plan_day SET learner_state_cutoff='legacy' WHERE (plan_id,day_number) IN
                (SELECT json_extract(t.output_envelope_json,'$.review_course_lesson.plan_id'),
                        json_extract(t.output_envelope_json,'$.review_course_lesson.day_number') FROM tutor_turn t
                 WHERE json_valid(t.output_envelope_json) AND json_type(t.output_envelope_json,'$.review_course_lesson')='object')""")
    c.execute("""CREATE TABLE IF NOT EXISTS proactive_plan_action(
      child_id TEXT NOT NULL,action_id TEXT NOT NULL,plan_id TEXT NOT NULL REFERENCES proactive_plan(plan_id) ON DELETE CASCADE,
      request_hash TEXT NOT NULL,PRIMARY KEY(child_id,action_id))""")
    c.execute('CREATE INDEX IF NOT EXISTS proactive_plan_owner ON proactive_plan(child_id,subject,status)')


def _semester(value):
    terms = {'上学期':'上册', '下学期':'下册', '上册':'上册', '下册':'下册'}
    _need(isinstance(value,str) and value in terms, 'PLAN_TERM_INVALID', '请选择上册或下册。', 422)
    return terms[value]


def _profile(c, child):
    row = c.execute("SELECT grade FROM child_profile WHERE child_id=? AND status='active'", (child,)).fetchone()
    _need(row, 'PLAN_CHILD_NOT_FOUND', '未找到当前学生档案。', 404)
    _need(not c.execute("""SELECT 1 FROM deletion_job WHERE child_id=? AND target_type='child_scope'
        AND status!='completed' AND scope IN ('learning','knowledge','tutor','media','all_history')""",(child,)).fetchone(),
        'PLAN_DATA_BUSY','正在处理这份学习资料，请稍后重试。')
    return row['grade']


def _selection(c, child_id, subject, semester, grade):
    if not _table(c, 'curriculum_supply_selection'):
        return None
    row = c.execute("""SELECT version,scope_json FROM curriculum_supply_selection WHERE child_id=? AND subject=?
                     ORDER BY version DESC LIMIT 1""",(child_id,subject)).fetchone()
    if row is None:
        return None
    scope = json.loads(row['scope_json'])
    if scope.get('grade') != grade or scope.get('semester') != {'上册':'上学期','下册':'下学期'}[semester]:
        return None
    source = c.execute("""SELECT content_hash FROM knowledge_source WHERE child_id=? AND source_id=? AND grade_band=?
        AND subject=? AND version_label=? AND review_status='approved' AND license_status IN ('public','family_owned_index')
        AND source_type IN ('textbook_index','school_material','curriculum')
        AND (effective_from IS NULL OR effective_from<=date('now','localtime'))
        AND (effective_to IS NULL OR effective_to>=date('now','localtime'))""",
        (child_id, scope.get('textbook_source_id'),grade,subject,scope.get('edition'))).fetchone()
    return (scope['edition'], row['version'], source['content_hash'] if source else None)


def _topics(c, grade, subject, semester, edition=None):
    return c.execute("""SELECT ct.topic_id,ct.unit_title,ct.title,ct.version_title
        FROM curriculum_topic ct JOIN curriculum_corpus cc USING(corpus_id)
        WHERE cc.status='ready' AND cc.review_status='approved_baseline' AND cc.license_status='public_personal_use'
        AND ct.maturity IN ('source_structured','verified') AND ct.grade_title=?
        AND replace(replace(ct.subject_title,'小学',''),'初中','')=?
        AND (ct.semester=? OR ct.semester=?) AND ct.version_title IS NOT NULL AND ct.version_title!=''
        AND (? IS NULL OR ct.version_title=?) ORDER BY ct.rowid""",
        (grade,subject,semester,{'上册':'上学期','下册':'下学期'}[semester],edition,edition)).fetchall()


def _normalize(value):
    return re.sub(r'[\W_]+','',value.casefold())


def _unit_order(name, original):
    english = re.match(r'^\s*(unit|project)\s*(\d+)\b', name, re.I)
    if english:
        index = int(english[2])
        return index if english[1].lower()=='unit' else index*4+.5
    match = re.match(r'^(?:第)?([0-9]+|[一二三四五六七八九十]+)(?:[、.．]|单元|章)', name)
    if not match:
        return 10000 + original
    num = match.group(1)
    if num.isdecimal():
        return int(num)
    digits = '〇一二三四五六七八九'
    if '十' in num:
        left, right = num.split('十',1)
        return (digits.find(left) if left else 1)*10 + (digits.find(right) if right else 0)
    return digits.find(num)


# Local cross-language lookup of broad concepts; the cloud only receives our
# separately authored task, never the matching printed chapter or lesson label.
# These are not approved draft-graph labels or mastery assertions.
_COURSE_CONCEPTS = {
    ('四年级', '数学'): {
        '运用升和毫升估量液体并换算': ('升和毫升', '认识毫升'),
        '比较同一物体从不同方向看到的形状': ('观察物体', '从前面右面和上面观察'),
        '依据条件整理信息并确定解题顺序': ('解决问题的策略',),
        '判断事件发生的可能程度': ('可能性',),
        '按重复单元预测周期中指定位置': ('简单的周期',),
        '用测量数据比较活动前后的变化': ('运动与身体变化',),
        '除数是两位数的除法': ('除以两位数', '试商', '除数是整十数'),
        '商的变化规律': ('商不变的规律',),
        '四则混合运算顺序': ('四则混合运算',),
        '数据收集与整理': ('数据的分段整理',),
        '线段直线射线': ('射线直线和角',),
    },
    ('四年级', '英语'): {
        '喜欢与偏好表达': ('i like', 'do you like'),
        '简单邀请与建议': ("let's make", 'let us make'),
        '用英语询问物品数量并作答': ('how many',),
        '描述自己能做和暂时不能做的事': ('i can', 'can you'),
        '地点与方位表达': ('new home', 'where is', 'where are'),
        '食物与购物表达': ('snack bar', 'how much'),
        '比较并描述人物或玩偶的外貌': ('dolls',),
        '人物信息询问': ('profile',),
    },
}


def authored_terms(grade, subject):
    """Course identity comes from neutral goals, never textbook search hints."""
    terms = {atom: f'catalog-atom:{grade}:{subject}:{_slug(atom)}'
             for sub,gr,track,_,_,_,atoms in CATALOGUES if (sub,gr,track)==(subject,grade,'school') for atom in atoms}
    for title in _COURSE_CONCEPTS.get((grade,subject), {}):
        terms.setdefault(title,'course-skill:'+_hash([grade,subject,title]))
    return terms


def _inventory(c, child, grade, subject, semester, edition):
    rows = _topics(c,grade,subject,semester,edition)
    _need(rows,'PLAN_TEXTBOOK_UNAVAILABLE','本机没有这套教材本册的已整理目录，请在家长中心核对教材版本。')
    chapters = defaultdict(list)
    for row in rows:
        chapters[row['unit_title'] or row['title']].append(row)
    # This catalogue's neutral teaching labels were independently written by the project.
    # A commercial lesson title may match locally, but is never used as its cloud replacement.
    terms = authored_terms(grade, subject)
    aliases = _COURSE_CONCEPTS.get((grade,subject), {})
    graph = _table(c,'kg_node')
    graph_ids, blocked_titles, reviewed_ids = {}, set(), set()
    if graph:
        for row in c.execute("""SELECT node_id,title,canonical_key,review_status,status FROM kg_node
                WHERE node_type='knowledge_point' AND json_extract(scope_json,'$.grade')=?
                AND json_extract(scope_json,'$.subject')=? AND json_extract(scope_json,'$.track')='school'
                AND (json_extract(scope_json,'$.child_id') IS NULL OR json_extract(scope_json,'$.child_id')=?)
                AND license_boundary='official_standard'""",(grade,subject,child)):
            if terms.get(row['title']) == row['canonical_key']:
                if row['status']=='active' and row['review_status'] not in ('rejected','restricted'):
                    # A neutral authored label keeps its existing course identity. Only a
                    # reviewed endpoint can change the sequence of the child's lessons.
                    graph_ids[row['title']]=row['node_id']
                    if row['review_status']=='approved':
                        reviewed_ids.add(row['node_id'])
                else:
                    blocked_titles.add(row['title'])
    names = _known_family_names(c)
    allowed = {}
    for title, ident in terms.items():
        if title not in blocked_titles:
            try:
                _plain(title,names)
                allowed[title]=graph_ids.get(title,ident)
            except ValueError:
                continue
    goals, edges, mapped, seen = [], [], [], set()
    units = sorted(chapters, key=lambda name: _unit_order(name,list(chapters).index(name)))
    for unit in units:
        texts = [_normalize(unit), *(_normalize(row['title']) for row in chapters[unit])]
        matches = [title for title in allowed
                   if any(_normalize(term) in text for term in (title,*aliases.get(title,())) for text in texts)]
        if matches:
            mapped.append(unit)
            for title in matches:
                if allowed[title] not in seen:
                    seen.add(allowed[title])
                    goals.append(dict(node_id=allowed[title],title=title,cloud_eligible=True,
                                      origin='project_authored' if allowed[title].startswith('course-skill:') else 'knowledge_catalog'))
        else:
            # Keep uncovered chapters in the parent's plan; never silently drop a unit or export its caption.
            ident = 'edition-unit:'+_hash([grade,subject,semester,edition,unit])
            goals.append(dict(node_id=ident,title=unit,cloud_eligible=False,origin='local_textbook'))
    if graph and _table(c,'kg_edge'):
        ids = {goal['node_id'] for goal in goals} & reviewed_ids
        for row in c.execute("""SELECT source_node_id,target_node_id FROM kg_edge WHERE relation_type='prerequisite_of'
                            AND review_status='approved'"""):
            if row[0] in ids and row[1] in ids:
                edges.append((row[0],row[1]))
    goals = _prerequisites(goals, edges)
    coverage = {'source_topics':len(rows),'chapters':len(chapters),'matched_chapters':len(mapped),
                'unmatched_chapters':[unit for unit in units if unit not in mapped]}
    digest = _hash([sorted(tuple(row) for row in rows),goals,sorted(edges)])
    return goals, coverage, digest


def _day_goals(goals, index, days):
    # Short books repeat the current topic when the family requests extra lessons.
    start = index*len(goals)//days
    stop = (index+1)*len(goals)//days
    return goals[start:max(start+1,stop)]


def _checked_day_material(day, plan, inventory):
    """Only curriculum labels and bounded observations may enter a new teaching prompt."""
    try:
        goals, reviews = json.loads(day['goals_json']), json.loads(day['review_json'])
        weak = json.loads(plan['weak_json'])
        expected = _day_goals(inventory, day['day_number']-1, plan['total_days'])
        valid = goals == expected and isinstance(reviews, list) and isinstance(weak, list)
        for review in reviews:
            findings = review.get('weak_at', [])
            valid = (valid and review in weak and {k:v for k,v in review.items() if k!='weak_at'} in inventory
                     and isinstance(findings, list) and all(set(v)=={'level','kind'}
                     and v['level'] in ('基础题','变式题','提高题')
                     and v['kind'] in ('incorrect','partial','unconfirmed','needed_help') for v in findings))
    except (TypeError, ValueError, AttributeError, KeyError):
        valid = False
    _need(valid, 'PLAN_SOURCE_CHANGED', '本课知识点或复习内容已修改，请重新核对课程。')
    return goals, reviews


def _prerequisites(goals, edges):
    position={goal['node_id']:i for i,goal in enumerate(goals)}
    degree=[0]*len(goals)
    following=defaultdict(list)
    for source,target in set(edges):
        degree[position[target]] += 1
        following[position[source]].append(position[target])
    ready=[i for i,count in enumerate(degree) if count==0]
    heapq.heapify(ready)
    ordered=[]
    while ready:
        i=heapq.heappop(ready)
        ordered.append(goals[i])
        for j in following[i]:
            degree[j]-=1
            if degree[j]==0:
                heapq.heappush(ready,j)
    _need(len(ordered)==len(goals),'PLAN_GRAPH_CYCLE','本册的知识点先后关系存在冲突，需复核后排课。')
    return ordered


def _constraints(weekdays, minutes):
    _need(isinstance(weekdays,(tuple,list)) and weekdays and all(type(v) is int and 1<=v<=7 for v in weekdays),
          'PLAN_CALENDAR_INVALID','请选择每周至少一个有效上课日。',422)
    _need(type(minutes) is int and 1<=minutes<=180,'PLAN_DURATION_INVALID','每节课时长应为 1 至 180 分钟。',422)
    return sorted(set(weekdays))


def _dates(start, end, week, count):
    answer=[]
    cursor=start
    while len(answer)<count and cursor<=end:
        if cursor.isoweekday() in week:
            answer.append(cursor.isoformat())
        if cursor==end: break
        cursor+=timedelta(days=1)
    _need(len(answer)==count,'PLAN_CALENDAR_TOO_SHORT','指定日期和上课日排不下这些课次，请延长结束日期或增加上课日。',422)
    return answer


def _name(value):
    _need(isinstance(value,str) and 1<=len(value.strip())<=80 and all(ord(ch)>=32 for ch in value),
          'PLAN_TITLE_INVALID','请输入 1 至 80 字的课程名称。',422)
    return value.strip()


def _owned(c, child, plan_id):
    _profile(c,child)
    row=c.execute("SELECT * FROM proactive_plan WHERE plan_id=? AND child_id=?",(plan_id,child)).fetchone()
    _need(row,'PLAN_NOT_FOUND','未找到这名学生的课程计划。',404)
    return row


def _current_lesson_minutes(c, row):
    if _table(c, 'proactive_practice_item'):
        printed = c.execute("""SELECT json_extract(validation_json,'$.workload.time_budget.lesson_minutes')
                               FROM proactive_practice_item WHERE plan_id=? AND day_number=? AND position=1""",
                            (row['plan_id'], row['current_day'])).fetchone()
        if printed and printed[0]:
            return printed[0]
    return row['minutes_per_lesson']


def _recorded_results(day):
    results = json.loads(day['results_json'] or '[]')
    for result in results:
        # Sheets completed before a child could explicitly declare independence
        # stored true for every unchecked box. Preserve the original record.
        if result['independent'] is True and not result.get('independence_confirmed'):
            result['independent'] = None
    return results


def ungraded_practice(c, child_id, *, plan_id=None, session_id=None):
    """Pending work for parent follow-up. No transcript, grade or mastery evidence.

    One row per item. A submitted draft takes precedence over any photo.
    For an unsubmitted sheet, only the latest admitted capture may count.
    A closed session does not authorize reopening a draft in another session.
    """
    if not all(_table(c, name) for name in ('proactive_practice_item', 'proactive_practice_capture',
                                            'privacy_storage_generation', 'deletion_job')):
        return []
    rows = c.execute("""
        SELECT i.item_id, p.subject, i.level, i.position, s.status, i.pending_answer IS NULL,
            CASE WHEN i.pending_answer IS NULL THEN a.created_at
                WHEN json_valid(i.validation_json) THEN json_extract(i.validation_json, '$.pending_submitted_at') END
        FROM proactive_plan p JOIN child_profile child ON child.child_id=p.child_id
        JOIN proactive_practice_batch b ON b.plan_id=p.plan_id AND b.child_id=p.child_id
             AND b.day_number=p.current_day AND b.state='ready'
        JOIN proactive_practice_item i ON i.plan_id=p.plan_id AND i.day_number=b.day_number AND i.child_id=p.child_id
        LEFT JOIN proactive_practice_capture pc ON pc.item_id=i.item_id AND pc.child_id=i.child_id
             AND CASE WHEN i.pending_answer IS NULL THEN pc.rowid=(
                 SELECT max(recent.rowid) FROM proactive_practice_capture recent
                 WHERE recent.item_id=i.item_id AND recent.child_id=i.child_id)
             ELSE pc.artifact_id=i.pending_artifact_ref END
        JOIN daily_session s ON s.child_id=i.child_id AND s.status IN ('active','completed')
             AND s.session_id=CASE WHEN i.pending_answer IS NULL THEN pc.session_id ELSE i.pending_session END
        LEFT JOIN capture_artifact a ON a.artifact_id=pc.artifact_id AND a.child_id=i.child_id
             AND a.session_id=s.session_id AND a.artifact_type='course_practice_ocr' AND a.local_path IS NULL
        WHERE p.child_id=? AND child.status='active' AND p.grade=child.grade AND i.judgement IS NULL
             AND (? IS NULL OR p.plan_id=?) AND (? IS NULL OR s.session_id=?)
             AND NOT EXISTS (SELECT 1 FROM deletion_job d WHERE d.child_id=p.child_id
                 AND d.target_type='child_scope' AND d.status!='completed'
                 AND d.scope IN ('learning','tutor','knowledge','media','all_history'))
             AND ((length(i.pending_answer)>0 AND i.pending_artifact_ref IS NULL) OR (
                 pc.session_id=s.session_id AND pc.revision=s.observation_revision
                 AND s.observation_status='enabled' AND pc.generation=(
                     SELECT generation FROM privacy_storage_generation WHERE singleton=1)
                 AND CASE WHEN json_valid(a.details_json)
                     THEN json_extract(a.details_json,'$.local_pipeline.image_sha256')=pc.digest END))
        ORDER BY i.position,i.item_id""", (child_id,plan_id,plan_id,session_id,session_id))
    return [dict(item_id=item, subject=subject, level=level, position=position, submitted_at=at,
                 followup='resubmit' if status=='completed' else 'paper' if paper else 'review')
            for item,subject,level,position,status,paper,at in rows]


def _ongoing_practice(c, plan):
    """Read the issued sheet only. Do not advance or rewrite a partially graded day."""
    if not _table(c, 'proactive_practice_item'):
        return [], None
    from .proactive_practice import answer_independence, valid_graded_item
    rows = c.execute("""SELECT i.*
        FROM proactive_practice_item i JOIN proactive_practice_batch b
        USING (plan_id,day_number,child_id)
        WHERE i.plan_id=? AND i.day_number=? AND i.child_id=? AND b.state='ready'""",
        (plan['plan_id'],plan['current_day'],plan['child_id'])).fetchall()
    if not rows:
        return [], None
    waiting = ungraded_practice(c, plan['child_id'], plan_id=plan['plan_id'])
    checked, pending = [], len(waiting)
    for item in rows:
        if not item['judgement']:
            continue
        if not valid_graded_item(c, item):
            pending += 1
            continue
        checked.append(dict(judgement=item['judgement'], independent=answer_independence(item), level=item['level']))
    progress = dict(total=len(rows), checked=len(checked), awaiting_review=pending)
    for kind in ('paper','resubmit'):
        positions = [row['position'] for row in waiting if row['followup']==kind]
        if positions:
            progress[kind+'_positions'] = positions
    return checked, progress


def _view(c,row):
    from .course_learning_state import choices, family_view
    from .course_workload import LEVELS
    plan={key:row[key] for key in ('plan_id','child_id','title','grade','subject','semester','edition','start_date',
                            'end_date','minutes_per_lesson','total_days','current_day','status','version')}
    current_minutes = _current_lesson_minutes(c, row)
    days=[]
    for day in c.execute('SELECT * FROM proactive_plan_day WHERE plan_id=? ORDER BY day_number',(row['plan_id'],)).fetchall():
        state='completed' if day['completed_at'] else ('current' if day['day_number']==row['current_day'] else 'upcoming')
        progress = None
        if state == 'current':
            results, progress = _ongoing_practice(c, row)
        else:
            results = _recorded_results(day)
        outcomes={'correct_independent':0,'correct_assisted':0,'correct_unconfirmed':0,'incorrect':0,'partial':0}
        assisted = {}
        for answer in results:
            label=answer['judgement']
            if label=='correct':
                label={True:'correct_independent', False:'correct_assisted', None:'correct_unconfirmed'}[answer['independent']]
            elif label in ('incorrect', 'partial') and answer['independent'] is False:
                # This breakdown is a subset of the need-for-review count.
                level = answer.get('level') if answer.get('level') in LEVELS else '未分层练习'
                assisted.setdefault(level, dict(level=level, incorrect=0, partial=0))[label] += 1
            outcomes[label]+=1
        minutes = day['completed_minutes_planned'] or (current_minutes if state=='current' else row['minutes_per_lesson'])
        days.append({'lesson_minutes': minutes, 'completed_minutes_planned':day['completed_minutes_planned'],'outcome_counts':outcomes,
                     **({'practice_progress':progress} if progress else {}),
                     **({'assisted_review':[assisted[k] for k in (*LEVELS, '未分层练习') if k in assisted]} if assisted else {}),
                     'day_number':day['day_number'],'status':state,'original_date':day['original_date'],
                    'scheduled_date':day['scheduled_date'],'completed_at':day['completed_at'],'goals':json.loads(day['goals_json']),
                    'review_goals':json.loads(day['review_json'])})
        if state == 'current' and row['status'] == 'active':
            focus = choices(c, child_id=row['child_id'], subject=row['subject'],
                            goals=days[-1]['goals'] + days[-1]['review_goals'], as_of=day['learner_state_cutoff'])
            if focus:
                days[-1]['teaching_focus'] = family_view(focus)
    return {**plan,'days':days,'weekdays':json.loads(row['weekdays_json']),'coverage':json.loads(row['coverage_json']),
            'completed_days':sum(bool(day['completed_at']) for day in days),'weak_goals':json.loads(row['weak_json'])}


def _action(c,child,action,request):
    _need(isinstance(action,str) and 1<=len(action)<=200,'PLAN_ACTION_REQUIRED','请求编号无效，请重试。',422)
    found=c.execute('SELECT * FROM proactive_plan_action WHERE child_id=? AND action_id=?',(child,action)).fetchone()
    if found:
        _need(found['request_hash']==_hash(request),'PLAN_ACTION_CONFLICT','该请求已用于另一项课程操作。')
        return _view(c,_owned(c,child,found['plan_id']))
    return None


class ProactivePlan:
    def __init__(self,database):
        self.database=database
        with database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            ensure_schema(c)
            c.commit()

    def textbooks(self,*,child_id,subject,semester):
        term=_semester(semester)
        with self.database.connect() as c:
            grade=_profile(c,child_id)
            selection=_selection(c,child_id,subject,term,grade)
            counts=defaultdict(int)
            for row in _topics(c,grade,subject,term):
                counts[row['version_title']]+=1
        return [{'edition':edition,'semester':term,'topic_count':count,'selected':bool(selection and selection[0]==edition and selection[2])}
                for edition,count in sorted(counts.items())]

    def create(self,*,child_id,subject,semester,days,client_action_id,title=None,start_date=None,end_date=None,
               weekdays=None,minutes_per_lesson=25,edition=None):
        term=_semester(semester)
        _need(type(days) is int and 1<=days<=120,'PLAN_DAYS_INVALID','课次数应为 1 至 120 次。',422)
        week=_constraints(list(range(1,8)) if weekdays is None else weekdays,minutes_per_lesson)
        request=['create',subject,term,days,title,start_date,end_date,week,minutes_per_lesson,edition]
        with self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            previous=_action(c,child_id,client_action_id,request)
            if previous: return previous
            grade=_profile(c,child_id)
            selected=_selection(c,child_id,subject,term,grade)
            _need(edition or (selected and selected[2]),'PLAN_TEXTBOOK_REQUIRED','请先在课程设置中选择并确认这名学生使用的教材版本。')
            use_selected = selected and (edition is None or edition==selected[0])
            if use_selected:
                _need(selected[2],'PLAN_SOURCE_WITHDRAWN','这名学生的教材来源已变更，请核对后重新选择。')
            book=edition or selected[0]
            goals,coverage,inventory_hash=_inventory(c,child_id,grade,subject,term,book)
            _need(len(goals)<=days*3,'PLAN_DURATION_TOO_SHORT',f'本册有 {len(goals)} 项教学目标。为留出练习时间，请至少安排 {(len(goals)+2)//3} 节课。',422)
            start=_date(start_date) if start_date else _today()
            if end_date:
                end=_date(end_date)
            else:
                end=start+timedelta(days=min(7*days,(date.max-start).days))
            dates=_dates(start,end,week,days)
            key=str(uuid4())
            c.execute("""INSERT INTO proactive_plan VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key,child_id,_name(title if title is not None else f'{grade}{subject}{term}复习'),subject,grade,term,book,
                 selected[1] if use_selected else None,_hash([inventory_hash,selected[2] if use_selected else None]),
                 _json(coverage),start.isoformat(),end_date or dates[-1],_json(week),minutes_per_lesson,days,1,'active','[]',1,_now()))
            for i,when in enumerate(dates):
                selected_goals=_day_goals(goals,i,days)
                c.execute("""INSERT INTO proactive_plan_day
                          (plan_id,day_number,original_date,scheduled_date,goals_json,review_json) VALUES(?,?,?,?,?,?)""",
                          (key,i+1,when,when,_json(selected_goals),'[]'))
            c.execute('INSERT INTO proactive_plan_action VALUES(?,?,?,?)',(child_id,client_action_id,key,_hash(request)))
            c.commit()
            return _view(c,_owned(c,child_id,key))

    def get(self,*,child_id,plan_id):
        with self.database.connect() as c:
            c.execute('BEGIN')
            return _view(c,_owned(c,child_id,plan_id))

    def list(self,*,child_id):
        with self.database.connect() as c:
            c.execute('BEGIN')
            _profile(c,child_id)
            rows = c.execute('SELECT * FROM proactive_plan WHERE child_id=? ORDER BY rowid DESC',(child_id,)).fetchall()
            return [_view(c,row) for row in rows]

    def current(self,*,child_id,subject=None):
        plans=[p for p in self.list(child_id=child_id) if subject is None or p['subject']==subject]
        return next((p for p in plans if p['status']=='active'),plans[0] if plans else None)

    def agenda(self,*,child_id,date=None):
        return self.agenda_for_plans(self.list(child_id=child_id), date)

    @staticmethod
    def agenda_for_plans(plans, date=None):
        when=_date(date).isoformat() if date else _today().isoformat()
        scheduled=[]
        for p in plans:
            for d in p['days']:
                if p['status']=='paused' and not d['completed_at']:
                    continue
                overdue=d['status']=='current' and when==_today().isoformat() and d['scheduled_date']<when
                if d['scheduled_date']==when or overdue:
                    minutes = d['lesson_minutes']
                    scheduled.append({k:p[k] for k in ('plan_id','title','subject')} |
                                     {k:d[k] for k in ('day_number','status','scheduled_date')} |
                                     {'overdue':overdue, 'minutes_per_lesson':minutes})
        scheduled.sort(key=lambda item:(item['scheduled_date'],item['title'],item['day_number']))
        return {'date':when,'scheduled':scheduled,'total_minutes':sum(i['minutes_per_lesson'] for i in scheduled)}

    def update(self,*,child_id,plan_id,client_action_id,expected_version,operation,title=None,start_date=None,
               end_date=None,weekdays=None,minutes_per_lesson=None,day_number=None,scheduled_date=None):
        _need(operation in ('edit','pause','resume','reschedule'),'PLAN_OPERATION_INVALID','请选择有效的课程操作。',422)
        request=['update',plan_id,expected_version,operation,title,start_date,end_date,weekdays,minutes_per_lesson,day_number,scheduled_date]
        with self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            previous=_action(c,child_id,client_action_id,request)
            if previous: return previous
            row=_owned(c,child_id,plan_id)
            _need(type(expected_version) is int and row['version']==expected_version,'PLAN_VERSION_CHANGED','课程已更新，请刷新后再修改。')
            _need(row['status']!='completed','PLAN_ALREADY_COMPLETED','该课程已完成，记录可在课程历史中查看。')
            old=_view(c,row)
            new_title=row['title'] if title is None else _name(title)
            minutes=row['minutes_per_lesson'] if minutes_per_lesson is None else minutes_per_lesson
            week=_constraints(old['weekdays'] if weekdays is None else weekdays,minutes)
            start=_date(start_date or row['start_date'])
            end=_date(end_date or row['end_date'])
            _need(start<=end,'PLAN_DATE_INVALID','结束日期应晚于或等于开始日期。',422)
            status=row['status']
            calendar_changed=(start.isoformat()!=row['start_date'] or end.isoformat()!=row['end_date'] or week!=old['weekdays'])
            if operation in ('pause','resume'):
                _need(not any(v is not None for v in (title,start_date,end_date,weekdays,minutes_per_lesson,day_number,scheduled_date)),
                      'PLAN_OPERATION_INVALID','暂停或恢复课程时，请单独提交日程修改。',422)
                _need((operation=='pause')==(status=='active'),'PLAN_STATE_CHANGED','课程状态已改变，请刷新。')
                status='paused' if operation=='pause' else 'active'
            elif day_number is not None or scheduled_date is not None:
                _need(operation=='reschedule' and type(day_number) is int and 1<=day_number<=len(old['days'])
                      and not calendar_changed,'PLAN_DAY_INVALID','请选择要调整的单节课及其日期。',422)
                when=_date(scheduled_date)
                day=old['days'][day_number-1]
                previous_date=old['days'][day_number-2]['scheduled_date'] if day_number>1 else None
                next_date=old['days'][day_number]['scheduled_date'] if day_number<len(old['days']) else None
                _need(not day['completed_at'] and start<=when<=end and
                      (not previous_date or previous_date<=scheduled_date) and (not next_date or scheduled_date<=next_date),
                      'PLAN_DAY_ORDER','已完成课次保留原日程；新日期需在课程周期内且不打乱先后顺序。')
                c.execute('UPDATE proactive_plan_day SET scheduled_date=? WHERE plan_id=? AND day_number=?',(scheduled_date,plan_id,day_number))
            elif calendar_changed:
                pending=[d for d in old['days'] if not d['completed_at']]
                completed=[d for d in old['days'] if d['completed_at']]
                if completed:
                    _need(start.isoformat()<=completed[0]['scheduled_date'] and end.isoformat()>=completed[-1]['scheduled_date'],
                          'PLAN_COMPLETED_DATES','调整后的课程周期需包含已完成课次的原日程。')
                first=max(start,_date(completed[-1]['scheduled_date'])+timedelta(days=1)) if completed else start
                for d,when in zip(pending,_dates(first,end,week,len(pending))):
                    c.execute('UPDATE proactive_plan_day SET scheduled_date=? WHERE plan_id=? AND day_number=?',(when,plan_id,d['day_number']))
            elif operation=='reschedule':
                raise PlanError('PLAN_DATE_REQUIRED','请选择要调整的课次或日期。',422)
            c.execute("""UPDATE proactive_plan SET title=?,start_date=?,end_date=?,minutes_per_lesson=?,weekdays_json=?,
                status=?,version=version+1 WHERE plan_id=?""",(new_title,start.isoformat(),end.isoformat(),minutes,_json(week),status,plan_id))
            c.execute('INSERT INTO proactive_plan_action VALUES(?,?,?,?)',(child_id,client_action_id,plan_id,_hash(request)))
            c.commit()
            return _view(c,_owned(c,child_id,plan_id))


def day_context(c,*,child_id,session_id,plan_id,day_number,freeze_learning_state=False,include_learning_state=True):
    row=_owned(c,child_id,plan_id)
    _need(c.execute("SELECT 1 FROM daily_session WHERE child_id=? AND session_id=? AND status='active'",(child_id,session_id)).fetchone(),
          'PLAN_SESSION_REQUIRED','请先进入这名学生当前的学习会话。')
    _need(row['status']=='active' and type(day_number) is int and row['current_day']==day_number,
          'PLAN_DAY_INACTIVE','这节课当前不可开始，请回到课程日历。')
    day=c.execute('SELECT * FROM proactive_plan_day WHERE plan_id=? AND day_number=?',(plan_id,day_number)).fetchone()
    _need(day and not day['completed_at'] and day['scheduled_date']<=_today().isoformat(),
          'PLAN_DAY_NOT_DUE','还没到这节课的日期，可由家长在日历上调课。')
    grade=_profile(c,child_id)
    _need(grade==row['grade'],'PLAN_SCOPE_CHANGED','学生年级已更改，请重新核对课程范围。')
    selection=_selection(c,child_id,row['subject'],row['semester'],grade)
    selected_hash=None
    if row['selection_version'] is not None:
        _need(selection and selection[:2]==(row['edition'],row['selection_version']) and selection[2],
              'PLAN_SOURCE_CHANGED','这门课程使用的教材已更新，请重新核对课程。')
        selected_hash=selection[2]
    inventory,_,digest=_inventory(c,child_id,grade,row['subject'],row['semester'],row['edition'])
    _need(_hash([digest,selected_hash])==row['source_hash'],'PLAN_SOURCE_CHANGED','教材目录或知识点已修改，请重新核对课程。')
    goals,reviews=_checked_day_material(day,row,inventory)
    _need(all(g['cloud_eligible'] for g in goals+reviews),'PLAN_LOCAL_ONLY_TOPIC',
          '本节含仅供本地查阅的教材单元，缺少能用于云端讲题的知识点映射。')
    cutoff = day['learner_state_cutoff']
    if freeze_learning_state and cutoff is None:
        _need(c.in_transaction, 'PLAN_TRANSACTION_REQUIRED', '请重试打开本课。')
        cutoff = _now()
        c.execute('UPDATE proactive_plan_day SET learner_state_cutoff=? WHERE plan_id=? AND day_number=?',
                  (cutoff, plan_id, day_number))
    from .course_learning_state import choices
    focus = choices(c, child_id=child_id, subject=row['subject'], goals=goals+reviews, as_of=cutoff) if include_learning_state else []
    return {'grade':grade,'subject':row['subject'],'semester':row['semester'],'edition':row['edition'],'plan_id':plan_id,
            'minutes_per_lesson':_current_lesson_minutes(c, row),
            'day_number':day_number,'status':'current','goals':goals,'review_goals':reviews, 'teaching_focus':focus}


def _apply_results(weak, by_id, results):
    """Record only observable assistance/result and exercise level, never infer a misconception."""
    for key,goal in by_id.items():
        checks=[r for r in results if r['node_id']==key]
        if not checks:
            continue
        attempted_levels = {r.get('level') for r in checks
                            if r['independent'] is not None or r['judgement'] != 'correct'}
        findings = [finding for finding in weak.get(key,{}).get('weak_at',[])
                    if finding['level'] not in attempted_levels]
        if not findings and all(r['independent'] and r['judgement']=='correct' for r in checks):
            weak.pop(key,None)
            continue
        for check in checks:
            if check['independent'] and check['judgement']=='correct':
                continue
            level=check.get('level')
            if level in ('基础题','变式题','提高题'):
                kind=check['judgement']
                if kind == 'correct':
                    kind = 'unconfirmed' if check['independent'] is None else 'needed_help'
                observation={'level':level,'kind':kind}
                if observation not in findings:
                    findings.append(observation)
        weak[key]={k:v for k,v in goal.items() if k!='weak_at'}
        if findings:
            weak[key]['weak_at']=findings


def record_day_result(c,*,child_id,session_id,plan_id,day_number,results):
    """Only the practice service may call this, after checking stored host-verified receipts, in the same transaction."""
    _need(c.in_transaction,'PLAN_TRANSACTION_REQUIRED','本次练习未能保存，请重试。')
    context=day_context(c,child_id=child_id,session_id=session_id,plan_id=plan_id,day_number=day_number,
                        include_learning_state=False)
    by_id={goal['node_id']:goal for goal in context['goals']+context['review_goals']}
    _need(isinstance(results,list) and bool(results) and all(isinstance(r,dict) and r.get('node_id') in by_id
          and r.get('judgement') in ('correct','incorrect','partial') and 'independent' in r
          and (r['independent'] is None or type(r['independent']) is bool) for r in results)
          and {r['node_id'] for r in results}==set(by_id),'PLAN_PRACTICE_REQUIRED','请先核对本节所有目标的作答。')
    row=_owned(c,child_id,plan_id)
    weak={goal['node_id']:goal for goal in json.loads(row['weak_json'])}
    _need(all(r.get('level') is None or r['level'] in ('基础题','变式题','提高题') for r in results),
          'PLAN_PRACTICE_REQUIRED','练习类型无效，请重新核对。')
    results=[{key:r[key] for key in ('node_id','judgement','independent','level') if key in r} for r in results]
    for result in results:
        if result['independent'] is True:
            result['independence_confirmed'] = True
    _apply_results(weak,by_id,results)
    c.execute('UPDATE proactive_plan_day SET results_json=?,completed_at=?,completed_minutes_planned=? WHERE plan_id=? AND day_number=?',
              (_json(results),_now(),context['minutes_per_lesson'],plan_id,day_number))
    next_day=day_number+1 if day_number<row['total_days'] else None
    if next_day:
        following=c.execute('SELECT goals_json FROM proactive_plan_day WHERE plan_id=? AND day_number=?',(plan_id,next_day)).fetchone()
        primaries={g['node_id'] for g in json.loads(following[0])}
        # Keep at most two supplemental checks per lesson. Unscheduled remaining needs
        # remain on the course record. Re-tested failures rotate behind older needs.
        for key in by_id:
            if key in weak: weak[key]=weak.pop(key)
        reviews=([goal for key,goal in weak.items() if key in primaries]
                 + [goal for key,goal in weak.items() if key not in primaries][:2])
        c.execute('UPDATE proactive_plan_day SET review_json=? WHERE plan_id=? AND day_number=?',(_json(reviews),plan_id,next_day))
    c.execute('UPDATE proactive_plan SET current_day=?,weak_json=?,status=?,version=version+1 WHERE plan_id=?',
              (next_day or day_number,_json(list(weak.values())),'active' if next_day else 'completed',plan_id))
    return _view(c,_owned(c,child_id,plan_id))


def export_course_data(c, child):
    """Same local-only parent export as the rest of the learning record."""
    if not _table(c,'proactive_plan'):
        return {}
    rows = list(c.execute('SELECT * FROM proactive_plan WHERE child_id=? ORDER BY rowid',(child,)))
    data={'courses':[_view(c,row) for row in rows]}
    if _table(c,'proactive_practice_item'):
        from .proactive_practice import answer_independence
        data['practice_items']=[]
        for row in c.execute("""SELECT i.* FROM proactive_practice_item i
                JOIN proactive_plan p ON p.plan_id=i.plan_id AND p.child_id=i.child_id
                LEFT JOIN daily_session s ON s.session_id=i.submit_session AND s.child_id=i.child_id
                WHERE i.child_id=? AND (s.session_id IS NOT NULL OR (i.submit_session IS NULL AND i.judgement IS NULL))
                ORDER BY i.plan_id,i.day_number,i.position""",(child,)):
            entry={k:row[k] for k in ('item_id','plan_id','day_number','position','level','node_id',
                                      'question','answer','judgement','feedback','artifact_ref')}
            entry['independent']=answer_independence(row)
            data['practice_items'].append(entry)
        data['practice_batches']=[dict(row) for row in c.execute('SELECT plan_id,day_number,state FROM proactive_practice_batch WHERE child_id=?',(child,))]
        data['paper_captures']=[dict(row) for row in c.execute("""SELECT pc.artifact_id,pc.item_id,pc.session_id,pc.revision
            FROM proactive_practice_capture pc JOIN daily_session s USING(session_id,child_id)
            JOIN proactive_practice_item i USING(item_id,child_id)
            WHERE pc.child_id=?""",(child,))]
    return data


def purge_course_data(c, child, scope, artifact_id=None):
    if not _table(c,'proactive_plan'):
        return {}
    if scope in ('learning','knowledge','all_history'):
        return {'proactive_plan':c.execute('DELETE FROM proactive_plan WHERE child_id=?',(child,)).rowcount}
    if scope!='media' or not _table(c,'proactive_practice_item'):
        return {}
    # A confirmed paper response can alter the remaining programme. Revert only
    # those courses from the first such day, preserving the family calendar and
    # unaffected courses. Reconstruct needs from the remaining independent records.
    affected=c.execute("""SELECT plan_id,min(day_number) AS first FROM proactive_practice_item
                        WHERE child_id=? AND artifact_ref IS NOT NULL AND (? IS NULL OR artifact_ref=?)
                        GROUP BY plan_id""",(child,artifact_id,artifact_id)).fetchall()
    for row in affected:
        key,first=row
        weak={}
        by_id={}
        for day in c.execute('SELECT * FROM proactive_plan_day WHERE plan_id=? ORDER BY day_number',(key,)):
            by_id.update({g['node_id']:g for g in json.loads(day['goals_json'])})
            if day['day_number']>=first: continue
            results=_recorded_results(day)
            _apply_results(weak,by_id,results)
        c.execute('DELETE FROM proactive_practice_batch WHERE plan_id=? AND day_number>=?',(key,first))
        c.execute("""UPDATE proactive_plan_day SET results_json=NULL,completed_at=NULL,completed_minutes_planned=NULL,
                  review_json=CASE WHEN day_number=? THEN review_json ELSE '[]' END WHERE plan_id=? AND day_number>=?""",
                  (first,key,first))
        c.execute("""UPDATE proactive_plan SET current_day=?,weak_json=?,version=version+1,
                 status=CASE WHEN status='completed' THEN 'active' ELSE status END WHERE plan_id=?""",(first,_json(list(weak.values())),key))
    columns={row[1] for row in c.execute('PRAGMA table_info(proactive_practice_item)')}
    if 'pending_artifact_ref' in columns:
        c.execute("""UPDATE proactive_practice_item SET pending_artifact_ref=NULL,pending_answer=NULL,pending_assisted=NULL,
                     validation_json=json_remove(validation_json,'$.pending_independent','$.pending_submitted_at'),
                     pending_session=NULL,answer_claim=NULL,answer_lease=NULL
                     WHERE child_id=? AND pending_artifact_ref IS NOT NULL AND (? IS NULL OR pending_artifact_ref=?)""",
                  (child,artifact_id,artifact_id))
    return {'proactive_paper_captures':c.execute('DELETE FROM proactive_practice_capture WHERE child_id=? AND (? IS NULL OR artifact_id=?)',
                                                 (child,artifact_id,artifact_id)).rowcount,
            'courses_rewound_after_media_erasure':len(affected)}
