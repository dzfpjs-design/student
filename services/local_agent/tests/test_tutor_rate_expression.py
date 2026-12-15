import asyncio
import json
from types import SimpleNamespace

import pytest

from home_study_agent.model_gateway import ModelResult
from home_study_agent.tutor_independent_reply import assess, parse_assessment, _passages
from home_study_agent.tutor_rate_expression import rate_expression_check


TASK = '小明6分钟走了720米。请列式求平均每分钟走多少米？'


def decide(reply, confidence='medium', task=TASK, **updates):
    verdict = dict(verdict='correct', confidence=confidence, task='1', answer='1')
    verdict.update(updates)
    return parse_assessment(json.dumps(verdict), _passages(task), _passages(reply))


@pytest.mark.parametrize('task,reply', [
    (TASK, '我的算式是720除以6。'),
    (TASK, '七百二十除以六'),
    ('走了1000米，用了5分钟。请列式求平均每分钟走多少米。', '1000米÷5分钟'),
    ('小红3小时读了90页，请列式求每小时读多少页。', '90/3'),
    ('打印机4秒打印了48页。请列式求平均每秒打印多少页？', '４８÷４'),
])
def test_exact_expression_uses_both_sources(task, reply):
    decision = decide(reply, task=task)
    assert decision['status'] == 'correct' and decision['confidence'] == 'high'
    assert decision['verification_basis'] == 'review_and_unit_rate_v1'
    assert decision['review_confidence'] == 'medium'


@pytest.mark.parametrize('reply', ['6除以720', '720×6', '720÷60', '720千米÷6分钟', '6分钟÷720米'])
def test_wrong_order_operator_and_operand_veto_cloud_positive(reply):
    assert decide(reply, confidence='high')['status'] == 'uncertain'


@pytest.mark.parametrize('task,reply', [
    (TASK, '720除6'), (TASK, '我不确定是不是720÷6'), (TASK, '720÷6，也可能是6÷720'),
    (TASK, '720÷6。妈妈告诉我的。'), (TASK, '七百二除以六'),
    ('小明走了720米，小红走了6分钟，请列式求小明每分钟走多少米？', '720÷6'),
    ('小明走了720米，用了6分钟，请列式求小红每分钟走多少米？', '720÷6'),
    (TASK, '720÷6=119'), (TASK, '720÷6？'), (TASK, '720÷6。解释不出来。'),
    (TASK + '请说明原因。', '720÷6'), (TASK.replace('每分钟', '每秒'), '720÷6'),
    (TASK.replace('列式', '列式并计算'), '720÷6'), (TASK.replace('走了', '还剩'), '720÷6'),
    (TASK.replace('720', '7.20'), '20÷6'), (TASK.replace('6分钟', '6分钟休息了2分钟'), '720÷6'),
    (TASK.replace('720米', '720米又走了80米'), '720÷6'),
    (TASK.replace('720米', '不到720米'), '720÷6'),
])
def test_does_not_expand_scope_of_a_medium_assessment(task, reply):
    assert rate_expression_check(_passages(task), _passages(reply)) is None
    assert decide(reply, task=task)['status'] in ('uncertain', 'assisted')


def test_model_disagreement_invalid_provenance_or_assistance_never_becomes_credit():
    for quote, expected in [('我', '8'), ('算出5', '试着换个办法')]:
        result = decide('我算出5。', 'high', task='3加2等于多少？', verdict='incorrect',
                        conflict={'quote':quote, 'expected':expected})
        assert result['status'] == 'uncertain'
    assert decide('720÷6', 'low')['status'] == 'uncertain'
    assert decide('720÷6', 'medium', answer='4')['status'] == 'uncertain'
    assert decide('720÷6', 'high', verdict='incorrect',
                  conflict={'quote':'720÷6','expected':'6÷720'})['status'] == 'uncertain'
    assert decide('720÷6。妈妈告诉我的。')['status'] == 'assisted'


ROLE = '换成小明6分钟走了480米，求他每分钟走多少米时，应该选哪个数作除数？'
CHOICE = '选6，因为每一分钟对应一份，总共6份。'


def test_review_cannot_relabel_choice_as_opposite_quantity():
    result = decide(CHOICE, 'high', task=ROLE, verdict='incorrect',
                    conflict={'quote': CHOICE, 'expected': '除数是6，不是选6作被分的总数。'})
    assert result['status'] == 'uncertain'
    assert decide(CHOICE, task=ROLE)['status'] == 'correct'
    assert decide('选480', 'high', task=ROLE)['status'] == 'uncertain'
    assert decide('选480', task=ROLE.replace('作除数', '作被除数'))['status'] == 'correct'
    assert decide('选6，因为每一分钟对应一份，总共4份。', 'high', task=ROLE)['status'] == 'uncertain'
    assert decide('选6，别人告诉我的。', 'high', task=ROLE)['status'] == 'assisted'
    assert decide('选6', task=ROLE + '还要解释。')['status'] == 'uncertain'


def test_read_aloud_transfer_from_another_context():
    problem = '小明骑自行车从家到学校一共骑了840米，用了7分钟。请列式求小明每分钟骑多少米'
    assert decide('我的算式是840除以7。', task=problem)['status'] == 'correct'
    assert decide('我的算式是7除以840。', 'high', task=problem)['status'] == 'uncertain'


@pytest.mark.parametrize('last,isolated', [(ROLE, True), ('除数选几？', False), ('改写' + ROLE, False)])
def test_only_isolate_the_displayed_question_if_self_contained(last, isolated):
    sent = []
    async def complete(request):
        sent.append(json.loads(request.messages[1]['content'])['题目'])
        result = json.dumps(dict(verdict='correct', confidence='high', task='1', answer='1'))
        return ModelResult(content=result, provider='deepseek', model='synthetic', latency_ms=1)
    demo = '先看例子：5分钟走了1000米，平均每分钟走的路程要把1000米分成5份。'
    asyncio.run(assess(gateway=SimpleNamespace(complete=complete), repository=SimpleNamespace(
        start_model_call=lambda *a: 'check-id', finish_model_call=lambda *a, **k: None),
        session_id='class-id', child_id='child-id', task=demo + ROLE, reply=CHOICE,
        guided=True, guided_question=last, provider='deepseek', model='synthetic',
        pre_dispatch=lambda: None, post_result=lambda: None))
    assert sent == [_passages(ROLE if isolated else demo + ROLE)]
