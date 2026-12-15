import json

import pytest

from home_study_agent.tutor_blackboard import (
    build_degraded_presentation,
    parse_tutor_blackboard_response,
    presentation_visible_text,
    interactive_presentation,
    scaffold_presentation,
)


@pytest.mark.parametrize(('task', 'valid'), [
    ('请你写这一步：1000÷5，然后跟我说说，这里的5表示什么？', False),
    ('请说说哪个是除数，再帮我写出算式。', False),
    ('先画出五格，接着请你用一句话解释每格表示什么。', False),
    ('请列出算式， 再 给 我 讲 一讲为什么。', False),
    ('请把已知条件写下来，请你解释其中一个数。', False),
    ('哪个是被除数？再说出除数。', False),
    ('Write the expression and explain your answer.', False),
    ('请用一个算式表示每分钟走多少米，不用再算结果。', True),
    ('请再写出这一步。', True),
    ('先走了五分钟，再走了两分钟，一共走了多久？', True),
    ('请你跟我说说，这里的 5 表示什么？', True),
    ('看着这个算式，跟我说说 5 表示什么。', True),
    ('把这个式子化简，接着帮我写出最后的答案。', False),
    ('把两段路合在一起，写出表示总路程的算式。', True),
])
def test_guided_and_independent_turns_leave_only_one_task(task, valid):
    guided = json.dumps({'guided_step': {'demonstration': '把一段路平均分成五份。', 'task': task}})
    practice = json.dumps({'teaching_move': 'independent_attempt',
                           'independent_check': {'given': '走一千米用了五分钟。', 'task': task}})
    for result in (scaffold_presentation(guided, '数学', 4), interactive_presentation(practice, '数学', 4)):
        spoken, board, _, ready = result
        assert ready is valid
        if not valid:
            assert task not in spoken and task not in presentation_visible_text(board)


def test_independent_expression_must_not_supply_the_operation_in_words():
    for task, valid in [('写出表示被平均分的总量除以份数的式子',False),
                        ('请列出路程 ÷ 时间的算式。',False),
                        ('写出求平均每分钟走多少米的算式。',True),
                        ('在720除以6中，这个6是什么量？',True)]:
        raw = json.dumps({'teaching_move':'independent_attempt',
                          'independent_check': {'given':'小华骑车6分钟走了720米。','task': task}})
        assert interactive_presentation(raw,'数学',4)[-1] is valid
    for given, valid in [('书架上原有五本书，又加上三本书。',True),
                         ('求速度应该用路程除以时间。',False)]:
        raw = json.dumps({'teaching_move':'independent_attempt',
                          'independent_check': {'given':given, 'task':'请列式。'}})
        assert interactive_presentation(raw,'数学',4)[-1] is valid


def test_internal_observation_label_is_never_read_as_a_book_title():
    raw = json.dumps({'blackboard': {'title':'看这一步', 'segments':[{
        'narration':'《ob》里你说不知道该除以什么。','blocks':[{'kind':'text','text':'《小王子》里你说过的话'}]}]}})
    spoken, board = parse_tutor_blackboard_response(raw, '数学', 4)
    assert spoken == '你说不知道该除以什么。'
    assert '《小王子》' in presentation_visible_text(board)


def test_parses_structured_multimodal_tutor_presentation() -> None:
    answer, board = parse_tutor_blackboard_response(
        '''{
          "blackboard": {
            "title": "判别式与根的数量",
            "segments": [
              {
                "narration": "先看判别式这个量。",
                "blocks": [
                  {"kind": "heading", "text": "判别式", "tone": "cyan"},
                  {"kind": "formula", "latex": "\\\\Delta=b^2-4ac", "text": "先算它的符号"}
                ]
              },
              {
                "narration": "当它等于零时，两个根会重合。你能说出有几个不同的实数根吗？",
                "blocks": [
                  {"kind": "relation", "nodes": ["判别式等于0", "两个根重合", "1个不同实数根"]},
                  {"kind": "question", "text": "有几个不同的实数根？", "tone": "yellow"}
                ]
              }
            ]
          }
        }''',
        "数学",
        3,
    )

    assert answer.startswith("先看判别式")
    assert board["source"] == "model_structured"
    assert len(board["segments"]) == 2
    assert board["segments"][0]["blocks"][1]["kind"] == "formula"
    assert "两个根重合" in presentation_visible_text(board)


def test_invalid_model_shape_degrades_to_bounded_local_timeline() -> None:
    answer, board = parse_tutor_blackboard_response(
        "先圈出已知条件。然后找出题目要求什么？",
        "数学",
        1,
    )

    assert answer == "先圈出已知条件。然后找出题目要求什么？"
    assert board["source"] == "local_degraded"
    assert board["degraded_reason"] == "invalid_json"
    assert len(board["segments"]) == 2
    assert board["segments"][1]["blocks"][0]["kind"] == "question"


def test_degraded_board_never_accepts_empty_content() -> None:
    board = build_degraded_presentation("", "语文", 2)
    assert board["segments"][0]["narration"]
    assert board["segments"][0]["blocks"][0]["text"]


def test_repairs_common_model_schema_drift_without_losing_the_spoken_timeline() -> None:
    answer, board = parse_tutor_blackboard_response(
        '''这是板书：
        {"blackboard":{"segments":[
          {"speech":"先看判别式的符号。","blocks":[
            {"kind":"equation","formula":"\\\\Delta=b^2-4ac","label":"判别式"},
            {"kind":"bullet","items":["大于零","有两个不等实根"]}
          ]},
          {"narration":"你能说说为什么吗？","blocks":[{"kind":"question","text":"为什么？"}]}
        ]}}
        ```''',
        "数学",
        6,
    )

    assert answer == "先看判别式的符号。你能说说为什么吗？"
    assert board["source"] == "model_structured_repaired"
    assert board["title"] == "第6级讲解"
    assert board["segments"][0]["blocks"][0]["kind"] == "formula"
    assert "json_wrapper_removed" in board["repair_warnings"]
    assert "block_normalized" in board["repair_warnings"]
