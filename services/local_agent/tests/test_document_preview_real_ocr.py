"""Explicit target-machine acceptance: actual local detector, geometry and persistence."""
import base64
import io
import sys
from uuid import uuid4

import pytest
import numpy as np
import cv2

from PIL import Image, ImageDraw, ImageFont

from test_app import client_for
from test_document_ocr_preview import start_homework


def paper(*, first, desk_lamp=False, uncovered=False):
    image = Image.new('RGB', (1600, 1600), (48, 48, 48))
    draw = ImageDraw.Draw(image)
    draw.rectangle((90, 65, 1510, 1535), fill='white')
    font = ImageFont.load_default(size=26)
    observations = [
        ('Triangle perimeter calculation', 190, 245),
        ('Compare product including decimals', 870, 285),
        ('Horizontal axis of the diagram', 870, 565),
        ('Find the missing dimension', 190, 845),
        ('Rectangle with equal diagonals', 870, 1065),
        ('Estimate kilograms and ounces', 190, 1285),
    ]
    observations.extend([('Identify the equivalent fractions.', 190, 525),
                         ('Calculate the change in volume.', 870, 825)])
    for text, x, y in observations:
        draw.text((x, y), text, fill='black', font=font)
    covered = (850, 807, 1400, 875) if first else (165, 495, 715, 575)
    if not uncovered:
        draw.rectangle(covered, fill=(174, 125, 93) if desk_lamp else 'white')
    if desk_lamp:
        # White paper peaks below the old browser threshold on both sides.
        # Otsu sees only the brighter half as a page; text spans the shadow.
        exposure = .20 + .29 * np.clip((np.arange(image.width) - 710) / 120, 0, 1)
        if not first:
            exposure = exposure[::-1]
        image = Image.fromarray((np.asarray(image) * exposure[None, :, None]).astype(np.uint8))
    data = io.BytesIO()
    image.save(data, format='PNG')
    return base64.b64encode(data.getvalue()).decode()


def test_high_quality_flicker_reread_on_dim_paper_is_readable_only_as_history(tmp_path):
    page = Image.open(io.BytesIO(base64.b64decode(paper(first=True, desk_lamp=True))))
    encoded = io.BytesIO()
    page.save(encoded, format='JPEG', quality=94)
    with client_for(tmp_path) as client:
        root, db, generation = start_homework(client)
        response = client.post(root + '/previews', json={
            'image_base64': base64.b64encode(encoded.getvalue()).decode(), 'client_action_id': str(uuid4()),
            'expected_generation': generation, 'expected_lease_id': 'preview-lease',
            'expected_phase': 'homework_capture', 'history_only': True,
        })
        assert response.status_code == 200, response.status_code
        result = response.json()
        assert result['history_reason'] == 'fixed_flicker'
        assert 'page_draft' not in result and 'cloud_vision_fallback' not in result
        assert 'equivalent fractions' in result['text'].lower()
        assert 'change in volume' not in result['text'].lower()
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM capture_artifact').fetchone()[0] == 0
            assert c.execute('SELECT count(*) FROM document_page_revision').fetchone()[0] == 0
    with client_for(tmp_path) as restarted:
        assert restarted.get(root + '/previews').json()['items'] == [result]


def test_dim_light_correction_preserves_original_coordinates_and_unreadable_frames():
    from home_study_agent.local_ocr.service import _prepare_page
    raw = base64.b64decode(paper(first=True, desk_lamp=True))
    frame = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    prepared, quality, color = _prepare_page(frame)
    assert frame.max() < 135
    assert prepared.shape == color.shape == frame.shape
    assert np.array_equal(color, frame)
    assert quality['transforms']['illumination_compensated']
    assert quality['transforms']['crop_skipped_shadow_ink']
    assert quality['transforms']['frame_to_prepared'] == np.eye(3).tolist()
    assert 'page_boundary_uncertain' in quality['issues']
    for value in (3, 75):
        _, quality, _ = _prepare_page(np.full((240, 320, 3), value, np.uint8))
        assert not quality['transforms']['illumination_compensated']
        assert not quality['passed'] and 'content_unverifiable' in quality['issues']


@pytest.mark.parametrize('desk_lamp', [False, True], ids=['even-light', 'dim-side-shadow'])
def test_real_detector_merges_complementary_paper_and_reads_it_after_restart(tmp_path, desk_lamp):
    token = str(uuid4())
    with client_for(tmp_path) as client:
        monitor_route, _, generation = start_homework(client)
        route = monitor_route + '/previews'
        def read(first):
            response = client.post(route, json={
                'image_base64': paper(first=first, desk_lamp=desk_lamp), 'client_action_id': str(uuid4()),
                'expected_generation': generation, 'expected_lease_id': 'preview-lease',
                'expected_phase': 'homework_capture', 'page_token': token,
            })
            assert response.status_code == 200, response.status_code
            return response.json()
        first, second = read(True), read(False)
        assert first['page_draft']['reason'] == 'anchor_started'
        draft = second['page_draft']
        assert draft['merged'] is True, draft['reason']
        assert draft['frame_count'] == 2
        lines = draft['lines']
        assert any('equivalent fractions' in line['text'].lower() and line['status'] == 'historical' for line in lines)
        assert any('change in volume' in line['text'].lower() and line['status'] == 'current' for line in lines)
        assert len({line['frame_sha256'] for line in lines}) == 2
    with client_for(tmp_path) as client:
        items = client.get(route).json()['items']
        assert next(item for item in items if item['preview_id'] == second['preview_id'])['page_draft'] == draft


@pytest.mark.skipif(sys.platform != 'win32', reason='Explicit target Windows RapidOCR acceptance')
def test_real_detector_short_arithmetic_uses_original_ink_for_complementary_draft(tmp_path):
    from test_document_visual_registration import math_paper
    token = str(uuid4())
    with client_for(tmp_path) as client:
        monitor_route, _, generation = start_homework(client)
        route = monitor_route + '/previews'
        def read(hidden):
            raw, _, _ = math_paper(hidden=hidden)
            response = client.post(route, json={'image_base64': base64.b64encode(raw).decode(),
                'client_action_id': str(uuid4()), 'expected_generation': generation,
                'expected_lease_id': 'preview-lease', 'expected_phase': 'homework_capture', 'page_token': token})
            assert response.status_code == 200, response.text
            return response.json()
        first, second = read((7,)), read((6,))
        assert first['page_draft']['reason'] == 'anchor_started', first['page_draft']['reason']
        draft = second['page_draft']
        assert draft['merged'] and draft['frame_count'] == 2, draft
        assert draft['alignment_method'] == 'local_orb_v1'
        assert any(line['status'] == 'historical' and line['preview_id'] == first['preview_id']
                   and min(point[1] for point in line['canonical_polygon']) > .70 for line in draft['lines'])
        assert len({line['frame_sha256'] for line in draft['lines']}) == 2
