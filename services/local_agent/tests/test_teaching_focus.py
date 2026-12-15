import json

import pytest

from home_study_agent import teaching_focus as focus, teaching_notes as notes
from home_study_agent.mistake_learning import _source_only_coaching_note
from home_study_agent.tutor_blackboard import teaching_note_from_presentation


@pytest.mark.parametrize('words, expected', [
    ('我会证明。计算时不知道第一行怎么算。', '计算时不知道第一行怎么算。'),
    ('我知道要用质量守恒。还不会配平这个方程式。', '还不会配平这个方程式。'),
    ('二次函数图像已经听过了。不会自己判断开口方向。', '不会自己判断开口方向。'),
    ('全程走了一千米。我知道用除法，但不知道1000米除什么。妈妈教我才列出来。', '妈妈教我才列出来。'),
])
def test_notebook_and_tutor_keep_the_same_difficulty_and_qualifiers(words, expected):
    quotes = notes.observation_quotes(words)
    note = dict(topic='例题第一步', observed='@1', uncertainty='哪一步需要帮助', move='请孩子写出第一步',
                next_check='让孩子独立列出第一行')
    payload = dict(teaching_note=note)
    recalled = teaching_note_from_presentation(json.dumps(payload), words, [], quotes)
    notebook = _source_only_coaching_note(payload, {}, words, graph_material=False, observation_quotes=quotes)
    assert notebook == recalled and expected in recalled['observed']
    assert notes.is_observed_clause(notebook['observed'], words)
    if '妈妈' in words:
        assert '1000米除什么' in recalled['observed']
        assert '除号后面' in notes.check_goal(recalled)
        assert '妈妈' not in notes.check_goal(recalled)


def test_no_focus_for_retracted_hypothetical_or_private_statement():
    for question in ('1000米到底除以什么？', '我不知道1000米该除以什么？'):
        assert notes.observation_quotes(question) == {}
        assert focus.live_focus({}, question=question) == 'divisor'
    assert not focus.live_focus(notes.observation_quotes('妈妈不会选除数。'))
    assert focus.conflicts('divisor', {}, '你说被除数应该是几，为什么？')
    revised = notes.observation_quotes('我现在知道除数了，但我不知道被除数怎么选。')
    assert focus.live_focus(revised, {'observed':'我不知道除数怎么选。'}) != 'divisor'
    for words in ('我不是不会证明。', '我之前不知道除什么，现在会了。', '如果不知道除什么该怎么办？',
                  '我不会。现在明白了。', '我不知道哪个量，邮箱是test@example.com。'):
        assert not focus.live_focus(notes.observation_quotes(words))


@pytest.mark.parametrize('words,wrong,right', [
    ('知道要用除法，但不知道1000米除什么。', '谁是被除数？', '应该除以什么？'),
    ('不知道哪个数作被除数。', '除数选几？', '你选哪个数作被除数？'),
])
def test_opposite_quantity_is_rejected_before_delivery(words, wrong, right):
    kind = focus.live_focus(notes.observation_quotes(words))
    assert kind == focus.live_focus({}, previous={'observed': words})
    assert focus.conflicts(kind, {}, '先看已知量。' + wrong)
    assert focus.conflicts(kind, {'segments':[{'blocks':[{'kind':'question','text':wrong}]}]}, '你试试。')
    assert not focus.conflicts(kind, {}, right)
    assert not focus.conflicts(kind, {}, '请列式求每分钟走多少米。')
    assert not focus.conflicts('', {}, wrong)
