"""Synthetic equations crossing a strong illumination transition."""
import cv2
import numpy as np
import pytest

from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine, _prepare_page
from home_study_agent.local_ocr.workflow import LocalOcrWorkflow
from test_document_crop_boundary_ink import worksheet


def crossing_expression(level, *, scale=1, sign=True, second_number=False, result=48):
    # Render a fine pen stroke *after* scaling. The darker 38 and the sign are
    # different strokes on separate lines. Neither should mask the other.
    image = cv2.resize(worksheet(level), None, fx=scale, fy=scale)
    cv2.putText(image, f'26 + 74 =  {result}', (103 * scale, 306 * scale),
                cv2.FONT_HERSHEY_SIMPLEX, .9 * scale, (42,) * 3, max(2, scale), cv2.LINE_AA)
    if sign:
        x = 100 * scale - 2
        cv2.line(image, (x - 15 * scale, 297 * scale), (x, 297 * scale),
                 (3,) * 3, 1, cv2.LINE_AA)
    if second_number:
        cv2.putText(image, '38', (12 * scale, 405 * scale), cv2.FONT_HERSHEY_SIMPLEX,
                    .8 * scale, (3,) * 3, 2 * scale, cv2.LINE_AA)
    return image


@pytest.mark.parametrize('scale', [1, 2, 5])
@pytest.mark.parametrize('second_number', [False, True])
def test_fine_stroke_and_other_digit_are_independently_retained(scale, second_number):
    image = crossing_expression(24, scale=scale, second_number=second_number)
    original = image.copy()
    normalized, quality, raw = _prepare_page(image)
    np.testing.assert_array_equal(raw, original)
    assert 'page_boundary_uncertain' in quality['issues']
    assert not quality['passed']
    assert not quality['transforms']['perspective_correction']
    points = np.array(quality['metrics']['boundary_ink_points']) / scale
    assert any(74 < x < 100 and abs(y - 297) < 2 for x, y in points)
    if second_number:
        assert any(x < 55 and 383 < y < 410 for x, y in points)
    # Bright and dim paper should be close in level near the pen mark.
    row = normalized[294 * scale, :, 0].astype(int)
    assert abs(row[95 * scale] - row[102 * scale]) < 35
    assert row[95 * scale] - int(normalized[297 * scale, 95 * scale, 0]) > 130
    assert normalized[300 * scale, 765 * scale, 0] < 125


@pytest.mark.parametrize('level,scale,second_number,sign,result', [
    (24, 1, False, True, 48),
    (24, 2, True, True, 48),
    (65, 2, True, True, 48),
    # A child's arithmetic can be wrong. Do not infer an absent sign or
    # erase an observed one just because the written result would disagree.
    (24, 1, True, False, 48),
    (65, 2, True, True, 50),
])
def test_full_page_rapidocr_keeps_sign_only_when_written(tmp_path, level, scale, second_number, sign, result):
    image = crossing_expression(level, scale=scale, sign=sign, second_number=second_number, result=result)
    service = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)
    response = service._process(cv2.imencode('.png', image)[1].tobytes(), 'cpu')
    lines = [line['text'].replace(' ', '') for line in response['lines']]
    assert ('-' if sign else '') + f'26+74={result}' in lines
    assert sum('Divide' in t for t in lines) >= 3
    if second_number:
        assert '38' in lines
    assert 'page_boundary_uncertain' in response['quality']['issues']


@pytest.mark.parametrize('level,quality,sign', [(24, 93, True), (65, 74, True), (65, 74, False),
                                              (24, 73, False), (24, 98, False)])
def test_large_jpeg_transition_does_not_change_written_sign(tmp_path, level, quality, sign):
    image = crossing_expression(level, scale=5, sign=sign, second_number=True)
    raw = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()
    engine = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)
    result = engine._process(raw, 'cpu')
    lines = [line['text'].replace(' ', '') for line in result['lines']]
    assert ('-' if sign else '') + '26+74=48' in lines
    assert not result.get('boundary_sign_review')
    assert '38' in lines and sum('Divide' in text for text in lines) == 4
    assert 'page_boundary_uncertain' in result['quality']['issues']


@pytest.mark.parametrize('jpeg_quality,written', [(73, 48), (98, 48), (98, 96)])
def test_missed_boundary_sign_cannot_hide_behind_a_second_readable_number(tmp_path, jpeg_quality, written):
    image = crossing_expression(24, scale=5, second_number=True, result=written)
    raw = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, jpeg_quality])[1].tobytes()
    engine = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)
    result = engine._process(raw, 'cpu')
    lines = [line['text'].replace(' ', '') for line in result['lines']]
    assert '38' in lines
    assert 'page_boundary_uncertain' in result['quality']['issues']
    if f'-26+74={written}' not in lines:
        assert result['quality']['metrics']['unread_boundary_ink']
        details = LocalOcrWorkflow._pipeline_details(
            {'result': result, 'image_hash': 'synthetic'}, {'task': {'task_id': 'test'}, 'behavior_fps_cap': 0})
        assert details['boundary_sign_review'] == [{'whole': f'26+74={written}', 'crop': f'-26+74={written}'}]
        assert any(row.get('local_reread_conflict') for row in result['lines'])
        assert result['manual_review']['required']
