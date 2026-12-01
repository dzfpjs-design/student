"""Read one isolated strip independently of its problem, answer or neighboring handwriting."""
from hashlib import sha256
import json
import math

import cv2
import numpy as np

from . import document_vision_regions as regions


PROMPT = ('这是一行独立的作业笔迹。只照抄图片上看得清楚的字符，从左到右保留每个数字、'
          '符号和孩子写错的地方。不要计算或猜题，不要补全。请返回 JSON '
          '{"rows":[{"slot":1,"visibility":"readable","reading":"照抄的笔迹"}]}。'
          '有字符看不清时请用 visibility="unreadable"、reading=""。')


def local_reading(jpeg, engine):
    """Require consistent recognition and per-character alignments on two views of the same ink."""
    image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None or not 6 <= image.shape[0] <= 512 or not 10 <= image.shape[1] <= 4096:
        return None
    # Remove blank padding only. Preserve faint, wrong and crossed-out strokes.
    backdrop = np.quantile(image, .90)
    ink = image < backdrop - max(14, backdrop * .09)
    y, x = np.where(ink)
    if len(x) < 12 or not hasattr(engine, 'read_rectified_line'):
        return None
    crop = image[y.min():y.max()+1, x.min():x.max()+1]
    readings = []
    for view in (crop, cv2.morphologyEx(crop, cv2.MORPH_OPEN, np.ones((2,2),np.uint8))):
        contrast = cv2.normalize(view,None,0,255,cv2.NORM_MINMAX)
        padded = cv2.copyMakeBorder(contrast,3,3,5,5,cv2.BORDER_CONSTANT,value=255)
        rgb = cv2.cvtColor(padded,cv2.COLOR_GRAY2BGR)
        if not readings:
            engine.recognize(rgb, 'cpu')  # loads the installed offline recognizer when needed
        info = engine.read_rectified_line(rgb)
        if not info:
            return None
        text, confidence, columns, horizontal_steps = info
        value = regions.compact(text)
        if (not value or not .85 <= confidence <= 1 or len(columns)!=len(value)
                or not math.isfinite(horizontal_steps) or horizontal_steps<=0
                or not all(math.isfinite(a) and 0<=a<=horizontal_steps for a in columns)
                or any(b<=a for a,b in zip(columns,columns[1:]))):
            return None
        readings.append(value)
    return readings[0] if readings[0]==readings[1] else None


def merge_verified(service, image, *, parent_request, child, session, allowed, scope, still_allowed, names, main):
    """Main evidence is already durable. Reserve and settle each blind read independently."""
    from dataclasses import replace
    from .document_vision import DocumentVisionError, _reject_private_text
    def require_current():
        service._require_permission(child,session,allowed,homework_capture=scope)
        service._check_still_allowed(still_allowed)
    for gap in image.isolated_gaps:
        require_current()
        if not gap.jpeg or not 1 <= gap.slot <= len(image.rows):
            continue
        source = image.rows[gap.slot-1]
        if source['role']!='unread' or source['local_text']:
            continue
        if main['region_review']['rows'][gap.slot-1].get('reading_basis')=='isolated_photo_and_local_ink':
            continue
        # The full-page detector missed this region, so its privacy scan did too.
        # Preflight any newly legible characters before an outbound call. A view
        # with no independent optical support could never yield a verified result.
        try:
            with service._gate._lock:
                local=local_reading(gap.jpeg, service._gate.ocr_engine)
            if not local:
                continue
            _reject_private_text(local,names)
        except Exception:
            continue
        single = replace(image, jpeg=gap.jpeg, rows=(source,), isolated_gaps=())
        child_request = parent_request + ':gap' + str(gap.slot)
        digest = sha256(gap.jpeg + json.dumps([image.frame_sha256, image.source_ocr_sha256,
                                               source],sort_keys=True).encode()).hexdigest()
        try:
            settled = service._reserve(child,child_request,digest)
        except DocumentVisionError:
            # The main receipt must still reopen if this row is busy, over budget, or failed earlier.
            continue
        if settled is None:
            observed_tokens = 0
            try:
                require_current()
                body=service._request(single,before_send=require_current,isolated_gap=True)
                response=regions.parse(body,single,names,isolated_gap=True)
                observed_tokens=response.get('total_tokens') or 0
                if not service.settings.accepts_reported_model(body.get('model')):
                    raise DocumentVisionError('DOCUMENT_VISION_MODEL_UNAVAILABLE',diagnostic_stage='model_identity')
                cloud=response['region_review']['rows'][0]
                reading=''
                if cloud['status']=='cloud_only' and cloud['visibility']=='readable':
                    if local==regions.compact(cloud['reading']) and all(
                            local!=regions.compact(row['local_text']) for row in image.rows if row['local_text']):
                        reading=cloud['reading']
                settled={'reading':reading,'total_tokens':observed_tokens}
                service._finish(child,child_request,result=settled,session_id=session,allowed=allowed,
                                still_allowed=still_allowed,homework_capture=scope)
            except Exception as ex:
                error=ex if isinstance(ex,DocumentVisionError) else DocumentVisionError('DOCUMENT_VISION_REQUEST_FAILED')
                service._finish(child,child_request,error=error,observed_tokens=observed_tokens)
                require_current()
                continue
        if not settled.get('reading'):
            continue
        with service.database.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            service._require_permission(child,session,allowed,homework_capture=scope,connection=db)
            service._check_still_allowed(still_allowed)
            stored=db.execute("""SELECT result_json FROM document_vision_request
                WHERE child_id=? AND request_id=? AND status='succeeded'""",(child,parent_request)).fetchone()
            if not stored:
                continue
            current=json.loads(stored[0])
            review=current['region_review']
            if (review.get('source_frame_sha256')!=image.frame_sha256
                    or review.get('source_ocr_sha256')!=image.source_ocr_sha256
                    or len(review['rows'])!=len(image.rows)):
                continue
            row=review['rows'][gap.slot-1]
            if (row['role']!='unread' or row['local_text'] or row['prepared_region']!=source['prepared_region']):
                continue
            row.update(reading=settled['reading'],status='cloud_only',visibility='readable',
                       reading_basis='isolated_photo_and_local_ink',question_number=None,subject=None)
            db.execute('UPDATE document_vision_request SET result_json=? WHERE child_id=? AND request_id=?',
                       (json.dumps(current,ensure_ascii=False),child,parent_request))
            db.commit()
            main=current
    require_current()
    return main
