"""A real revision transaction consuming synthetic same-frame OCR artifacts."""
from datetime import datetime
from hashlib import sha256
import json
from zoneinfo import ZoneInfo

import pytest

from home_study_agent.repository import utc_now
from home_study_agent.document_monitoring import DocumentMonitoringService
from home_study_agent.local_ocr.cache_lifecycle import ensure_schema
from home_study_agent.local_ocr.text_geometry import build
from home_study_agent.observed_question_regions import select_for_review, verified_occurrences
from home_study_agent.daily_visual_evidence import project_daily_visual_evidence
from home_study_agent.daily_observed_report_source import build_daily_observed_source
from test_document_monitoring import _service, _artifact
from test_document_page_question_inventory import lane_page, LANE_WORDS, LANE_GEOMETRY


def seed_page(db, result, *, image=None, child='child', artifact='paper', kind='single_frame'):
    frame=image or sha256(b'generated exercise page').hexdigest()
    if not result.get('text_geometry'):
        size=result['quality']['transforms']['prepared_size']
        result['text_geometry']=build(result['lines'],frame_sha256=frame,frame_size=size,prepared_size=size,
            frame_to_prepared=[[1,0,0],[0,1,0],[0,0,1]],degrees=0)
    details=dict(monitor_capture_kind=kind,monitor_frame_sha256=frame,monitor_generation=1,lines=result['lines'],
                 local_pipeline=dict(image_sha256=frame,engine=result.get('engine','rapidocr-onnx'),route='cpu',
                    question_blocks=result['question_blocks'],text_geometry=result['text_geometry'],quality=result['quality']))
    text='\n'.join(r['text'] for r in result['lines'])
    _artifact(db,artifact,text)
    with db.connect() as c:
        ensure_schema(c)
        c.execute('UPDATE capture_artifact SET details_json=? WHERE artifact_id=?',(json.dumps(details),artifact))
        c.execute('''INSERT INTO ocr_job(job_id,request_id,image_hash,preferred_route,status,created_at,completed_at,
           result_json,child_id,session_id,artifact_id,owner_key,monitor_generation,publication_started)
           VALUES(?,?,?,'cpu','completed',?,?,?,?,?,?,?,1,1)''',
           ('job-'+artifact,'pipeline:ocr-'+artifact,frame,utc_now(),utc_now(),json.dumps(result),child,'study',artifact,'session:study'))
        c.commit()


def split_page():
    src=lane_page('s',LANE_WORDS,LANE_GEOMETRY,
                  extra=[('第七个角落没有可归题的算式。',(1000,320,240,30))])
    result=src['result']
    # A real OCR engine may deliver right text before left on a tilted page.
    rows=result['lines']
    result['lines']=[rows[i] for i in (1,0,3,2,4)]
    result['question_blocks'][0]['text']='\n'.join(row['text'] for row in result['lines'][:4])
    return result


@pytest.mark.parametrize('alternative', ['150×6=800', '150÷6=800', '150×6=900', None])
def test_preserve_work_beside_verified_question_without_scoring_or_guessing_digits(tmp_path, alternative):
    from test_document_written_responses import sample
    from home_study_agent.local_ocr.written_responses import attach_written_responses
    text='1. 工人每天铺路150米，6天一共铺路多少米？'
    image, blocks, lines=sample([text,'1506=800'], colored=(1,))
    blocks[0].update(confidence=.94,line_count=2,boundary_review_reasons=[])
    if alternative:
        lines[1]['ink_reading']=alternative
    candidates=attach_written_responses(image, blocks, lines)
    result=dict(lines=lines,question_blocks=blocks, written_response_candidates=candidates,
                quality={'transforms':{'prepared_size':list(image.shape[:2][::-1])}})
    db,service=_service(tmp_path)
    service.start('study','begin')
    seed_page(db,result)
    saved=service.record_revision('study','paper','print','accept')
    assert saved['observation_counts_verified'] and saved['observed_question_count']==1
    assert saved['observed_answer_evidence_count']==saved['observed_handwritten_question_count']==0
    expected=dict(number=1,text='1506=800',review_required=True)
    if alternative in ('150×6=800','150÷6=800'):
        expected['ink_reading']=alternative
    assert saved['paper_work_readings']==[expected]
    assert saved['paper_inventory']==dict(located_questions=1,located_handwriting=0,
                                          pending_work=0,partial_fragments=0)
    again=DocumentMonitoringService(db).status('study')['latest_revision']
    assert again['paper_work_readings']==[expected]
    assert again['extracted_text']==text+'\n1506=800'
    assert not again['auto_saved_mistakes']
    with db.connect() as c:
        c.execute("UPDATE ocr_job SET result_json='{}' WHERE artifact_id='paper'")
        c.commit()
    damaged=service.status('study')['latest_revision']
    assert not damaged['paper_work_readings'] and damaged['paper_inventory'] is None


def test_unlocated_worksheet_keeps_pending_work_without_assigning_a_question_or_author(tmp_path):
    from test_document_written_responses import sample
    from home_study_agent.local_ocr.written_responses import attach_written_responses
    img,blocks,lines=sample(['三盒彩球每盒16个，再添15个共有多少个？','16×3=48','48+15=63',
        '四次分别收集11、15、19、23个，平均每次几个？','11+15+19+23=68','68÷4=17','答：平均17个。'],
        dim=True,kind='fragment')
    candidates=attach_written_responses(img,blocks,lines)
    result=dict(lines=lines,question_blocks=blocks,written_response_candidates=candidates,
                quality={'transforms':{'prepared_size':list(img.shape[:2][::-1])}})
    db,service=_service(tmp_path)
    service.start('study','begin')
    seed_page(db,result)
    saved=service.record_revision('study','paper','print','accept')
    restored=DocumentMonitoringService(db).status('study')['latest_revision']
    assert restored['paper_inventory']==saved['paper_inventory']
    assert restored['paper_inventory']['pending_work']==5
    assert restored['paper_inventory']['partial_fragments']>0
    assert restored['paper_inventory']['located_questions']==restored['paper_inventory']['located_handwriting']==0
    assert not restored['paper_work_readings'] and not restored['observed_questions']
    assert not restored['auto_saved_mistakes'] and not restored['observed_answer_evidence_count']


def test_stable_frame_observation_report_and_frozen_question_preserve_same_source_after_restart(tmp_path):
    db,service=_service(tmp_path)
    service.start('study','begin')
    seed_page(db,split_page())
    revision=service.record_revision('study','paper','print','accept')
    rid=revision['revision_id']
    day=datetime.fromisoformat(revision['created_at']).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    expected='\n'.join(LANE_WORDS)
    assert expected not in revision['extracted_text']
    assert revision['observed_question_count']==1 and revision['marked_question_count']==0
    assert revision['queued_mistake_candidate_count']==0 and revision['observed_answer_evidence_count']==0
    assert not revision['auto_saved_mistakes']
    for _ in range(2):
        DocumentMonitoringService(db)
        with db.connect() as c:
            c.execute('BEGIN')
            ids,verified=verified_occurrences(c,rid,'paper','child')
            assert set(verified)==ids and len(ids)==1
            value=next(iter(verified.values()))
            assert value['question_text']==expected
            assert value['region']['coordinate_space']=='original_frame_pixels' and len(value['region']['line_polygons'])==4
            status,chosen=select_for_review(c,'child',rid,'paper','给我读第六题')
            assert status=='selected' and chosen['question_text']==expected
            assert select_for_review(c,'child',rid,'paper','第六题和例二')[0]=='ambiguous'
            assert select_for_review(c,'child',rid,'paper','读一下这张纸')[0]=='page'
            assert select_for_review(c,'child',rid,'paper','例七')[0]=='unavailable'
            assert not verified_occurrences(c,rid,'paper','another_child')[1]
            assert not verified_occurrences(c,'another_revision','paper','child')[1]
            report=build_daily_observed_source(c,'child',day)
            assert [q['text'] for q in report['questions']]==[expected]
        assert [q['text'] for q in project_daily_visual_evidence(db,'child',day)['questions']]==[expected]


@pytest.mark.parametrize('damage',['geometry','region','ownership','job_status','image','stale_text'])
def test_modified_original_job_region_or_question_cannot_be_used_by_voice_or_report(tmp_path,damage):
    db,service=_service(tmp_path);service.start('study','begin')
    seed_page(db,split_page())
    rev=service.record_revision('study','paper','sig','accept')
    with db.connect() as c:
        if damage=='geometry':
            c.execute("UPDATE ocr_job SET result_json=json_set(result_json,'$.text_geometry.orientation_degrees',180)")
        elif damage=='region':
            c.execute("UPDATE observed_question_source_region SET receipt_json='{}'")
        elif damage=='ownership':
            c.execute("UPDATE ocr_job SET session_id='different'")
        elif damage=='job_status':
            c.execute("UPDATE ocr_job SET status='quarantined'")
        elif damage=='image':
            c.execute("UPDATE capture_artifact SET details_json=json_set(details_json,'$.monitor_frame_sha256',?)",('a'*64,))
        else:
            c.execute("UPDATE capture_artifact SET extracted_text='改过内容'")
        c.commit()
        ids,v=verified_occurrences(c,rev['revision_id'],'paper','child')
        assert ids and not v
        assert select_for_review(c,'child',rev['revision_id'],'paper','读例6')[0]=='unavailable'
        c.execute('BEGIN')
        day=datetime.fromisoformat(rev['created_at']).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
        assert not build_daily_observed_source(c,'child',day)['questions']


def test_generic_name_keeps_another_unsegmented_exercise_open_but_explicit_number_still_works(tmp_path):
    db,service=_service(tmp_path);service.start('study','begin')
    page=split_page()
    page['lines'][-1]['text']='例7根据图中的信息，要付多少钱？'
    seed_page(db,page)
    revision=service.record_revision('study','paper','sig','accept')
    with db.connect() as c:
        params=(c,'child',revision['revision_id'],'paper')
        assert select_for_review(*params,'请念一下这道题')==('ambiguous',None)
        assert select_for_review(*params,'请念一下第六题')[0]=='selected'
        assert select_for_review(*params,'第七题怎么做')[0]=='unavailable'


def test_generic_request_selects_the_only_observed_question_without_declared_total(tmp_path):
    db,service=_service(tmp_path);service.start('study','begin')
    seed_page(db,split_page())
    row=service.record_revision('study','paper','sig','accept')
    with db.connect() as c:
        assert select_for_review(c,'child',row['revision_id'],'paper','我卡在这道题')[0]=='selected'


def test_cloud_failures_only_release_already_verified_local_reading_for_known_transport_codes(tmp_path):
    from home_study_agent.document_vision import PRIVACY_GATE_VERSION
    from home_study_agent.observed_question_regions import cloud_blocks_selected_review
    db,_=_service(tmp_path)
    fallback=dict(status='blocked',reason='DOCUMENT_VISION_RATE_LIMITED',
        privacy=dict(gate_version=PRIVACY_GATE_VERSION,original_frame_uploaded=False,video_uploaded=False,
                     raw_image_stored=False,transmission_attempted=False,provider_response_received=False,uploaded=None),
        provenance=dict(source='qwen_vl',local_text_preserved=True))
    with db.connect() as c:
        c.execute('''INSERT OR IGNORE INTO privacy_preference(singleton_id,cloud_model_text_allowed,cloud_audio_allowed,
            raw_media_storage_allowed,model_improvement_allowed,model_call_retention_days,tutor_turn_retention_days,
            report_retention_days,updated_at) VALUES(1,0,0,0,0,7,7,7,?)''',(utc_now(),))
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=1 WHERE singleton_id=1')
        selected=dict(question_text='synthetic')
        def blocked(receipt,question=selected):
            return cloud_blocks_selected_review(c,receipt,question,'child','study')
        for reason in ('DOCUMENT_VISION_TIMEOUT','DOCUMENT_VISION_RATE_LIMITED','DOCUMENT_VISION_NETWORK_ERROR'):
            assert not blocked({**fallback,'reason':reason})
        for reason in ('DOCUMENT_VISION_FACE_DETECTED','DOCUMENT_VISION_PRIVATE_TEXT',
                       'DOCUMENT_VISION_CLOUD_NOT_ALLOWED','DOCUMENT_VISION_STUDY_NOT_ACTIVE','OTHER',None):
            assert blocked({**fallback,'reason':reason})
        assert blocked(fallback,None)
        assert blocked({**fallback,'privacy':{**fallback['privacy'],'face_detected':True}})
        assert blocked({**fallback,'privacy':{**fallback['privacy'],'original_frame_uploaded':True}})
        assert blocked({**fallback,'provenance':{}})
        assert not blocked({**fallback, 'provenance': dict(source='openai_compatible_vision', local_text_preserved=True)})
        assert blocked({**fallback, 'provenance': dict(source='unknown', local_text_preserved=True)})
        c.execute('UPDATE privacy_preference SET cloud_model_text_allowed=0 WHERE singleton_id=1')
        assert blocked(fallback)


def test_mixed_legacy_revision_is_recovered_when_another_item_is_already_in_question_bank(tmp_path):
    db,service=_service(tmp_path);service.start('study','start')
    page=split_page()
    raw='7. 计算 42÷7。'
    page['lines'].append(dict(text=raw,confidence=.98,box=[[90,850],[430,850],[430,885],[90,885]]))
    page['question_blocks'].append(dict(block_kind='question',text=raw,confidence=.98,
        bbox_xywh=[90,850,340,35],needs_manual_boundary_check=False,boundary_review_reasons=[]))
    seed_page(db,page)
    revision=service.record_revision('study','paper','sig','accept')
    assert sorted(q['number'] for q in revision['observed_questions'])==[6,7]
    with db.connect() as c:
        c.execute("DELETE FROM observed_question WHERE canonical_text LIKE '例6%'")
        c.execute('DELETE FROM observed_page_inventory_revision')
        c.execute('DELETE FROM observed_question_source_region')
        c.commit()
    for _ in range(2):
        DocumentMonitoringService(db)
        with db.connect() as c:
            assert c.execute('SELECT count(*) FROM observed_question_occurrence').fetchone()[0]==2
            assert c.execute('SELECT count(*) FROM observed_question_source_region').fetchone()[0]==2
            assert c.execute('SELECT max(occurrence_count) FROM observed_question').fetchone()[0]==1
            assert select_for_review(c,'child',revision['revision_id'],'paper','这题怎么办')[0]=='ambiguous'


def test_frozen_report_refuses_withdrawn_geometry_even_when_page_text_is_unchanged(tmp_path):
    from home_study_agent.daily_report_frozen_dependencies import build as freeze,valid
    from home_study_agent.daily_report_observation import _projection
    db,service=_service(tmp_path);service.start('study','begin')
    seed_page(db,split_page())
    rev=service.record_revision('study','paper','sig','accept')
    day=datetime.fromisoformat(rev['created_at']).astimezone(ZoneInfo('Asia/Shanghai')).date().isoformat()
    with db.connect() as c:
        c.execute('BEGIN')
        entries=freeze(c,'child',_projection(c,'child',day))
        assert {'question','question_region'}<={e[0] for e in entries}
        assert valid(c,'child',entries)
        c.execute("UPDATE ocr_job SET status='quarantined'");c.commit();c.execute('BEGIN')
        assert not valid(c,'child',entries)


def test_numbered_diagram_clarification_requires_same_page_evidence(tmp_path):
    from home_study_agent.observed_question_regions import clarification_for_review
    db, service = _service(tmp_path)
    service.start('study', 'begin')
    page = lane_page('diagram', ['例7根据图中的信息，要付多少钱？'], [(100,300,350,30)])['result']
    seed_page(db, page)
    revision = service.record_revision('study', 'paper', 'sig', 'accept')
    with db.connect() as c:
        params = (c, 'child', revision['revision_id'], 'paper')
        assert select_for_review(*params, '讲第七题') == ('unavailable', None)
        hint = clarification_for_review(*params, '讲第七题第二问', blocked=False)
        assert hint == {'number':7, 'part':2, 'example':False, 'reason':'diagram'}
        assert clarification_for_review(*params, '讲第七题和第八题', blocked=False) is None
        assert clarification_for_review(*params, '讲第七题', blocked=True)['reason'] == 'blocked'
        assert clarification_for_review(*params, '讲第八题', blocked=False)['reason'] == 'incomplete'
        assert clarification_for_review(c, 'other', *params[2:], '讲第七题', blocked=False)['reason'] == 'incomplete'
        c.execute("UPDATE ocr_job SET status='quarantined'")
        assert clarification_for_review(*params, '讲第七题', blocked=False)['reason'] == 'incomplete'


@pytest.mark.parametrize('text', ['第七题的答案是二', '第七题第二问等于十二', '第七题我先用一千除以时间',
    '第一题和第二题', '第七题第二问和第三问', '第七题，1000米用时5分钟怎么算？', '我选第二问', '清空第七题'])
def test_unbound_page_pointer_does_not_replace_an_answer_or_explicit_task(text):
    from home_study_agent.document_voice_question import unbound_request
    assert unbound_request(text) is None


def test_complete_ocr_never_supplies_a_diagram_or_resolves_a_second_heading_by_itself(tmp_path):
    from test_document_page_question_inventory import source
    from home_study_agent.observed_question_regions import clarification_for_review
    db, service = _service(tmp_path)
    service.start('study', 'begin')
    page = source('drawing', [('question', '7. 右图中两条平行线的距离是多少？', False),
                             ('question', '8. 买下图书需20元，付50元，应找回多少元？', False)])['result']
    seed_page(db, page)
    revision = service.record_revision('study', 'paper', 's1', 'start-first')
    with db.connect() as c:
        params = (c, 'child', revision['revision_id'], 'paper')
        assert select_for_review(*params, '讲第七题') == ('unavailable', None)
        assert clarification_for_review(*params, '讲第七题', blocked=False)['reason'] == 'diagram'
        assert select_for_review(*params, '讲第八题')[0] == 'selected'
        assert select_for_review(*params, '讲第八题第二问') == ('ambiguous', None)
        assert select_for_review(*params, '第八题和七题') == ('ambiguous', None)

    duplicate = split_page()
    duplicate['lines'][-1]['text'] = '例6另一道题只露出了开头'
    seed_page(db, duplicate, artifact='second', image=sha256(b'second photographed sheet').hexdigest())
    second = service.record_revision('study', 'second', 's2', 'start-second')
    with db.connect() as c:
        params = (c, 'child', second['revision_id'], 'second')
        assert select_for_review(*params, '讲第六题') == ('ambiguous', None)
        assert clarification_for_review(*params, '讲第六题', blocked=False)['reason'] == 'multiple'
