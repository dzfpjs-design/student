import pytest

from home_study_agent import tutor_grade_scope


@pytest.mark.parametrize('grade,subject,phrase', [
    ('初三', '化学', 'n = 2 mmol'),
    ('九年级', '化学', '除以摩尔质量'),
    ('初中3年级', '化学', '阿伏加德罗常数'),
    ('四年级', '数学', '求一元二次方程的根'),
    ('4年级', '数学', '取对数'),
    ('小学四年级', '物理', '使用动量守恒'),
])
def test_later_stage_method_requires_an_original_source(grade, subject, phrase):
    assert tutor_grade_scope.outside(grade, subject, phrase, set())
    allowed = tutor_grade_scope.requested(grade, subject, [f'我想试试{phrase}。'])
    assert allowed and not tutor_grade_scope.outside(grade, subject, phrase, allowed)


def test_applicable_grade_and_child_scoped_opt_out():
    assert not tutor_grade_scope.outside('初三', '化学', '相对原子质量与元素质量比', set())
    assert not tutor_grade_scope.outside('高一', '化学', '摩尔质量', set())
    assert not tutor_grade_scope.outside('初三', '化学', 'molecule', set())
    allowed = tutor_grade_scope.requested('初三', '化学', ['用摩尔质量试一题', '这次不用摩尔质量'])
    assert not allowed
