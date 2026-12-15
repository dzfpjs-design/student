"""Native OCR under weak light, including a desk lamp illuminating only one column."""
import base64
import re
from uuid import uuid4

import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from home_study_agent.document_lighting import estimate_page_lighting
from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine, _line_bbox
from home_study_agent.local_ocr.faint_ink import faint_ink_centers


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
        assert not len(faint_ink_centers(gray, underexposed=True))


def shaded_worksheet(top, bottom, blur, opacity, noise, portrait):
    examples = ('1. 125 + 347 =', '2. 850 - 224 =', '3. 567 + 103 =', '4. 210 + 677 =', '5. 820 - 148 =')
    marks = np.zeros((720, 1280), np.uint8)
    for i, text in enumerate(examples):
        cv2.putText(marks, text, (145, 105 + i * 121), cv2.FONT_HERSHEY_SIMPLEX, 1.35, 255, 3, cv2.LINE_AA)
    field = np.linspace(top, bottom, marks.shape[0])[:, None]
    image = (1 - opacity * marks.astype(float) / 255) * field
    image += np.random.default_rng(2).normal(0, noise, size=image.shape)
    image = np.clip(image, 0, 255).astype(np.uint8)
    if blur:
        image = cv2.GaussianBlur(image, (0, 0), blur)
    if portrait:
        image = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    raw = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 82])[1].tobytes()
    return examples, raw


@pytest.mark.parametrize('top,bottom,blur,opacity,noise,portrait', [
    (230, 230, 0, .82, 0, False),  # normal lighting does not use the recovery path
    (12, 32, 1, .82, 0, False), (19, 37, 1.4, .55, 0, False),
    (10, 55, 1.7, .75, .45, False), (9, 54, 1.45, .53, .65, False),
    (19, 37, 1.4, .55, 0, True),
])
def test_gradual_shadow_is_not_cropped_as_a_page_edge(tmp_path, top, bottom, blur, opacity, noise, portrait):
    examples, raw = shaded_worksheet(top, bottom, blur, opacity, noise, portrait)
    result = LocalOcrService.default(tmp_path / 'ocr.db')._process(raw, 'cpu')
    assert [''.join(line['text'].split()) for line in result['lines']] == [''.join(text.split()) for text in examples]
    assert sum(block['block_kind'] == 'question' for block in result['question_blocks']) == len(examples)
    assert not result['proven_wrong_questions']
    transforms = result['quality']['transforms']
    if top == bottom:
        assert not transforms['underexposed_rows']
    else:
        assert transforms['underexposed_rows'] and transforms['crop_skipped_shadow_ink']
        assert not transforms['perspective_correction']
        assert 'too_dark' in result['quality']['issues']
        assert result['manual_review']['required']
        assert np.allclose(transforms['frame_to_prepared'], np.eye(3))
        assert all(line['frame_polygon'] for line in result['text_geometry']['lines'])


def test_black_frame_is_not_enhanced_or_published_as_writing(tmp_path):
    raw = cv2.imencode('.png', np.zeros((480, 640), np.uint8))[1].tobytes()
    result = LocalOcrService.default(tmp_path / 'ocr.db')._process(raw, 'cpu')
    assert not result['quality']['transforms']['underexposed_rows']
    assert not result['lines'] and not result['question_blocks'] and not result['written_response_candidates']
    assert result['manual_review']['required']


def test_actual_dim_page_preview_survives_api_restart_without_making_a_revision(tmp_path):
    from test_app import client_for
    from test_document_ocr_preview import start_homework
    examples, raw = shaded_worksheet(19, 37, 1.4, .55, 0, False)
    with client_for(tmp_path) as client:
        monitor, db, generation = start_homework(client)
        route = monitor + '/previews'
        payload = {
            'image_base64': base64.b64encode(raw).decode(), 'client_action_id': str(uuid4()),
            'expected_generation': generation, 'expected_lease_id': 'preview-lease',
            'expected_phase': 'homework_capture', 'page_token': str(uuid4()),
        }
        request = client.post(route, json=payload)
        assert request.status_code == 200
        result = request.json()
        assert result['question_count'] == len(examples)
        assert ''.join(result['text'].split()) == ''.join(''.join(examples).split())
        assert client.post(route, json=payload).json() == result
        with db.connect() as connection:
            assert connection.execute('SELECT COUNT(*) FROM capture_artifact').fetchone()[0] == 0
            assert connection.execute('SELECT COUNT(*) FROM document_ocr_preview').fetchone()[0] == 1
    with client_for(tmp_path) as restarted:
        assert restarted.get(route).json()['items'] == [result]
