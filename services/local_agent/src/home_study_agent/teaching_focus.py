"""Select a learner's explicit difficulty without diagnosing a missing skill.

Free text stays in its already authorized user message. Only fixed directions
and validated source numbers may be interpolated into system instructions.
"""
import re


_BLOCK = re.compile(r'不(?:知(?:道|晓)?|懂|会|明白|清楚|确定|理解)|没(?:弄|搞|想|看|听)?(?:懂|明白|清楚)|'
                    r'卡在|拿不准|分不清|想不出|算不出|搞不清|为什么要|怎么判断|该怎么')
_CORRECTION = re.compile(r'不是不|并非不|并不是|没有不|不再|原来不|过去不|之前不|上次不|刚才不|'
                         r'现在(?:已经|又|可|我)?(?:会|懂|明白|知道)|我改|我说错|如果|假如|他说|她说|'
                         r'(?:他|她|爸爸|妈妈|弟弟|妹妹|哥哥|姐姐|同学|老师)(?:也|还)?不(?:会|知道|懂|明白)')
_ABOUT = re.compile(r'[，,。；;！？!?]|\s*(?:可是|但是|不过|只是|而是|但|却)')
_ROLES = {
    'divisor': re.compile(r'(?<!被)除数|除以?(?:谁|几|哪|什么|多少)|除号(?:的)?(?:后|右)'),
    'dividend': re.compile(r'被除数|(?:谁|哪个数|什么数)(?:应该|该|要)?除以|除号(?:的)?(?:前|左)'),
}
_DIRECTION = {
    'divisor': '孩子要判断除号后面的量。先看要求的单位和已知量的含义，让孩子选除数或列一个式子。不要改问被除数。',
    'dividend': '孩子要判断除号前面的量。根据要求与已知量的含义，让孩子选被除数或列一个式子。不要改问除数。',
}
_GENERIC = ('紧扣孩子自己说的困难，把已经做出的部分当起点。若还分不清原因，让孩子写或说出'
            '能区分原因的第一步，等回应再判断。不要重考孩子刚才已经明确给出的步骤。')


def _role(text):
    found = [name for name, pattern in _ROLES.items() if pattern.search(text)]
    return found[0] if len(found) == 1 else ''


def difficulty(words):
    """No inference from a title, a bare answer, or a report of a past difficulty."""
    if not words or _CORRECTION.search(words):
        return ''
    clauses = [c for c in _ABOUT.split(words) if c.strip()]
    problems = [c for c in clauses if _BLOCK.search(c)]
    if not problems:
        return ''
    if any(re.search(r'已经|明白了|懂了|会了|知道了', c) for c in clauses[clauses.index(problems[-1])+1:]):
        return ''
    return _role('，'.join(problems)) or 'explicit'


def focus_quote(quotes):
    """Only select a unique, authorized whole sentence. Respect later corrections."""
    choices = [(ref, q) for ref, q in quotes.items() if re.fullmatch(r'@[1-6]', ref) and difficulty(q)]
    if len(choices) != 1 or any(_CORRECTION.search(q) for q in quotes.values()):
        return None
    ref, quote = choices[0]
    later = list(quotes.values())[list(quotes).index(ref)+1:]
    if any(re.search(r'明白|会了|知道|懂了|想通|改成', q) for q in later):
        return None
    return ref, quote


def observation(selected, words, quotes):
    """Prefer a concrete difficulty over a neighboring recitation of the givens."""
    focus = focus_quote(quotes)
    if not focus or focus[1] not in words:
        return selected
    if words and len(words) <= 120 and words == ''.join(quotes.values()):
        # Keep the adjacent qualifier even when the model only cites a
        # difficulty or a later assisted answer. Never fill a redacted gap.
        spans = list(quotes.values())
        index = spans.index(focus[1])
        first, last = index, index
        for i, span in enumerate(spans):
            if re.search(r'教我|才[会写列算]|提示|帮我|照着|抄|我会|会了|能做|我能|自己', span):
                first, last = min(first, i), max(last, i)
        if first != last:
            return ''.join(spans[first:last+1])
    if selected == focus[1]:
        return selected
    if not re.search(r'我|自己|写|算|答|提示|帮|教|抄|改|错|[=÷×]', selected):
        return focus[1]
    # Preserve help and qualifying context. Never join disjoint quotations.
    combined = selected + focus[1]
    if len(combined) <= 120 and combined in words:
        return combined
    return selected


def direction(focus):
    return _DIRECTION.get(focus, _GENERIC if focus else '')


def live_focus(quotes, previous=None, question=None):
    # A spoken question can guide this turn without being treated as
    # an observation of performance or included in a saved quotation.
    if question and len(question) <= 240:
        if _CORRECTION.search(question):
            return ''
        if not quotes:
            if difficulty(question):
                return difficulty(question)
            if re.search(r'除以?(?:谁|几|哪|什么|多少)|(?:谁|什么|哪个数)(?:来|作|是|当)+被?除数', question):
                return _role(question)
    hit = focus_quote(quotes)
    if hit:
        return difficulty(hit[1])
    if any(_CORRECTION.search(q) or _BLOCK.search(q) for q in quotes.values()):
        return ''
    # Only a bound lesson opening / linked exercise may inherit this focus.
    if previous:
        return difficulty(previous.get('observed', ''))
    return ''


def conflicts(focus, board, spoken):
    """Veto an explicit question about the opposite quantity, not a worked example."""
    if focus not in _ROLES:
        return False
    tasks = [b.get('text', '') for segment in board.get('segments', ())
             for b in segment.get('blocks', ()) if b.get('kind') == 'question']
    tasks.extend(c for c in re.split(r'[。！!\n]', spoken) if c.endswith(('?', '？')))
    for task in tasks:
        ask = re.split(r'[，,；;：:。]', task)[-1]
        if re.fullmatch(r'为什么[？?]?', ask):
            ask = task
        if not re.search(r'谁|哪|什么|多少|几|选|找出|指出|[？?]', ask) or re.search(r'不问|不是|不用|不必', ask):
            continue
        role = _role(ask)
        if role and role != focus:
            return True
    return False
