import json
import sqlite3
from copy import deepcopy
from hashlib import sha256

from home_study_agent.parent_paper_vision import add_paper_vision_readings


def test_cloud_only_ink_reopens_without_promoting_to_student_work(tmp_path):
    from home_study_agent.document_ocr_preview import DocumentOcrPreviewService
    from home_study_agent.worksheet_photo import GATE
    path=tmp_path/'receipt.db'
    frame='f'*64
    ocr={'text_geometry':{'frame_sha256':frame,'prepared_size':[650,450],'orientation_degrees':90}}
    source=json.dumps(ocr)
    coords={'x':64,'y':45,'width':150,'height':26}
    row=dict(role='unread',status='cloud_only',reading_basis='isolated_photo_and_local_ink',local_text='',reading='24×6=144',prepared_region=coords)
    photo=dict(privacy=dict(gate_version=GATE,uploaded='worksheet_photo_regions'),
               region_review=dict(source_frame_sha256=frame,source_ocr_sha256=sha256(source.encode()).hexdigest(),rows=[row]))
    db=sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE document_ocr_preview(preview_id,frame_sha256,child_id,session_id,client_action_id,monitor_generation,
            phase,text,question_count,frame_signature,page_draft_json,created_at);
        CREATE TABLE ocr_job(job_id,request_id,child_id,session_id,monitor_generation,image_hash,status,result_json,artifact_id);
        CREATE TABLE capture_artifact(artifact_id,details_json,child_id,session_id,status,artifact_type);
        CREATE TABLE document_vision_request(request_id,child_id,status,result_json,created_at);
    """)
    db.execute("INSERT INTO document_ocr_preview VALUES('p',?,'c','s','a',8,'homework_capture','',0,NULL,NULL,'today')",(frame,))
    db.execute("INSERT INTO ocr_job VALUES('job','document-preview:a','c','s',8,?,'completed',?,NULL)",(frame,source))
    db.execute("INSERT INTO document_vision_request VALUES('preview:p','c','succeeded',?,'today')",(json.dumps(photo),))
    db.commit();db.close()
    db=sqlite3.connect(path);db.row_factory=sqlite3.Row
    def read(child='c',session='s'):
        receipt={};add_paper_vision_readings(db,child,session,['p'],None,receipt)
        assert 'written_response_candidates' not in receipt and 'partial_questions' not in receipt
        return receipt.get('cloud_only_candidates',[])
    expected=dict(source_id='p',reading=row['reading'],prepared_region=coords)
    assert read()==[expected] and read(child='sibling')==read(session='different')==[]
    preview=db.execute('SELECT * FROM document_ocr_preview').fetchone()
    assert DocumentOcrPreviewService._readback(db,preview)['cloud_vision_fallback']==photo
    for bad in [dict(role='printed'),dict(status='agrees'),dict(local_text='preexisting'),
                dict(prepared_region=dict(coords,x=500)),dict(prepared_region=dict(coords,y=-1))]:
        altered=deepcopy(photo);altered['region_review']['rows'][0].update(bad)
        db.execute('UPDATE document_vision_request SET result_json=?',(json.dumps(altered),));assert read()==[]
    for purpose in ['gate','digest','frame']:
        altered=deepcopy(photo)
        if purpose=='gate':altered['privacy']['gate_version']='synthetic_other'
        else:altered['region_review']['source_ocr_sha256' if purpose=='digest' else 'source_frame_sha256']='a'*64
        db.execute('UPDATE document_vision_request SET result_json=?',(json.dumps(altered),));assert read()==[]
        if purpose!='gate': assert 'cloud_vision_fallback' not in DocumentOcrPreviewService._readback(db,preview)
    for old_status in ('cloud_only', 'unreadable'):
        legacy=deepcopy(photo)
        legacy['region_review']['rows'][0].pop('reading_basis')
        legacy['region_review']['rows'][0]['status']=old_status
        db.execute('UPDATE document_vision_request SET result_json=?',(json.dumps(legacy),))
        receipt={}
        add_paper_vision_readings(db,'c','s',['p'],None,receipt)
        assert receipt['unread_ink_regions']==[dict(source_id='p',prepared_region=coords,zone='上部')]
        assert 'cloud_only_candidates' not in receipt and row['reading'] not in str(receipt)
        displayed = DocumentOcrPreviewService._readback(db,preview)['cloud_vision_fallback']['region_review']['rows'][0]
        assert displayed['reading'] == '' and displayed['status'] == 'unreadable'
    db.close()


def test_cloud_readback_requires_matching_child_session_frame_text_and_unique_region():
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE document_ocr_preview(preview_id,frame_sha256,child_id,session_id);
        CREATE TABLE capture_artifact(artifact_id,details_json,child_id,session_id,status,artifact_type);
        CREATE TABLE document_vision_request(request_id,child_id,status,result_json);
        INSERT INTO document_ocr_preview VALUES('one',printf('%064d',1),'child','session');
    """)
    mark = dict(x=5,y=15,width=90,height=21)
    row = dict(role='work', local_text='91-35=55',reading='91+35=55',status='conflicts',prepared_region=mark)
    local = dict(text=row['local_text'],region=mark,region_source_id='one',number=1,review_required=True)
    original = dict(written_response_candidates=[local])
    ref = dict(region_review=dict(source_frame_sha256='1'.zfill(64),rows=[row]))
    def read(input_rows=original, session='session'):
        page = deepcopy(input_rows)
        add_paper_vision_readings(db,'child',session,['one'],None,page)
        return page['written_response_candidates']
    def put(child='child', receipt=ref):
        db.execute('delete from document_vision_request')
        db.execute('insert into document_vision_request values(?,?,?,?)',
                   ('preview:one:retry1',child,'succeeded',json.dumps(receipt)))
    put()
    result = read()[0]
    assert result['text']==row['local_text'] and result['number']==1 and result['review_required']
    assert result['cloud_readings']==[{'status':'conflicts','reading':'91+35=55'}]
    assert 'cloud_readings' not in read(session='another')[0]
    assert all('cloud_readings' not in item for item in read({'written_response_candidates':[local,dict(local)]}))
    for modified in [dict(local,region_source_id='other'),dict(local,text='91-37=55'),dict(local,region=dict(mark,y=80)),dict(local,region=dict(mark,width=30))]:
        assert 'cloud_readings' not in read({'written_response_candidates':[modified]})[0]
    put(child='other')
    assert 'cloud_readings' not in read()[0]
    put(receipt={'region_review':dict(ref['region_review'],source_frame_sha256='9'*64)})
    assert 'cloud_readings' not in read()[0]

    whole='12×3=36（支） 18+1=19（支）'
    crop=dict(mark,width=39)
    segment=dict(local,text='12×3=36(支)',region=crop,source_line_region=mark,region_scope='equation_crop',
                 binding_basis='same_frame_reread_segment',source_line_readings=[dict(line_index=4,text=whole)])
    batch=dict(row,line_index=4,local_text=whole,reading=whole,status='agrees')
    def contextual(items, update=None):
        record=dict(batch,**(update or {}))
        put(receipt=dict(region_review=dict(ref['region_review'],rows=[record])))
        return read({'written_response_candidates':items})
    exact=contextual([segment])[0]
    assert exact['cloud_readings']==[dict(status='agrees',reading='12×3=36（支）')]
    assert exact['source_line_cloud_readings']==[dict(status='agrees',reading=whole)]
    longer='12×3=36（支） 18+1=18（支）'
    mixed=contextual([segment],{'reading':longer,'status':'conflicts'})[0]
    assert mixed['source_line_cloud_readings'][0]['reading']==longer and 'cloud_readings' not in mixed
    assert mixed['number']==1 and mixed['text']==segment['text']
    lost=contextual([segment],{'reading':'','status':'unreadable'})[0]
    assert lost['source_line_cloud_readings']==[dict(status='unreadable',reading='')] and 'cloud_readings' not in lost
    for change in [dict(line_index=5),dict(prepared_region=dict(mark,y=55)),dict(local_text='别的算式')]:
        item=contextual([segment],change)[0]
        assert 'source_line_cloud_readings' not in item and 'cloud_readings' not in item
    second=dict(segment,region=dict(crop,x=54),text='18+1=19(支)')
    offset=contextual([dict(segment,region=dict(crop,x=54))])[0]
    assert 'cloud_readings' not in offset and offset['source_line_cloud_readings'][0]['reading']==whole
    for item in contextual([segment,second]):
        assert 'source_line_cloud_readings' not in item and 'cloud_readings' not in item
