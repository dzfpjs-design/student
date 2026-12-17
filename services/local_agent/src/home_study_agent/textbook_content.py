"""Identify *visible material* in document OCR, independently of numbered questions.

The result describes a page, not the learner. No student state, inferred
activity, correctness, or mastery belongs in this projection.
"""
from __future__ import annotations

import re
import unicodedata

_HAN = r'[\u3400-\u9fff]'
_WORD = r"[a-zA-Z]+(?:['’-][a-zA-Z]+)*"
_SECTION = re.compile(
    r'^(第[零〇一二三四五六七八九十百两0-9]+(?:单元|章|节|课|讲|篇)|'
    r'(?:unit|lesson|module|chapter|section)\s*(?:[0-9]+|one|two|three|four|five|six|seven|eight|nine|ten)\b)'
    r'[\s.:、\-]*', re.I)
_NUMBER = re.compile(r'^(?:\d{1,2}(?:\.\d{1,2})?[.、\s]*|[一二三四五六七八九十]+[、.])(?=[\u3400-\u9fff])')
_GENERIC = re.compile(
    r'^(?:课文|课后|课堂|综合|课前|拓展|单元|自主|同步|课外|课内|短文|现代文|英语|语文|科学|'
    r'数学|古诗词?|文言文|基础|教材|知识|能力|巩固|达标|本课|学习|思考|随堂|综合性)?'
    r'(?:阅读(?:理解|材料|训练|短文)?|理解|练习|小结|测试|思考|探究|任务|活动|作业|训练|习题|'
    r'目标|例题|导入|复习|重点|检测|朗读|课文|预习|积累|目录|笔记|题目|拓展|正文|对话|要点)?'
    r'[一二三四五六七八九十0-9() ]*$|^(?:starters?|story time|let.s (?:read|talk|learn)|'
    r'(?:listen|look|read)(?: and .+)?|reading(?: comprehension)?|grammar|practice|vocabulary|dialogue|text|words|exercise[s]?)$', re.I)
_READING = re.compile(r'阅读(?:理解|下[列面]|短文|材料|文[章段]|训练)|课文|朗读|默读|读[短下]文|'
                      r'\b(?:read (?:the|and)|reading comprehension|story time)\b', re.I)
_TASK = re.compile(r'^(?:答[案题复]|参考答案|写出|给出|问答|简答|答[:.]|答\s|请|找出|结合|联系上下文|概括|题目|test your|读一读|想一想|试一试|练一练|说一说|填一填|算一算|下面|下列|选择|填空|判断|'
                   r'解答|计算下|读短文|阅读|根据|完成|回答|哪个|求出|如图|例\s*\d|[A-D][.、]|'
                   r'read (?:the|and)|answer the|choose |fill in|listen and|look and)|'
                   r'正确的是|为什么|下列各|完成.*题|共\d+分|_+|[=+÷×]|[()]\s*[A-D]|[(]\s*[)]', re.I)
_BAD = re.compile(r'说明书|生产日期|保质期|净含量|使用须知|售后服务|服务热线|咨询电话|客服电话|'
                  r'优惠券|促销|限时优惠|立即购买|扫码[购领]|关注公众号|免费领取|立即报名|仅售|'
                  r'add to cart|buy now|free shipping|discount code|click here', re.I)
_PRIVATE = re.compile(r'姓名|我的名字|我的姓名|我叫|学号|考号|(?:班级|地址|住址|电话|联系方式|家庭成员|学校)\s*[:：]|(?:手机号|联系电话|收件人|家庭住址)|'
                      r'\d{8,}|@|https?://|www\.|[<>]|[\x00-\x08\x0e-\x1f\u202a-\u202e\u2066-\u2069]', re.I)
# Vocabulary provides subject hints, never a replacement for source text.
_CUES = {
    '数学': r'平行四边形|三角形|四边形|梯形|长方形|正方形|直角|锐角|钝角|量角器|角的|射线|数轴|'
          r'加法|减法|乘法|除法|运算律|交换律|分配律|结合律|商不变|除数|余数|小数|分数|数位|'
          r'位数|因数|公倍数|自然数|整数|函数|方程(?!式)|周长|面积|统计图|平均数|相交|垂直|平行线',
    '物理': r'长度和时间|国际单位制|惯性|牛顿|力的作用|运动和静止|参照物|匀速|机械运动|速度|声波|声现象|光的|折射|透镜|'
          r'电流|电压|电阻|电路|功率|功和能|密度|压强|浮力|比热容|内能|熔化|汽化|磁场',
    '化学': r'化学式|元素|化合物|化学反应|化学方程式|原子|分子|离子|氧气|二氧化碳|酸碱|催化剂|'
          r'氧化物|溶质|溶液|质量守恒|化合价|物质的变化|物质的性质',
    '生物': r'细胞|染色体|光合作用|呼吸作用|生态系统|食物链|遗传|生物体',
    '地理': r'经纬度|地球自转|地球公转|经线|纬线|大洲|大洋|地形|气候|季风',
    '历史': r'朝代|公元前|春秋战国|王朝|皇帝|变法|革命|近代史',
    '语文': r'课文|朗读|默读|生字|古诗|诗人|作者|散文|比喻|拟人|文言文|阅读理解',
}
_SUBJECT = re.compile(r'^(?:小学|初中|[一二三四五六七八九]年级|义务教育教科书)*'
                      r'(语文|数学|英语|地理|历史|生物|物理|化学|科学|道德与法治)(?:课本|教科书|[上下]册|[一二三四五六七八九]年级|[() ])*$')
_DEFINITION = re.compile(r'(?:叫[做作]|称[为作]|记[为作]|又称|简称)[“「]?([\u3400-\u9fff]{1,12})'
                         r'|(?:^|[，,。；;])([\u3400-\u9fff]{2,10})(?:是指|指的是|是由|就是|表示|是(?=一种|一个|单位))')
_VERSE = re.compile(r'([\u3400-\u9fff]{5}|[\u3400-\u9fff]{7})[,，]([\u3400-\u9fff]{5}|[\u3400-\u9fff]{7})[。!?！？]')
# The subject of an exercise can differ from that of the article it quotes.
# "阅读" alone occurs in many subjects. Require independent language tasks.
_LANGUAGE_TASK = re.compile(
    r'词语|拼音|加点|注音|带点|字词|汉字|关联词|词义|句子|句意|分段|自然段|画线句|划线句|中心思想|上下文|修辞|近义词|反义词|'
    r'生字|形近字|多音字|段意|组词|造句|偏旁|字音|字形|缩句|仿写|朗读')
_LANGUAGE_PROMPT = re.compile(
    r'文中|的意思|^短文[中的]|^课文[中的]|^这篇|^第.{1,4}段|^下文|^填[入上]|'
    r'^用.{0,4}(?:画出|标出|圈出)|^读[音句]|^内容理解|^基础知识|^看图|^用自己的话|^说说')
_ENGLISH = re.compile(r'[A-Za-z]{2,}')


def _clean(raw):
    value = unicodedata.normalize('NFKC', raw)
    value = re.sub(r'(?<=第)\s*(\d{1,3})\s*(?=[课篇章讲节单])', r'\1', value)
    return re.sub(r'(?<=[\u3400-\u9fff]) +(?=[\u3400-\u9fff])', '', ' '.join(value.split())).strip(' •·|#')


def _title(line):
    line = line.strip(' 《》【】:“”"')
    if (not 2 <= len(line) <= 44 or _GENERIC.fullmatch(line) or _TASK.search(line)
            or _SUBJECT.fullmatch(line) or re.search(r'[。.,，;；]|[?!？].+', line)
            or re.fullmatch(r'.{0,6}(?:年级|上册|下册|教科书|出版社|单元|练习册)', line)):
        return ''
    han = re.findall(_HAN, line)
    if han:
        return line if 2 <= len(han) <= 22 and len(set(han)) > 1 else ''
    return line if 1 <= len(re.findall(_WORD, line)) <= 8 and _ENGLISH.search(line) else ''


def _extract(text: str, *, public: bool) -> dict | None:
    """Return a compact source-supported reading candidate, or abstain."""
    if not isinstance(text, str) or not text.strip():
        return None
    source = text[:12000]
    if _BAD.search(source):
        return None
    # OCR sometimes keeps a reading instruction and prose in a single row.
    source = re.sub(r'(?:阅读(?:理解|[下这]面?的?短文|短文)|读短文)[^。\n]{0,25}[。：:]', r'\g<0>\n', source)
    lines = []
    for raw in source.splitlines()[:200]:
        raw = raw.strip()
        if not raw or _PRIVATE.search(raw) or _PERSONAL.search(_clean(raw)):
            continue
        line = _clean(raw)
        if line and not re.fullmatch(r'[-— ]*\d{1,3}[-— ]*', line):
            lines.append((raw, line))
    if not lines:
        return None
    body = '\n'.join(v for _, v in lines)
    reading = _READING.search(body)
    tasks = set(_LANGUAGE_TASK.findall(body))
    literacy = len(tasks) >= 2 or bool(tasks and reading)
    prose = bool(literacy or reading)
    section = None
    numbered_title = False
    heading = None
    definitions = []
    evidence = []
    verse = False
    poetry = len(_VERSE.findall(body)) >= 2 or bool(re.search(r'[（(【\[]?[唐宋元明清][）)】\]]|古诗|诗人|诗词|诗句|五言|七言', body))
    continuation_index = None
    explicit = ''
    for i, (_, line) in enumerate(lines):
        label = _SUBJECT.fullmatch(line)
        if label:
            explicit = explicit or label[1]
            continue
        if not prose and re.match(r'^(?:课后练习|巩固练习|课后习题|思考与练习|课堂作业|单元测试)', line):
            break
        if _GENERIC.fullmatch(line) or i == continuation_index:
            continue
        prefix = _SECTION.match(line)
        tail = _NUMBER.sub('', line)
        if prefix:
            section = (i, prefix[1])
            tail = line[prefix.end():]
        if not prefix and (_TASK.search(tail) or (_NUMBER.match(line) and not _title(tail))):
            continue
        if prose and (_LANGUAGE_TASK.search(tail) or _LANGUAGE_PROMPT.search(tail)):
            continue
        if poetry and _VERSE.search(tail):
            verse = True
        if i < 32 and (not heading or prefix or (_NUMBER.match(line) and not evidence)):
            title = _title(tail)
            if title:
                continuation_index = None
                if title.endswith(('的', '和', '与', '及', '中')) and i+1 < len(lines):
                    continuation = _title(lines[i+1][1])
                    if continuation and len(continuation) <= 10:
                        title += continuation
                        continuation_index = i+1
                heading = (i, title)
                numbered_title = bool(_NUMBER.match(line))
                continue
        matches = [] if literacy else list(_DEFINITION.finditer(tail))
        for m in matches:
            term = m[1] or m[2]
            if term not in ('什么', '多少', '它们', '我们') and not re.search('怎么|为什么|什么', term):
                definitions.append((i, term))
        if matches or _VERSE.search(tail) or (
                len(re.findall(_HAN, tail)) >= 7 and (re.search(r'[.。!?！？,，;；]', tail) or heading and (prose or section or explicit))) or (
                len(re.findall(_WORD, tail)) >= 3 and re.search(r"[.?!]", tail)):
            evidence.append(i)

    count = len(_ENGLISH.findall(body))
    english = (count >= 4 and 2 * count > len(re.findall(_HAN, body))
               and re.search(r"\b(?:unit|lesson|the|a|an|to|in|at|for|of|this|that|my|is|are|was|we|i|you|he|she|they|and)\b", body, re.I))
    # A heading alone, a list of exercises, or unrelated OCR fragments do not
    # establish a reading. Short, explicit definitions count as body evidence.
    if not evidence or (len(evidence) < 2 and not (prose or section or heading or definitions or verse)):
        return None
    # Plain numbered prose lessons often omit the subject and the word '课'.
    chinese_lesson = heading and numbered_title
    content = '\n'.join(lines[i][1] for i in sorted(set(evidence + ([heading[0]] if heading else []))))
    words = {name: list(dict.fromkeys(re.findall(pattern, content))) for name, pattern in _CUES.items()}
    strongest = max(words, key=lambda name: len(words[name]))
    if literacy:
        subject = '语文'
    elif explicit:
        subject = explicit
    elif english:
        subject = '英语'
    elif words[strongest] and words[strongest] != ['速度']:
        subject = strongest
    else:
        subject = '语文' if verse and not words[strongest] else ''
    if not subject and not words[strongest] and (prose or chinese_lesson) and len(re.findall(_HAN, content)) >= 7:
        subject = '语文'
    if not (subject or section or definitions or reading or (heading and words[strongest])):
        return None

    if public and not heading:
        return None
    def_indices = [i for i, _ in definitions]
    if heading:
        title_index, theme = heading
    elif definitions:
        title_index, theme = definitions[0]
    elif words.get(subject) and subject != '语文':
        term = words[subject][0]
        title_index, theme = next((i, term) for i in evidence if term in lines[i][1])
    else:
        title_index, theme = evidence[0], ''
    if not theme or _GENERIC.fullmatch(theme):
        # A short excerpt labels untitled reading material. Do not invent a title.
        line = lines[evidence[0]][1]
        theme = re.split(r'[。!?！？;；]', line, maxsplit=1)[0].strip()[:32]
        title_index = evidence[0]
    if len(theme) < 2 and not (definitions and subject):
        return None
    title = theme
    if section and not numbered_title and section[0] <= title_index <= section[0]+2:
        title = section[1] + ' ' + theme
    if public:
        # Do not export excerpts, original evidence or terms harvested from prose.
        # A concise heading is the only part of the OCR eligible for a report.
        if not _report_heading(theme, title, section, numbered_title, lines[title_index][0]):
            return None
        return dict(subject=subject, title=title[:64], topics=[theme])
    anchors = []
    indices = ([section[0]] if section else []) + [title_index]
    if continuation_index is not None:
        indices.append(continuation_index)
    for i in indices + def_indices + evidence:
        raw = lines[i][0][:80]
        if raw not in anchors:
            anchors.append(raw)
    topics = list(dict.fromkeys([theme[:32]] + [v for _, v in definitions]))
    return dict(subject=subject, title=title[:64], topics=topics[:4], anchors=anchors[:4])


_PERSONAL = re.compile(
    r'(?:[一二三四五六七八九十0-9]+年(?:级)?|[一二三四五六七八九十0-9]+)[()一二三四五六七八九十0-9]*班|'
    r'小区|单元楼|街道|宿舍|签[字名]|笔记本|收件|联系人|住址|家庭|监护人|通讯录|'
    r'(?:路|街|巷|弄|里|村|区|镇|大厦|小区|幢|栋|座|楼)\s*[0-9一二三四五六七八九十百]+|'
    r'\d+(?:号|栋|室|幢|楼|座)|\b(?:road|street|avenue|lane|tel|mobile|room)\b', re.I)


def _report_heading(theme, title, section, numbered_title, raw):
    """Require positive heading evidence. A short OCR line can also be a name."""
    if (len(theme) > 32 or _PRIVATE.search(title) or _PERSONAL.search(title)
            or re.search(r'电话|地址|联系|老师|同学|学校|小学|初中|学号|学生|家长|班级|答案|'
                         r'姓名|名字|名叫|微信|手机号|[=:：@/]|(?:QQ)?\d{5,}|name is|'
                         r'(?:phone|address|email|class|name)\b', title, re.I)):
        return False
    if not re.search(_HAN, theme):
        # Avoid interpreting a student's name or an arbitrary sentence as a unit.
        return bool(section and re.search(r'\b(?:my|your|our|the|a|an|of|to|how|where|what|when|why|can|at|in|is|are|and)\b',
                                           theme, re.I))
    concept = any(re.search(cue, theme) for cue in _CUES.values())
    if len(theme) <= 4:
        return concept or (raw.startswith('《') and raw.endswith('》'))
    if re.search(r'我[们叫]|你们|他们|一个|[了着过]|是指|叫[做作]|就是', theme):
        return False
    # A lesson number alone does not make arbitrary OCR safe to include.
    return bool(concept or ('的' in theme and len(theme) <= 12)
                or ((section or numbered_title) and re.search('意义|运用|练习|原理|读写|认识|方法|应用|性质|变化|定律|运动|实验', theme)))



# A cropped chapter may retain several related academic terms but no heading.
# Keep the terms themselves as evidence and never manufacture a chapter number.
_FOCUS = (
    ('语文', '字词与阅读', r'拼音|加点字?|词语|字音|字形|组词|选字|形近字|生字|近义词|反义词|课文|阅读理解|自然段|修辞|中心思想|句意|联系上下文'),
    ('数学', '多位数与近似数', r'四舍五入|近似数|数位|数级|计数单位|万位|亿位|多位数|[一二三四五六七八九十]位数|万级|亿级'),
    ('数学', '四则运算', r'加法|乘法|除法|减法|乘数|因数|被除数|(?<!被)除数|余数|运算律|交换律|结合律|分配律'),
    ('数学', '图形与测量', r'三角形|四边形|长方形|正方形|面积|周长|垂直|平行线|量角器|锐角|钝角|直角|射线'),
    ('英语', '英语语法', r'一般现在时|一般过去时|现在进行时|过去分词|动词原形|第三人称单数|不定式|现在完成时|情态动词|人称代词'),
    ('物理', '电路', r'电路|电源|电压|电流|电阻|欧姆定律|串联|并联'),
    ('化学', '化学反应', r'化学反应|化学方程式|质量守恒|化合价|反应物|生成物|配平|氧化反应'),
    ('生物', '细胞', r'细胞核|细胞质|细胞膜|细胞壁|液泡|叶绿体|线粒体'),
    ('地理', '地球与经纬网', r'经线|纬线|经度|纬度|经纬网|地球自转|地球公转|赤道|本初子午线'),
)


def is_category_summary(book):
    """A topic-only report entry can contain labels but no transcribed strings."""
    for subject, name, pattern in _FOCUS:
        if book.get('subject') != subject:
            continue
        allowed = {name}
        if name == '多位数与近似数':
            allowed.update(('近似数', '数位与计数单位'))
        if name == '字词与阅读':
            allowed.update(('字词', '阅读理解'))
        terms = book.get('topics')
        if (book.get('title') in allowed and isinstance(terms, list) and 2 <= len(terms) <= 6
                and all(isinstance(t, str) and re.fullmatch(pattern, t) for t in terms)
                and len(set(terms)) == len(terms)):
            return True
    return False


def _focus(text):
    if not isinstance(text, str) or len(text) < 18 or _BAD.search(text[:12000]):
        return None
    lines = [(raw, _clean(raw)) for raw in text[:12000].splitlines()[:200] if raw.strip() and not _PRIVATE.search(raw)]
    body = '\n'.join(line for _, line in lines)
    if not re.search(r'练习|教材|课本|课文|复习|学习|单元|第.{1,4}课|例题|请|下列|填空|选择|写出|填入|[。？！?]', body):
        return None
    groups = []
    literacy = bool(_READING.search(body) and _LANGUAGE_TASK.search(body))
    for subject, name, terms in _FOCUS:
        if literacy and subject != '语文':
            continue
        matches = list(dict.fromkeys(re.findall(terms, body)))
        if len(matches) < 2:
            continue
        if len(matches) == 2 and not ('近似数' in matches and '四舍五入' in matches):
            if not any(subject in line for _,line in lines) and len(re.findall(terms,body))<3:
                continue
        if subject == '语文':
            if len(set(matches) - {'课文','阅读理解','自然段'}) < 1:
                continue
            has_words = bool(re.search('拼音|词语|字音|字形|加点|组词|生字|选字|形近字|反义词|近义词',body))
            has_reading = bool(re.search('阅读|自然段|中心思想|联系上下文|理解课文',body))
            name = '字词与阅读' if has_words and has_reading else '字词' if has_words else '阅读理解'
        if name == '多位数与近似数':
            rounding = '近似数' in matches or '四舍五入' in matches
            big = len(set(matches) - {'近似数','四舍五入'}) > 0 or '万' in body and '亿' in body
            name = name if big and rounding else '近似数' if rounding else '数位与计数单位'
        proof = [raw[:80] for raw,line in lines if re.search(terms,line)][:4]
        groups.append((len(matches),dict(subject=subject,title=name,topics=matches[:4],anchors=proof)))
    if not groups:
        return None
    groups.sort(key=lambda group: -group[0])
    if len(groups)>1 and groups[0][0]==groups[1][0] and groups[0][1]['subject']!=groups[1][1]['subject']:
        return None
    return groups[0][1]


def _reading(text, *, public):
    result = _extract(text, public=public)
    focus = _focus(text)
    if not focus:
        return result
    if result:
        # Preserve distinct, named lessons. A generic exercise heading or
        # an unlabelled line of prose is less useful than supported terms.
        lines = [_clean(raw) for raw in text[:12000].splitlines()[:32]]
        named = _SECTION.match(result['title']) or any(
            _NUMBER.match(raw) and result['title'] in raw for raw in lines)
        literacy = bool(_READING.search(text[:12000]) and _LANGUAGE_TASK.search(text[:12000]))
        if named or (result['subject'] == '语文' and literacy and focus['subject'] != '语文'):
            return result
        if result['subject'] and result['subject'] != focus['subject'] and any(
                _SUBJECT.fullmatch(line) and result['subject'] in line for line in lines):
            return result
        if (result['subject'] == focus['subject'] and result['title'] in lines[:6]
                and not re.search('练习|答案|填空|题目|选择|写出|填入|第.{1,3}题|达标|测试',result['title'])
                and _report_heading(result['title'],result['title'],None,False,result['title'])):
            return result
    if public:
        return {k: focus[k] for k in ('subject','title','topics')}
    return focus


def textbook_content(text: str) -> dict | None:
    """Scoped observation, including short source evidence for cross-frame checks."""
    return _reading(text, public=False)


def public_textbook(text: str) -> dict | None:
    """Parent-report projection. Untitled passages and source evidence stay local."""
    return _reading(text, public=True)
