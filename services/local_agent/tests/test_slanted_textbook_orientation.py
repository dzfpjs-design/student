"""Rotated textbook baselines must remain distinguishable from vertical columns."""
import math

import pytest

from home_study_agent.local_ocr.service import (
    _horizontal_text_fraction, _page_orientation_evidence, _page_orientation_rank, _segment_questions,
)


def row(angle, offset, confidence=.93, length=268, height=24):
    a = math.radians(angle)
    x, y = math.cos(a), math.sin(a)
    box = [[round(350 + i*x - (offset+j)*y), round(350 + i*y + (offset+j)*x)]
           for i, j in ((0, 0), (length, 0), (length, height), (0, height))]
    return dict(box=box, text="相邻两个计数单位之间的进率是多少", confidence=confidence)


def rows(angle, **options):
    return [row(angle, at, **options) for at in (-42, 0, 42, 84)]


@pytest.mark.parametrize("angle", [-38, 38])
def test_parallel_long_lines_follow_baselines_instead_of_axis_aligned_envelopes(angle):
    document = rows(angle)
    assert _horizontal_text_fraction(document) == 1
    assert _horizontal_text_fraction(rows(angle + 90)) == 0
    # Detector implementations may start at any corner and reverse the order.
    for item in document:
        box = item['box']
        item['box'] = list(reversed(box[1:] + box[:1]))
    assert _horizontal_text_fraction(document) == 1


@pytest.mark.parametrize("document", [
    rows(45), rows(-43), rows(53), rows(90), rows(37, length=42),
    [row(37, 0)] * 4, rows(-37)[:2], [row(37, x) for x in (0, 4, 6, 9)],
    rows(37)[:2] + rows(-36)[2:],
])
def test_ambiguous_or_overlapping_boxes_never_become_direction_proof(document):
    assert _horizontal_text_fraction(document) < .7


def test_direction_confirmation_still_requires_rotation_coverage_and_a_clear_winner():
    class Engine:
        name = 'synthetic'

        def recognize_page_orientation(self, image, route):
            raise AssertionError("scoring must not invoke OCR")

    engine = Engine()
    def trial(direction, angle, confidence):
        return (0, direction, engine, 'cpu', rows(angle, confidence=confidence))

    candidates = [trial(0, 38, .94), trial(90, -52, .94), trial(180, 38, .90), trial(270, -52, .32)]
    best = max(candidates, key=_page_orientation_rank)
    assert _page_orientation_evidence(candidates, best)['ambiguous']
    candidates[2] = trial(180, 38, .4)
    assert _page_orientation_evidence(candidates[:-1], best)['ambiguous']
    assert not _page_orientation_evidence(candidates, best)['ambiguous']
    assert _page_orientation_evidence(candidates + [
        (0, 0, engine, 'cpu', rows(38, confidence=.94), None, None, None, True)
    ], best)['ambiguous']
    for winner, opposite in ((.81, .77), (.62, .4)):
        candidates[0] = trial(0, 38, winner)
        candidates[2] = trial(180, 38, opposite)
        assert _page_orientation_evidence(candidates, candidates[0])['ambiguous']


@pytest.mark.parametrize("angle", [40, -40])
def test_projection_preserves_equation_order_and_original_geometry_but_never_grades(tmp_path, angle):
    from test_ocr_orientation41 import GlobalEngine, _process
    lines = []
    for x, y, width, text in [(0, 0, 320, '1. Find the answer'), (140, 36, 115, '123-14=109'),
                              (0, 76, 306, '2. Answer now'), (80, 119, 121, '140+5=145')]:
        item = row(angle, y, confidence=.97, length=width, height=16)
        a = math.radians(angle)
        item['box'] = [[round(i - 50 + x*math.cos(a)), round(j + 50 + x*math.sin(a))] for i, j in item['box']]
        item['text'] = text
        lines.append(item)
    scrambled = [lines[i] for i in (2, 1, 3, 0)]
    blocks = _segment_questions(scrambled, 800, 960)
    assert len(blocks) == 2
    assert '123-14=109' in blocks[0]['text'] and '123-14=109' not in blocks[1]['text']
    assert '140+5=145' in blocks[1]['text'] and '140+5=145' not in blocks[0]['text']
    assert all(b['needs_manual_boundary_check'] for b in blocks)
    result = _process(tmp_path, [GlobalEngine([scrambled, [], [], []])])
    assert result['lines'] == lines
    assert result['quality']['orientation_evidence']['local_review_only']
    assert not result['quality']['orientation_evidence']['ambiguous']
    assert not result['quality']['passed'] and result['manual_review']['required']
    assert not result['correction_mark_candidates'] and not result['written_response_candidates']
    assert not result['wrong_question_candidates'] and not result['local_arithmetic_reread']['attempted']


def test_slanted_text_flows_to_local_revision_but_not_teaching_or_page_crops(tmp_path):
    from test_ocr_orientation41 import GlobalEngine
    from test_visual_capture_producer import local_client, advance_to_study, capture, revise

    with local_client(tmp_path) as client:
        client.app.state.local_ocr.engines = [GlobalEngine([rows(38), [], [], []])]
        sid, _ = advance_to_study(client, action_prefix='slanted-text')
        root = f'/v1/sessions/{sid}/document-monitor'
        assert client.post(root+'/start', json={'client_action_id': 'slant-start'}).status_code == 200
        artifact, _ = capture(client, sid)
        assert artifact['details']['local_pipeline']['quality']['orientation_evidence']['local_review_only']
        assert not artifact['details'].get('visual_capture')
        page = revise(client, sid, artifact)
        assert page.status_code == 200, page.text[:120]
        saved = page.json()
        assert saved['review_required'] and saved['observed_question_count'] == 0
        assert '计数单位' in saved['extracted_text']
        assert not saved.get('learning_analysis') and not saved.get('page_source')
        assert not saved['study_signal']['may_prompt_child']
        assert revise(client, sid, artifact).json()['revision_id'] == saved['revision_id']
    with local_client(tmp_path) as client:
        monitor = client.app.state.document_monitoring
        retained = monitor.status(sid)['latest_revision']
        assert retained['revision_id'] == saved['revision_id']
        assert retained['extracted_text'] == saved['extracted_text']
        assert retained['review_required'] and not retained.get('auto_saved_mistakes')
