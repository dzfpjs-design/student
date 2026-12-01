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
