"""Rehearse the wrong turns that can make an unrelated lesson feel remembered."""
import json

import pytest

from home_study_agent import learner_teaching_policy as policy
from home_study_agent.learner_state import _tutor_task_identity
from home_study_agent.teaching_recall import rank


def step(topic, observed, unknown, probe):
    return dict(topic=topic, observed=observed, uncertainty=unknown, next_check=probe)


rate = step('单位量中的等分关系', '求速度，1000米要除什么？', '每分钟表示什么', '指出平均分的是哪个量')
curve = step('二次函数的系数和图像', '没自己画过图。', '会不会判断开口', '独立判断开口方向')
inverse = step('反比例函数的图像', '不知道系数的符号', '会判断象限吗', '从坐标判断正负')
circle = step('圆综合题的线段计算', '证明会了，第一行算式怎么写？', '能否用上刚证明的关系', '写求半径的第一行')


class Matcher:
    def __init__(self, *values, status='ready'):
        self.values, self.status = list(values), status

    def scores(self, query, docs):
        return {'status': self.status, 'scores': self.values}


def test_specific_current_request_beats_similarity_and_one_label_only_is_not_a_goal():
    assert rank([rate], '速度是每分钟200米，5分钟走多少米', '数学', Matcher(.99)) == []
    assert rank([rate], '每分钟有多少秒', '数学', Matcher(.99)) == []
    assert rank([rate], '每分钟卖多少本书', '数学', Matcher(.99)) == []
    assert rank([curve], '一次函数的系数和图像', '数学', Matcher(.99)) == []
    assert rank([curve, inverse], '函数的图像', '数学', Matcher(.77, .78)) == []
    assert rank([circle], '圆里证明好了下一步怎么算', '数学', Matcher(.72)) == [circle]
    assert rank([circle], '圆里证明好了下一步怎么算', '数学', Matcher(.72, status='unavailable')) == []
    assert rank([circle], '圆里证明好了下一步怎么算', '数学', Matcher(float('nan'))) == []
    assert rank([circle], '圆里证明好了下一步怎么算', '数学', None) == []


def test_reviewed_primary_binding_and_ambiguity():
    assert rank([curve], '请作图', '数学', None, (curve['topic'],)) == [curve]
    assert rank([curve], '请作图', '数学', None) == []
    assert rank([curve], '一次函数怎么画', '数学', None, (curve['topic'],)) == []
    other = step('速度含义', '用时5分钟，走了400米。', '每分钟是什么意思', '请解释')
    assert rank([rate, other], '每分钟走多少米', '数学', None) == []


@pytest.mark.parametrize('other', ['0.5米÷4分钟', '5米÷40分钟', '5米×4分钟', '5米÷4秒', '-5米÷4分钟'])
def test_typographic_repetition_is_not_a_new_retest(other):
    identity = _tutor_task_identity('请试试：5 米 ÷ 4 分钟。请列式。')
    assert identity == _tutor_task_identity('５米÷４分钟？')
    assert identity != _tutor_task_identity(other)


def test_change_teaching_method_without_turning_correlation_into_a_diagnosis():
    facts = dict(next_action='probe', state='needs_probe', prerequisite_probes=[],
                 method_observations=[{'method':'口头讲解', 'subsequent_result':'partial'}])
    assert policy._strategy(facts) == 'switch_representation'
    assert policy._strategy(dict(facts, state='mixed')) == 'contrast_steps'
    assert policy._strategy(dict(facts, prerequisite_probes=[{'status':'hypothesis_to_check'}])) == 'check_prerequisite'
    assert policy._strategy(dict(facts, next_action='vary')) is None


def test_do_not_deliver_double_prompt_as_one_guided_step():
    from home_study_agent.tutor_blackboard import scaffold_presentation
    def check(task):
        text = json.dumps({'guided_step': {'demonstration':'三格里的每一格都表示一分钟。', 'task':task}})
        return scaffold_presentation(text, '数学', 4)[-1]
    assert check('你会把它分成几份？')
    assert not check('除数是几？并说说它表示什么。')
    assert not check('请写出算式，然后解释每个数的意义。')


def test_demonstration_has_a_checked_visible_representation():
    from home_study_agent.tutor_blackboard import scaffold_presentation
    table = {'kind':'table', 'columns':['条件', '含义'], 'rows':[['200米', '总路程'], ['3分钟', '总时间']]}
    step = {'demonstration':'把整个路程看成同样长的三段。', 'task':'每一段表示什么？', 'representation':table}
    raw = json.dumps({'guided_step':step})
    spoken, board, independent, visible = scaffold_presentation(raw, '数学', 4)
    demonstration, question = board['segments'][0]['blocks']
    assert visible and not independent and demonstration['rows'] == table['rows']
    assert spoken.endswith(question['text']) and question['kind'] == 'question'
    table['rows'][0].pop()
    assert not scaffold_presentation(json.dumps({'guided_step':step}), '数学', 4)[-1]
