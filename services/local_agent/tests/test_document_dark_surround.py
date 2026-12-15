"""Synthetic camera pixels. No real worksheet or model is needed."""
import cv2
import numpy as np
import pytest

from home_study_agent.local_media_ai import LocalMediaAI
from home_study_agent.local_ocr.service import _prepare_page


def sheet(*, desk=24, level=209, ink=84, blank=False):
    image = np.full((620,800,3),desk,np.uint8)
    image[102:518,100:701] = level
    if not blank:
        for i,text in enumerate(('1. How many identical squares?', '2. Divide the rectangle into 4 parts.',
                                  '3. Which shape has the greater area?')):
            cv2.putText(image,text,(137,190+88*i),cv2.FONT_HERSHEY_SIMPLEX,.8,(ink,)*3,2,cv2.LINE_AA)
    return image


def qualities(image):
    _, pipeline, _ = _prepare_page(image)
    capture = LocalMediaAI._image_quality(image)
    merged = LocalMediaAI._merge_ocr_quality(capture,pipeline)
    return pipeline,capture,merged


@pytest.mark.parametrize('kind',['plain','jpeg','large','skew','illuminated','pale_margin','enlarged_blur','black_ink'])
def test_four_inset_edges_prove_dark_pixels_are_outside_the_sheet(kind):
    image=sheet()
    if kind=='black_ink':
        image=sheet(desk=40,ink=0)
    elif kind=='jpeg':
        _,encoded=cv2.imencode('.jpg',image,[cv2.IMWRITE_JPEG_QUALITY,90])
        image=cv2.imdecode(encoded,cv2.IMREAD_COLOR)
    elif kind in ('large','enlarged_blur'):
        scale=2 if kind=='large' else 3
        image=cv2.resize(image,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    elif kind=='pale_margin':
        image[444:516,100:701]=255
    elif kind=='skew':
        image=cv2.warpPerspective(image,cv2.getPerspectiveTransform(
            np.float32([[100,102],[700,102],[700,517],[100,517]]),
            np.float32([[105,91],[728,110],[690,535],[86,490]])),(800,620),borderValue=(24,)*3)
    elif kind=='illuminated':
        image[102:518,100:184] = np.minimum(image[102:518,100:184],144)
    pipeline,capture,merged=qualities(image)
    if kind=='plain':
        assert pipeline['metrics']['page_ratio']==pytest.approx(.502,abs=.001)
        assert pipeline['metrics']['ink_contrast']==pytest.approx(125,abs=3)
        assert pipeline['metrics']['shadow_ratio']==pytest.approx(.4995,abs=.006)
    if kind=='pale_margin':
        assert pipeline['metrics']['glare_ratio']==pytest.approx(.087,abs=.001)
    if kind=='illuminated':
        assert pipeline['transforms']['illumination_compensated']
    assert pipeline['transforms']['perspective_correction']
    assert capture['metrics']['dark_ratio']>.38 and pipeline['metrics']['shadow_ratio']>.35
    for quality in (pipeline,capture,merged):
        assert quality['metrics']['dark_surround_proven'],quality['metrics']
        assert quality['metrics']['dark_outside_share']>.92
        assert quality['metrics']['page_dark_ratio']<.05
        if kind=='enlarged_blur':
            assert not quality['passed'] and quality['issues']==['blurred']
        else:
            assert quality['passed'] and not quality['issues']


@pytest.mark.parametrize('case',[
    'dim','dark_band','cut_corner','one_side','half_sheet','shadow_text','small_white_box',
    'white_box_inside_sheet','empty_outline','slim_shadow','dim_half',
    'hand','touching_edge','isolated_lit_region','blank','faint','glare',
])
def test_ambiguous_darkness_and_existing_quality_warnings_are_not_waived(case):
    image=sheet()
    if case=='dim':
        image=sheet(level=91,ink=16)
    elif case=='dim_half':
        image[102:518,100:410]=np.minimum(image[102:518,100:410],145)
    elif case=='slim_shadow':
        image[125:486,301:305]=22
    elif case=='empty_outline':
        image=sheet(blank=True)
        cv2.rectangle(image,(154,164),(640,447),(0,0,0),2)
    elif case=='dark_band':
        image[125:500,366:373]=18
    elif case=='cut_corner':
        cv2.fillConvexPoly(image,np.array([[99,101],[182,101],[99,192]],np.int32),(24,)*3)
    elif case=='one_side':
        image[102:518,100:320]=np.minimum(image[102:518,100:320],114)
    elif case=='half_sheet':
        image[:,:400]=20
    elif case=='shadow_text':
        # The apparent white page is the visible half of a larger page.
        cv2.putText(image,'286',(10,250),cv2.FONT_HERSHEY_SIMPLEX,.85,(4,4,4),2)
        cv2.putText(image,'135',(10,310),cv2.FONT_HERSHEY_SIMPLEX,.85,(4,4,4),2)
    elif case=='small_white_box':
        image[:]=20
        image[210:416,255:552]=236
        cv2.putText(image,'paper',(280,334),cv2.FONT_HERSHEY_SIMPLEX,1,(0,0,0),2)
    elif case=='white_box_inside_sheet':
        image[80:540,72:725]=244
        image[95:525,95:706]=18
        image[102:518,100:701]=sheet()[102:518,100:701]
    elif case=='hand':
        cv2.ellipse(image,(470,305),(100,75),0,0,360,(85,137,192),-1)
    elif case=='touching_edge':
        image=np.roll(image,-100,axis=1)
    elif case=='isolated_lit_region':
        image[552:596,90:390]=240
    elif case=='blank':
        image=sheet(blank=True)
    elif case=='faint':
        image=sheet(ink=195)
    elif case=='glare':
        image[140:310,278:383]=255
    pipeline,capture,merged=qualities(image)
    assert not merged['passed'],case
    assert merged['metrics']['dark_ratio']>.38
    if case=='hand':
        assert 'possible_hand_occlusion' in capture['issues'] and 'possible_hand_occlusion' in merged['issues']
    for quality in (pipeline,capture,merged):
        assert 'heavy_shadow' in quality['issues'], (case,quality['metrics'])
    if case=='blank':
        assert 'content_unverifiable' in merged['issues']
    if case=='glare':
        assert 'glare' in merged['issues']
    if case=='faint':
        assert 'low_contrast' in merged['issues']


@pytest.mark.parametrize('case', ['clear','low_reading','shadow','hand','formula','boundary'])
def test_original_ocr_score_and_review_reasons_survive_save_and_restart(tmp_path,case):
    import json
    from home_study_agent.database import Database
    from home_study_agent.document_monitoring import DocumentMonitoringService
    from test_document_monitoring import _service

    db,monitor=_service(tmp_path)
    monitor.start('study','start')
    image=sheet()
    if case=='shadow':
        image[117:501,400:427]=28
    elif case=='hand':
        cv2.ellipse(image,(470,305),(100,75),0,0,360,(85,137,192),-1)
    raw=cv2.imencode('.png',image)[1].tobytes()
    _,pipeline,_=_prepare_page(image)
    # Exercise the capture boundary with already issued formula/text warnings.
    existing={'formula':'formula_review_required','boundary':'question_boundary_review_required'}.get(case)
    if existing:
        pipeline['issues'].append(existing)
        pipeline['passed']=False
    score=.69 if case=='low_reading' else .93
    line=dict(text='1. How many identical squares?',confidence=score,box=[[37,66],[460,66],[460,92],[37,92]])
    media=LocalMediaAI(db,tmp_path,tmp_path/'no-models')
    artifact=media.ocr('study',raw,'frame',False,
                       prepared_result=dict(quality=pipeline,lines=[line],engine='synthetic-reading'))
    revision=monitor.record_revision('study',artifact['artifact_id'],'page','revision')
    warned=case not in ('clear','low_reading')
    assert artifact['status']==('quality_warning' if warned else 'completed')
    assert artifact['confidence']==(.49 if warned else score)
    assert revision['review_required']==(case!='clear')
    restored=Database(tmp_path/'study.db')
    prior=DocumentMonitoringService(restored).status('study')['latest_revision']
    assert prior['revision_id']==revision['revision_id']
    with restored.connect() as connection:
        row=connection.execute("SELECT details_json,confidence FROM capture_artifact WHERE artifact_id=?",
                               (artifact['artifact_id'],)).fetchone()
        details=json.loads(row[0])
        assert details['ocr_confidence']==score and row[1]==artifact['confidence']
        if existing:
            assert existing in details['quality']['issues']
        assert details['quality']['metrics']['dark_ratio']>.38
        assert details['quality']['pipeline_metrics']['shadow_ratio']>.35
