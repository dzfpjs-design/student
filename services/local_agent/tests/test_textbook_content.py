"""Synthetic OCR only. The projection names the paper, never the learner."""
import pytest

from home_study_agent.textbook_content import public_textbook, textbook_content


@pytest.mark.parametrize('ocr, course, theme', [
    ('小学数学四年级上册\n第 3 单 元\n角 的 度 量\n从一点引出的两条射线组成的图形叫作角。', '数学', '角的度量'),
    ('平行四边形的\n认识\n两组对边分别平行的四边形叫作平行四边形。\n课后练习\n1. 画一个平行四边形。', '数学', '平行四边形的认识'),
    ('课文\n第 3 课\n放风筝\n迎着风，我们拉起线。', '语文', '放风筝'),
    ('第二单元 观察\n3. 秋天的果实\n院子里的葡萄架上，挂满了葡萄。', '语文', '秋天的果实'),
    ('4 白桦\n那枝头点点的积雪，\n让我们看到了希望。', '语文', '白桦'),
    ('阅读短文，完成练习\n河边的竹林\n我们来到河边，看见了一片竹林。\n1. 找出文中的动词。', '语文', '河边的竹林'),
    ('阅读理解\n微风吹过稻田，田野里翻起层层波浪。\n请说说你的感受。', '语文', '稻田'),
    ('阅读下面短文，完成练习。小河静静地流过村庄。', '语文', '小河'),
    ('春日\n[唐] 无名氏\n新叶摇春色，长堤照晚霞。', '语文', '春日'),
    ('Unit 4\nMy friends\nStory time\nI have a good friend. She likes cats.', '英语', 'My friends'),
    ("Unit 2 What's for dinner?\nI would like some rice.", '英语', "What's for dinner?"),
    ('Read the passage and answer the questions.\nA day at school\nWe play games together.', '英语', 'A day at school'),
    ('第 4 节 物体的运动\n我们把物体位置随时间的变化叫作机械运动。', '物理', '物体的运动'),
    ('物体在单位时间内通过的路程叫做速度。\n在国际单位制中，速度的单位是米每秒。', '物理', '速度'),
    ('初中化学\n溶液的组成\n被溶解的物质叫做溶质。能溶解其他物质的物质叫作溶剂。', '化学', '溶液的组成'),
    ('地理\n第二章\n地球的自转\n地球绕地轴不停地旋转。', '地理', '地球的自转'),
])
def test_visible_content(ocr, course, theme):
    data = textbook_content(ocr)
    assert data and set(data) == {'title', 'subject', 'anchors', 'topics'}
    assert data['subject'] == course
    assert theme in data['title'] and len(data['title']) <= 64
    assert 1 <= len(data['topics']) <= 4 and all(len(t) <= 32 for t in data['topics'])
    assert 1 <= len(data['anchors']) <= 4 and all(a in ocr and len(a) <= 80 for a in data['anchors'])
    assert not {'阅读理解', 'Story time', '阅读短文', '完成练习'}.intersection(data['topics'])


def test_topics_are_supported_by_page_and_ignore_student_label():
    ocr = '姓名：小明\n物理\n第 2 节\n力和运动\n力是指物体对物体的作用。我们把物体保持原来运动状态的性质叫作惯性。'
    item = textbook_content(ocr)
    assert '惯性' in item['topics']
    assert '小明' not in str(item)
    assert '力和运动' in item['title']


@pytest.mark.parametrize('ocr', [
    '', None, '课文\n语文\n35', '课 外 阅 读\n阅读理解\n完成练习。',
    '阅读理解\n请认真阅读短文，完成下面的练习。\n1.选择题。\n2.填空题。',
    'ABF DBS\nPRLF EF rre.\nLFa FK CT.', 'X!#\ncbpp\nQ\n02762231\nA B C D\nOK',
    '课后练习\n1. 王老师上午以每小时50千米的速度行驶。\n2. 小明以每小时60千米的速度追赶。',
    '选择题\n1.下面关于速度的说法正确的是？\nA.速度越大，时间越短。',
    '数学\n1. 3+2=5\n2. 5+8=13', 'Unit 3', '第三课\n大自然的声音',
    '第一课 英语阅读理解\nThis is an English book.\n点击立即购买，限时优惠。',
    '物理\n速度与运动\n本产品使用说明书。速度是指运动的快慢。',
])
def test_does_not_invent_material(ocr):
    assert textbook_content(ocr) is None


@pytest.mark.parametrize('task', [
    '给加点词语注音。', '从第二自然段中找出对应的词语。', '根据拼音补充词语并朗读。', '找出文中的近义词。',
])
def test_literacy_task_outweighs_article_vocabulary(task):
    page = '阅读理解\n数学家的故事\n这位数学家研究了乘法、除法和分数的意义。\n1. ' + task
    item = textbook_content(page)
    assert item['subject'] == '语文'
    assert item['title'] == '数学家的故事'
    assert item['topics'] == ['数学家的故事']
    assert task not in str(item)
    assert public_textbook(page) == dict(subject='语文', title='数学家的故事', topics=['数学家的故事'])


def test_reading_keyword_or_velocity_alone_do_not_determine_subject():
    lesson = '第四课 速度与时间\n物体单位时间内行驶的路程叫作速度。\n速度和时间可以用来计算路程。'
    assert public_textbook(lesson) == dict(subject='', title='第四课 速度与时间', topics=['速度与时间'])
    assert public_textbook('四年级数学\n' + lesson)['subject'] == '数学'
    assert public_textbook('物理\n' + lesson)['subject'] == '物理'
    assert textbook_content('数学\n阅读下面的材料\n三角形的特征\n三角形有三个顶点、三条边。')['subject'] == '数学'


@pytest.mark.parametrize('text', [
    '阅读理解\n小河静静地流过村庄。村庄旁有一座小桥。',
    '阅读理解\n小河静静地流过村庄\n村庄旁有一座小桥。',
    '阅读理解\n李小凡\n校园旁的小河日夜不停地流过村庄。',
    '阅读理解\n吴小雨 王小文\n校园旁的小河日夜不停地流过村庄。',
    '课文\n姓名\n李明\n我们来到山脚，发现了许多小鸟。',
    '阅读理解\n答案见下页\n这位科学家喜欢研究细胞的结构。',
    '阅读理解\n1. 答案是这道题\n这位科学家喜欢研究细胞的结构。',
    '阅读理解\n给加点字注音\n这位科学家喜欢研究细胞的结构。',
    '阅读理解\n电话00000000000\n这位科学家喜欢研究细胞的结构。',
    'Unit 2\nPeter Brown\nWe have a lot of friends.',
    '阅读理解\n我的名字是王小文\n我们来到山脚，发现了许多小鸟。',
    '速度是指单位时间内通过的路程。', '你好，我叫小明。', '我叫作小明。'
])
def test_public_projection_rejects_unverified_title_and_identity(text):
    assert public_textbook(text) is None


def test_public_view_has_no_source_prose_or_contact_details():
    text = '姓名：小明\n电话 00000000000\n第二章 电流与电压\n小明和实验小组的同学测量电压。'
    assert public_textbook(text) == {'subject': '物理', 'title': '第二章 电流与电压', 'topics': ['电流与电压']}


def test_title_is_not_an_explanation_or_privacy_safe_body_in_itself():
    assert textbook_content('Unit 2 Where is the school?') is None
    assert textbook_content('第四课\n速度与时间') is None
    assert textbook_content('语文\n小鸟回家\n一只小鸟找不到自己的家\n它只好四处询问')['title'] == '小鸟回家'


@pytest.mark.parametrize('raw,subject,terms', [
    ('填空练习\n用四舍五入法把数改写成用万作单位的近似数。\n一个九位数有亿位。', '数学', ['四舍五入', '近似数']),
    ('语文练习\n看拼音写词语。\n给加点字选择读音。\n阅读短文，概括第三自然段。', '语文', ['拼音','词语']),
    ('请用化学方程式描述反应。\n从反应物和生成物出发，根据质量守恒配平。', '化学', ['化学方程式','反应物']),
    ('图中是一个串联电路。\n请分析两端的电压与流过电阻的电流。', '物理', ['串联', '电路']),
])
def test_untitled_material_preserves_multiple_supported_topics(raw,subject,terms):
    for classify in (textbook_content, public_textbook):
        result=classify(raw)
        assert result and result['subject']==subject
        assert all(t in result['topics'] for t in terms)
        assert '。' not in result['title']


@pytest.mark.parametrize('text', ['如果今天有大雨，活动就会被取消。','新店限时优惠！数学课本含近似数和四舍五入练习。',
                                 '地址：电压电流电阻练习\n联系电话：12345678'])
def test_material_task_noise_is_not_a_lesson(text):
    assert not textbook_content(text)
    assert not public_textbook(text)


@pytest.mark.parametrize('heading',['五年二班某同学','四（2）班测试人','合成市虚拟路17号','示例楼二单元','三年级六班测试人','测试区海星街二十三号'])
def test_export_does_not_treat_a_class_or_address_as_a_chapter(heading):
    raw = f'第一课 {heading}\n加法把两个数合并成一个数。'
    assert public_textbook(raw) is None
