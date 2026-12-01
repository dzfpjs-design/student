"""Attach stored, source-bound regional vision readings to the parent paper receipt."""
import json
import math


def _covers(outer, inner):
    keys = ('x', 'y', 'width', 'height')
    try:
        x, y, w, h = (outer[k] for k in keys)
        a, b, u, v = (inner[k] for k in keys)
        if not all(type(n) in (float, int) and math.isfinite(n) for n in (x, y, w, h, a, b, u, v)):
            return False
        if min(w, h, u, v) <= 0:
            return False
        overlap = max(0, min(x+w, a+u)-max(x, a)) * max(0, min(y+h, b+v)-max(y, b))
        return overlap >= .85 * u*v
    except (KeyError, TypeError):
        return False


def _line_matches(item, row, role):
    local = ''.join(row['local_text'].split())
    region, observed = item.get('region'), row.get('prepared_region')
    if not local or not region or not observed:
        return False
    if role == 'printed':
        return local in ''.join(item['observed_text'].split()) and _covers(region, observed)
    texts = [item['text'], *(r['text'] for r in item.get('source_line_readings', []))]
    return (local in {''.join(s.split()) for s in texts}
            and _covers(observed, region) and _covers(region, observed))


def add_paper_vision_readings(db, child, session, selected, artifact_id, readings):
    """Never promote a readback into the child's answer, a grade, or a question assignment."""
    if not (readings.get('written_response_candidates') or readings.get('partial_questions')):
        return
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_vision_request'").fetchone():
        return
    results = db.execute("""WITH sources AS (
        SELECT preview_id id, 'preview:' || preview_id request, frame_sha256 sha FROM document_ocr_preview
        WHERE child_id=? AND session_id=? AND preview_id IN (SELECT value FROM json_each(?))
        UNION ALL SELECT artifact_id, 'artifact:' || artifact_id, json_extract(details_json,'$.local_pipeline.image_sha256')
        FROM capture_artifact WHERE child_id=? AND session_id=? AND artifact_id=? AND status='completed'
          AND artifact_type='document_ocr')
        SELECT s.id,s.sha,v.result_json FROM sources s JOIN document_vision_request v ON v.request_id IN (s.request, s.request||':retry1', s.request||':retry2')
        WHERE v.child_id=? AND v.status='succeeded' AND length(s.sha)=64 AND json_valid(v.result_json)""",
        (child, session, json.dumps(selected), child, session, artifact_id, child))
    for result in results:
        payload = json.loads(result['result_json'] or '{}')
        review = payload.get('region_review') if isinstance(payload, dict) else None
        if not isinstance(review, dict) or not isinstance(review.get('rows'), list) or review.get('source_frame_sha256') != result['sha']:
            continue
        unmatched_work = 0
        for row in review['rows']:
            if not isinstance(row, dict):
                continue
            role, status = row.get('role'), row.get('status')
            if (role not in ('work','printed') or status not in ('agrees','conflicts','partial','unreadable')
                    or not isinstance(row.get('local_text'), str) or not isinstance(row.get('reading'), (str, type(None)))):
                continue
            key = 'written_response_candidates' if role == 'work' else 'partial_questions'
            matches = [item for item in readings.get(key, []) if item.get('region_source_id') == result['id']
                       and _line_matches(item, row, role)]
            if len(matches) == 1:
                entry = {'status': status, 'reading': (row.get('reading') or '')[:500]}
                if entry not in matches[0].setdefault('cloud_readings', []):
                    matches[0]['cloud_readings'].append(entry)
            elif role == 'work':
                unmatched_work += 1
        if unmatched_work:
            readings.setdefault('unmatched_cloud_work', []).append({'source_id': result['id'], 'count': unmatched_work})
