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
