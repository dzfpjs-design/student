"""Parent-authorized course planning and the child's current lesson workspace."""
import base64
import binascii
import hashlib
import json
import re
from typing import Literal, Optional
from datetime import date as CalendarDate
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr, StrictInt, StrictBool

from .course_workload import lesson_budget
from .local_ocr.cache_lifecycle import OcrActionConflict, OcrSourceInvalid
from .local_ocr.workflow import OcrWorkflowDeferredError, OcrWorkflowFailedError
from .proactive_plan import ProactivePlan, PlanError, day_context
from .proactive_practice import ProactivePractice, ProactivePracticeError

SUBJECTS = ('数学', '语文', '英语', '物理', '化学', '地理', '生物', '历史', '道德与法治', '科学')
CN_DIGITS = '零一二三四五六七八九'
NUM = r'[0-9]+|[一二两三四五六七八九十]+'
COURSE_KEY = 'review-course:'


class Action(BaseModel):
    model_config = ConfigDict(extra='forbid')
    client_action_id: StrictStr = Field(min_length=8, max_length=128)


class CreateCourse(Action):
    request: Optional[StrictStr] = Field(default=None, min_length=2, max_length=500)
    title: Optional[StrictStr] = Field(default=None, min_length=1, max_length=100)
    subject: Optional[StrictStr] = Field(default=None, min_length=1, max_length=40)
    semester: Optional[Literal['上册', '下册']] = None
    days: Optional[StrictInt] = Field(default=None, ge=1, le=90)
    edition: Optional[StrictStr] = Field(default=None, min_length=1, max_length=120)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    weekdays: Optional[list[StrictInt]] = None
    minutes_per_lesson: Optional[StrictInt] = Field(default=None, ge=5, le=120)


class EditCourse(Action):
    expected_version: StrictInt = Field(ge=1)
    operation: Literal['edit', 'pause', 'resume', 'reschedule']
    title: Optional[StrictStr] = Field(default=None, min_length=1, max_length=100)
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    weekdays: Optional[list[StrictInt]] = None
    minutes_per_lesson: Optional[StrictInt] = Field(default=None, ge=5, le=120)
    day_number: Optional[StrictInt] = Field(default=None, ge=1)
    scheduled_date: Optional[str] = None


class StartCourse(Action):
    confirm_unknown_outcome_retry: bool = False


class Capture(Action):
    lease_id: StrictStr = Field(min_length=1, max_length=120)
    image_base64: StrictStr = Field(min_length=32, max_length=24_000_000)


class Answer(Action):
    answer: StrictStr = Field(min_length=1, max_length=4000)
    assisted: Optional[StrictBool] = None
    independent_confirmed: StrictBool = False
    artifact_id: Optional[StrictStr] = Field(default=None, min_length=1, max_length=150)


def invalid(code, message, status=422):
    return HTTPException(status, detail={'code': code, 'message': message})


def _number(text):
    text = text.replace('两', '二')
    if text.isascii() and text.isdigit():
        return int(text)
    if text in CN_DIGITS and len(text) == 1:
        return CN_DIGITS.index(text)
    parts = text.split('十')
    if len(parts) == 2 and all(len(p) <= 1 and (not p or p in CN_DIGITS) for p in parts):
        return (CN_DIGITS.index(parts[0]) if parts[0] else 1) * 10 + (CN_DIGITS.index(parts[1]) if parts[1] else 0)
    return None


def _grades(text):
    grades = {_number(s) for s in re.findall('(' + NUM + r')\s*年级', text)}
    grades.update(6 + CN_DIGITS.index(n) for n in re.findall(r'初([一二三])', text))
    return grades


def plan_parameters(text, profile_grade):
    import unicodedata
    text = unicodedata.normalize('NFKC', text)
    grades = _grades(text)
    if grades and grades != _grades(profile_grade):
        raise invalid('COURSE_PROFILE_MISMATCH', '这句话中的年级与当前孩子不同，请切换档案或改正年级。')
    subjects = [s for s in SUBJECTS if s in text]
    terms = {half + '册' for half in re.findall(r'([上下])(?:一?册|学期)', text)}
    numbers = {_number(n) for n in re.findall('(' + NUM + r')\s*(?:个学习日|个上课日|个复习日|天|日)', text)}
    if re.search(r'(?:\d|[一二两三四五六七八九十])\s*(?:[-~～至到]|或者|或)\s*(?:\d|[一二两三四五六七八九十])', text):
        raise invalid('COURSE_DURATION_AMBIGUOUS', '请选一个确定的复习天数。')
    if len(subjects) != 1 or len(terms) != 1 or len(numbers) != 1 or None in numbers:
        raise invalid('COURSE_SCOPE_REQUIRED', '请写清一门学科、上册或下册以及复习天数，例如“四年级数学上册，复习10天”。')
    return dict(subject=subjects[0], semester=terms.pop(), days=numbers.pop())


@contextmanager
def course_errors():
    try:
        yield
    except PlanError as exc:
        raise invalid(exc.code, str(exc), exc.status) from None
    except ProactivePracticeError as exc:
        messages = {
            'PRACTICE_DIFFERENT_WORKSHEET': '照片上的题号与当前练习不符，请核对课程和题号后重拍。',
            'PRACTICE_SELECT_CURRENT_RESPONSE': '请在识别文字中只保留当前题的作答，再确认。',
            'PRACTICE_OCR_UNREADABLE': '没有读清这道题，请调整光线重新拍摄，或直接填写原答。',
            'PRACTICE_CAMERA_LEASE_REQUIRED': '请先连接当前会话的高拍仪再拍摄。',
            'PRACTICE_GRADING_IN_PROGRESS': '本题正在判读，请稍后查看结果。',
            'PRACTICE_GENERATION_IN_PROGRESS': '本课正在备题，请稍后查看。',
            'PRACTICE_CLOUD_TEXT_UNAVAILABLE': '当前没有可用的云端文字授权，请在家长中心核对。',
            'PRACTICE_REPEATED_QUESTION': '生成的练习与这门课此前的题目重复，请重新生成一组新题。',
            'PRACTICE_QUESTIONS_UNVERIFIED': '生成的练习未通过核对，请重新备题。',
            'PRACTICE_MODEL_UNAVAILABLE': '练习模型暂时不可用，请核对家长中心模型配置或稍后重试。',
            'PRACTICE_ALREADY_ANSWERED': '这道题已有作答，请刷新查看原记录。',
        }
        raise invalid(exc.code, messages.get(exc.code,'这道练习的状态或来源已变化，请重新打开本课核对。'), exc.status) from None


def review_title(goal):
    labels = {'incorrect':'未做对', 'needed_help':'提示后做对', 'partial':'部分正确',
              'unconfirmed':'答对，待独立复测'}
    outcomes = [f"{item['level']}{labels[item['kind']]}" for item in goal.get('weak_at', [])
                if isinstance(item, dict) and item.get('level') in ('基础题','变式题','提高题')
                and item.get('kind') in labels]
    return goal['title'] + ('（'+'、'.join(outcomes)+'）' if outcomes else '')


def signature(day, *, include_time=True):
    # Only the approved curriculum and pending review, never an OCR draft,
    # nickname, publisher excerpt, upstream system ID or an inferred child quote.
    material = [day['subject'], day['grade'], day['semester'], day['day_number'],
            *([day['minutes_per_lesson']] if include_time else []),
            [[g['node_id'], g['title']] for g in day['goals']],
            [[g['node_id'], review_title(g)] for g in day['review_goals']]]
    if day.get('teaching_focus'):
        material.append(['course_state_opening_v2', [[x['node_id'], x['action'],
                         x.get('strategy'), x['evidence_version']] for x in day['teaching_focus']]])
    return material


def lesson_key(scope, material):
    encoded = json.dumps([scope, material], sort_keys=True, ensure_ascii=False)
    return COURSE_KEY + hashlib.sha256(encoded.encode()).hexdigest()


class LessonSource:
    def __init__(self, scope, day):
        self.scope = scope
        self.day = day
        self.signature = signature(day)
        self.action_id = lesson_key(scope, self.signature)

    def check(self, connection):
        from .tutor_dispatch_authorization import TutorDispatchRevokedError
        try:
            current = day_context(connection, **self.scope)
            if signature(current) != self.signature:
                raise TutorDispatchRevokedError()
        except PlanError:
            raise TutorDispatchRevokedError() from None

    def question(self):
        from .course_learning_state import instruction, OPENING
        day = self.day
        budget = lesson_budget(day['minutes_per_lesson'])
        topics = '、'.join(g['title'] for g in day['goals'])
        review = '、'.join(review_title(g) for g in day['review_goals'])
        focus = f'先用一个短问题复测上次留下的“{review}”，听孩子回答再决定要不要补讲。' if review else ''
        opening = '结合一个符合年级的新例题，用讲述和分步板书引入，给孩子一个能辨别当前理解的问题，然后等孩子回答。'
        if day.get('teaching_focus'):
            item = day['teaching_focus'][0]
            focus = f'上次留下的复习目标是“{review}”。' if review else ''
            opening = '本课先处理“'+item['title']+'”。'+instruction(item)
            opening += ('在板书上给出这个小任务所需的全部条件，留一个问题等孩子回答。'
                        if item.get('strategy') else '本轮讲述和板书按以下安排展开：'+OPENING[item['action']])
        return (f"开始{day['grade']}{day['subject']}{day['semester']}复习计划第{day['day_number']}课。"
                f"本课共{budget['lesson_minutes']}分钟，讲解和互动约{budget['teaching_minutes']}分钟，给独立练习留{budget['practice_minutes']}分钟。"
                f"今天的学习目标是“{topics}”。{focus}{opening}课后另做独立练习。")


def saved_lesson_current(c, session_id, child_id, envelope):
    receipt = envelope.get('review_course_lesson')
    if 'review_course_lesson' not in envelope:
        return True
    if not isinstance(receipt, dict) or set(receipt) != {'plan_id', 'day_number', 'source_key'}:
        return False
    scope = dict(session_id=session_id, child_id=child_id, plan_id=receipt['plan_id'], day_number=receipt['day_number'])
    try:
        day = day_context(c, **scope)
        # Previously saved turns predate time allocation. Their child, material and calendar checks still apply.
        return receipt['source_key'] in (lesson_key(scope, signature(day)), lesson_key(scope, signature(day, include_time=False)))
    except (PlanError, ValueError, TypeError, KeyError):
        return False


def create_course_router(db, gateway, parent_auth, local_auth, workflow, start_tutor):
    router = APIRouter(dependencies=[Depends(local_auth)])
    base = '/v1/sessions/{session_id}/review-course'
    parent_base = '/v1/parent/children/{child_id}/review-course'
    day_base = base + '/{plan_id}/days/{day_number}'
    plans = ProactivePlan(db)
    practice = ProactivePractice(db, gateway)

    def owner(session_id):
        with db.connect() as c:
            row = c.execute("""SELECT s.child_id FROM daily_session s JOIN child_profile p USING(child_id)
                WHERE s.session_id=? AND s.status='active' AND p.status='active'""", (session_id,)).fetchone()
        if not row:
            raise invalid('COURSE_ACTIVE_SESSION_REQUIRED', '请进入当前孩子的学习会话。', 409)
        return row['child_id']

    def scope(session_id, plan_id, day_number):
        return dict(session_id=session_id, child_id=owner(session_id), plan_id=plan_id, day_number=day_number)

    def summary(child_id, date):
        owned = plans.list(child_id=child_id)
        return {'plans': owned, 'plan': next((p for p in owned if p['status']=='active'), None),
                'agenda': plans.agenda_for_plans(owned, date.isoformat() if date else None)}

    @router.get(parent_base+'/textbooks')
    def editions(child_id: str, subject: str, semester: str, request: Request):
        parent_auth.require(request.headers.get('X-HSC-Parent'))
        with course_errors():
            return {'textbooks':plans.textbooks(child_id=child_id,subject=subject,semester=semester)}

    @router.patch(parent_base+'/{plan_id}')
    def update(child_id: str, plan_id: str, body: EditCourse, request: Request):
        parent_auth.require(request.headers.get('X-HSC-Parent'))
        with course_errors():
            return {'plan': plans.update(child_id=child_id,plan_id=plan_id,**body.model_dump(exclude_none=True))}

    @router.get(parent_base)
    def parent_course(child_id: str, request: Request, date: Optional[CalendarDate]=None):
        parent_auth.require(request.headers.get('X-HSC-Parent'))
        with course_errors():
            return summary(child_id, date)

    @router.post(parent_base)
    def create(child_id: str, body: CreateCourse, request: Request):
        parent_auth.require(request.headers.get('X-HSC-Parent'))
        with db.connect() as c:
            child = c.execute("SELECT grade FROM child_profile WHERE child_id=? AND status='active'", (child_id,)).fetchone()
        if not child:
            raise invalid('COURSE_PROFILE_MISSING', '找不到当前孩子的档案。', 404)
        with course_errors():
            params = body.model_dump(exclude_none=True, exclude={'request'})
            if body.request:
                if 'minutes_per_lesson' not in params:
                    durations = {_number(n) for n in re.findall('(' + NUM + r')\s*分钟', body.request)}
                    if len(durations) == 1 and None not in durations:
                        params['minutes_per_lesson'] = durations.pop()
                if all(params.get(key) for key in ('subject','semester','days')):
                    grades = _grades(body.request)
                    if grades and grades != _grades(child['grade']):
                        raise invalid('COURSE_PROFILE_MISMATCH','请切换到对应年级的孩子档案。')
                else:
                    parsed = plan_parameters(body.request, child['grade'])
                    params = {**parsed, **params}
            if any(not params.get(key) for key in ('subject','semester','days')):
                raise invalid('COURSE_SCOPE_REQUIRED','请填写课程学科、学期和课次数。')
            return {'plan': plans.create(child_id=child_id, **params)}

    @router.get(base)
    def current(session_id: str, date: Optional[CalendarDate]=None):
        with course_errors():
            return summary(owner(session_id), date)

    @router.post(day_base + '/start')
    async def start(session_id: str, plan_id: str, day_number: int, body: StartCourse):
        with course_errors():
            bound = scope(session_id, plan_id, day_number)
            with db.connect() as c:
                c.execute('BEGIN IMMEDIATE')
                lesson = LessonSource(bound, day_context(c, **bound, freeze_learning_state=True))
                c.commit()
            return await start_tutor(lesson, body.confirm_unknown_outcome_retry)

    @router.get(day_base + '/practice')
    def items(session_id: str, plan_id: str, day_number: int):
        with course_errors():
            return practice.list_items(**scope(session_id, plan_id, day_number))

    @router.post(day_base + '/practice')
    async def generate(session_id: str, plan_id: str, day_number: int, body: Action):
        with course_errors():
            return await practice.generate(**scope(session_id, plan_id, day_number), client_action_id=body.client_action_id)

    @router.post(day_base + '/practice/{item_id}/capture')
    async def capture(session_id: str, plan_id: str, day_number: int, item_id: str, body: Capture):
        try:
            data = base64.b64decode(body.image_base64, validate=True)
        except (ValueError, binascii.Error):
            raise invalid('COURSE_CAPTURE_INVALID', '这张照片没有读完整，请重新拍摄。') from None
        with course_errors():
            try:
                return await practice.capture(workflow, **scope(session_id, plan_id, day_number), item_id=item_id,
                    lease_id=body.lease_id, image_bytes=data, client_action_id=body.client_action_id)
            except OcrWorkflowDeferredError:
                raise invalid('COURSE_OCR_BUSY', '高拍仪正在识别，请稍后再试。', 409) from None
            except (OcrActionConflict, OcrSourceInvalid):
                raise invalid('COURSE_CAPTURE_CHANGED', '拍摄来源或当前题已改变，请重新拍摄。', 409) from None
            except OcrWorkflowFailedError:
                raise invalid('COURSE_CAPTURE_UNREADABLE', '这张图没有读清，请调整后重拍。') from None

    @router.post(day_base + '/practice/{item_id}/answer')
    async def answer(session_id: str, plan_id: str, day_number: int, item_id: str, body: Answer):
        with course_errors():
            # Older clients always sent false for an untouched checkbox.
            assisted = body.assisted if body.assisted or body.independent_confirmed else None
            return await practice.answer(**scope(session_id, plan_id, day_number), item_id=item_id,
                answer=body.answer, artifact_id=body.artifact_id, assisted=assisted, client_action_id=body.client_action_id)
    return router
