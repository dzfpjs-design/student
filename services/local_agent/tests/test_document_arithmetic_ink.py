import base64
from hashlib import sha256
from uuid import uuid4

import cv2
import numpy as np
import pytest

from home_study_agent.local_ocr.arithmetic_ink import reread_division_ink, valid_division_reading


def arithmetic_photo(printed: str, *, color=(32, 45, 85)):
    image = np.full((94, 560, 3), 245, np.uint8)
    cursor = 25
    for char in printed:
        advance = 30
        if char.isdigit():
            cv2.putText(image, char, (cursor, 65), cv2.FONT_HERSHEY_SIMPLEX, 1.28, color, 2, cv2.LINE_AA)
        elif char == '=':
            cv2.line(image, (cursor + 3, 50), (cursor + 24, 50), color, 2, cv2.LINE_AA)
            cv2.line(image, (cursor + 3, 58), (cursor + 24, 58), color, 2, cv2.LINE_AA)
        elif char in '÷:-~':
            if char != ':':
                cv2.line(image, (cursor + 2, 52), (cursor + 23, 53), color, 2, cv2.LINE_AA)
            if char != '-':
                xpos = cursor + 13 if char != '~' else cursor + 23
                cv2.circle(image, (xpos, 42), 2, color, -1, cv2.LINE_AA)
                cv2.circle(image, (cursor + 13, 63), 3, color, -1, cv2.LINE_AA)
        elif char == '.':
            cv2.circle(image, (cursor + 3, 65), 2, color, -1, cv2.LINE_AA)
            advance = 13
        else:
            advance = 14
        cursor += advance
    box = [[22, 31], [cursor + 2, 31], [cursor + 2, 72], [22, 72]]
    return image, box


@pytest.mark.parametrize('photographed, raw, recovered', [
    ('2468÷2=1234', '24682=1234', '2468÷2=1234'),
    ('1.2468÷2=1234', '1.24682=1234', '1.2468÷2=1234'),
    ('246 82=1234', '24682=1234', None),
    ('2468-2=1234', '24682=1234', None),
    ('2468:2=1234', '24682=1234', None),
    ('2468~2=1234', '24682=1234', None),
    ('2468÷2=1234', '24682=123', None),
    ('24÷68÷2=1234', '24682=1234', None),
    ('2468÷2=1234', '2468÷2=1234', None),
])
def test_only_unambiguous_division_ink_between_verified_digit_slots(photographed, raw, recovered):
    image, box = arithmetic_photo(photographed)
    line = {'text': raw, 'box': box, 'confidence': .97}
    annotated, = reread_division_ink(image, [line])
    assert annotated['text'] == raw and annotated['box'] == box
    assert 'ink_reading' not in line
    assert annotated.get('ink_reading') == recovered


def test_blue_pen_division_on_an_oblique_line_and_crop_missing_upper_dot():
    frame, box = arithmetic_photo('2468÷2=1234', color=(160, 97, 55))
    rotation = cv2.getRotationMatrix2D((220, 55), 3.3, 1)
    rotated = cv2.warpAffine(frame, rotation, frame.shape[:2][::-1], borderValue=(245, 245, 245))
    rotated_box = cv2.transform(np.asarray([box], dtype=np.float32), rotation)[0].tolist()
    line = {'text': '24682=1234', 'box': rotated_box}
    recovered, = reread_division_ink(rotated, [line])
    assert recovered['ink_reading'] == '2468÷2=1234'
    cv2.rectangle(frame, (145, 33), (168, 46), (245, 245, 245), -1)
    missed, = reread_division_ink(frame, [{'text': line['text'], 'box': box}])
    assert 'ink_reading' not in missed


def test_raw_reading_validation_cannot_change_other_digits_or_existing_equations():
    assert valid_division_reading('1.24682=1234', '1.2468÷2=1234')
    assert not valid_division_reading('24682=1234', '2468÷2=1235')
    assert not valid_division_reading('24682=1234', '24682=12÷34')
    assert not valid_division_reading('2468-2=1234', '2468÷-2=1234')


def test_document_preview_keeps_original_and_ink_reading_after_restart(tmp_path, monkeypatch):
    from home_study_agent.local_ocr import service
    from test_app import client_for
    from test_document_ocr_preview import start_homework
    from test_document_preview_accumulator import ANCHORS, PAGE, raw_frame, transform

    synthetic = cv2.imdecode(np.frombuffer(raw_frame(219, ANCHORS, transform()), np.uint8), cv2.IMREAD_COLOR)
    formula, box = arithmetic_photo('2468÷2=1234')
    left, top = 88, 644
    synthetic[top:top + formula.shape[0], left:left + formula.shape[1]] = formula
    image = cv2.imencode('.png', synthetic)[1].tobytes()
    source_sha = sha256(image).hexdigest()
    prepare = service._prepare_page

    def prepare_without_crop(frame):
        _, quality, _ = prepare(frame)
        quality['transforms'].update(frame_to_prepared=np.eye(3).tolist(),
                                     prepared_size=[frame.shape[1], frame.shape[0]])
        return frame, quality, frame

    def raw_ocr(_engine, frame, _route):
        if frame[3, 4, 0] != 219:
            return []
        lines = [
            {'text': text, 'confidence': .97, 'kind': 'printed',
             'box': [[round(p * 1599), round(q * 1599)] for p, q in (
                 (x - .086, y - .012), (x + .086, y - .012), (x + .086, y + .012), (x - .086, y + .012))]}
            for text, x, y in ANCHORS
        ]
        return lines + [{'text': '24682=1234', 'confidence': .97, 'kind': 'printed',
                         'box': [[x + left, y + top] for x, y in box]}]

    monkeypatch.setattr(service, '_prepare_page', prepare_without_crop)
    monkeypatch.setattr(service.RapidOcrEngine, 'health', lambda _: {'ready': True})
    monkeypatch.setattr(service.RapidOcrEngine, 'recognize_page_orientation', raw_ocr)
    with client_for(tmp_path) as client:
        path, database, generation = start_homework(client)
        route = path + '/previews'
        request = {'image_base64': base64.b64encode(image).decode('ascii'), 'client_action_id': str(uuid4()),
                   'expected_generation': generation, 'expected_lease_id': 'preview-lease',
                   'expected_phase': 'homework_capture', 'frame_signature': source_sha, 'page_token': PAGE}
        response = client.post(route, json=request)
        assert response.status_code == 200, response.text
        preview = response.json()
        assert '24682=1234' in preview['text'] and '2468÷2=1234' not in preview['text']
        observation, = [line for line in preview['page_draft']['lines'] if line.get('ink_reading')]
        assert observation['ink_reading'] == '2468÷2=1234'
        assert observation['text'] == '24682=1234' and observation['frame_sha256'] == source_sha
        assert client.post(route, json=request).json() == preview
        with database.connect() as connection:
            for table in ['capture_artifact', 'document_page_revision', 'mistake_case']:
                assert connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] == 0
    with client_for(tmp_path) as restarted:
        assert preview in restarted.get(route).json()['items']
