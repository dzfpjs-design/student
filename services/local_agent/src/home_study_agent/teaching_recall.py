"""Find one relevant teaching step, without treating similarity as progress."""
from difflib import SequenceMatcher
import math
import re
import unicodedata

from .mistake_graph import _SUBJECT_TERMS

# Strip conversational padding before measuring overlap. In particular, two
# questions with the same numbers or the same request for help need not be related.
_PADDING = re.compile(
    r'上次|今天|昨天|这道题|这类题|一道题|这个问题|能不能|为什么|怎么算|怎样|怎么|我不会|不知道|'
    r'没弄懂|没学会|应用题|计算题|解答题|练习题|计算方法|知识点|继续|帮我|讲解|复习|题目|课后|学习|'
    r'我想|再看看|讲讲|想问|还是|一下|是多少|什么|请孩子|能否|是否|独立|判断|说明|解释|'
    r'请先|第一步|下一步|哪一步|自己|算式|答案|的|如何|[^\w]+|\d+'
)
_UNIT = re.compile(r'每(?:平方|立方)?(?:分钟|小时|千米|厘米|公里|千克|毫升|秒|天|年|月|米|人|个|组|份|箱|袋|本|辆)')
_MEASURE = re.compile(_UNIT.pattern[1:])
_MAX_SEMANTIC_NOTES = 12


def _parts(text, subject):
    clean = unicodedata.normalize('NFKC', text).lower().replace(subject, '')
    clean = re.sub('到底|的话|究竟', '', clean)
    return [word for word in _PADDING.split(clean) if len(word) >= 2]


def _overlap(first, second):
    return max((SequenceMatcher(None, a, b, autojunk=False).find_longest_match().size
                for a in first for b in second), default=0)


def _focus(question):
    # For a word problem the requested quantity matters more than the givens.
    parts = [part.strip() for part in re.split('[，,；;。！？!?\\n]', question) if part.strip()]
    return parts[-1] if parts else question


def _names(text, subject):
    return {name for name in _SUBJECT_TERMS.get(subject, ()) if name in text}


def support(note, question, subject, graph_titles):
    topic = note['topic']
    focus = _focus(question)
    requested = _names(focus, subject) or _names(question, subject)
    prior = _names(topic, subject) or _names(note['observed'], subject)
    if requested and prior and requested.isdisjoint(prior):
        return None
    if topic in graph_titles:
        return 12
    question_parts = _parts(question, subject)
    topic_parts = _parts(topic, subject)
    direct = _overlap(question_parts, topic_parts)
    observed = note['observed']
    if len(''.join(question_parts)) >= 4 and question_parts == _parts(observed, subject):
        return 11
    steps = '。'.join((note['uncertainty'], note['next_check']))
    material = '。'.join((steps, topic, observed))
    units = set(_UNIT.findall(material))
    # A rate provided as data is not a request to find that rate.
    if units.intersection(_UNIT.findall(question)):
        if not units.intersection(_UNIT.findall(focus)) or re.search(r'每\w{1,3}?\s*\d', focus):
            return None
        # "per minute" alone is equally compatible with unit conversions,
        # a sales question and distance per minute.
        goal_units = set(_MEASURE.findall(_UNIT.sub('', focus)))
        stored_units = set(_MEASURE.findall(_UNIT.sub('', material)))
        if goal_units and stored_units and not goal_units.intersection(stored_units):
            return None
        if goal_units.intersection(stored_units) and re.search('多少|几|平均|表示|含义|意思|求|怎么算', focus):
            return 6
    if topic in question and topic_parts:
        return 10
    if direct >= 4 or (direct == 3 and requested.intersection(prior)):
        return min(direct, 7) + 2
    anchor = _overlap(_parts(focus, subject), _parts(observed + '。' + steps, subject))
    if anchor >= 5:
        return min(anchor, 8)
    if max(direct, anchor) >= 2 and len(''.join(question_parts)) >= 4:
        return 0
    return None


def rank(notes, question, subject, matcher, graph_titles=()):
    """Consume only current notes from the same child and subject, newest first."""
    explicit, candidates = [], []
    for note in notes:
        strength = support(note, question, subject, graph_titles)
        if strength:
            explicit.append((strength, note))
        elif strength == 0 and len(candidates) < _MAX_SEMANTIC_NOTES:
            candidates.append(note)
    if explicit:
        best = max(strength for strength, _ in explicit)
        tied = [n for strength, n in explicit if strength == best]
        if len({n['topic'] for n in tied}) > 1:
            return []
        return [tied[0]]
    if not candidates or matcher is None or len(question) > 400:
        return []
    # Compare meanings on device only. A weak/ambiguous candidate is never
    # substituted for a missing skill, and no embeddings are persisted.
    documents = ['。'.join((n['topic'], n['observed'], n['uncertainty'], n['next_check'])) for n in candidates]
    result = matcher.scores(question, documents)
    scores = result.get('scores', [])
    if (result.get('status') != 'ready' or len(scores) != len(candidates)
            or any(not math.isfinite(s) or abs(s) > 1.001 for s in scores)):
        return []
    order = sorted(range(len(scores)), key=scores.__getitem__, reverse=True)
    best = order[0]
    if scores[best] < .66 or (len(order) > 1 and scores[best] - scores[order[1]] < .06):
        return []
    return [candidates[best]]
