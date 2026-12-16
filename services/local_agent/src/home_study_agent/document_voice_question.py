"""Recognise a spoken locator without giving it authority over a page or answer."""
import re
from typing import NamedTuple, Optional
from unicodedata import normalize

from .document_page_question_inventory import printed_example_heading

_NUMERALS = '0-9零〇一二两三四五六七八九十百'
_DIGITS = rf'[{_NUMERALS}]+'
_HEAD = rf'第\s*({_DIGITS})\s*(?:道|个)?\s*题|(?<!举)例\s*(?:题)?\s*({_DIGITS})(?![{_NUMERALS}])'
_SPOKEN_PART = rf'第\s*({_DIGITS})\s*(?:小题|小问|问)'
_PART = rf'{_SPOKEN_PART}|(?:第\s*)?\(\s*({_DIGITS})\s*\)(?:小题|小问|问)?'
_SERIES = rf'{_DIGITS}\s*(?:(?:道)?题|小问|问)?\s*(?:、|和|与|到|至|及|跟|或)\s*(?:第|例)?\s*{_DIGITS}\s*(?:道题|题|小问|问)'
_REQUEST = re.compile(
    r'(?:小知)?(?:能不能|可以|能)?(?:请)?(?:帮我|给我|帮忙)?'
    r'(?:讲解|讲讲|讲|读读|读|念|看看|看|教我|说说)?(?:一下|一讲|一遍|下)?'
    r'(?:(?:这张|这份|这页|这本|这道)?(?:试卷|卷子|作业|练习册|纸|书|题目)?(?:上的|上|里的|的)?)'
    rf'(?:{_HEAD})(?:的)?(?:{_PART})?'
    r'(?:怎么做|怎么解|怎么算|怎么写|怎么讲|怎么想|是什么意思|我不会做|我不会|我没看懂|讲一下|讲讲)?'
    r'(?:吧|吗|呢|可以吗)?'
)


class Locator(NamedTuple):
    scope: str  # page, pointed, numbered, ambiguous, unavailable
    number: Optional[int] = None
    part: Optional[int] = None
    example: bool = False


def _number(token):
    printed = printed_example_heading('例' + token.replace('两', '二'))
    return printed[0] if printed else None


def locate(transcript):
    speech = normalize('NFKC', transcript or '')
    heads = list(re.finditer(_HEAD, speech))
    # A parenthesized numeral alone may be part of a formula.
    parts = list(re.finditer(_PART if heads else _SPOKEN_PART, speech))
    if not heads:
        if parts:
            return Locator('ambiguous')
        if re.search(r'这(?:一)?(?:道|个)?题|那(?:一)?(?:道|个)题', speech):
            return Locator('pointed')
        return Locator('page')
    if re.search(_SERIES, speech) or len(parts) > 1:
        return Locator('ambiguous')
    labels = {(_number(m[1] or m[2]), bool(m[2])) for m in heads}
    if len(labels) != 1:
        return Locator('ambiguous')
    number, example = labels.pop()
    if not number:
        return Locator('unavailable')
    if parts:
        part = parts[0]
        # Never promote a whole question to a subquestion, nor attach a
        # separately mentioned part to a guessed parent.
        if len(heads) != 1 or part.start() < heads[0].end() or not re.fullmatch(
                r'[\s,、的]*', speech[heads[0].end():part.start()]):
            return Locator('ambiguous')
        n = _number(part[1] or part[2])
        return Locator('ambiguous', number, n, example) if n else Locator('ambiguous')
    return Locator('numbered', number, None, example)


def unbound_request(transcript):
    """Only a stand-alone pointer. Never absorb a dictated problem or answer."""
    speech = normalize('NFKC', transcript or '')
    if not _REQUEST.fullmatch(re.sub(r'[\s,。.!?、]', '', speech)):
        return None
    target = locate(speech)
    if target.number is None:
        return None
    label = f'例{target.number}' if target.example else f'第{target.number}题'
    if target.part:
        return f'{label}第{target.part}问的条件我还没看清，你能把题干和第{target.part}问一起读给我听吗？'
    return f'{label}的题目我还没看清，你能把这道题读给我听吗？'


_NUMBER = r'(?:\d+(?:[./]\d+)?|[零〇一二三四五六七八九十百千万两]+)'
_LENGTH = r'(?:[千厘分毫]?米|公里)'
_DURATION = r'(?:小时|分钟|秒)'
_GIVEN = re.compile(
    rf'{_NUMBER}\s*(?:{_LENGTH}|{_DURATION}|[平立]方[千厘分毫]?米|[千毫]?[克升]|元|角钱|棵|辆|箱|袋|本|支|个|人|张|份|倍)')
_SINGLE_STEM = re.compile(rf'(?:走|跑|行驶|骑|用|花|买|卖|装|有|长|宽|高|底|半径|直径|单价|路程|时间)(?:了|是|为|有)?\s*{_GIVEN.pattern}[。.!]?$')
_OTHER_REQUEST = re.compile(r'^(?:小知[,， ]*)?(?:为什么|为啥|能不能|你能|还有多久)|计时|提醒我|休息一下')
_GOAL = re.compile(
    r'(?:^|[，,。:：\s]|(?<=[米克升里时钟秒元]))(?:请|试|是|要)?求(?:出|一求)?[^。!?]{1,30}[。!?]?$|'
    r'多少|几(?:个|分|米|厘米|倍|棵|元)|(?:除以?|乘以?|加|减)(?:什么|几|哪个|谁)|怎么算|怎么做')
_MEASURE = r'(?:平均)?(?:速度|路程|时间|周长|面积|体积|长度|角度|总价|单价|数量)'
_SHORT_GOAL = re.compile(_MEASURE + r'[。!?]?')
# A bare topic or a general request for advice is not a dictated final line.
_EXPLICIT_GOAL = re.compile(
    rf'(?:(?:题目|问题|这道题)?(?:要?求出?|是求|问(?:的是|的)?){_MEASURE}|'
    r'(?:平均)?每(?:小时|分钟|秒|人|份|盒|箱|辆|本)(?:能|要)?(?:走|跑|行驶|装|分到|有|用|花)?'
    r'多少(?:米|千米|公里|个|本|元|支|克|千克))[。!?]?')
_CORRECTION = re.compile(r'说错|念错|读错|更正|改成|不是\s*[0-9零〇一二两三四五六七八九十百千万]')


def _one_condition(text):
    return (len(text) <= 64 and len(_GIVEN.findall(text)) == 1
            and re.search(_GIVEN.pattern + r'[。.!]?$', text) is not None
            and not re.search(r'[?？]|吗|呢|怎么|为什么|告诉我|答案|提醒|计时|倒计|休息|打开|阅读|现在是', text))


def _join_spoken(left, right):
    prefix = left.rstrip()
    return prefix + ('，' if prefix and prefix[-1] not in '，,。.!?！？：:' else '') + right.strip()


def _repeated_condition(first, second):
    from .learning_state import normalize_spoken_math
    # Compare speech forms only for duplication. Never rewrite the child's
    # original words. Equal lengths of two different sides can be legitimate.
    def key(words):
        return normalize_spoken_math(re.sub(r'[\s，,。.!]+', '', words))
    return key(first) == key(second)


def _missing_measure(facts, goal):
    """Reject a cross-turn join that lacks even the required kinds of units.

    This neither solves a problem nor restricts complete, self-contained speech.
    """
    if not (_EXPLICIT_GOAL.fullmatch(goal) or _SHORT_GOAL.fullmatch(goal)):
        return None
    values = _GIVEN.findall(facts)
    lengths = sum(bool(re.fullmatch(_NUMBER + r'\s*' + _LENGTH, item)) for item in values)
    if '速度' in goal or re.search(r'每(?:小时|分钟|秒).*多少(?:千米|米|公里)', goal):
        durations = sum(bool(re.fullmatch(_NUMBER + r'\s*' + _DURATION, item)) for item in values)
        if not lengths or not durations:
            return '路程和用时' if not lengths and not durations else '用时' if not durations else '路程'
    if re.search(r'周长|面积|体积', goal) and values and not lengths and not re.search(r'[平立]方[千厘分毫]?米', facts):
        return '图形的尺寸'
    return None


def _matches_recording(c, child_id, session_id, binding, original):
    """The stored agent turn is not authority to reuse a revised voice input."""
    return c.execute("""SELECT 1 FROM voice_input
        WHERE child_id=? AND session_id=? AND voice_input_id=? AND status='completed'
            AND transcript=?""", (child_id, session_id, binding.get('voice_input_id'), original)).fetchone() is not None


def _first_fragment(c, child_id, session_id, turn_id, original, phase, voice, *, was_goal):
    """Follow exactly one consecutive link, never search old turns by content."""
    import json
    source = c.execute("""SELECT agent_turn_id,transcript,action_json,tool_status
        FROM agent_turn WHERE child_id=? AND session_id=? ORDER BY rowid DESC LIMIT 1 OFFSET 1""",
        (child_id, session_id)).fetchone()
    if not source or source['agent_turn_id'] != turn_id or source['tool_status'] != 'completed':
        return None
    action = json.loads(source['action_json'])
    binding = action.get('voice_input_binding') or {}
    waiting = 'awaiting_spoken_conditions' if was_goal else 'awaiting_spoken_goal'
    if (action.get('source') != 'numbered_page_clarification'
            or action.get('numbered_page_prompt') != original or action.get('numbered_page_phase') != phase
            or action.get(waiting) is not True or binding.get('question_validation') != 'valid'
            or binding.get('question_reference') != voice.get('question_reference')
            or not _matches_recording(c, child_id, session_id, binding, source['transcript'])):
        return None
    return source['transcript']


def spoken_continuation(c, session_id, child_id, phase, voice, transcript):
    """A short-lived pointer to an oral problem, never an OCR source.

    The last acknowledged prompt must still be the immediate predecessor at
    speech onset. Do not look for an older match if the child changed direction.
    """
    import json
    from datetime import datetime, timezone
    from .voice_capture_binding import capture_started_at
    text = normalize('NFKC', transcript).strip()
    if (not 2 <= len(text) <= 1750 or unbound_request(text) or _OTHER_REQUEST.search(text)
            or re.search(r'换题|换[一了张]*[页题纸卷]|翻页|下一题|上一题|重新拍|取消|打开|关闭|停止|暂停|不讲|换个问题|另一[道个]题|不是第', text)):
        return None
    # Consume a self-contained question or a clearly introduced first segment.
    # A standalone answer, instruction, or ordinary follow-up keeps its owner.
    correction = bool(_CORRECTION.search(text))
    explicit_goal = bool(_EXPLICIT_GOAL.fullmatch(text))
    goal = explicit_goal or bool(_GOAL.search(text) or _SHORT_GOAL.fullmatch(text))
    complete = goal or bool(re.search(r'\?$|为什么', text))
    introduced = bool(re.match(r'^(?:题干|题目|题上|题中|题里|题目的意思|这道题|已知|原题)', text))
    quantitative = len(re.findall(r'[\d零〇一二两三四五六七八九十百千万]+(?:\.\d+)?', text)) >= 2
    task = bool(re.search(r'第.+?问|文中|下面|如下|图中|求出|老师说', text))
    quantities = len(_GIVEN.findall(text)) >= 2
    standalone = len(text) >= 6 and (introduced or quantities or (complete and (task or quantitative)))
    single = _one_condition(text)
    if not (standalone or goal or correction or single or quantities):
        return None
    prior = c.execute("""SELECT agent_turn_id,transcript,action_json,completed_at,tool_status
        FROM agent_turn WHERE session_id=? AND child_id=? ORDER BY rowid DESC LIMIT 1""",
        (session_id, child_id)).fetchone()
    if not prior or prior['tool_status'] != 'completed':
        return None
    stored = json.loads(prior['action_json'])
    old = stored.get('voice_input_binding') or {}
    if (stored.get('numbered_page_phase') != phase or not old.get('voice_input_id')
            or voice.get('question_validation') != 'valid' or old.get('question_validation') != 'valid'
            or old['voice_input_id'] == voice['voice_input_id']
            or old.get('question_reference') != voice.get('question_reference')
            or not _matches_recording(c, child_id, session_id, old, prior['transcript'])):
        return None
    onset = capture_started_at(c, voice['voice_input_id'])
    if not onset or not prior['completed_at']:
        return None
    start = datetime.fromisoformat(onset)
    prompt = datetime.fromisoformat(prior['completed_at'])
    if not (0 <= (start - prompt).total_seconds() <= 120 and
            0 <= (datetime.now(timezone.utc) - prompt).total_seconds() <= 150):
        return None
    if c.execute("""SELECT 1 FROM voice_input WHERE child_id=? AND session_id=? AND rowid>
        (SELECT rowid FROM voice_input WHERE voice_input_id=?) AND voice_input_id<>? LIMIT 1""",
        (child_id, session_id, old['voice_input_id'], voice['voice_input_id'])).fetchone():
        return None
    if stored.get('source') != 'numbered_page_clarification':
        if stored.get('type') != 'control_document_monitor' or stored.get('command') != 'review':
            return None
        receipt = c.execute("""SELECT json_extract(s.result_json, '$.execution_receipt.output.observed_question_selection')
            FROM agent_step s JOIN agent_plan p USING(plan_id)
            WHERE p.agent_turn_id=? AND s.step_index=0""", (prior['agent_turn_id'],)).fetchone()
        if not receipt or receipt[0] not in ('ambiguous', 'unavailable'):
            return None
    original = stored.get('numbered_page_prompt') or prior['transcript']
    if not unbound_request(original):
        return None
    target = locate(original)
    mentioned = locate(text)
    if (mentioned.number is not None and (target.number != mentioned.number or target.example != mentioned.example)
            or mentioned.part and mentioned.part != target.part
            or re.search(_SERIES, text) or len(list(re.finditer(_HEAD, text))) > 1):
        return None
    parts = re.findall(_SPOKEN_PART, text)
    if parts and (len(parts) != 1 or _number(parts[0]) != target.part):
        return None
    partial = stored.get('awaiting_spoken_goal') is True
    needs_facts = stored.get('awaiting_spoken_conditions') is True
    label = f'例{target.number}' if target.example else f'第{target.number}题'
    if target.part:
        label += f'第{target.part}问'
    # No arithmetic intent may reconcile changed facts on the child's behalf.
    if correction:
        return dict(prompt=original, label=label, complete=False, restart=True) if partial or needs_facts else None
    if explicit_goal and not partial:
        return dict(prompt=original, label=label, complete=False, needs_facts=True)
    # Up to two facts and one goal, in any order. Store only turn IDs.
    # Never fill missing words from older conversations or unverified OCR.
    previous = normalize('NFKC', prior['transcript']).strip()
    goal_turn, fact_turn = stored.get('spoken_goal_turn'), stored.get('spoken_condition_turn')
    earlier = None
    if goal_turn or fact_turn:
        earlier = _first_fragment(c, child_id, session_id, goal_turn or fact_turn, original, phase,
                                  voice, was_goal=bool(goal_turn))
        if not earlier:
            return None
    if needs_facts and not complete:
        requested = earlier if goal_turn else prior['transcript']
        spoken_goal = normalize('NFKC', requested).strip()
        if not (_EXPLICIT_GOAL.fullmatch(spoken_goal) or _SHORT_GOAL.fullmatch(spoken_goal)):
            return None
        facts = transcript
        if not quantities:
            if not single:
                return None
            if not earlier:
                return dict(prompt=original, label=label, complete=False, needs_facts=True,
                            goal_turn=prior['agent_turn_id'])
            first = prior['transcript'] if goal_turn else earlier
            previous_fact = normalize('NFKC', first).strip()
            if not _one_condition(previous_fact):
                return None
            if _repeated_condition(previous_fact, text):
                return dict(prompt=original, label=label, complete=False, restart=True, repeated=True)
            facts = _join_spoken(first, transcript)
        missing = _missing_measure(normalize('NFKC', facts), spoken_goal)
        if missing:
            return dict(prompt=original, label=label, complete=False, restart=True, missing=missing)
        question = _join_spoken(facts, requested)
        measured = True
    elif partial and not complete and single and _one_condition(previous) and not earlier:
        if _repeated_condition(previous, text):
            return dict(prompt=original, label=label, complete=False, restart=True, repeated=True)
        return dict(prompt=original, label=label, complete=False, fact_turn=prior['agent_turn_id'])
    elif partial and goal and not quantities:
        facts = _join_spoken(earlier, prior['transcript']) if earlier else prior['transcript']
        missing = _missing_measure(normalize('NFKC', facts), text)
        if missing:
            if not earlier and _one_condition(previous):
                return dict(prompt=original, label=label, complete=False, missing=missing, needs_facts=True,
                            fact_turn=prior['agent_turn_id'])
            return dict(prompt=original, label=label, complete=False, restart=True, missing=missing)
        question = _join_spoken(facts, transcript)
        measured = len(_GIVEN.findall(question)) >= 2
    elif standalone and complete:
        question, measured = transcript, quantities and goal
    elif not partial and not complete and (standalone or (single and _SINGLE_STEM.search(text))):
        return dict(prompt=original, label=label, complete=False, one_fact=single)
    else:
        return None
    if len(question) > 1900:
        return None
    return dict(prompt=original, label=label, question=question, complete=True,
                measured_problem=measured, clarification_id=prior['agent_turn_id'])


def already_claimed(c, voice):
    """A locally answered manual input cannot replay as an orphan after reconnect."""
    if voice['purpose'] != 'native_cloud_dialogue':
        return False
    return c.execute("""SELECT 1 FROM agent_turn
        WHERE session_id=? AND child_id=? AND transcript=?
          AND json_extract(action_json,'$.voice_input_id')=?
          AND (json_extract(action_json,'$.source') IN ('numbered_page_clarification','numbered_page_dictation')
            OR (json_extract(action_json,'$.type')='control_document_monitor'
              AND json_extract(action_json,'$.command')='review'
              AND json_extract(action_json,'$.voice_input_binding.question_reference.kind')='document'))
        LIMIT 1""", (voice['session_id'], voice['child_id'], voice['transcript'], voice['voice_input_id'])).fetchone() is not None
