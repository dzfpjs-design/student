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


def already_claimed(c, voice):
    """A locally answered manual input cannot replay as an orphan after reconnect."""
    if voice['purpose'] != 'native_cloud_dialogue' or not unbound_request(voice['transcript']):
        return False
    return c.execute("""SELECT 1 FROM agent_turn
        WHERE session_id=? AND child_id=? AND transcript=?
          AND json_extract(action_json,'$.voice_input_id')=?
          AND (json_extract(action_json,'$.source')='numbered_page_clarification'
            OR (json_extract(action_json,'$.type')='control_document_monitor'
              AND json_extract(action_json,'$.command')='review'
              AND json_extract(action_json,'$.voice_input_binding.question_reference.kind')='document'))
        LIMIT 1""", (voice['session_id'], voice['child_id'], voice['transcript'], voice['voice_input_id'])).fetchone() is not None
