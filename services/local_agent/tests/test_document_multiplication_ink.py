import cv2
import numpy as np
import pytest

from home_study_agent.local_ocr.arithmetic_ink import (
    reread_division_ink, reread_operator_ink, valid_division_reading, valid_operator_reading,
)
from test_document_arithmetic_ink import arithmetic_photo


def photo(expression, dim=False):
    """Draw marks directly so no missing system font can turn × into □."""
    pen = (159, 58, 20)
    blank = ''.join('  ' if c in '×+○□⨂∙xX/' else c for c in expression)
    image, box = arithmetic_photo(blank, color=pen)
    cursor = 25
    for c in expression:
        if c not in '×+○□⨂∙xX/':
            cursor += 13 if c == '.' else 30
            continue
        x, y = cursor + 14, 51
        if c in '×⨂xX/':
            if c == 'x':
                y += 6
            d = 13 if c == 'X' else 8
            for sign in ([1] if c == '/' else [-1, 1]):
                cv2.line(image, (x - d, y + sign*d), (x + d, y - sign*d), pen, 2, cv2.LINE_AA)
        if c == '+':
            cv2.line(image, (x - 8, y), (x + 8, y), pen, 2)
            cv2.line(image, (x, y - 8), (x, y + 8), pen, 2)
        if c == '□':
            cv2.rectangle(image, (x - 9, y - 9), (x + 9, y + 9), pen, 2)
        if c in '○⨂':
            cv2.circle(image, (x, y), 10, pen, 2)
        if c == '∙':
            cv2.circle(image, (x, y), 2, pen, -1)
        cursor += 28
    if dim:
        image = np.uint8(image * .28)
    return image, box


@pytest.mark.parametrize('dim', [True, False])
@pytest.mark.parametrize('expression', [
    '150×6=900', '18×15=270', '1.18×15=270',
    '18×15=271',  # A wrong result must not change the visible operator or digits.
])
def test_cross_requires_visible_ink_and_never_changes_the_answer(expression, dim):
    image, box = photo(expression, dim)
    raw = expression.replace('×', '')
    line = dict(text=raw, box=box, confidence=.98)
    annotated, = reread_operator_ink(image, [line])
    assert 'ink_reading' not in line
    assert annotated == {**line, 'ink_reading': expression}
    assert valid_operator_reading(raw, expression)
    assert not valid_division_reading(raw, expression)
    assert reread_division_ink(image, [line]) == [line]


@pytest.mark.parametrize('expression', [
    '1506=900', '150+6=900', '150□6=900', '150∙6=900', '150○6=900', '150⨂6=900',
    '150x6=900', '150X6=900', '150/6=900', '15×0×6=900', '150×6=90', '1506=9×00',
])
def test_no_cross_inserted_from_a_plausible_product_alone(expression):
    image, box = photo(expression)
    line = dict(text='1506=900', box=box)
    assert reread_operator_ink(image, [line]) == [line]


def test_only_one_new_symbol_may_be_inserted_between_the_left_hand_digits():
    assert valid_operator_reading('１８１５＝２７０', '１８×１５＝２７０')
    assert valid_operator_reading('1815=270', '18÷15=270')
    for invalid in ('18x15=270', '1815=27×0', '18×15=271', '×1815=270', '18××15=270'):
        assert not valid_operator_reading('1815=270', invalid)
    assert not valid_operator_reading('18+15=270', '18×15=270')
