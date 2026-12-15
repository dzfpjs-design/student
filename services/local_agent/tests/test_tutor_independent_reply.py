import asyncio
import json
from types import SimpleNamespace

import pytest

from home_study_agent.model_gateway import ModelResponseError, ModelResult
from home_study_agent.tutor_dispatch_authorization import TutorDispatchRevokedError
from home_study_agent.tutor_independent_reply import assess, parse_assessment


TASK = '三分钟行驶240米，求平均每分钟走多少米，并解释。'
ANSWER = '我算的是240除以3，等于80米每分钟。因为把总路程平分给三分钟。'


def result(status='correct', confidence='high', task='1', answer='2'):
    return json.dumps(dict(verdict=status, confidence=confidence, task=task, answer=answer))


@pytest.mark.parametrize('status', ['correct', 'assisted', 'no_attempt', 'uncertain'])
def test_assessment_grounded_in_one_task_and_the_actual_reply(status):
    texts = {'1': '240÷3=80。', '2': '因为是把总路程平分到每一分钟。'}
    r = parse_assessment(result(status), {'1': TASK}, texts)
    assert r['status'] == status
    if status == 'correct':
        assert texts['2'].rstrip('。') in r['feedback']
        assert '？' not in r['feedback'] and '掌握' not in r['feedback']
    else:
        assert r['feedback'] == ''


@pytest.mark.parametrize('status', ['incorrect', 'partial'])
def test_negative_decision_requires_a_real_contradiction_or_missing_instruction(status):
    tasks = {'1': '写出算式，解释5的含义。'}
    answers = {'2': '5代表每份的路程。'}
    verdict = json.loads(result(status))
    def check():
        return parse_assessment(json.dumps(verdict), tasks, answers)['status']
    assert check() == 'uncertain'
    verdict['conflict'] = {'quote':'凭空捏造', 'expected':'分成5份'}
    assert check() == 'uncertain'
    verdict['conflict'] = ({'quote':'5代表每份的路程','expected':'分成5份'} if status == 'incorrect'
                           else {'quote':'写出算式','expected':'1000÷5'})
    assert check() == status
    answers['2'] += '我改一下，是1000除以5，分成5份，每份对应一分钟。'
    assert check() == 'uncertain'


@pytest.mark.parametrize('content', [result(confidence='medium'), result(answer='10'), result(task=''),
                                    result(status='mastered'), '{"verdict":"correct"}', '{} extra'])
def test_missing_evidence_or_unsure_cannot_confirm_correct(content):
    assert parse_assessment(content, {'1': TASK}, {'2': ANSWER})['status'] == 'uncertain'


def test_spoken_equation_echo_can_omit_neutral_prefix_but_not_a_qualifier():
    said = '我的算式是600除以5。'
    verdict = result(answer='600除以5')
    matched = parse_assessment(verdict, {'1':TASK}, {'1':said})
    assert matched['answer_quote'] == said and matched['status'] == 'correct'
    for altered in ('我的算式不是600除以5。','我的算式是600除以5？','我的算式是600除以5，我不确定。',
                    '妈妈教我600除以5。','我改成了600除以5。','我的算式是600除以50。'):
        assert parse_assessment(verdict, {'1':TASK}, {'1':altered})['status'] == 'uncertain'


@pytest.mark.parametrize('wrong', ['240÷3=81米每分钟。', '我写的是240除以3，等于81米每分钟。'])
def test_numeric_contradiction_overrides_cloud_correct(wrong):
    assert parse_assessment(result(answer='1'), {'1': TASK}, {'1': wrong})['reason_code'] == 'TUTOR_REPLY_NUMERIC_CONFLICT'


def test_assessment_sends_only_bound_task_and_current_text_with_two_authority_checks():
    received, saved, authorized = [], [], []
    async def complete(request):
        received.append(request)
        return ModelResult(content=result(), provider='deepseek', model='synthetic', latency_ms=4)
    r = asyncio.run(assess(gateway=SimpleNamespace(complete=complete), repository=SimpleNamespace(
        start_model_call=lambda *a, **k: 'synthetic-request', finish_model_call=lambda *a, **k: saved.append((a, k))),
        child_id='private-child-id', session_id='private-session-id', task=TASK, reply=ANSWER,
        provider='deepseek', model='synthetic', pre_dispatch=lambda: authorized.append('before'),
        post_result=lambda: authorized.append('after')))
    assert r['status'] == 'correct' and r['task_quote'] == TASK
    sent = json.loads(received[0].messages[1]['content'])
    assert sent['本次回答']['2'] == '因为把总路程平分给三分钟。'
    assert set(sent) == {'题目', '本次回答'} and 'private-child' not in str(sent)
    assert authorized == ['before', 'after'] and saved[-1][0][1] == 'completed'


@pytest.mark.parametrize('failure', ['network', 'revoked', 'interrupted'])
def test_failed_or_revoked_review_never_supplies_credit(failure):
    saved = []
    async def complete(request):
        if failure == 'network':
            raise ModelResponseError('MODEL_HTTP_503')
        if failure == 'interrupted':
            raise asyncio.CancelledError()
        return ModelResult(content=result(), provider='deepseek', model='synthetic', latency_ms=3)
    def after():
        raise TutorDispatchRevokedError()
    args = dict(gateway=SimpleNamespace(complete=complete), repository=SimpleNamespace(
        start_model_call=lambda *a: 'r', finish_model_call=lambda *a, **k: saved.append(a[1])),
        child_id='c', session_id='s', task=TASK, reply=ANSWER, provider='deepseek', model='synthetic',
        pre_dispatch=lambda: None, post_result=after)
    if failure == 'network':
        assert asyncio.run(assess(**args))['status'] == 'uncertain'
    else:
        with pytest.raises(asyncio.CancelledError if failure == 'interrupted' else TutorDispatchRevokedError):
            asyncio.run(assess(**args))
    assert saved == ['failed']


def test_unique_verbatim_sentence_carries_the_same_witness_as_its_id():
    text = {'1': '我看过一次。', '2': '我自己列600÷8。'}
    for witness in ('2', 2, text['2']):
        r = parse_assessment(result(task=TASK, answer=witness), {'1': TASK}, text)
        assert r['status'] == 'correct' and r['answer_quote'] == text['2']
    for witness in ('自己列600÷8', '我自己列600/8。', True):
        assert parse_assessment(result(answer=witness), {'1': TASK}, text)['status'] == 'uncertain'
    assert parse_assessment(result(answer=text['2']), {'1': TASK}, {'1': text['2'], '2': text['2']})['status'] == 'uncertain'


@pytest.mark.parametrize('qualifier', [
    '我是照妈妈写的抄的，不是自己想的。',
    '这次不是我独立列出来的。',
    '我妈妈给了我提示。',
    '上次我自己做，这次是爸爸帮我算的。',
    '老师告诉我该用哪个数去除。',
    '这题是妈妈教了以后我才写的。',
    '我是在提示下才写好这道题的。',
    '妈妈把算式写在纸上，我跟着填的。',
    '老师先把步骤列在黑板上，我照着写的。',
    '是妈妈教我的，如果再换一道我还不会。',
])
def test_correct_excerpt_cannot_discard_a_separate_disclosure_of_help(qualifier):
    reply = {'1': '我列的是600÷8。', '2': qualifier}
    assessed = parse_assessment(result(answer='1'), {'1': '独立列式。'}, reply)
    assert assessed['status'] == 'assisted' and assessed['answer_quote'] == qualifier
    assert not assessed['feedback'] and assessed['reason_code'] == 'TUTOR_REPLY_HELP_DISCLOSED'


@pytest.mark.parametrize('qualifier', [
    '我没有让妈妈帮我写。',
    '这次不是妈妈教的，是我自己想的。',
    '上次是妈妈帮我写的，这次自己写。',
    '上次卡住，是妈妈帮我写的；这次是我自己列的。',
    '同学以为我是照着抄的，但这一次是我自己写的。',
    '妈妈没有给我提示，只帮我拿了草稿纸。',
    '妈妈在旁边看我写作业。',
    '昨天老师把步骤列在黑板上，我照着写的。这次自己推出来了。',
    '妈妈把算式写在纸上和我对答案，我自己早就做好了。',
    '如果妈妈帮我算，就不是自己做的了。',  # speech about a hypothetical
])
def test_past_denied_or_incidental_help_does_not_cancel_current_independence(qualifier):
    reply = {'1': '我列的是600÷8。', '2': qualifier}
    assert parse_assessment(result(answer='1'), {'1': '独立列式。'}, reply)['status'] == 'correct'
