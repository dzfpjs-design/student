"""HTTP preview captures and real registration. OCR readings and paper are synthetic."""
from home_study_agent.document_printed_history import _history_sources
from home_study_agent.local_ocr.cache_lifecycle import request_digest
from test_app import client_for
from test_document_ocr_preview import start_homework
from test_document_preview_accumulator import ANCHORS, HIDDEN_LEFT, HIDDEN_RIGHT, cpu_observations, upload


def test_registered_paper_survives_restart_but_not_an_intervening_revocation(tmp_path, cpu_observations):
    with client_for(tmp_path) as client:
        root, _, generation = start_homework(client)
        sid = root.split('/')[3]
        ids = []
        for index, line in enumerate([HIDDEN_LEFT, HIDDEN_RIGHT, HIDDEN_LEFT], 1):
            response, _ = upload(client, root + '/previews', generation, cpu_observations,
                                 ANCHORS + [line], index, action_id=f'history-capture-{index}')
            response.raise_for_status()
            ids.append(response.json()['preview_id'])

    with client_for(tmp_path) as restarted:
        db = restarted.app.state.document_monitoring.database
        with db.connect() as c:
            sources = list(_history_sources(c, 'child-primary-4', sid, [ids[0]]))
            assert [r['source_id'] for r in sources] == ids[1:]
            assert all(r['page_association'] == 'verified' for r in sources)
            c.execute("INSERT INTO ocr_request_tombstone VALUES (?,'deleted')",
                      (request_digest('document-preview:history-capture-2'),))
            c.commit()
        with db.connect() as c:
            assert not list(_history_sources(c, 'child-primary-4', sid, [ids[0]]))
            assert not list(_history_sources(c, 'child-primary-4', sid, [ids[2]]))
