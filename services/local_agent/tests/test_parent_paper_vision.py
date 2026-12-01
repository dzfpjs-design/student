import json
import sqlite3
from copy import deepcopy

from home_study_agent.parent_paper_vision import add_paper_vision_readings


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
