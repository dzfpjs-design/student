"""Independent, synthetic text geometry and mutual ORB descriptors; no household samples."""
from hashlib import sha256

import numpy as np
import pytest

from home_study_agent.document_preview_accumulator import build_page_draft
from home_study_agent.document_visual_registration import Landmarks, register


TEXTS = [
    '在江南水乡记录春日的潮汐变化', '窗外的燕子衔回了细小的树枝',
    '沿着山间小径观察岩层的颜色', '松鼠将三枚核桃埋在了落叶下',
    '小船从北岸出发向东南方向行驶', '柿子成熟时村里的山坡染成红色',
    '梧桐叶把雨滴送到水池中央', '溪流汇入沼泽滋养了浅滩的芦苇',
    '午后的小鹿来到林边饮水', '傍晚时分竹林深处传来了钟声',
    '河堤上的柳树已经长出新芽', '不同季节风向会发生明显变化',
]


def document(tag, *, replacements=None, shift_rows=False, crowded=False, template=False):
    lines = []
    for idx, text in enumerate(TEXTS):
        col, row = idx % 2, idx // 2
        x = .10 + .48 * col
        y = .12 + row * (.006 if crowded else .12)
        if shift_rows and idx % 2 == 0:
            y += .045
        if template:
            text = f'答题要求 {text}'
        text = (replacements or {}).get(idx, text)
        box = [[x, y], [x + .29, y], [x + .29, y + .028], [x, y + .028]]
        lines.append({'text': text, 'confidence': .96, 'original_polygon': box})
    return {'frame_size': [1000, 1000], 'frame_sha256': sha256(tag.encode()).hexdigest(), 'lines': lines}


def landmarks(a, b, *, good=116, total=181, reset=False):
    # Matching descriptors are observed in different places when the writer's hand
    # moves. BFMatcher and RANSAC still run without injecting a fit or a receipt.
    rng = np.random.default_rng(42)
    p = rng.uniform(.08, .89, size=(total, 2)).astype(np.float32)
    q = p + rng.normal(0, .00025, p.shape).astype(np.float32)
    q[good:] = rng.uniform(.08, .89, size=q[good:].shape)
    if reset:
        q[:good] += .16
    descriptors = rng.integers(0, 256, size=(total, 32), dtype=np.uint8)
    return Landmarks(a['frame_sha256'], p, descriptors), Landmarks(b['frame_sha256'], q, descriptors.copy())


def test_free_writing_distractors_keep_exact_body_lines_and_one_genuine_correction_separate():
    a = document('a')
    b = document('b', replacements={2: '沿着山间小径观察岩石的颜色'})
    matrix, conflict, evidence = register(a, b, *landmarks(a, b))
    assert matrix is not None and not conflict
    assert evidence['status'] == 'verified' and evidence['inliers'] / evidence['matches'] < .65
    assert evidence['body_agreement_lines'] >= 6
    old = build_page_draft('sequence', 'first', a, visual_anchor=True)
    draft = build_page_draft('sequence', 'second', b, anchor_id='first', anchor=a,
                             previous=old, visual_matrix=matrix, registration=evidence)
    assert draft['merged']
    assert all(any(line['text'] == text and line['conflict'] for line in draft['lines'])
               for text in [a['lines'][2]['text'], b['lines'][2]['text']])


def test_touching_ocr_boxes_cannot_destroy_independent_exact_body_agreement():
    # One wide OCR region connects adjacent line boxes; overlap components
    # are ambiguous even though eight exact underlying lines stay in position.
    a, b = document('old'), document('new')
    for frame, tag in [(a, '原始读值'), (b, '重新读取')]:
        for row in [0, 2, 4]:
            y = .12 + row * .12
            frame['lines'].append({'text': f'{tag}{row}', 'confidence': .96,
                                   'original_polygon': [[.09, y], [.90, y], [.90, y + .16], [.09, y + .16]]})
    matrix, conflict, evidence = register(a, b, *landmarks(a, b, good=130, total=145))
    assert matrix is not None and not conflict and evidence['body_agreement_lines'] >= 6


@pytest.mark.parametrize('case', ['shared_form', 'copied_text', 'reset', 'shift_rows', 'header_only', 'few_visual_inliers'])
def test_corroboration_refuses_ambiguous_sources(case):
    a = document('old', crowded=case == 'header_only', template=case == 'shared_form')
    replacements = {1: '请比较这两座桥的结构差异', 10: '冻土分布与当地气温有什么关系'} if case == 'copied_text' else {}
    b = document('new', replacements=replacements, shift_rows=case == 'shift_rows',
                 crowded=case == 'header_only', template=case == 'shared_form')
    features = landmarks(a, b, good=40 if case == 'few_visual_inliers' else 116, reset=case == 'reset')
    assert register(a, b, *features)[0] is None


@pytest.mark.parametrize('strong_vision', [False, True])
def test_copied_worksheet_with_different_operands_is_separate_even_with_shared_long_prompts(strong_vision):
    a = document('copied A', replacements={3: '小船行驶了72千米用了4小时', 10: '农场将36个鸡蛋装进6只纸盒'})
    b = document('copied B', replacements={3: '小船行驶了48千米用了4小时', 10: '农场将96个鸡蛋装进6只纸盒'})
    matrix, conflict, _ = register(a, b, *landmarks(a, b, good=160 if strong_vision else 116))
    assert matrix is None and conflict


def test_stale_landmarks_of_previous_page_cannot_certify_similar_reprint():
    a, b, later = document('first page'), document('second page'), document('source reset')
    fixed, moving = landmarks(a, b)
    assert register(a, later, fixed, moving)[0] is None


def test_real_ink_landmarks_independently_verify_rows_despite_merged_ocr_boxes():
    import cv2
    from home_study_agent.document_visual_registration import extract_landmarks

    def ink(tag, cover):
        frame = document(tag)
        canvas = np.full((1001, 1001), 247, np.uint8)
        stems = ['Each kite climbs', 'Blue wharves line', 'Maple branches shade', 'Morning dew falls',
                 'Small birds cross', 'A canoe turns', 'Silver clouds cover', 'Tall firs shelter',
                 'Marsh grasses bend', 'Clear streams flow', 'We drove past', 'Warm breezes lift']
        for i, line in enumerate(frame['lines']):
            line['text'] = stems[i] + ' the valley.'
            x, y = np.rint(np.array(line['original_polygon'][3]) * 1000).astype(int)
            cv2.putText(canvas, line['text'], (x, y), cv2.FONT_HERSHEY_SIMPLEX, .63, 17, 2, cv2.LINE_AA)
        # One extra OCR box spans multiple genuine rows, independently of
        # the real pixel evidence. This reproduces ambiguous overlap groups.
        for row in [0, 2, 4]:
            y = .12 + row * .12
            frame['lines'].append({'text': f'{tag} aggregate {row}', 'confidence': .95,
                                   'original_polygon': [[.09, y], [.90, y], [.90, y + .16], [.09, y + .16]]})
        if cover:
            cv2.ellipse(canvas, (670, 800), (190, 60), 10, 0, 360, 152, -1)
        raw = cv2.imencode('.png', canvas)[1].tobytes()
        frame['frame_sha256'] = sha256(raw).hexdigest()
        features = extract_landmarks(raw, frame)
        assert features is not None
        return frame, features

    a, fixed = ink('old', False)
    b, moving = ink('new', True)
    matrix, conflict, stats = register(a, b, fixed, moving)
    assert matrix is not None and not conflict
    assert stats['body_agreement_lines'] == 12


@pytest.mark.parametrize(('degrees','step','should_register'), [
    (4.3,(-.044,.044),True),   # centre drift .062, corner drift .099
    (4.3,(.065,-.065),False),  # centre drift .092 even though this corner hardly moves
    (6.2,(0.,0.),False),
])
def test_rotation_and_true_page_centre_motion_have_independent_limits(degrees,step,should_register):
    from home_study_agent.document_preview_accumulator import _scale
    fixed=document('unmoved')
    moved=document('repositioned')
    scale=_scale(fixed)
    angle=np.deg2rad(degrees)
    rot=np.array([[np.cos(angle),np.sin(angle)],[-np.sin(angle),np.cos(angle)]])
    def move(points):
        return ((np.asarray(points)*scale-scale/2)@rot.T+scale/2+step)/scale
    first,copy=landmarks(fixed,moved,good=150,total=150)
    second=Landmarks(copy.frame_sha256,move(first.points),copy.descriptors)
    for line in moved['lines']:
        line['original_polygon']=move(line['original_polygon']).tolist()
    matrix,_,evidence=register(fixed,moved,first,second)
    assert (matrix is not None)==should_register
    if should_register:
        assert evidence['status']=='verified' and abs(evidence['centre_motion_diagonal']-.0622)<.001
    else:
        assert evidence['status']=='pose_outside_limits'
