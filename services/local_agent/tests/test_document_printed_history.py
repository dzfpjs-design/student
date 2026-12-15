from copy import deepcopy
from hashlib import sha256
import json
import sqlite3

import pytest

from home_study_agent.document_printed_history import recover_missing_printed_questions
from test_document_page_question_inventory import A, B, source

TAIL = '小明已经读完了其中的二十五页，第二天又读了十六页，请问他还有多少页没有读完？'
STEM = '一本故事书共有九十页，' + TAIL
HEADINGS = [('question', '1. ' + A, False), ('question', '2. ' + B, False)]


def fixture():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE document_ocr_preview (preview_id,frame_sha256,created_at,monitor_generation,lease_id,
            phase,page_token,child_id,session_id,client_action_id,page_draft_json);
        CREATE TABLE ocr_job (request_id,image_hash,child_id,session_id,monitor_generation,status,result_json);
    """)
    def insert(tag, stem=STEM, token='one', siblings=HEADINGS, image_from=None, child='c', session='s', root='parent', conflict=None):
        result = source(image_from or tag, [*siblings, ('question', '3. ' + stem, False)])
        sha = result['frame_sha256']
        stamp = db.execute('select count(*) from document_ocr_preview').fetchone()[0]
        draft = {'anchor_preview_id': root, 'reason': 'merged', 'registration': {'method': 'local_orb_v1',
                 'status': 'verified', 'anchor_frame_sha256': sha256(root.encode()).hexdigest(), 'source_frame_sha256': sha}}
        if root == tag:
            draft = {'anchor_preview_id': root, 'reason': 'anchor_started'}
        if conflict:
            draft = {'anchor_preview_id': tag, 'reason': 'anchor_started', 'registration': {'method': 'local_orb_v1',
                     'status': 'conflicting_page', 'anchor_frame_sha256': sha256(conflict.encode()).hexdigest(),
                     'source_frame_sha256': sha}}
        draft.update(alignment_method='local_orb_v1', merged=draft['reason'] == 'merged')
        db.execute('insert into document_ocr_preview values (?,?,?,?,?,?,?,?,?,?,?)',
                   (tag, sha, stamp, 1, 'lease', 'homework_capture', token, child, session, tag, json.dumps(draft)))
        db.execute('insert into ocr_job values (?,?,?,?,?,?,?)', ('document-preview:' + tag, sha,
                   child, session, 1, 'completed', json.dumps(result['result'])))
    insert('parent')
    inventory = dict(questions=[dict(number=n, section='', question_text=f'{n}. {text}') for n, text in enumerate([A, B], 1)],
        partial_questions=[dict(partial_id='cropped', section='', number=None, observed_text=TAIL,
                                source_ids=['parent'], missing=['question_start_unconfirmed'])],
        pending=[dict(reason='expected_count_mismatch', number=None), dict(reason='unresolved_fragment', number=None)],
        recognized_count=2, complete=False, written_response_candidates=[{'source_id':'parent','text':'43'}])
    return db, insert, inventory


def test_only_confirmed_printed_stem_is_recovered_and_each_origin_is_recorded():
    db, insert, inv = fixture()
    insert('older'); insert('later')
    pending = deepcopy(inv['partial_questions'][0])
    pending.update(partial_id='other', missing=['conflicting_readings'])
    inv['partial_questions'].append(pending)
    recover_missing_printed_questions(db, 'c', 's', ['parent'], inv, 3, None)
    assert inv['recognized_count'] == 3
    question = inv['questions'][-1]
    assert question['question_text'] == '3. ' + STEM
    assert set(question['source_ids']) == {'parent', 'later', 'older'}
    assert set(question['corroborating_preview_ids']) == {'later', 'older'}
    assert inv['written_response_candidates'] == [{'source_id':'parent','text':'43'}]
    assert inv['partial_questions'] == [pending] and not inv['complete']


@pytest.mark.parametrize('unsafe', ['same_image', 'new_page', 'conflicting_prefix', 'one_matching_sibling',
                                     'different_child', 'different_session', 'mismatched_operation'])
def test_does_not_complete_a_cutoff_stem_from_ineligible_history(unsafe):
    db, insert, inv = fixture()
    insert('first')
    kwargs = dict(same_image={'image_from':'first'}, new_page={'token':'two'},
                  conflicting_prefix={'stem':'一本故事书共有八十页，'+TAIL},
                  one_matching_sibling={'siblings':HEADINGS[:1]}, different_child={'child':'d'},
                  different_session={'session':'x'}, mismatched_operation={})[unsafe]
    insert('second', **kwargs)
    if unsafe == 'conflicting_prefix':
        insert('third')
    if unsafe == 'mismatched_operation':
        db.execute("update ocr_job set request_id='unrelated' where request_id='document-preview:second'")
    recover_missing_printed_questions(db,'c','s',['parent'],inv,3,None)
    assert inv['recognized_count'] == 2 and not inv['complete']
    assert len(inv['partial_questions']) == 1
    if unsafe == 'conflicting_prefix':
        assert {'number':3, 'section':'', 'reason':'conflicting_readings'} in inv['pending']


@pytest.mark.parametrize('boundary', ['same_printed_copy', 'known_different_page', 'token_reused',
                                      'stale_root_hash', 'conflict_to_third_page'])
def test_shared_print_and_reused_token_never_certify_history(boundary):
    from home_study_agent.document_printed_history import _history_sources
    db, insert, inv = fixture()
    if boundary == 'known_different_page':
        insert('replacement', root='replacement', conflict='parent')
        insert('replacement-again', root='replacement')
    else:
        if boundary == 'token_reused':
            insert('intervening', token='another', root='intervening')
        if boundary == 'conflict_to_third_page':
            insert('intervening', root='intervening', conflict='other-reference')
        root = 'replacement' if boundary == 'same_printed_copy' else 'parent'
        insert('replacement', root=root)
        insert('replacement-again', root=root)
        if boundary == 'stale_root_hash':
            db.execute("""update document_ocr_preview set page_draft_json=json_set(page_draft_json,
                '$.registration.anchor_frame_sha256','wrong') where preview_id!='parent'""")
    history = list(_history_sources(db,'c','s',['parent']))
    assert not any(x['page_association'] == 'verified' for x in history)
    assert set(x['source_id'] for x in history if x['source_id'].startswith('replacement')) == (
        set() if boundary == 'known_different_page' else {'replacement', 'replacement-again'})
    recover_missing_printed_questions(db,'c','s',['parent'],inv,3,None)
    assert not inv['complete'] and inv['recognized_count'] == 2


@pytest.mark.parametrize('case', ['numbered_overlap','wrapped','wrapped_faint','wrapped_duplicate','wrapped_reversed',
                                  'no_capture','printed_copy','different_number','uncovered_gap',
                                  'changed_premise','competing_heading','wrong_region','faint','same_image','wrong_section'])
def test_targeted_header_recapture_requires_all_words_on_the_selected_page(case):
    from home_study_agent.document_page_question_inventory import inventory_page_questions
    db, insert, inv = fixture()
    insert('copy-a', root='copy-a')
    insert('copy-b', root='copy-b')
    tail = inv['partial_questions'][0]
    tail.update(region_source_id='parent', region=dict(x=40, y=80, width=720, height=20))
    tail_source = source('parent', [('fragment',TAIL,True)])
    selected = [tail_source]
    prefix = STEM[:-10]
    if case == 'uncovered_gap':
        prefix = '一本故事书共有'
    if case == 'changed_premise':
        prefix = prefix.replace('九十','八十')
    number = 4 if case == 'different_number' else 3
    if case.startswith('wrapped'):
        prefix = prefix[:15] + '\n' + prefix[15:]
    recapture = source('closer', [('question', f'{number}. ' + prefix, False)])
    if case not in ('no_capture', 'printed_copy'):
        # The crop went through the same structured OCR inventory as a new
        # capture. Its first row is readable, while the question's end is absent.
        candidates = inventory_page_questions([recapture])['partial_questions']
        assert len(candidates) == 1
        inv['partial_questions'].extend(candidates)
        selected.append(recapture)
        if case == 'wrapped_faint':
            recapture['result']['lines'][1]['confidence'] = .82
        if case == 'wrapped_duplicate':
            recapture['result']['lines'].append(deepcopy(recapture['result']['lines'][1]))
        if case == 'wrapped_reversed':
            a, b = recapture['result']['lines']
            a['box'], b['box'] = b['box'], a['box']
        if case == 'wrong_region':
            candidates[0]['region']['x'] += 50
        if case == 'faint':
            recapture['result']['lines'][0]['confidence'] = .82
        if case == 'same_image':
            recapture['frame_sha256'] = tail_source['frame_sha256']
        if case == 'wrong_section':
            candidates[0]['section'] = '另一部分'
        if case == 'competing_heading':
            rival = source('rival',[('question','3. '+prefix.replace('九十','七十'),False)])
            selected.append(rival)
            inv['partial_questions'].extend(inventory_page_questions([rival])['partial_questions'])
    else:
        # History includes printed duplicates, but no selected header.
        selected.append(tail_source)
    recover_missing_printed_questions(db, 'c', 's', ['parent'], inv, 3, None, selected_sources=selected,
                                     parent_confirmed=case != 'printed_copy')
    if case not in ('numbered_overlap', 'wrapped'):
        assert inv['recognized_count'] == 2 and not inv['complete']
        assert tail['possible_printed_reading']['recapture_overlap'] == TAIL[:16]
        assert tail['possible_printed_reading']['missing_prefix_length'] == len(STEM) - len(TAIL)
        return
    assert inv['complete'] and inv['recognized_count'] == 3 and not inv['partial_questions']
    q = inv['questions'][-1]
    assert q['question_text'] == '3. ' + STEM
    assert q['region'] is None and q['region_source_id'] is None
    assert [(s['source_id'],s['role']) for s in q['selected_text_spans']] == [('closer','numbered_opening'),('parent','ending')]
    assert set(q['corroborating_preview_ids']) == {'copy-a','copy-b'}


@pytest.mark.parametrize('case', ['full','ambiguous','different_tail','not_attested'])
def test_complete_recapture_closes_only_its_unique_previous_crop(case):
    from home_study_agent.document_page_question_inventory import inventory_page_questions
    db, _, inv = fixture()
    old = source('older-photo',[('fragment',TAIL,True)])
    new = source('new-photo',[('question','3. '+STEM,False)])
    complete = inventory_page_questions([new])['questions']
    if case == 'ambiguous':
        complete.append({**complete[0], 'number': 4})
    inv['questions'].extend(complete)
    inv['recognized_count'] = len(inv['questions'])
    inv['pending'] = [dict(reason='unresolved_fragment',number=None)]
    tail = inv['partial_questions'][0]
    tail.update(region_source_id='older-photo',source_ids=['older-photo'], region=dict(x=40,y=55,width=720,height=20))
    if case == 'different_tail':
        tail['observed_text'] = TAIL.replace('二十五','二十三')
    recover_missing_printed_questions(db,'c','s',['parent'],inv,len(inv['questions']),None,
                                      selected_sources=[old,new], parent_confirmed=case != 'not_attested')
    assert inv['complete'] == (case == 'full')
    if case == 'full':
        assert inv['questions'][-1]['source_ids'] == ['new-photo','older-photo']
        assert not inv['pending'] and not inv['partial_questions']
