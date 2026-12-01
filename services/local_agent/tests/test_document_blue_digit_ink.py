"""Privacy checks for a fully bounded paper with dark-blue handwritten digits."""
import base64
import json
import cv2
import httpx
import numpy as np
import pytest

from home_study_agent.document_vision import BLUE_DIGIT_GATE_VERSION, DocumentVisionError, PageOnlySafetyGate
from home_study_agent.local_ocr.service import RapidOcrEngine
from normal_provider_owner import normal_provider_owner
from test_document_vision import analyze, context, response_body, service


def worksheet(extension='.png', color=(100, 40, 25), extra=None):
    frame = np.full((1000, 800, 3), (40, 75, 40), dtype=np.uint8)
    cv2.rectangle(frame, (80, 60), (720, 950), (255, 255, 255), -1)
    for y, question, answer in [(240, '1. Calculate 27 + 34', '68'), (530, '2. Calculate 82 - 47', '42')]:
        cv2.putText(frame, question, (135,y), cv2.FONT_HERSHEY_SIMPLEX, 1.05, (0,0,0), 2, cv2.LINE_AA)
        cv2.putText(frame, answer, (200,y+85), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.8, color, 3, cv2.LINE_AA)
    if extra:
        extra(frame)
    return cv2.imencode(extension, frame, [cv2.IMWRITE_JPEG_QUALITY, 94] if extension == '.jpg' else [])[1].tobytes()


@pytest.fixture(scope='module')
def ocr():
    return RapidOcrEngine()


@pytest.mark.parametrize('extension', ['.png', '.jpg'])
def test_confirmed_blue_digits_upload_only_verified_binary_rows(context, normal_provider_owner, ocr, extension):
    posted = []
    def transport(request):
        uri = json.loads(request.content)['messages'][0]['content'][1]['image_url']['url']
        image = cv2.imdecode(np.frombuffer(base64.b64decode(uri.split(',')[1]), np.uint8), cv2.IMREAD_GRAYSCALE)
        assert set(np.unique(image)) == {0, 255}
        assert image[round(image.shape[0] * .80):].min() == 255  # An unrecognized black mark is erased.
        posted.append([line['text'] for line in ocr.recognize(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR), 'cpu')])
        return httpx.Response(200, json=response_body())
    vision = service(context, transport)
    vision._gate = PageOnlySafetyGate(ocr)
    page = worksheet(extension, extra=lambda image: cv2.circle(image, (580,820), 9, (30,30,30), 2))
    receipt = analyze(vision, page)
    assert len(posted) == 1 and {'42','68'} <= set(posted[0])
    assert receipt['privacy']['gate_version'] == BLUE_DIGIT_GATE_VERSION


@pytest.mark.parametrize('fault', ['blue_patch', 'blue_pen', 'mixed_skin', 'red', 'skin', 'face', 'name', 'unproven'])
def test_unverified_colors_and_private_material_never_dispatched(context, monkeypatch, ocr, fault):
    color = {'red': (35,35,135), 'skin': (40,76,126)}.get(fault, (100,40,25))
    additions = {
        'blue_patch': lambda img: cv2.rectangle(img, (235,303), (247,316), (100,40,25), -1),
        'mixed_skin': lambda img: cv2.circle(img, (340,325), 8, (40,76,126), -1),
        'blue_pen': lambda img: cv2.line(img, (310,322), (400,315), (100,40,25), 4),
        'name': lambda img: cv2.putText(img,'Name: Alice',(138,710),cv2.FONT_HERSHEY_SIMPLEX,1.0,(0,0,0),2),
    }
    if fault == 'face':
        class Detector:
            def empty(self): return False
            def detectMultiScale(self, *_args, **_kwargs): return [(40,40,60,60)]
        monkeypatch.setattr(cv2, 'CascadeClassifier', lambda _: Detector())
    class UnconfirmedColor:
        def recognize(self, image, route):
            return [] if np.array_equal(image[:,:,0],image[:,:,2]) else ocr.recognize(image, route)
    vision = service(context, lambda _: pytest.fail('Unverified image was sent'))
    vision._gate = PageOnlySafetyGate(UnconfirmedColor() if fault == 'unproven' else ocr)
    code = {'face':'FACE_DETECTED', 'name':'PII_DETECTED'}.get(fault, 'NON_DOCUMENT_CONTENT')
    with pytest.raises(DocumentVisionError, match=code) as failure:
        analyze(vision, worksheet(color=color, extra=additions.get(fault)))
    assert not failure.value.transmission_attempted


def test_two_blue_solids_fail_even_if_both_ocr_reads_mistake_them_for_digits():
    gray = np.full((140,180), 255, np.uint8)
    colored = np.zeros_like(gray, dtype=bool)
    colored[81:112,45:62] = True
    colored[81:112,72:89] = True
    gray[colored] = 45
    question_box = np.array([[10,10],[160,10],[160,30],[10,30]], np.int32)
    digit_box = np.array([[40,75],[95,75],[95,118],[40,118]], np.int32)
    class MistakenDigits:
        def recognize(self, *_):
            return [{'text':'68', 'confidence':.99, 'box':digit_box.tolist()}]
    with pytest.raises(DocumentVisionError, match='NON_DOCUMENT_CONTENT'):
        PageOnlySafetyGate(MistakenDigits())._verified_blue_digit_rows(
            gray, colored, colored.astype(np.uint8) * 255,
            [('Question 1: calculate', question_box), ('68', digit_box)])


def test_homework_ocr_receipt_retains_verified_ink_gate_after_reopen(tmp_path, ocr):
    from hashlib import sha256
    from test_app import client_for
    from test_homework_document_vision import setup_homework_vision

    sends = []
    def transport(request):
        sends.append(request.method)
        return httpx.Response(200, json=response_body())
    with client_for(tmp_path) as client:
        root, _, sid, vision = setup_homework_vision(client, transport)
        vision._gate = PageOnlySafetyGate(ocr)
        action = 'synthetic-blue-answer'
        receipt = root + '/receipts/ocr/' + action
        assert client.post(receipt + '/prepare').is_success
        saved = client.post(root + '/ocr', json={'client_action_id':action,
            'image_base64':base64.b64encode(worksheet('.jpg')).decode()})
        assert saved.is_success and sends == ['POST']
        evidence = saved.json()['details']['cloud_vision_fallback']
        assert evidence['privacy']['gate_version'] == BLUE_DIGIT_GATE_VERSION and evidence['needs_confirmation']
    with client_for(tmp_path) as reopened:
        assert reopened.post(f'/v1/sessions/{sid}/devices/register', json={'device_type':'document_camera',
            'system_id_hash':sha256(b'homework-camera').hexdigest(), 'capabilities':{}}).is_success
        recovered = reopened.get(receipt + '/result')
        assert recovered.is_success
        assert recovered.json()['result']['details']['cloud_vision_fallback'] == evidence
