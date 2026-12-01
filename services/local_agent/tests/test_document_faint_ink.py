from hashlib import sha256
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import pytest

from home_study_agent.local_ocr.faint_ink import complementary_lines, faint_ink_centers
from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine, _line_bbox, _prepare_page


QUESTIONS = ('1. 128 + 376 =', '2. 196 + 248 =', '3. 731 + 125 =',
             '4. 846 + 247 =', '5. 915 + 382 =', '6. 467 + 348 =')


def faint_sheet(minimum_light):
    height, width = 720, 1080
    field = minimum_light + 67 * np.clip((np.linspace(0, 1, width) - .2) * 2, 0, 1)
    marks = Image.new('L', (width, height), 0)
    draw = ImageDraw.Draw(marks)
    for i, question in enumerate(QUESTIONS):
        draw.text((55 if i < 3 else 560, 105 + (i % 3) * 142), question,
                  font=ImageFont.load_default(size=32), fill=255)
    ink = np.asarray(marks) / 255.
    gray = np.uint8(np.rint(field - ink * np.where(np.arange(width) < 500, 4, 40)))
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


@pytest.mark.parametrize('minimum_light', [48, 158], ids=['dim-desk-side-shadow', 'faint-pencil-under-shadow'])
def test_real_rapidocr_keeps_both_columns_and_native_source_coordinates(tmp_path, minimum_light):
    sheet = faint_sheet(minimum_light)
    raw = cv2.imencode('.png', sheet)[1].tobytes()
    service = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)
    result = service._process(raw, 'cpu')
    quality = result['quality']
    assert quality['transforms']['crop_skipped_shadow_ink'] and not quality['transforms']['perspective_correction']
    assert quality['transforms']['frame_to_prepared'] == np.eye(3).tolist()
    rows = {re.sub(r'\s+', '', line['text']): line for line in result['lines']}
    assert {re.sub(r'\s+', '', question) for question in QUESTIONS}.issubset(rows)
    for i, question in enumerate(QUESTIONS):
        x, y, w, h = _line_bbox(rows[re.sub(r'\s+', '', question)])
        assert (x < 500) == (i < 3) and abs(y - (105 + i % 3*142)) < 24
    assert result['text_geometry']['frame_sha256'] == sha256(raw).hexdigest()
    if minimum_light == 158:
        assert quality['faint_ink_recovery'] == {'attempted': True, 'added_lines': 3}


def test_flat_light_sensor_noise_and_isolated_specks_never_supply_new_text_regions():
    rng = np.random.default_rng(22)
    for sigma in (0, 1.4, 2.5, 4, 9):
        gray = np.uint8(np.clip(80 + rng.normal(0, sigma, size=(720, 1080)), 0, 255))
        assert len(faint_ink_centers(gray)) == 0
    gray = np.full((600, 600), 100, np.uint8)
    for x, y in ((40, 50), (120, 200), (530, 450)):
        cv2.circle(gray, (x, y), 3, 94, -1)
    assert len(faint_ink_centers(gray)) == 0


@pytest.mark.parametrize('shadow_floor', [14, 24])
def test_deep_shadow_at_midpage_keeps_both_columns_and_their_original_positions(tmp_path, shadow_floor):
    height, width = 720, 1080
    ink = Image.new('L', (width, height))
    draw = ImageDraw.Draw(ink)
    for index, question in enumerate(QUESTIONS):
        draw.text((58 + (index // 3) * 502, 103 + (index % 3) * 140), question,
                  font=ImageFont.load_default(size=33), fill=230)
    reflectance = cv2.GaussianBlur(1 - np.asarray(ink) / 255., (0, 0), .7)
    exposure = shadow_floor + (205 - shadow_floor) * np.clip((np.arange(width) - 480) / 80, 0, 1)
    grain = np.random.default_rng(53).normal(0, .7, (height, width))
    page = np.uint8(np.clip(np.rint(reflectance * exposure + grain), 0, 255))
    raw = cv2.imencode('.png', page)[1].tobytes()
    service = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()])
    result = service._process(raw, 'cpu')
    assert result['quality']['transforms']['crop_skipped_shadow_ink']
    assert result['text_geometry']['frame_sha256'] == sha256(raw).hexdigest()
    normalized = lambda text: re.sub(r'\s+', '', text)
    positions = {normalized(result['lines'][line['line_index']]['text']): np.mean(line['frame_polygon'], axis=0)
                 for line in result['text_geometry']['lines']}
    for index, question in enumerate(QUESTIONS):
        cx, cy = positions[normalized(question)]
        assert (cx < 480) == (index < 3)
        assert abs(cy - (120 + (index % 3) * 140)) < 20


def test_deep_shadow_does_not_amplify_flat_clipped_background_or_sensor_grain():
    from home_study_agent.document_lighting import _deep_shadow_rows

    rng = np.random.default_rng(88)
    for level, noise in [(0, 0), (18, 0), (18, 1.6), (21, 5)]:
        image = np.full((480, 720), 205, np.uint8)
        image[:, :350] = np.uint8(np.clip(level + rng.normal(0, noise, (480, 350)), 0, 255))
        cv2.circle(image, (85, 230), 2, 0, -1)
        field = cv2.morphologyEx(image, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
        assert not len(_deep_shadow_rows(image, field))


def test_alternative_cannot_replace_changed_digit_or_add_text_over_a_blank_region():
    def row(text, x):
        return {'text': text, 'confidence': .98, 'box': [[x, 30], [x+100, 30], [x+100, 55], [x, 55]]}
    centers = np.array([[x, 45] for x in (12, 19, 28, 34, 143, 150, 158, 166)])
    baseline = [row('23 + 16', 10)]
    conflict, new, invented = row('28 + 16', 10), row('3. 720 + 58', 140), row('4. 315 + 24', 260)
    assert complementary_lines(baseline, [conflict, new, invented], centers, _line_bbox) == [new]
    assert not complementary_lines(baseline, [new, row('3. 729 + 58', 140)], centers, _line_bbox)


def test_optional_contrast_failure_keeps_the_original_recognized_page(tmp_path, monkeypatch):
    from home_study_agent.local_ocr import service as pipeline
    sheet = faint_sheet(158)
    raw = cv2.imencode('.png', sheet)[1].tobytes()
    service = LocalOcrService(tmp_path / 'ocr.sqlite', [RapidOcrEngine()], timeout_seconds=30)

    def unavailable(_gray):
        raise TimeoutError('synthetic optional contrast pass unavailable')
    monkeypatch.setattr(pipeline, 'contrast_view', unavailable)
    result = service._process(raw, 'cpu')
    assert result['quality']['faint_ink_recovery'] == {'attempted': True, 'added_lines': 0, 'unavailable': True}
    assert any('846' in line['text'] for line in result['lines'])
    assert result['text_geometry']['frame_sha256'] == sha256(raw).hexdigest()


@pytest.mark.parametrize('dark', [True, False])
def test_preview_preserves_clear_single_digits_and_quarantines_only_unreadable_frames(tmp_path, dark):
    from test_local_ocr_pipeline import FakeEngine
    from home_study_agent.document_preview_accumulator import verified_frame

    class OneDigit(FakeEngine):
        name = RapidOcrEngine.name

        def recognize(self, image, route):
            return [{'text': '7', 'confidence': .73, 'box': [[60, 60], [85, 60], [85, 87], [60, 87]]}]

    image = np.full((200, 200), 20 if dark else 230, np.uint8)
    if not dark:
        cv2.putText(image, '7', (60, 87), cv2.FONT_HERSHEY_SIMPLEX, 1, 25, 2)
    raw = cv2.imencode('.png', image)[1].tobytes()
    result = LocalOcrService(tmp_path / 'ocr.sqlite', [OneDigit()])._process(raw, 'cpu')
    digest = sha256(raw).hexdigest()
    if dark:
        assert result['lines'] == result['question_blocks'] == result['written_response_candidates'] == []
        assert verified_frame(result, digest) is None
        assert result['manual_review']['required']
        assert 'unreadable_low_light_fragment' in result['manual_review']['reasons']
        candidate = result['manual_review']['low_light_fragment']
        assert (candidate['text'], candidate['confidence'], candidate['frame_sha256']) == ('7', .73, digest)
        assert len(candidate['frame_polygon']) == 4
    else:
        assert [row['text'] for row in result['lines']] == ['7']
        assert verified_frame(result, digest)
        assert 'low_light_fragment' not in result['manual_review']
