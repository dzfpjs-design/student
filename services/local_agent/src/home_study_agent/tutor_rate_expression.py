"""A second, deterministic check of single-expression unit-rate tasks.

Only two positive, explicit quantities and a matching per-unit goal qualify.
This witness never grades explanations, resolves competing answers, or supplies
credit without a successful positive assessment from the authorized reviewer.
"""
import re
import unicodedata


_NUMBER = r'(?:[1-9][0-9]{0,5}|[零一二两三四五六七八九十百千]{1,8})'
_TIME = r'分钟|小时|秒钟|秒'
_AMOUNT = r'千米|公里|米|页|个|道题|道|套|件|本|千克|克|升|毫升|字'
_QUANTITY = re.compile(rf'(?P<number>{_NUMBER})(?P<unit>{_TIME}|{_AMOUNT})')
_ACTION = r'(?:骑行|骑|行驶|行|跑步|跑|步行|走|游泳|游|读|阅读|看|做|完成|加工|生产|打|写|装|流出|打印)'
_SUBJECT = re.compile(r'小[明红华丽亮林刚军芳强宇月雨]|他|她|你|同学|小?汽车|火车|自行车|机器|打印机|打字员|工人')
_GOAL = re.compile(rf'(?:平均)?每(?:一)?(?P<time>{_TIME})(?:平均)?{_ACTION}?(?:了|出|完|的)?(?:多少|几)?(?P<amount>{_AMOUNT})')
_TASK = re.compile(r'(?:请你?|你能)?(?:只|独立|自己)?(?:写(?:出|下)?(?:一个)?算式|列(?:出)?(?:一个)?算式|列式|用算式表示)')
_ROLE_TASK = re.compile(
    r'(?:应该|该|要|应)?(?:选|用|把)(?:哪个数|哪一个数|哪个量|几|什么)(?:来)?(?:作|做|当|当作)(被?除数)'
    r'|(?:选|找出|判断)?(被?除数)(?:应该|该|应)?(?:选|是|用)(?:几|哪个数|哪个量|多少|什么)'
    r'|除号(后面|前面)(?:应该|该|应)?(?:选|填|写)(?:几|哪个数|哪个量|多少|什么)')
_CHOICE = re.compile(
    rf'(?:我)?(?:选|选择|选的是|用|应该选|是|被?除数是)?({_NUMBER})({_TIME}|{_AMOUNT})?'
    rf'(?:[,。]?因为每(?:一)?({_TIME})(?:对应|是|算)一份,?(?:一共|总共|共|分成)({_NUMBER})份)?[。!]?')
_EXPRESSION = re.compile(
    rf'(?:(?:我(?:写的|列的|的)?|这道题的)?(?:算式|式子|答案)(?:是|为)[：:,，]?|我(?:列|写)(?:的是)?)?'
    rf'({_NUMBER})({_TIME}|{_AMOUNT})?(除以|÷|/|乘以|乘|×|\*|加上?|减去?|\+|-)({_NUMBER})({_TIME}|{_AMOUNT})?[。！!]?'
)


def _integer(text):
    if text.isascii():
        return int(text)
    # Round-trip through canonical language forms. Do not guess at ambiguous
    # shorthand like 一千二, or treat an incomplete ASR token as a number.
    text = text.replace('两', '二')
    digits = '零一二三四五六七八九'
    value = pending = 0
    for char in text:
        if char in digits:
            pending = digits.index(char)
        else:
            value += (pending or 1) * {'千': 1000, '百': 100, '十': 10}[char]
            pending = 0
    value += pending
    if not 0 < value < 10000:
        return None
    spelling = ''
    gap = False
    for power, unit in ((1000, '千'), (100, '百'), (10, '十'), (1, '')):
        digit = value // power % 10
        if digit:
            if gap:
                spelling += '零'
            if spelling or power != 10 or digit != 1:
                spelling += digits[digit]
            spelling += unit
            gap = False
        elif spelling:
            gap = True
    return value if text == spelling else None


def _clean(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))


def rate_expression_check(tasks, answers):
    """Return True for an exact rate expression, False for a contradiction, else None."""
    task = _clean(''.join(tasks.values()))
    if len(task) > 140 or len(answers) != 1:
        return None
    reply = _clean(next(iter(answers.values())))
    roles = list(_ROLE_TASK.finditer(task))
    if len(_TASK.findall(task)) + len(roles) != 1:
        return None
    said = (_CHOICE if roles else _EXPRESSION).fullmatch(reply)
    goals = list(_GOAL.finditer(task))
    quantities = list(_QUANTITY.finditer(task))
    if not said or len(goals) != 1 or len(quantities) != 2:
        return None
    goal = goals[0]
    # Consume the entire instruction and givens. Extra demands, a third fact,
    # comparison, a change of units or a negative condition invalidate the proof.
    prefix, instruction = task[:quantities[-1].end()], task[quantities[-1].end():]
    if goal.start() < len(prefix) or re.search(r'[0-9零一二两三四五六七八九十百千万]', _QUANTITY.sub('', prefix).replace('一共', '共')):
        return None
    facts = _QUANTITY.sub('', prefix)
    subjects = _SUBJECT.findall(facts.replace('骑自行车', '骑车'))
    targets = _SUBJECT.findall(instruction.replace('请你', '请').replace('你能', ''))
    if (len(subjects) > 1 or len(targets) > 1 or
            (targets and targets[0] not in ('他', '她') and targets != subjects)):
        return None
    if not re.fullmatch(rf'(?:换成|换个例子|小[明红华丽亮林刚军芳强宇月雨]|他|她|你|同学|汽车|小汽车|火车|自行车|机器|打印机|打字员|'
                        rf'车|从家到学校|从学校到家|到学校|去学校|去上学|'
                        rf'工人|这段路|全程|路程|的|时间|用时|用|花|费|在|内|了|共|总共|一共|完|长|为|是|'
                        rf'{_ACTION}|[。,:、]){{0,42}}', facts):
        return None
    request = _GOAL.sub('', _ROLE_TASK.sub('', _TASK.sub('', instruction)))
    if not re.fullmatch(r'(?:求出?|小[明红华丽亮林刚军芳强宇月雨]|他|她|时|表示|的|该|如何|应该|怎么|是多少|吗|不用计算|不必计算|[。,:!?、]){0,16}', request):
        return None
    values = {q['unit']: _integer(q['number']) for q in quantities}
    total, count = values.get(goal['amount']), values.get(goal['time'])
    if roles:
        role = next(g for g in roles[0].groups() if g)
        dividend = role in ('被除数', '前面')
        label = re.search('被?除数', reply)
        if label and (label[0] == '被除数') != dividend:
            return False
        chosen, unit, per, shares = said.groups()
        value = _integer(chosen)
        if not total or not count or total == count or not value:
            return None
        if unit and unit != (goal['amount'] if dividend else goal['time']):
            return False
        if shares and (per != goal['time'] or _integer(shares) != count):
            return False
        return value == (total if dividend else count)
    left, left_unit, operator, right, right_unit = said.groups()
    a, b = _integer(left), _integer(right)
    if not total or not count or not a or not b:
        return None
    if (left_unit and left_unit != goal['amount']) or (right_unit and right_unit != goal['time']):
        return False
    return (a, b) == (total, count) and operator in ('除以', '÷', '/')
