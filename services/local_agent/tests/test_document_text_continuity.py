from copy import deepcopy
import json
import sqlite3

import pytest

from home_study_agent.document_text_continuity import fit_text_observations
from test_app import client_for
from test_document_body_registration import document
from test_document_page_question_inventory import A, B, source
from test_document_ocr_preview import start_homework
from test_document_preview_accumulator import (
    ANCHORS, ANOTHER_PAGE, HIDDEN_LEFT, HIDDEN_RIGHT, NEW_ANSWER, OLD_ANSWER,
    cpu_observations, upload,
)


@pytest.mark.parametrize('case', ['different_content', 'shared_form', 'numbered_repeat', 'two_replacements', 'one_changed_given',
                                  'strip', 'region_distorted', 'sparse', 'duplicate'])
def test_no_text_association_without_independent_multiregion_evidence(case):
    a, b = document('old'), document('new')
    if case == 'duplicate':
        b = deepcopy(a)
    elif case == 'one_changed_given':
        a['lines'][2]['text'] = '从车站到学校全程一共有450米'
        b['lines'][2]['text'] = '从车站到学校全程一共有480米'
    elif case == 'different_content':
        for line in b['lines']:
            line['text'] += '新内容'
    elif case == 'shared_form':
        a, b = document('old', template=True), document('new', template=True)
    elif case == 'numbered_repeat':
        for index, (old, new) in enumerate(zip(a['lines'], b['lines'])):
            old['text'] = new['text'] = f'第{index}小题需要在横线上写下完整的答案'
    elif case == 'two_replacements':
        b = document('new', replacements={0: '桥梁跨越了宽广的山谷', 11: '船舶经过天边的海峡'})
    elif case == 'strip':
        a, b = document('old', crowded=True), document('new', crowded=True)
    elif case == 'region_distorted':
        for row in b['lines']:
            if row['original_polygon'][0][0] > .5 and row['original_polygon'][0][1] > .42:
                for point in row['original_polygon']:
                    point[0] += .04
    else:
        b['lines'] = b['lines'][:5]
    assert fit_text_observations(a, b) is None


@pytest.mark.parametrize('case', ['same','changed_prompt','unlinked','conflict','other_child','age','turn','other_image','stale_ocr'])
def test_adjacent_printed_pair_is_direct_source_bound_and_survives_restart(tmp_path, case):
    from home_study_agent.local_ocr.text_geometry import build
    from home_study_agent.document_preview_accumulator import verified_frame
    from home_study_agent.document_text_continuity import attach_text_continuity
    from home_study_agent.parent_assisted_pages import _suggest_complementary_previews
    path = tmp_path/'captures.db'
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE document_ocr_preview(preview_id,child_id,session_id,frame_sha256,geometry_json,page_draft_json,
            created_at,phase,monitor_generation,lease_id,page_token,client_action_id);
        CREATE TABLE ocr_job(child_id,session_id,request_id,monitor_generation,image_hash,status,result_json);
    """)
    for i, pid in enumerate(('older','newer')):
        shared = B.replace('60','70') if i and case=='changed_prompt' else B
        entries = [('question','2. '+shared,False)]
        if not i:
            entries.insert(0, ('question','1. '+A,False))
        else:
            entries.append(('question','3. 一辆客车每小时行驶70千米，5小时能行驶多少千米？',False))
            if case=='unlinked':
                entries.pop(0)
        src = source(pid,entries)
        sha = src['frame_sha256']
        result = src['result']
        if i:
            for line, block in zip(result['lines'],result['question_blocks']):
                block['bbox_xywh'][1] += 140
                for point in line['box']:
                    point[1] += 140
        for line in document(pid)['lines']:
            points = [[round(x*799), round(y*770+400)] for x,y in line['original_polygon']]
            result['lines'].append(dict(text=line['text'],confidence=.97,box=points))
        result.update(engine='rapidocr-onnx',text_geometry=build(result['lines'],frame_sha256=sha,
            frame_size=[800,1200],prepared_size=[800,1200],frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]],degrees=0))
        frame = verified_frame(result,sha)
        assert frame
        if i and case=='stale_ocr':
            result['lines'][-1]['text'] += '变化'
        draft = dict(reason='anchor_started',merged=False)
        if i and case=='conflict':
            draft.update(registration={'status':'conflicting_page'})
        created = '2026-02-15 17:00:00' if not i else ('2026-02-15 17:05:00' if case=='age' else '2026-02-15 17:00:24')
        if i and case == 'same':
            live = deepcopy(draft)
            attach_text_continuity(db, ('s','c','homework','lease',1), 'paper', pid, frame, live, created,
                                   current_result=result)
            live_pair = live['text_continuity']['printed_pair']
        db.execute("""INSERT INTO document_ocr_preview VALUES (?,'c','s',?,?,?,?,'homework',1,'lease',?,?)""",
                   (pid,sha,json.dumps(frame),json.dumps(draft),created,'new' if i and case=='turn' else 'paper',pid))
        db.execute("""INSERT INTO ocr_job VALUES (?,'s',?,1,?,'completed',?)""",
                   ('x' if i and case=='other_child' else 'c','document-preview:'+pid,
                    'different' if i and case=='other_image' else sha,json.dumps(src['result'])))
    db.commit()
    db.close()
    reopened = sqlite3.connect(path)
    reopened.row_factory = sqlite3.Row
    items = [dict(preview_id='newer'),dict(preview_id='older')]
    _suggest_complementary_previews(reopened,'c','s',items)
    assert 'printed_pair' not in items[1]
    if case=='same':
        assert items[0]['printed_pair']==dict(previous_preview_id='older',question_count=3,recovered_numbers=[1])
        assert live_pair == items[0]['printed_pair']
    else:
        assert 'printed_pair' not in items[0]
    assert not reopened.total_changes
    reopened.close()


def test_http_text_reading_preserves_complementary_lines_and_versions_without_visual_receipt(
        tmp_path, monkeypatch, cpu_observations):
    from home_study_agent import document_ocr_preview as previews
    monkeypatch.setattr(previews, 'extract_landmarks', lambda *_args, **_kwargs: None)
    with client_for(tmp_path) as client:
        root, db, gen = start_homework(client)
        route = root + '/previews'
        first, _ = upload(client, route, gen, cpu_observations, [*ANCHORS, HIDDEN_LEFT, OLD_ANSWER], 140)
        second, _ = upload(client, route, gen, cpu_observations, [*ANCHORS, HIDDEN_RIGHT, NEW_ANSWER], 141)
        assert first.status_code == second.status_code == 200
        first, second = first.json(), second.json()
        original = second['page_draft']
        assert original['merged'] is False and original['anchor_preview_id'] is None
        assert original.get('alignment_method') is None and original.get('registration', {}).get('status') != 'verified'
        view = original['text_continuity']
        assert view['status'] == 'candidate' and view['method'] == 'ocr_text_geometry_v1'
        assert view['anchor_preview_id'] == first['preview_id'] and view['source_preview_id'] == second['preview_id']
        assert view['frame_count'] == 2 and view['body_agreement_lines'] == 6
        by_text = {line['text']: line for line in view['lines']}
        assert by_text[HIDDEN_LEFT[0]]['status'] == 'historical' and by_text[HIDDEN_RIGHT[0]]['status'] == 'current'
        assert by_text[OLD_ANSWER[0]]['conflict'] and by_text[NEW_ANSWER[0]]['conflict']
        assert {line['preview_id'] for line in view['lines']} == {first['preview_id'], second['preview_id']}
        next_frame, _ = upload(client, route, gen, cpu_observations, ANCHORS, 142)
        assert next_frame.json()['page_draft']['text_continuity']['frame_count'] == 3
        other, _ = upload(client, route, gen, cpu_observations, ANCHORS, 143, token=ANOTHER_PAGE)
        assert 'text_continuity' not in other.json()['page_draft']
        returned, _ = upload(client, route, gen, cpu_observations, ANCHORS, 144)
        assert 'text_continuity' not in returned.json()['page_draft']
    with client_for(tmp_path) as restarted:
        saved = {p['preview_id']: p for p in restarted.get(route).json()['items']}
        assert saved[second['preview_id']] == second
        with db.connect() as connection:
            stored = connection.execute('SELECT page_draft_json FROM document_ocr_preview WHERE preview_id=?',
                                        (second['preview_id'],)).fetchone()[0]
            assert json.loads(stored)['text_continuity'] == view
            # An older client stored only its single-frame OCR. Reopening
            # reconstructs its reading from prior captures, without rewriting it.
            connection.execute("""UPDATE document_ocr_preview SET page_draft_json =
                json_remove(page_draft_json,'$.text_continuity','$.text_continuity_checked') WHERE preview_id=?""",
                               (second['preview_id'],))
            connection.commit()
        old = {p['preview_id']: p for p in restarted.get(route).json()['items']}
        assert old[second['preview_id']]['page_draft']['text_continuity'] == view
        with db.connect() as connection:
            assert connection.execute("""SELECT json_type(page_draft_json,'$.text_continuity')
                FROM document_ocr_preview WHERE preview_id=?""", (second['preview_id'],)).fetchone()[0] is None


def test_http_missing_minus_and_repeated_reading_keep_both_origins_after_restart(
        tmp_path, monkeypatch, cpu_observations):
    from home_study_agent import document_ocr_preview as previews
    monkeypatch.setattr(previews, 'extract_landmarks', lambda *_args, **_kwargs: None)
    signed, unsigned = '-1250+300=950', '1250+300=950'
    with client_for(tmp_path) as client:
        root, _, gen = start_homework(client)
        route = root + '/previews'
        captures = []
        for index, reading in enumerate([signed, unsigned, unsigned], start=165):
            response, _ = upload(client, route, gen, cpu_observations,
                                 [*ANCHORS, (reading, .24, .69)], index)
            assert response.status_code == 200
            captures.append(response.json())
        latest = captures[-1]
        view = latest['page_draft']['text_continuity']
        assert not latest['page_draft']['merged'] and view['status'] == 'candidate'
        assert {(r['preview_id'], r['text'], r['status']) for r in view['lines'] if r['conflict']} == {
            (captures[0]['preview_id'], signed, 'historical'),
            (latest['preview_id'], unsigned, 'current'),
        }
    with client_for(tmp_path) as restarted:
        saved = {p['preview_id']: p for p in restarted.get(route).json()['items']}
        assert all(saved[item['preview_id']] == item for item in captures)


def test_short_partial_read_does_not_break_direct_comparison_or_grant_a_pair(
        tmp_path, monkeypatch, cpu_observations):
    from home_study_agent import document_ocr_preview as previews
    monkeypatch.setattr(previews, 'extract_landmarks', lambda *_args, **_kwargs: None)
    with client_for(tmp_path) as client:
        root, _, gen = start_homework(client)
        route = root + '/previews'
        first, _ = upload(client, route, gen, cpu_observations, [*ANCHORS, HIDDEN_LEFT, OLD_ANSWER], 161)
        partial, _ = upload(client, route, gen, cpu_observations, ANCHORS[:2]+ANCHORS[-2:], 162)
        last, _ = upload(client, route, gen, cpu_observations, [*ANCHORS, HIDDEN_RIGHT, NEW_ANSWER], 163)
        assert first.status_code == partial.status_code == last.status_code == 200
        first, partial, last = first.json(), partial.json(), last.json()
        assert 'text_continuity' not in partial['page_draft']
        assert not last['page_draft']['merged']
        view = last['page_draft']['text_continuity']
        assert view['status'] == 'candidate' and view['frame_count'] == 2 and 'printed_pair' not in view
        assert {line['preview_id'] for line in view['lines']} == {first['preview_id'],last['preview_id']}
        by_text = {line['text']: line for line in view['lines']}
        assert by_text[HIDDEN_LEFT[0]]['status'] == 'historical'
        assert by_text[OLD_ANSWER[0]]['status'] == 'historical' and by_text[OLD_ANSWER[0]]['conflict']
        assert by_text[NEW_ANSWER[0]]['status'] == 'current' and by_text[NEW_ANSWER[0]]['conflict']
    with client_for(tmp_path) as restarted:
        saved = {p['preview_id']: p for p in restarted.get(route).json()['items']}
        assert saved[last['preview_id']] == last
        assert saved[partial['preview_id']] == partial


@pytest.mark.parametrize('case', ['same','conflict','old_conflict','different_token','new_lease','old',
                                  'changed_text','shift','empty','only_three','replay','pair_only','different_last'])
def test_sparse_middle_must_be_a_stationary_subset_and_never_bypass_page_change(case):
    from home_study_agent.document_text_continuity import attach_text_continuity
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE document_ocr_preview(preview_id,child_id,session_id,frame_sha256,geometry_json,
                 page_draft_json,created_at,phase,monitor_generation,lease_id,page_token)""")
    first, partial, last = (document(key) for key in ('first','partial','last'))
    partial['lines'] = partial['lines'][:2] + partial['lines'][-2:]
    if case == 'changed_text':
        partial['lines'][0]['text'] += '修改了条件'
    elif case == 'shift':
        for corner in partial['lines'][1]['original_polygon']:
            corner[0] += .03
    elif case == 'only_three':
        partial['lines'].pop()
    elif case == 'replay':
        last['frame_sha256'] = first['frame_sha256']
    elif case == 'different_last':
        for line in last['lines'][2:9]:
            line['text'] += '另一页'
    for i,frame in enumerate([first, partial]):
        draft = dict(reason='insufficient_anchors', merged=False)
        if (i and case == 'conflict') or (not i and case == 'old_conflict'):
            draft['registration'] = {'status':'conflicting_page'}
        db.execute("""INSERT INTO document_ocr_preview VALUES (?,'c','s',?,?,?,?,'homework',1,?,?)""",
                   (str(i), frame['frame_sha256'], None if i and case == 'empty' else json.dumps(frame),
                    json.dumps(draft), '2026-11-28 11:58:00' if not i and case == 'old' else '2026-11-28 11:59:30',
                    'different' if i and case == 'new_lease' else 'lease',
                    'another' if i and case == 'different_token' else 'page'))
    latest = dict(reason='insufficient_anchors', merged=False)
    attach_text_continuity(db, ('s','c','homework','lease',1), 'page', 'latest', last, latest,
                           '2026-11-28 12:00:00', pair_only=case=='pair_only')
    db.close()
    assert ('text_continuity' in latest) is (case == 'same')
    assert not latest['merged']


def test_slanting_lines_with_intersecting_bounding_boxes_remain_independent():
    from home_study_agent.document_text_overlap import compare
    upper = [[.10, .10], [.60, .40], [.59, .42], [.09, .12]]
    lower = [[x, y + .07] for x, y in upper]
    old = [dict(text='Prior row remains readable', confidence=.98, canonical_polygon=upper)]
    new = [dict(text='Current row at another position', confidence=.98, canonical_polygon=lower)]
    assert compare(old, new) == []


def test_observed_suffix_and_numeric_revision_stay_distinct():
    from home_study_agent.document_text_continuity import _reading_view
    a, b = document('old'), document('new')
    for idx, before, after in [(3, '3. 观察两个正方形的位置关系。', '3. 观察两个正方形的位置关系'),
                               (4, '请记录上午水位的变化情况', '请记录上午水位的变化'),
                               (5, 'The child recorded 93', 'The child recorded 9')]:
        a['lines'][idx]['text'] = before
        b['lines'][idx]['text'] = after
    view = _reading_view([('old', a), ('new', b)])
    lines = {x['text']: x for x in view['lines']}
    assert not lines[b['lines'][3]['text']]['conflict']
    assert lines[a['lines'][4]['text']]['status'] == 'historical' and not lines[a['lines'][4]['text']]['conflict']
    assert lines[a['lines'][5]['text']]['conflict'] and lines[b['lines'][5]['text']]['conflict']


@pytest.mark.parametrize('before,after', [
    ('−1250+300=950', '1250+300=950'),
    ('1250+300=950', '−1250+300=950'),
    ('计算煤炭的年增长率为100%', '计算煤炭的年增长率为100'),
    ('1250+300=950', '1250+300=950。'),
])
def test_truncated_operator_is_not_a_printed_suffix(before, after):
    from home_study_agent.document_text_continuity import _reading_view
    a, b = document('old'), document('new')
    a['lines'][4]['text'], b['lines'][4]['text'] = before, after
    view = _reading_view([('old', a), ('new', b)])
    assert {(x['preview_id'], x['text']) for x in view['lines'] if x['conflict']} == {('old', before), ('new', after)}


@pytest.mark.parametrize('new_ink', [None, '246÷82=1234', '2468÷2=1234'])
def test_equal_raw_digits_never_discard_an_earlier_division_candidate(new_ink):
    from home_study_agent.document_text_continuity import _reading_view
    a, b = document('old'), document('new')
    raw = '24682=1234'
    a['lines'][4].update(text=raw, ink_reading='2468÷2=1234')
    b['lines'][4].update(text=raw)
    if new_ink:
        b['lines'][4]['ink_reading'] = new_ink
    view = _reading_view([('old', a), ('new', b)])
    rows = {x['preview_id']:x for x in view['lines'] if x['text']==raw}
    assert rows['new']['status'] == 'current' and rows['new'].get('ink_reading') == new_ink
    if new_ink == '2468÷2=1234':
        assert len(rows) == 1 and not rows['new']['conflict']
    else:
        assert rows['old']['status'] == 'historical' and rows['old']['ink_reading'] == '2468÷2=1234'
        assert rows['new']['conflict'] and rows['old']['conflict']


@pytest.mark.parametrize('last', ['63+18=71','63+18=81','63+18=91'])
def test_repeat_does_not_vote_away_competing_readings(last):
    from home_study_agent.document_text_continuity import _reading_view
    texts = ['63+18=71', '63+18=81', last]
    frames = [(str(i),document(str(i), replacements={4:text})) for i,text in enumerate(texts)]
    view = _reading_view(frames)
    conflicts = [x for x in view['lines'] if x['conflict']]
    assert len(conflicts) == len(set(texts))
    assert {x['text'] for x in conflicts} == set(texts)
    assert [(x['text'],x['preview_id']) for x in conflicts if x['status']=='current'] == [(last,'2')]


def test_old_missing_geometry_remains_a_single_frame():
    from home_study_agent.document_text_continuity import stored_observation
    source = document('old')
    digest = source['frame_sha256']
    assert stored_observation(json.dumps(source), digest) == source
    for raw in (None, '{', 'null', '[]', '{}', json.dumps({**source, 'lines': [{'text': 'missing geometry'}]}),
                json.dumps({**source, 'frame_size': [0, 0]})):
        assert stored_observation(raw, digest) is None
    assert stored_observation(json.dumps(source), 'other source') is None


@pytest.mark.parametrize('case', ['separate_to_full','full_to_separate','reversed_words','operand_changed','outside_row','mixed_frames','joined_digits'])
def test_exact_printed_segmentation_uses_the_original_baseline_and_polygons(case):
    from home_study_agent.document_text_continuity import _combine_readings
    import numpy as np
    # The page is upside down in original camera coordinates, as it often is
    # while the child's book faces the child.
    def line(text, x, right, y, source):
        return dict(text=text, canonical_polygon=[[right,y+.02],[x,y+.02],[x,y],[right,y]],
                    confidence=.98, preview_id=source, conflict=False)
    left='学校组织了六个班的同学'
    right='参加植树活动。'
    parts=[line(left,.4,.8,.45,'pieces'),line(right,.2,.4,.45,'pieces')]
    whole=[line(left+right,.2,.8,.45,'whole')]
    if case == 'reversed_words':
        whole[0]['text'] = right+left
    if case == 'operand_changed':
        whole[0]['text'] = (left+right).replace('六','七')
    if case == 'mixed_frames':
        parts[1]['preview_id'] = 'other-image'
    if case == 'joined_digits':
        parts[0]['text'] += '12'
        parts[1]['text'] = '34' + right
        whole[0]['text'] = left+'1234'+right
    if case == 'outside_row':
        parts[1] = line(right,.2,.4,.55,'pieces')
    previous,current = (whole,parts) if case=='full_to_separate' else (parts,whole)
    kept,separate = _combine_readings(previous,current,[[0,0],[1,0],[1,1],[0,1]],np.ones(2))
    if case in {'full_to_separate','separate_to_full'}:
        assert not separate and kept == current
        assert all(l['corroborating_preview_ids'] == [previous[0]['preview_id']] for l in kept)
    else:
        assert not any('corroborating_preview_ids' in l for l in kept)
