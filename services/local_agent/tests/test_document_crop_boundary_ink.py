"""A bright paper-like rectangle must not erase isolated arithmetic marks."""
import cv2
import numpy as np
import pytest

from home_study_agent.local_media_ai import LocalMediaAI
from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine, _line_bbox, _prepare_page


def worksheet(level=24):
    # A half-dark frame whose global luma is near 95. A brighter rectangle
    # alone cannot tell desk from an extension of the paper in shadow.
    image = np.full((620, 800, 3), level, np.uint8)
    image[102:518, 100:701] = 168
    for row in range(4):
        cv2.putText(image, f'{row + 1}. Divide 238 by 7', (142, 204 + 65 * row),
                    cv2.FONT_HERSHEY_SIMPLEX, .8, (86,) * 3, 2, cv2.LINE_AA)
    return image


@pytest.mark.parametrize('mark', ('-', '1', '7', '26'))
@pytest.mark.parametrize('level', (24, 44, 65))
def test_isolated_arithmetic_in_shade_survives_crop_and_gains_contrast(mark, level):
    image = worksheet(level)
    cv2.putText(image, mark, (23, 300), cv2.FONT_HERSHEY_SIMPLEX, .8, (3,) * 3, 2)
    normalized, quality, raw = _prepare_page(image)
    assert not quality['passed'] and 'page_boundary_uncertain' in quality['issues']
    assert quality['transforms']['crop_skipped_shadow_ink']
    assert not quality['transforms']['perspective_correction']
    np.testing.assert_array_equal(raw, image)
    np.testing.assert_array_equal(quality['transforms']['frame_to_prepared'], np.eye(3))
    assert quality['transforms']['illumination_compensated']
    assert np.ptp(normalized[270:310, 10:78, 0]) >= 75
    if level < 50:
        assert 'heavy_shadow' in quality['issues']


def test_inset_bright_sheet_and_touching_frame_offer_different_guidance():
    image = worksheet()
    _, original, _ = _prepare_page(image)
    assert original['passed'] and original['metrics']['dark_surround_proven']
    assert original['transforms']['perspective_correction']
    image = np.roll(image, 99, axis=1)
    for frame in (image, cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)):
        capture = LocalMediaAI._image_quality(frame)
        assert 'heavy_shadow' in capture['issues']
        assert capture['metrics']['page_candidate_at_edge']
        assert any('四边' in message for message in capture['messages'])


def test_skewed_crop_preserves_mark_in_full_sensor_coordinates():
    image = worksheet()
    image = cv2.warpPerspective(image, cv2.getPerspectiveTransform(
        np.float32([[100, 102], [700, 102], [700, 517], [100, 517]]),
        np.float32([[111, 85], [712, 114], [697, 520], [88, 500]])),
        (800, 620), borderValue=(24,) * 3)
    assert _prepare_page(image)[1]['transforms']['perspective_correction']
    cv2.putText(image, '5', (738, 380), cv2.FONT_HERSHEY_SIMPLEX, .8, (3,) * 3, 2)
    image = cv2.resize(image, (4160, 3120), interpolation=cv2.INTER_CUBIC)
    _, quality, raw = _prepare_page(image)
    assert raw.shape == image.shape
    assert 'page_boundary_uncertain' in quality['issues']
    assert quality['transforms']['crop_skipped_shadow_ink']


@pytest.mark.parametrize('mark', ['-', '1', '26'])
@pytest.mark.parametrize('level', [24, 65])
def test_pen_strokes_thinner_than_a_sampling_cell_block_native_crop(mark, level):
    # Draw after resizing. Enlarging a low-resolution pen line with the
    # background masks precisely the sampling error this test guards against.
    image = cv2.resize(worksheet(level), (4160, 3120))
    cv2.putText(image, mark, (115, 1561), cv2.FONT_HERSHEY_SIMPLEX, 1.5,
                (4,) * 3, 1, cv2.LINE_AA)
    _, quality, raw = _prepare_page(image)
    assert raw.shape == image.shape
    assert quality['transforms']['crop_skipped_shadow_ink']
    assert 'page_boundary_uncertain' in quality['issues']
    assert len(quality['metrics']['boundary_ink_points']) >= 1


def test_native_thin_stroke_check_does_not_treat_isolated_noise_as_writing():
    from home_study_agent.document_lighting import exterior_ink_lighting
    gray = cv2.resize(worksheet(65)[:, :, 0], (4160, 3120))
    corners = np.array([[520, 514], [3640, 514], [3640, 2602], [520, 2602]])
    gray[1100, 115] = 4
    assert exterior_ink_lighting(gray, corners) is None
    noise = np.random.default_rng(113).normal(0, 3, gray.shape).astype(np.int16)
    assert exterior_ink_lighting(np.clip(gray + noise, 0, 255).astype(np.uint8), corners) is None


@pytest.mark.parametrize('mark', ('26', '1', '-'))
def test_real_rapidocr_keeps_digits_and_flags_unread_boundary_strokes(tmp_path, mark):
    image = worksheet()
    cv2.putText(image, mark, (23, 300), cv2.FONT_HERSHEY_SIMPLEX, .8, (3,) * 3, 2)
    raw = cv2.imencode('.png', image)[1].tobytes()
    service = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)
    result = service._process(raw, 'cpu')
    assert 'page_boundary_uncertain' in result['quality']['issues']
    assert sum('238' in line['text'] for line in result['lines']) == 4
    dark_side = [line for line in result['lines'] if _line_bbox(line)[0] < 100]
    merged = LocalMediaAI._merge_ocr_quality(LocalMediaAI._image_quality(image), result['quality'])
    if mark == '-':
        assert not dark_side
        assert result['quality']['metrics']['unread_boundary_ink']
        assert any('未识别' in message and '符号' in message for message in merged['messages'])
        return
    assert not result['quality']['metrics']['unread_boundary_ink']
    assert len(dark_side) == 1
    assert dark_side[0]['text'].strip() == mark
    x, y, width, height = _line_bbox(dark_side[0])
    assert 0 <= x < x + width < 100 and 250 < y < y + height < 330


def test_local_gain_does_not_amplify_unrelated_black_desk():
    image = worksheet()
    cv2.putText(image, '1', (23, 300), cv2.FONT_HERSHEY_SIMPLEX, .8, (3,) * 3, 2)
    normalized, _, _ = _prepare_page(image)
    assert np.ptp(normalized[270:310, 10:78, 0]) >= 140
    assert normalized[300, 765, 0] < 125
