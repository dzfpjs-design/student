"""Native OCR under weak light, including a desk lamp illuminating only one column."""
import re

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from home_study_agent.document_lighting import estimate_page_lighting
from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine, _line_bbox


PROBLEMS = ('1. 284 + 136 =', '2. 673 + 212 =', '3. 385 + 427 =',
            '4. 536 + 145 =', '5. 427 + 561 =', '6. 235 + 358 =')


@pytest.mark.parametrize('lit_side', [13, 49], ids=['uniform-darkness', 'dim-lamp-side-shadow'])
def test_underexposed_rows_survive_without_clearing_the_original_light_warning(tmp_path, lit_side):
    width, height = 1080, 720
    strokes = Image.new('L', (width, height))
    draw = ImageDraw.Draw(strokes)
    font = ImageFont.load_default(size=34)
    for i, prompt in enumerate(PROBLEMS):
        draw.text((45 + i // 3 * 520, 100 + i % 3 * 150), prompt, font=font, fill=255)
    reflectance = 1 - .93 * np.asarray(strokes, dtype=np.float32) / 255
    illumination = 13 + (lit_side - 13) * np.clip((np.arange(width) - 475) / 65, 0, 1)
    page = np.uint8(np.rint(reflectance * illumination))
    lighting = estimate_page_lighting(page)
    assert lighting is not None and lighting.gain_floor < 48

    raw = cv2.imencode('.png', page)[1].tobytes()
    result = LocalOcrService(tmp_path / 'ocr.db', [RapidOcrEngine()])._process(raw, 'cpu')
    rows = {re.sub(r'\s', '', item['text']): item for item in result['lines']}
    for i, prompt in enumerate(PROBLEMS):
        rect = _line_bbox(rows[re.sub(r'\s', '', prompt)])
        assert rect and abs(rect[0] - (45 + i // 3 * 520)) < 20
        assert abs(rect[1] - (100 + i % 3 * 150)) < 20
    assert 'too_dark' in result['quality']['issues']
    assert not result['quality']['passed'] and result['manual_review']['required']


def test_underexposed_blank_and_sensor_noise_do_not_trigger_deep_gain():
    rng = np.random.default_rng(724)
    for noise in (0, 1, 3):
        gray = np.uint8(np.clip(12 + rng.normal(0, noise, size=(440, 680)), 0, 255))
        cv2.circle(gray, (80, 180), 3, 1, -1)
        lighting = estimate_page_lighting(gray)
        assert lighting is None or lighting.gain_floor == 48
