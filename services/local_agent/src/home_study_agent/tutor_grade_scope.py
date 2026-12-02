"""Conservative teaching defaults for unrequested methods from later school stages."""
import re


# This is a bounded terminology guard, not a grade-placement assessment. A
# learner may bring an advanced problem or explicitly request its method.
# Each entry groups synonymous names/units for one method, not teaching answers.
TERMS = (
    ('quadratic', 7, ('数学',), r'二次函数|一元二次方程'),
    ('similar_triangles', 7, ('数学',), r'相似三角形|三角形相似定理'),
    ('derivative', 10, ('数学', '物理'), r'导数|求导|微分|变化率极限'),
    ('integral', 10, ('数学', '物理'), r'积分法|定积分|不定积分|微积分'),
    ('logarithm', 10, ('数学',), r'对数函数|取对数|自然对数'),
    ('amount_of_substance', 10, ('化学', '科学', '物理'), r'摩尔|物质的量|阿伏[伽加]德罗|(?<![a-z])(?:[kmunpµμ]?mol)(?![a-z])'),
    ('equilibrium_constant', 10, ('化学', '科学'), r'化学平衡常数|电离平衡常数|溶度积常数|勒夏特列'),
    ('momentum', 10, ('物理', '科学'), r'动量定理|动量守恒|冲量'),
    ('electromagnetic_force', 10, ('物理', '科学'), r'洛伦兹力|安培力|电场强度'),
)
PATTERNS = [(key, stage, subjects, re.compile(pattern, re.I)) for key, stage, subjects, pattern in TERMS]
_DECLINES = re.compile(r'(?:不(?:想|要|用)|别(?:讲|用|教)?|跳过|没学过|还没学)(?:再|学|用|讲|教|引入|涉及|这个|那个|关于|的|高中){0,4}$')


def _grade_number(grade):
    if not isinstance(grade, str):
        return None
    digits = '一二三四五六七八九'
    m = re.fullmatch(r'(小学|初中|高中|初|高)?([一二三四五六七八九1-9])(?:年级)?', grade.strip())
    if not m:
        return None
    prefix, digit = m.groups()
    n = int(digit) if digit.isdigit() else digits.index(digit) + 1
    if prefix in ('初', '初中') and n <= 3:
        return 6 + n
    if prefix in ('高', '高中') and n <= 3:
        return 9 + n
    return n


def requested(grade, subject, student_sources, inherited=()):
    """Only the original task or learner words grant an exception for this topic."""
    level = _grade_number(grade)
    allowed = set(inherited)
    if level is None:
        return allowed
    for key, stage, subjects, terms in PATTERNS:
        if level >= stage or subject not in subjects:
            continue
        for words in student_sources:
            if not isinstance(words, str):
                continue
            for mention in terms.finditer(words):
                if _DECLINES.search(words[max(0, mention.start() - 22):mention.start()]):
                    allowed.discard(key)
                else:
                    allowed.add(key)
    return allowed


def outside(grade, subject, words, allowed):
    level = _grade_number(grade)
    return bool(level and isinstance(words, str) and any(
        level < stage and subject in subjects and key not in allowed and pattern.search(words)
        for key, stage, subjects, pattern in PATTERNS))
