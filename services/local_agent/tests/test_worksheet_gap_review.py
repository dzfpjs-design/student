"""End-to-end optical-gap receipts with controlled provider replies and no external network."""
import base64
import json

import httpx
import pytest

from home_study_agent import document_vision, worksheet_photo
from test_document_ocr_preview import start_homework
from test_document_vision_regions import cloud, parent, read
from test_visual_capture_producer import configure
from test_worksheet_photo_consent import app_options, client, status, toggle
from test_worksheet_photo_gaps import scene


class AlignedEngine:
    def __init__(self, value='2478/3=826'):
        self.value=value

    def recognize(self, image, route):
        return []

    def read_rectified_line(self, image):
        s = self.value
        return s, .98, list(range(len(s))), len(s)+1


@pytest.mark.parametrize('outcome', ['matches', 'infers', 'provider_fails', 'one_call_budget', 'new_private_text', 'no_optical_support'])
def test_isolated_row_independent_budget_replay_and_failure(tmp_path, monkeypatch, outcome):
    opts = app_options(tmp_path, document_vision_min_interval_seconds=0,
                       document_vision_daily_request_limit=1 if outcome=='one_call_budget' else 8)
    _, raw, local = scene('text')
    sheet = worksheet_photo.prepare(raw,local,(),'a'*64)
    gap, = sheet.isolated_gaps
    requests = []
    def provider(http_request):
        data = json.loads(http_request.content)['messages'][0]['content']
        jpeg = base64.b64decode(data[1]['image_url']['url'].split(',')[1])
        requests.append(jpeg)
        if jpeg==sheet.jpeg:
            body = cloud([read(i, '7x9=63' if r['role']=='unread' else r['local_text'])
                          for i,r in enumerate(sheet.rows,1)])
        else:
            assert jpeg==gap.jpeg and '只照抄' in data[0]['text']
            if outcome=='provider_fails':
                return httpx.Response(503)
            body = cloud([read(1, '7x9=63' if outcome=='infers' else '2478 / 3 = 826')])
        return httpx.Response(200,json={**body,'model':opts.document_vision_model})
    monkeypatch.setattr(document_vision,'_public_vision_peer',lambda url: url)
    with client(opts) as app:
        token = parent(app)
        assert app.put('/v1/parent/privacy',headers=token,json={'cloud_model_text_allowed':True}).is_success
        assert toggle(app,token,status(app,token),True).is_success
        route,db,generation = start_homework(app)
        configure(app)
        recognizer = app.app.state.local_ocr
        original = recognizer._process
        def recognize(*args,**kwargs):
            pipeline = original(*args,**kwargs)
            return {**pipeline, **local, 'quality':{**pipeline['quality'],**local['quality']}}
        monkeypatch.setattr(recognizer,'_process',recognize)
        service = app.app.state.document_vision
        service._transport = httpx.MockTransport(provider)
        local_value = {'new_private_text':'姓名张三','no_optical_support':''}.get(outcome,'2478/3=826')
        monkeypatch.setattr(service._gate,'ocr_engine',AlignedEngine(local_value))
        call=dict(expected_generation=generation,expected_lease_id='preview-lease',
                  image_base64=base64.b64encode(raw).decode(),client_action_id='independent-synthetic-ink')
        reply=app.post(route+'/previews',json=call)
        assert reply.is_success
        result=reply.json()['cloud_vision_fallback']
        assert result['status']=='needs_review' and not result['can_judge_correctness'] and not result['can_update_mastery']
        rows=result['region_review']['rows']
        assert all(row['reading']==row['local_text'] for row in rows if row['role']=='printed')
        new=rows[gap.slot-1]
        assert new['role']=='unread' and new['local_text']=='' and new['question_number'] is None
        if outcome=='matches':
            assert new['status']=='cloud_only' and new['reading']=='2478 / 3 = 826'
            assert new['reading_basis']=='isolated_photo_and_local_ink'
        else:
            assert new['status']=='unreadable' and new['reading']=='' and 'reading_basis' not in new
        count=1 if outcome in ('one_call_budget','new_private_text','no_optical_support') else 2
        assert len(requests)==count
        replay=app.post(route+'/previews',json=call).json()
        assert replay['cloud_vision_fallback']==result and len(requests)==count
        assert app.get(route+'/previews').json()['items'][0]['cloud_vision_fallback']==result
        with db.connect() as conn:
            entries=conn.execute('SELECT status,charged_tokens FROM document_vision_request ORDER BY created_at').fetchall()
            assert len(entries)==count and all(r['charged_tokens']>0 for r in entries)
            assert [r['status'] for r in entries]==(['succeeded','failed'] if outcome=='provider_fails' else ['succeeded']*count)


def test_real_optics_finds_the_synthetic_incorrect_equation(tmp_path):
    """Generated digits with fine broken strokes. No family pixels or paid API calls."""
    from pathlib import Path
    from home_study_agent.local_ocr.service import LocalOcrService, RapidOcrEngine
    from home_study_agent.worksheet_gap_review import local_reading
    raw=(Path(__file__).parent/'fixtures'/'synthetic-missed-pencil-line.png').read_bytes()
    ocr=LocalOcrService.default(tmp_path/'real-ocr.sqlite')
    if not ocr.engines[0].health()['ready']:
        pytest.skip('Offline RapidOCR models are unavailable')
    observed=ocr._process(raw,'cpu')
    sheet=worksheet_photo.prepare(raw,observed,(),'a'*64)
    assert sheet and sum(row['role']=='printed' for row in sheet.rows)==3
    work=[''.join(row['local_text'].split()) for row in sheet.rows if row['role']=='work']
    assert '12x5=60' in work
    if '7+2=18' in work:  # A future whole-page OCR may recover these fine strokes directly.
        assert not sheet.isolated_gaps
        return
    gap,=sheet.isolated_gaps
    source=sheet.rows[gap.slot-1]
    assert source['role']=='unread' and source['local_text']=='' and source['question_number'] is None
    assert local_reading(gap.jpeg,RapidOcrEngine())=='7+2=18'
