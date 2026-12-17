from __future__ import annotations

from difflib import SequenceMatcher
import hashlib
import json
import math
import re
from typing import Any
from uuid import uuid4

from .database import Database
from .document_frame_state import DOCUMENT_FRAME_STATES, normalize_document_frame_state
from .repository import observation_pause_scope, utc_now


PREVIEW_SESSION_STATES = {"check_in", "classroom_recall", "homework_capture", "plan_review", "study"}
DOCUMENT_ANALYSIS_STATES = {"homework_capture", "plan_review", "study"}

# These FKs are individually valid even when an imported row points to the
# wrong child's artifact. Use the same ownership chain for reads and recovery.
_REVISION_SCOPE = """JOIN document_monitor_session m ON m.monitor_id=r.monitor_id
                        AND m.child_id=r.child_id AND m.session_id=r.session_id
                    JOIN daily_session s ON s.session_id=r.session_id AND s.child_id=r.child_id"""
_REVISION_ARTIFACT = """capture_artifact a ON a.artifact_id=r.artifact_id
                        AND a.child_id=r.child_id AND a.session_id=r.session_id
                        AND a.artifact_type='document_ocr' AND a.status IN ('completed','quality_warning')"""


class DocumentMonitorGenerationConflictError(ValueError):
    code = "DOCUMENT_MONITOR_GENERATION_CONFLICT"

    def __init__(self):
        super().__init__(self.code)


class DocumentMonitoringService:
    """Persists document-camera signals and references local OCR artifacts."""

    def __init__(self, database: Database):
        self.database = database
        with self.database.connect() as connection:
            from .document_monitoring_schema import ensure_document_monitor_parents
            ensure_document_monitor_parents(connection)
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS document_monitor_event (
                  event_id TEXT PRIMARY KEY,
                  monitor_id TEXT NOT NULL REFERENCES document_monitor_session(monitor_id) ON DELETE CASCADE,
                  child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                  session_id TEXT NOT NULL REFERENCES daily_session(session_id) ON DELETE CASCADE,
                  event_type TEXT NOT NULL,
                  confidence REAL NOT NULL,
                  metrics_json TEXT NOT NULL,
                  observed_at TEXT NOT NULL,
                  client_action_id TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS idx_document_monitor_event_session
                  ON document_monitor_event(session_id, observed_at DESC);
                CREATE INDEX IF NOT EXISTS idx_document_page_revision_session
                  ON document_page_revision(session_id, revision_index DESC);
                CREATE TABLE IF NOT EXISTS observed_question (
                  question_id TEXT PRIMARY KEY,
                  child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                  question_fingerprint TEXT NOT NULL,
                  canonical_text TEXT NOT NULL,
                  first_revision_id TEXT NOT NULL REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                  latest_revision_id TEXT NOT NULL REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                  latest_artifact_id TEXT NOT NULL REFERENCES capture_artifact(artifact_id) ON DELETE CASCADE,
                  occurrence_count INTEGER NOT NULL DEFAULT 1,
                  marked_review_count INTEGER NOT NULL DEFAULT 0,
                  mistake_candidate_id TEXT REFERENCES mistake_capture_candidate(candidate_id) ON DELETE SET NULL,
                  first_seen_at TEXT NOT NULL,
                  last_seen_at TEXT NOT NULL,
                  UNIQUE(child_id, question_fingerprint)
                );
                CREATE TABLE IF NOT EXISTS observed_question_occurrence (
                  occurrence_id TEXT PRIMARY KEY,
                  question_id TEXT NOT NULL REFERENCES observed_question(question_id) ON DELETE CASCADE,
                  child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                  revision_id TEXT NOT NULL REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                  artifact_id TEXT NOT NULL REFERENCES capture_artifact(artifact_id) ON DELETE CASCADE,
                  confidence REAL NOT NULL,
                  marked_for_review INTEGER NOT NULL DEFAULT 0,
                  observed_at TEXT NOT NULL,
                  UNIQUE(question_id, revision_id)
                );
                CREATE INDEX IF NOT EXISTS idx_observed_question_child
                  ON observed_question(child_id, last_seen_at DESC);
                CREATE INDEX IF NOT EXISTS idx_observed_question_occurrence_revision
                  ON observed_question_occurrence(revision_id);
                CREATE TABLE IF NOT EXISTS document_inline_answer_projection (
                  revision_id TEXT PRIMARY KEY REFERENCES document_page_revision(revision_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS observed_answer_evidence (
                  visual_answer_evidence_id TEXT PRIMARY KEY,
                  occurrence_id TEXT NOT NULL UNIQUE REFERENCES observed_question_occurrence(occurrence_id) ON DELETE CASCADE,
                  question_id TEXT NOT NULL REFERENCES observed_question(question_id) ON DELETE CASCADE,
                  child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                  session_id TEXT NOT NULL REFERENCES daily_session(session_id) ON DELETE CASCADE,
                  revision_id TEXT NOT NULL REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                  artifact_id TEXT NOT NULL REFERENCES capture_artifact(artifact_id) ON DELETE CASCADE,
                  answer_text TEXT NOT NULL,
                  grading_marks_json TEXT NOT NULL,
                  evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('handwritten','grading_mark','mixed')),
                  evidence_json TEXT NOT NULL,
                  correctness REAL CHECK(correctness IS NULL),
                  scoring_status TEXT NOT NULL CHECK(scoring_status='unverified'),
                  hint_level INTEGER CHECK(hint_level IS NULL),
                  independent INTEGER CHECK(independent IS NULL),
                  elapsed_seconds INTEGER CHECK(elapsed_seconds IS NULL),
                  confidence REAL NOT NULL CHECK(confidence>=0 AND confidence<=1),
                  cloud_transmission_allowed INTEGER NOT NULL DEFAULT 0 CHECK(cloud_transmission_allowed=0),
                  observed_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_observed_answer_evidence_child
                  ON observed_answer_evidence(child_id, observed_at DESC);
                CREATE TRIGGER IF NOT EXISTS observed_answer_evidence_no_update
                BEFORE UPDATE ON observed_answer_evidence
                BEGIN SELECT RAISE(ABORT, 'immutable observed answer evidence'); END;
                CREATE TABLE IF NOT EXISTS document_monitor_request (
                  client_action_id TEXT PRIMARY KEY,
                  monitor_id TEXT NOT NULL REFERENCES document_monitor_session(monitor_id) ON DELETE CASCADE,
                  child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                  session_id TEXT NOT NULL REFERENCES daily_session(session_id) ON DELETE CASCADE,
                  operation TEXT NOT NULL CHECK(operation IN ('event','revision')),
                  request_sha256 TEXT NOT NULL,
                  event_id TEXT REFERENCES document_monitor_event(event_id) ON DELETE CASCADE,
                  revision_id TEXT REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                  CHECK((operation='event' AND event_id IS NOT NULL AND revision_id IS NULL)
                     OR (operation='revision' AND revision_id IS NOT NULL AND event_id IS NULL))
                );
                """
            )
            monitor_columns = {row['name'] for row in connection.execute('PRAGMA table_info(document_monitor_session)')}
            if not {'generation', 'generation_started_at'} <= monitor_columns:
                raise ValueError('DOCUMENT_MONITOR_MIGRATION_REQUIRED')
            revision_columns = {
                row["name"] for row in connection.execute("PRAGMA table_info(document_page_revision)")
            }
            if "study_signal_json" not in revision_columns:
                raise ValueError('DOCUMENT_MONITOR_MIGRATION_REQUIRED')
            from .answer_attempt_ledger import ensure_visual_promotion_schema
            ensure_visual_promotion_schema(connection)
            from .observed_question_regions import ensure_schema
            ensure_schema(connection)
            self._backfill_question_observations(connection)
            connection.commit()

    @staticmethod
    def _backfill_question_observations(connection: Any) -> None:
        """Idempotently migrate previously accepted OCR revisions into the question bank.

        A page that is still under the camera may keep the same content signature
        for hours.  Waiting for a changed page would therefore strand every
        revision accepted before the question-bank tables were introduced.
        Reconsider incomplete occurrences using the same evidence and dedupe
        rules as a newly accepted revision.
        """
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_artifact'"
        ).fetchone():
            return
        rows = connection.execute(
            f"""SELECT r.revision_id,r.created_at,r.content_sha256,
                      a.artifact_id,a.child_id,a.session_id,a.extracted_text,
                      a.confidence,a.details_json,a.status
               FROM document_page_revision AS r {_REVISION_SCOPE} JOIN {_REVISION_ARTIFACT}
               WHERE NOT EXISTS (
                       SELECT 1 FROM observed_question_occurrence AS occurrence
                       WHERE occurrence.revision_id=r.revision_id
                     )
                  OR (NOT EXISTS (
                        SELECT 1 FROM observed_answer_evidence AS answer
                        WHERE answer.revision_id=r.revision_id
                      ) AND (
                        a.details_json LIKE '%handwritten%'
                        OR a.details_json LIKE '%grading_mark%'
                        OR a.details_json LIKE '%wrong_question_candidates%'
                      ))
                  OR (a.details_json LIKE '%text_geometry%' AND NOT EXISTS (
                        SELECT 1 FROM observed_page_inventory_revision p WHERE p.revision_id=r.revision_id))
               ORDER BY r.created_at,r.revision_index"""
        ).fetchall()
        for row in rows:
            if not DocumentMonitoringService._accepted_text_matches(row):
                continue
            DocumentMonitoringService._record_question_observations(
                connection, row, row["revision_id"], row["created_at"], legacy=True
            )
        DocumentMonitoringService._backfill_inline_answers(connection)

    @staticmethod
    def _backfill_inline_answers(connection):
        """Only supplement existing occurrences backed by the original successful OCR receipt."""
        from .observed_question_regions import locally_restricted, printed_word_key
        pending = connection.execute('''SELECT r.revision_id FROM document_page_revision r WHERE NOT EXISTS (
            SELECT 1 FROM document_inline_answer_projection p WHERE p.revision_id=r.revision_id)''').fetchall()
        if not pending:
            return
        tables = {r[0] for r in connection.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('ocr_review_item','ocr_review_event','document_vision_request')")}
        for (revision_id,) in pending:
            if not connection.execute('INSERT OR IGNORE INTO document_inline_answer_projection VALUES(?)',
                                      (revision_id,)).rowcount or 'document_vision_request' not in tables:
                continue
            row = connection.execute(f'''SELECT a.*,r.content_sha256,r.created_at AS accepted_at,v.result_json
                FROM document_page_revision r {_REVISION_SCOPE} JOIN {_REVISION_ARTIFACT}
                JOIN document_vision_request v ON v.child_id=a.child_id AND v.request_id='artifact:'||a.artifact_id
                    AND v.status='succeeded'
                WHERE r.revision_id=?
                    AND NOT EXISTS (SELECT 1 FROM deletion_job d WHERE d.child_id=r.child_id
                        AND d.target_id=r.artifact_id AND d.target_type IN ('capture_artifact','capture_artifact_raw_media'))''',
                (revision_id,)).fetchone()
            if not row or not DocumentMonitoringService._accepted_text_matches(row):
                continue
            if 'ocr_review_item' in tables and connection.execute('''SELECT 1 FROM ocr_review_item
                    WHERE artifact_id=? AND child_id=? AND status IN ('confirmed','skipped') LIMIT 1''',
                    (row['artifact_id'], row['child_id'])).fetchone():
                continue
            if 'ocr_review_event' in tables and connection.execute('''SELECT 1 FROM ocr_review_event
                    WHERE artifact_id=? AND event_type != 'prepared' LIMIT 1''',(row['artifact_id'],)).fetchone():
                continue
            try:
                details = json.loads(row['details_json'])
                receipt = json.loads(row['result_json'])
            except (ValueError, TypeError):
                continue
            if (not isinstance(details,dict) or locally_restricted(details) or not isinstance(receipt,dict)
                    or details.get('cloud_vision_fallback') != receipt):
                continue
            cloud_blocks = DocumentMonitoringService._cloud_question_blocks(details)
            pipeline = details.get('local_pipeline')
            local_blocks = pipeline.get('question_blocks') if isinstance(pipeline,dict) else None
            local_blocks = local_blocks if isinstance(local_blocks,list) else []
            answers = DocumentMonitoringService._unique_cloud_answers(cloud_blocks, local_blocks)
            for occurrence in connection.execute('''SELECT o.occurrence_id,o.question_id,q.canonical_text
                    FROM observed_question_occurrence o JOIN observed_question q ON q.question_id=o.question_id
                    AND q.child_id=o.child_id WHERE o.revision_id=? AND o.artifact_id=? AND o.child_id=?
                    AND NOT EXISTS (SELECT 1 FROM observed_answer_evidence e WHERE e.occurrence_id=o.occurrence_id)''',
                    (revision_id, row['artifact_id'], row['child_id'])):
                evidence = answers.get(printed_word_key(occurrence['canonical_text']))
                if evidence:
                    DocumentMonitoringService._record_answer_evidence(connection, occurrence_id=occurrence['occurrence_id'],
                        question_id=occurrence['question_id'], artifact=row, revision_id=revision_id,
                        answer_evidence=evidence, now=row['accepted_at'])

    def start(self, session_id: str, client_action_id: str) -> dict:
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # Keep the physical document-camera preview available throughout an
            # active daily session. OCR and evidence writes remain protected by
            # _active_study_session/_active_monitor, so opening the preview
            # during check-in cannot create learning conclusions prematurely.
            session = self._active_session(session_id, connection)
            existing = connection.execute(
                "SELECT monitor_id,child_id,status,pause_origin FROM document_monitor_session WHERE session_id=?", (session_id,)
            ).fetchone()
            if existing:
                if existing["child_id"] != session["child_id"]:
                    raise ValueError("document monitor session ownership mismatch")
                # A delayed /start must never undo a newer manual pause. Only
                # /resume or a verified new desktop launch can lift this pause.
                if existing["status"] == "paused" and existing["pause_origin"] in {"document_control", "privacy"}:
                    raise ValueError("DOCUMENT_MONITOR_PAUSED")
                connection.execute(
                    """UPDATE document_monitor_session SET status='active',ended_at=NULL,pause_origin=NULL,
                       updated_at=?,generation_started_at=?,generation=generation+1 WHERE monitor_id=?""",
                    (now, now, existing["monitor_id"]),
                )
                monitor_id = existing["monitor_id"]
            else:
                monitor_id = str(uuid4())
                connection.execute(
                    """INSERT INTO document_monitor_session(
                         monitor_id,child_id,session_id,status,started_at,updated_at,generation_started_at
                       ) VALUES(?,?,?,'active',?,?,?)""",
                    (monitor_id, session["child_id"], session_id, now, now, now),
                )
            connection.commit()
        return self.status(session_id)

    def pause(self, session_id: str, client_action_id: str, *, from_control: bool = False) -> dict:
        return self._set_status(session_id, "paused", False, from_control=from_control)

    def resume(self, session_id: str, client_action_id: str) -> dict:
        return self._set_status(session_id, "active", False)

    def stop(self, session_id: str, client_action_id: str) -> dict:
        return self._set_status(session_id, "stopped", True)

    def record_event(
        self,
        session_id: str,
        event_type: str,
        confidence: float,
        metrics: dict[str, Any],
        client_action_id: str,
        observed_at: str | None = None,
    ) -> dict:
        frame_state = normalize_document_frame_state(event_type)
        if frame_state not in DOCUMENT_FRAME_STATES:
            raise ValueError("unsupported document monitor event")
        if not math.isfinite(confidence) or confidence < 0 or confidence > 1:
            raise ValueError("invalid document monitor confidence")
        sanitized_metrics = self._metrics(metrics)
        payload = {
            "event_type": event_type, "confidence": float(confidence),
            "metrics": metrics, "observed_at": observed_at,
        }
        request_hash = self._request_hash(client_action_id, payload)
        # Keep the original request digest. An upgraded client can retry the
        # same action using the new spelling only if every other field matches.
        alternate_hash = None
        if frame_state == "scene_motion":
            alias = "writing" if event_type == "scene_motion" else "scene_motion"
            alternate_hash = self._request_hash(client_action_id, {**payload, "event_type": alias})
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            monitor = self._active_monitor(connection, session_id)
            recorded_id = self._replayed_request(connection, monitor, client_action_id, "event", request_hash, alternate_hash)
            if recorded_id:
                return self._event(connection, recorded_id)
            replay = connection.execute(
                "SELECT * FROM document_monitor_event WHERE client_action_id=?", (client_action_id,)
            ).fetchone()
            if replay:
                if (replay["session_id"] != session_id or replay["child_id"] != monitor["child_id"]
                        or replay["monitor_id"] != monitor["monitor_id"]
                        or normalize_document_frame_state(replay["event_type"]) != frame_state
                        or replay["confidence"] != confidence
                        or json.loads(replay["metrics_json"]) != sanitized_metrics
                        or (observed_at is not None and replay["observed_at"] != observed_at)):
                    raise ValueError("document monitor action payload conflict")
                self._record_request(connection, monitor, client_action_id, "event", request_hash, replay["event_id"])
                connection.commit()
                return self._event(connection, replay["event_id"])
            event_id = str(uuid4())
            now = observed_at or utc_now()
            connection.execute(
                """INSERT INTO document_monitor_event(
                     event_id,monitor_id,child_id,session_id,event_type,confidence,
                     metrics_json,observed_at,client_action_id
                   ) VALUES(?,?,?,?,?,?,?,?,?)""",
                (event_id, monitor["monitor_id"], monitor["child_id"], session_id,
                 frame_state, confidence, json.dumps(sanitized_metrics, ensure_ascii=False), now, client_action_id),
            )
            connection.execute(
                "UPDATE document_monitor_session SET current_state=?,updated_at=? WHERE monitor_id=?",
                (frame_state, now, monitor["monitor_id"]),
            )
            self._record_request(connection, monitor, client_action_id, "event", request_hash, event_id)
            connection.commit()
            return self._event(connection, event_id)

    def record_revision(
        self, session_id: str, artifact_id: str, content_signature: str, client_action_id: str,
        *, expected_generation: int | None = None, expected_phase: str | None = None, _before_record=None, _on_recorded=None,
    ) -> dict:
        if not content_signature or len(content_signature) > 512:
            raise ValueError("invalid document content signature")
        payload = {
            "artifact_id": artifact_id, "content_signature": content_signature,
        }
        if expected_generation is not None:
            payload["expected_generation"] = expected_generation
        request_hash = self._request_hash(client_action_id, payload)
        # An HTTP traceback can keep a failed crop statement alive beyond
        # connection.close(). End the write transaction explicitly before
        # closing so a retry or clean shutdown can take the writer lock.
        with self.database.connect(rollback_on_error=True) as connection:
            connection.execute("BEGIN IMMEDIATE")
            monitor = self._active_monitor(connection, session_id)
            if _before_record is not None:
                _before_record(connection)
            if expected_phase and self._active_study_session(session_id, connection)['state'] != expected_phase:
                raise ValueError('document observation phase changed')
            # The OCR caller captures this epoch before starting work. Validate
            # inside the write transaction, including retries of a saved result.
            if expected_generation is not None and (
                type(expected_generation) is not int or expected_generation < 0
                or monitor["generation"] != expected_generation
            ):
                raise DocumentMonitorGenerationConflictError()
            recorded_id = self._replayed_request(connection, monitor, client_action_id, "revision", request_hash)
            if recorded_id:
                result = self._revision(connection, recorded_id)
                if (result['monitor_id'] != monitor['monitor_id'] or result['artifact_id'] != artifact_id
                        or result['content_signature'] != content_signature):
                    raise ValueError("document monitor action payload conflict")
                if _on_recorded is not None:
                    _on_recorded(connection, result)
                connection.commit()
                return result
            replay = connection.execute(
                "SELECT * FROM document_page_revision WHERE client_action_id=?", (client_action_id,)
            ).fetchone()
            if replay:
                if (replay["session_id"] != session_id or replay["child_id"] != monitor["child_id"]
                        or replay["monitor_id"] != monitor["monitor_id"]
                        or replay["artifact_id"] != artifact_id or replay["content_signature"] != content_signature):
                    raise ValueError("document monitor action payload conflict")
                self._record_request(connection, monitor, client_action_id, "revision", request_hash, replay["revision_id"])
                result = self._revision(connection, replay["revision_id"])
                if _on_recorded is not None:
                    _on_recorded(connection, result)
                connection.commit()
                return result
            artifact = connection.execute(
                """SELECT artifact_id,child_id,session_id,artifact_type,extracted_text,confidence,status,details_json
                   FROM capture_artifact WHERE artifact_id=?""",
                (artifact_id,),
            ).fetchone()
            if not artifact or artifact["session_id"] != session_id or artifact["child_id"] != monitor["child_id"] or artifact["artifact_type"] != "document_ocr":
                raise ValueError("OCR artifact does not belong to this document monitor")
            if artifact["status"] not in {"completed", "quality_warning"}:
                raise ValueError("OCR artifact is not complete")
            duplicate = connection.execute(
                "SELECT * FROM document_page_revision WHERE artifact_id=?", (artifact_id,)
            ).fetchone()
            if duplicate:
                if (duplicate["monitor_id"] != monitor["monitor_id"] or duplicate["session_id"] != session_id
                        or duplicate["child_id"] != monitor["child_id"]
                        or duplicate["content_signature"] != content_signature):
                    raise ValueError("document revision artifact payload conflict")
                # Bind the alternate action ID too, so it cannot later identify another page.
                self._record_request(connection, monitor, client_action_id, "revision", request_hash, duplicate["revision_id"])
                result = self._revision(connection, duplicate["revision_id"])
                if _on_recorded is not None:
                    _on_recorded(connection, result)
                connection.commit()
                return result
            previous = connection.execute(
                f"""SELECT r.revision_id,r.revision_index,r.created_at,r.change_summary_json,
                          r.child_id,r.session_id,r.content_sha256,a.artifact_id,a.extracted_text,a.details_json
                   FROM document_page_revision r LEFT JOIN {_REVISION_ARTIFACT}
                   WHERE r.monitor_id=? ORDER BY r.revision_index DESC LIMIT 1""",
                (monitor["monitor_id"],),
            ).fetchone()
            next_index = previous['revision_index'] + 1 if previous else 1
            from .observed_question_regions import locally_restricted
            # A broken reference must not leak text through the next page's removed lines.
            if previous and (previous['child_id'] != monitor['child_id'] or previous['session_id'] != session_id
                             or not previous['artifact_id'] or not self._accepted_text_matches(previous)
                             or locally_restricted(previous['details_json'])):
                previous = None
            current_text = self._normalized_text(artifact["extracted_text"] or "")
            previous_text = self._normalized_text((previous["extracted_text"] or "") if previous else "")
            change_summary = self._change_summary(previous_text, current_text)
            revision_id = str(uuid4())
            now = utc_now()
            confidence = float(artifact["confidence"] or 0)
            # High character confidence cannot repair a cropped margin,
            # uncertain orientation or shadow over a line of handwriting.
            review_required = (artifact["status"] == "quality_warning" or confidence < .75
                               or locally_restricted(artifact['details_json']))
            study_signal = self._study_signal(
                connection,
                monitor["monitor_id"],
                previous,
                change_summary,
                confidence,
                review_required,
                now,
            )
            connection.execute(
                """INSERT INTO document_page_revision(
                     revision_id,monitor_id,child_id,session_id,artifact_id,revision_index,
                     content_signature,content_sha256,previous_revision_id,change_summary_json,
                     ocr_confidence,review_required,study_signal_json,created_at,client_action_id
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (revision_id, monitor["monitor_id"], monitor["child_id"], session_id, artifact_id,
                 next_index, content_signature,
                 hashlib.sha256(current_text.encode("utf-8")).hexdigest(),
                 previous["revision_id"] if previous else None,
                 json.dumps(change_summary, ensure_ascii=False), confidence, int(review_required),
                 json.dumps(study_signal, ensure_ascii=False), now,
                client_action_id),
            )
            self._record_question_observations(connection, artifact, revision_id, now)
            connection.execute('INSERT INTO document_inline_answer_projection VALUES(?)',(revision_id,))
            connection.execute(
                "UPDATE document_monitor_session SET current_state='stable',updated_at=? WHERE monitor_id=?",
                (now, monitor["monitor_id"]),
            )
            self._record_request(connection, monitor, client_action_id, "revision", request_hash, revision_id)
            result = self._revision(connection, revision_id)
            if _on_recorded is not None:
                _on_recorded(connection, result)
            connection.commit()
            return result

    def capture_scope(self, session_id: str, phase=None, generation=None) -> tuple[str, int]:
        """Validate the live owner, lease and generation without projecting page history."""
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            monitor = self._active_monitor(connection, session_id)
            current_phase = self._active_study_session(session_id, connection)["state"]
            if phase is not None and current_phase != phase:
                raise ValueError("document observation phase changed")
            if generation is not None and monitor["generation"] != generation:
                raise ValueError("document observation was superseded")
            return current_phase, monitor["generation"]

    def status(self, session_id: str) -> dict:
        with self.database.connect() as connection:
            connection.execute("BEGIN")
            monitor = connection.execute(
                """SELECT m.* FROM document_monitor_session m JOIN daily_session s
                   ON s.session_id=m.session_id AND s.child_id=m.child_id WHERE m.session_id=?""", (session_id,)
            ).fetchone()
            if not monitor:
                return {"status": "not_started", "session_id": session_id, "generation": 0, "latest_event": None, "latest_revision": None}
            latest_event = connection.execute(
                "SELECT event_id FROM document_monitor_event WHERE monitor_id=? ORDER BY observed_at DESC LIMIT 1",
                (monitor["monitor_id"],),
            ).fetchone()
            latest_revision = connection.execute(
                "SELECT revision_id,child_id,session_id FROM document_page_revision WHERE monitor_id=? ORDER BY revision_index DESC LIMIT 1",
                (monitor["monitor_id"],),
            ).fetchone()
            if latest_revision and (latest_revision['child_id'] != monitor['child_id']
                                    or latest_revision['session_id'] != session_id):
                latest_revision = None
            cloud_image_calls = 0
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_vision_request'"
            ).fetchone():
                # Parse each session artifact once. A correlated EXISTS used to
                # rescan the entire OCR history for each cloud request.
                cloud_image_calls = connection.execute(
                    """SELECT COUNT(*) FROM document_vision_request AS request
                       WHERE request.child_id=? AND request.status IN ('reserved','succeeded','failed')
                         AND request.request_id IN (
                           SELECT json_extract(
                               CASE WHEN json_valid(artifact.details_json)
                                    THEN artifact.details_json ELSE '{}' END,
                               '$.cloud_vision_fallback.request_id'
                             )
                           FROM capture_artifact AS artifact
                           WHERE artifact.session_id=? AND artifact.child_id=?
                         )""",
                    (monitor["child_id"], session_id, monitor["child_id"]),
                ).fetchone()[0]
            return {
                **dict(monitor),
                "current_state": normalize_document_frame_state(monitor["current_state"]),
                "latest_event": self._event(connection, latest_event["event_id"]) if latest_event else None,
                "latest_revision": self._revision(connection, latest_revision["revision_id"]) if latest_revision else None,
                "raw_frames_stored": False,
                "cloud_image_calls": cloud_image_calls,
            }

    def _set_status(self, session_id: str, status: str, ended: bool, *, from_control: bool = False) -> dict:
        now = utc_now()
        with self.database.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if from_control and status == 'paused':
                # A child can pause while the initial status request is still
                # pending. Persist that choice without ever opening a device.
                session = self._active_session(session_id, connection)
                connection.execute("""INSERT INTO document_monitor_session
                    (monitor_id,child_id,session_id,status,started_at,updated_at,generation_started_at,pause_origin)
                    VALUES(?,?,?,'paused',?,?,?,'document_control')
                    ON CONFLICT(session_id) DO NOTHING""",
                    (str(uuid4()), session['child_id'], session_id, now, now, now))
            monitor = self._monitor(connection, session_id)
            if from_control and session["child_id"] != monitor["child_id"]:
                raise ValueError("document monitor session ownership mismatch")
            if status == "active":
                session = self._active_session(session_id, connection)
                if monitor["child_id"] != session["child_id"]:
                    raise ValueError("document monitor session ownership mismatch")
            if monitor["status"] != status:
                connection.execute(
                    """UPDATE document_monitor_session SET status=?,updated_at=?,ended_at=?,generation_started_at=?,pause_origin=?,
                       generation=generation+1 WHERE monitor_id=?""",
                    (status, now, now if ended else None, now, "document_control" if from_control else None,
                     monitor["monitor_id"]),
                )
            connection.commit()
        return self.status(session_id)

    def _active_session(self, session_id: str, connection: Any = None) -> Any:
        if connection is None:
            with self.database.connect() as opened:
                return self._active_session(session_id, opened)
        session = connection.execute(
            "SELECT session_id,child_id,status,state,ended_at,observation_status FROM daily_session WHERE session_id=?", (session_id,)
        ).fetchone()
        if (not session or session["status"] != "active" or session["state"] not in PREVIEW_SESSION_STATES
                or session["ended_at"] is not None):
            raise ValueError("document preview requires an active study session workflow")
        if session['observation_status'] != 'enabled' and observation_pause_scope(connection, session_id) != 'camera':
            raise ValueError('全局隐私暂停中，请家长解除后再读取作业。')
        return session

    def _active_study_session(self, session_id: str, connection: Any = None) -> Any:
        if connection is None:
            with self.database.connect() as opened:
                return self._active_study_session(session_id, opened)
        session = connection.execute(
            "SELECT session_id,child_id,status,state,ended_at,observation_status FROM daily_session WHERE session_id=?", (session_id,)
        ).fetchone()
        if not session or session["status"] != "active" or session["state"] not in DOCUMENT_ANALYSIS_STATES or session["ended_at"] is not None:
            raise ValueError("document monitoring requires an active study session")
        if session['observation_status'] != 'enabled' and observation_pause_scope(connection, session_id) != 'camera':
            raise ValueError('全局隐私暂停中，请家长解除后再读取作业。')
        return session

    def _active_monitor(self, connection: Any, session_id: str) -> Any:
        session = self._active_study_session(session_id, connection)
        if session['state'] != 'study':
            allowed = connection.execute('''SELECT 1 FROM daily_session s JOIN sensor_lease l ON l.session_id=s.session_id
                WHERE s.session_id=? AND s.child_id=? AND s.observation_status='enabled'
                AND l.device_type='document_camera' AND l.status='active' AND julianday(l.expires_at)>julianday('now') LIMIT 1''',
                (session_id, session['child_id'])).fetchone()
            if not allowed:
                raise ValueError('document camera authorization or lease unavailable')
        monitor = self._monitor(connection, session_id)
        if monitor["child_id"] != session["child_id"]:
            raise ValueError("document monitor session ownership mismatch")
        if monitor["status"] != "active":
            raise ValueError("document monitor is not active")
        return monitor

    @staticmethod
    def _request_hash(client_action_id: str, payload: dict[str, Any]) -> str:
        if not isinstance(client_action_id, str) or not client_action_id.strip() or len(client_action_id) > 200:
            raise ValueError("invalid document monitor action ID")
        try:
            serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError):
            raise ValueError("invalid document monitor request payload") from None
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    @staticmethod
    def _replayed_request(connection: Any, monitor: Any, action_id: str, operation: str,
                          request_hash: str, alternate_hash: str | None = None) -> str | None:
        row = connection.execute(
            "SELECT * FROM document_monitor_request WHERE client_action_id=?", (action_id,)
        ).fetchone()
        if row:
            if (row["session_id"] != monitor["session_id"] or row["child_id"] != monitor["child_id"]
                    or row["monitor_id"] != monitor["monitor_id"] or row["operation"] != operation
                    or row["request_sha256"] not in (request_hash, alternate_hash)):
                raise ValueError("document monitor action payload conflict")
            return row["event_id"] if operation == "event" else row["revision_id"]
        other_table = "document_page_revision" if operation == "event" else "document_monitor_event"
        if connection.execute(f"SELECT 1 FROM {other_table} WHERE client_action_id=?", (action_id,)).fetchone():
            raise ValueError("document monitor action payload conflict")
        return None

    @staticmethod
    def _record_request(connection: Any, monitor: Any, action_id: str, operation: str, request_hash: str, result_id: str) -> None:
        connection.execute("""INSERT INTO document_monitor_request
            (client_action_id,monitor_id,child_id,session_id,operation,request_sha256,event_id,revision_id)
            VALUES (?,?,?,?,?,?,?,?)""", (
            action_id, monitor["monitor_id"], monitor["child_id"], monitor["session_id"], operation, request_hash,
            result_id if operation == "event" else None, result_id if operation == "revision" else None,
        ))

    @staticmethod
    def _monitor(connection: Any, session_id: str) -> Any:
        monitor = connection.execute(
            "SELECT * FROM document_monitor_session WHERE session_id=?", (session_id,)
        ).fetchone()
        if not monitor:
            raise ValueError("document monitor has not started")
        return monitor

    @staticmethod
    def _metrics(metrics: dict[str, Any]) -> dict[str, Any]:
        allowed = {"motion_score", "skin_ratio", "paper_ratio", "brightness", "contrast", "raw_frame_stored", "capture_reason"}
        result = {key: value for key, value in metrics.items() if key in allowed and isinstance(value, (str, int, float, bool))}
        result["raw_frame_stored"] = False
        return result

    @staticmethod
    def _normalized_text(text: str) -> str:
        return "\n".join(line.strip() for line in text.splitlines() if line.strip())[:12000]

    @staticmethod
    def _accepted_text_matches(row: Any) -> bool:
        text = row["extracted_text"]
        if text is not None and not isinstance(text, str):
            return False
        normalized = DocumentMonitoringService._normalized_text(text or "")
        return hashlib.sha256(normalized.encode()).hexdigest() == row["content_sha256"]

    @staticmethod
    def _question_fingerprint(text: str) -> str:
        compact = re.sub(r"\s+", "", text).casefold()
        return hashlib.sha256(compact.encode("utf-8")).hexdigest()

    @staticmethod
    def _cloud_question_blocks(details: dict[str, Any], *, legacy=False) -> list[dict[str, Any]]:
        """Group grounded cloud OCR blocks into complete numbered questions.

        The cloud path only receives the privacy-gated binary page region.  Its
        result remains unverified evidence and is never sufficient for mastery,
        but it is materially safer than turning unreadable local OCR fragments
        into invented questions.
        """
        cloud = details.get("cloud_vision_fallback")
        if not isinstance(cloud, dict) or cloud.get("status") not in {"succeeded", "needs_review"}:
            return []
        privacy = cloud.get("privacy")
        if not isinstance(privacy, dict) or privacy.get("original_frame_uploaded") is not False:
            return []
        blocks = cloud.get("blocks")
        if not isinstance(blocks, list):
            return []
        from .document_answer_regions import grouped_answer_regions
        from .mistake_capture import QUESTION_MARKER

        grouped = []
        for _, region in grouped_answer_regions(blocks, QUESTION_MARKER, inline=not legacy):
            printed = [item for item in region if item.get('source') in (None, 'printed')]
            answers = [item for item in region if item.get('source') in ('handwritten', 'grading_mark')]
            text = "\n".join(DocumentMonitoringService._normalized_text(item['text']) for item in printed)
            if len(text) < 4:
                continue
            confidences = [float(item['confidence']) for item in region
                           if type(item.get('confidence')) in (float, int) and math.isfinite(item['confidence'])]
            grouped.append({'text': text, 'block_kind': 'question', 'needs_manual_boundary_check': True,
                            'confidence': min(confidences) if confidences else 0., 'source_kind': 'cloud_binary_page_ocr',
                            'answer_evidence': answers})
        return grouped

    @staticmethod
    def _answer_evidence(items: Any) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return []
        result = []
        for item in items:
            if not isinstance(item, dict) or item.get("source") not in {"handwritten", "grading_mark"}:
                continue
            text = DocumentMonitoringService._normalized_text(str(item.get("text") or ""))[:500]
            confidence = item.get("confidence")
            if not text or not isinstance(confidence, (int, float)) or not math.isfinite(confidence):
                continue
            clean = {
                "source": item["source"], "text": text,
                "confidence": round(min(1.0, max(0.0, float(confidence))), 4),
            }
            bbox = item.get("bbox")
            if (isinstance(bbox, list) and len(bbox) == 4
                    and all(isinstance(value, (int, float)) and math.isfinite(value) for value in bbox)):
                clean["bbox"] = [round(float(value), 6) for value in bbox]
            result.append(clean)
        return result[:12]

    @staticmethod
    def _record_answer_evidence(
        connection: Any, *, occurrence_id: str, question_id: str, artifact: Any,
        revision_id: str, answer_evidence: list[dict[str, Any]], now: str,
    ) -> None:
        evidence = DocumentMonitoringService._answer_evidence(answer_evidence)
        if not evidence:
            return
        handwritten = [item["text"] for item in evidence if item["source"] == "handwritten"]
        grading = [item["text"] for item in evidence if item["source"] == "grading_mark"]
        kind = "mixed" if handwritten and grading else ("handwritten" if handwritten else "grading_mark")
        connection.execute(
            """INSERT OR IGNORE INTO observed_answer_evidence(
                 visual_answer_evidence_id,occurrence_id,question_id,child_id,session_id,
                 revision_id,artifact_id,answer_text,grading_marks_json,evidence_kind,
                 evidence_json,correctness,scoring_status,hint_level,independent,
                 elapsed_seconds,confidence,cloud_transmission_allowed,observed_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,'unverified',NULL,NULL,NULL,?,0,?)""",
            (str(uuid4()), occurrence_id, question_id, artifact["child_id"], artifact["session_id"],
             revision_id, artifact["artifact_id"], "\n".join(handwritten)[:4000],
             json.dumps(grading, ensure_ascii=False), kind,
             json.dumps(evidence, ensure_ascii=False, sort_keys=True),
             min(item["confidence"] for item in evidence), now),
        )

    @staticmethod
    def _unique_cloud_answers(cloud_blocks, local_blocks):
        from .observed_question_regions import printed_word_key
        cloud_answers = {}
        for item in cloud_blocks:
            key = printed_word_key(item['text'])
            cloud_answers[key] = None if key in cloud_answers else item['answer_evidence']
        local_keys = set()
        for item in local_blocks:
            if isinstance(item,dict):
                key = printed_word_key(str(item.get('text') or ''))
                if key in local_keys:
                    cloud_answers.pop(key, None)
                local_keys.add(key)
        return cloud_answers

    @staticmethod
    def _strict_answer_disputed(details, facts, cloud_answers):
        """A cross and a confident OCR score cannot settle two readings of this same answer."""
        from .document_page_question_inventory import _box, _line_box, _near
        from .observed_question_regions import printed_word_key

        key = printed_word_key(facts['question_text'])
        if key in cloud_answers:
            remote = cloud_answers[key]
            if remote is None:  # repeated printed stem, no unique association
                return True
            ink = [item['text'] for item in DocumentMonitoringService._answer_evidence(remote)
                   if item['source'] == 'handwritten']
            if ink and (len(ink) != 1 or printed_word_key(re.sub(r'^[=＝]\s*', '', ink[0]))
                        != printed_word_key(facts['answer_text'])):
                return True
        crop = _box(facts.get('crop_bbox_xywh'))
        if not crop:
            return True
        for line in details.get('lines') or []:
            if (isinstance(line, dict) and any(line.get(k) for k in
                    ('local_reread_conflict', 'notation_reread', 'operator_reread')) and _near(_line_box(line), crop)):
                return True
        fallback = details.get('cloud_vision_fallback')
        review = fallback.get('region_review') if isinstance(fallback, dict) else None
        if not isinstance(review, dict):
            return False
        frame = details.get('monitor_frame_sha256')
        if not frame or frame != review.get('source_frame_sha256'):
            return True
        for row in review.get('rows') or []:
            if (not isinstance(row, dict) or row.get('role') not in ('work', 'printed')
                    or not (row.get('status') == 'conflicts' or row.get('local_disputed'))):
                continue
            region = row.get('prepared_region')
            box = _box([region.get(k) for k in ('x', 'y', 'width', 'height')]) if isinstance(region, dict) else None
            if not box or _near(box, crop):
                return True
        return False

    @staticmethod
    def _record_question_observations(connection: Any, artifact: Any, revision_id: str, now: str, *, legacy=False) -> None:
        """Persist complete local question blocks and queue marked ones once.

        The scoring and crop publication step runs as part of the accepting
        revision transaction. A mark without bound answer facts stays in review.
        """
        from .mistake_capture import MistakeCaptureService

        try:
            details = json.loads(artifact["details_json"] or "{}")
        except (TypeError, ValueError):
            return
        # A candidate includes pixels from older instants. Neither normal
        # processing nor restart/backfill may turn it into question evidence.
        from .observed_question_regions import locally_restricted
        if locally_restricted(details) or (isinstance(details, dict) and details.get('monitor_capture_kind') == 'multiframe_candidate'):
            return
        pipeline = details.get("local_pipeline") if isinstance(details, dict) else None
        blocks = pipeline.get("question_blocks") if isinstance(pipeline, dict) else None
        blocks = blocks if isinstance(blocks, list) else []
        candidates = []
        local_engine = pipeline.get("engine") if isinstance(pipeline, dict) else None
        local_route = pipeline.get("route") if isinstance(pipeline, dict) else None
        strict_facts = {}
        strict_stems = set()
        ambiguous_stems = set()
        corrections = {}
        orientation = ((pipeline.get('quality') or {}).get('orientation_evidence') or {}) if isinstance(pipeline, dict) else {}
        strict_source = artifact['status'] == 'completed' and orientation.get('ambiguous') is False
        for mark in (pipeline.get("correction_mark_candidates") or []) if isinstance(pipeline, dict) else []:
            if not isinstance(mark, dict) or mark.get("mark_kind") != "cross_like":
                continue
            key = DocumentMonitoringService._normalized_text(str(mark.get("text") or ""))
            corrections[key] = mark
            facts = mark.get("strict_capture_facts")
            if (strict_source and not mark.get("needs_manual_boundary_check", True) and isinstance(facts, dict)
                    and isinstance(facts.get("question_text"), str) and isinstance(facts.get("answer_text"), str)
                    and type(facts.get("confidence")) in (int, float) and .90 <= facts["confidence"] <= 1):
                stem = DocumentMonitoringService._question_fingerprint(facts['question_text'])
                if stem in strict_stems:
                    ambiguous_stems.add(stem)
                strict_stems.add(stem)
                strict_facts[key] = facts
        for block in blocks:
            if not isinstance(block, dict):
                continue
            key = DocumentMonitoringService._normalized_text(str(block.get("text") or ""))
            if block.get("needs_manual_boundary_check", True):
                if key in corrections:
                    candidates.append({**block, "source_kind": "local_ocr"})
                continue
            is_current = block.get("block_kind") == "question"
            bbox = block.get("bbox_xywh")
            is_legacy_rapidocr = (
                "block_kind" not in block
                and local_engine == "rapidocr-onnx"
                and local_route == "cpu"
                and isinstance(block.get("line_count"), int)
                and block["line_count"] > 0
                and isinstance(bbox, list)
                and len(bbox) >= 4
                and all(isinstance(value, (int, float)) and math.isfinite(value) for value in bbox[:4])
            )
            if is_current or is_legacy_rapidocr:
                candidates.append({
                    **block,
                    "source_kind": "local_ocr",
                    "question_block_schema": (
                        "rapidocr_question_block_v1" if is_legacy_rapidocr else "current"
                    ),
                })
        from .observed_question_regions import printed_word_key, projected_questions
        proofs = projected_questions(connection, revision_id, artifact["artifact_id"], artifact["child_id"]) if (
            isinstance(pipeline, dict) and pipeline.get('text_geometry')) else {}
        if isinstance(pipeline, dict) and pipeline.get('text_geometry'):
            connection.execute('INSERT OR IGNORE INTO observed_page_inventory_revision(revision_id) VALUES(?)',(revision_id,))
        for reconstructed, proof in proofs.items():
            candidates.append(dict(text=reconstructed,source_kind='located_question',
                                   confidence=proof['confidence']))
        cloud_blocks = DocumentMonitoringService._cloud_question_blocks(details, legacy=legacy)
        candidates.extend(cloud_blocks)
        if not candidates:
            return
        page_text = DocumentMonitoringService._normalized_text(str(artifact["extracted_text"] or ""))
        # Preserve boundaries within digit strings and case-sensitive symbols.
        # Only join sources on a complete printed stem in this one artifact.
        comparable_answers = DocumentMonitoringService._unique_cloud_answers(cloud_blocks, blocks)
        cloud_answers = {} if legacy else comparable_answers
        marked = {
            DocumentMonitoringService._normalized_text(item["question_text"])
            for item in MistakeCaptureService._marked_wrong_questions(details)
        }
        marked_evidence = {
            DocumentMonitoringService._normalized_text(item["question_text"]): [{
                "source": "grading_mark",
                "text": str(item.get("mark_kind") or "visible_mark"),
                "confidence": item.get("confidence", 0.0),
            }]
            for item in MistakeCaptureService._marked_wrong_questions(details)
        }
        recorded_fingerprints: set[str] = set()
        for index, block in enumerate(candidates):
            question_text = DocumentMonitoringService._normalized_text(str(block.get("text") or ""))
            if len(question_text) < 2:
                continue
            if block.get("source_kind") == "local_ocr" and question_text not in page_text:
                continue
            source_text = question_text
            facts = strict_facts.get(source_text) if block.get("source_kind") == "local_ocr" else None
            if facts:
                question_text = DocumentMonitoringService._normalized_text(facts["question_text"])
            elif block.get("printed_question_text") and block.get("source_kind") == "local_ocr":
                from .local_ocr.written_responses import verified_prompt
                prompt = verified_prompt(block)
                if prompt:
                    question_text = DocumentMonitoringService._normalized_text(prompt)
            confidence = block.get("confidence")
            confidence = float(confidence) if isinstance(confidence, (int, float)) and math.isfinite(confidence) else 0.0
            confidence = round(min(1.0, max(0.0, confidence)), 4)
            fingerprint = DocumentMonitoringService._question_fingerprint(question_text)
            if fingerprint in recorded_fingerprints:
                continue
            recorded_fingerprints.add(fingerprint)
            existing = connection.execute(
                "SELECT * FROM observed_question WHERE child_id=? AND question_fingerprint=?",
                (artifact["child_id"], fingerprint),
            ).fetchone()
            question_id = existing["question_id"] if existing else str(uuid4())
            is_marked = block.get("source_kind") != "located_question" and (source_text in marked or source_text in corrections)
            if not existing:
                connection.execute(
                    """INSERT INTO observed_question(
                         question_id,child_id,question_fingerprint,canonical_text,
                         first_revision_id,latest_revision_id,latest_artifact_id,
                         occurrence_count,marked_review_count,first_seen_at,last_seen_at
                       ) VALUES(?,?,?,?,?,?,?,0,0,?,?)""",
                    (question_id, artifact["child_id"], fingerprint, question_text,
                     revision_id, revision_id, artifact["artifact_id"], now, now),
                )
            occurrence_id = str(uuid4())
            inserted = connection.execute(
                """INSERT OR IGNORE INTO observed_question_occurrence(
                     occurrence_id,question_id,child_id,revision_id,artifact_id,
                     confidence,marked_for_review,observed_at
                   ) VALUES(?,?,?,?,?,?,?,?)""",
                (occurrence_id, question_id, artifact["child_id"], revision_id,
                 artifact["artifact_id"], confidence, int(is_marked), now),
            ).rowcount
            if inserted:
                connection.execute(
                    """UPDATE observed_question SET latest_revision_id=?,latest_artifact_id=?,
                         occurrence_count=occurrence_count+1,
                         marked_review_count=marked_review_count+?,last_seen_at=?
                       WHERE question_id=?""",
                    (revision_id, artifact["artifact_id"], int(is_marked), now, question_id),
                )
            else:
                recorded = connection.execute(
                    """SELECT occurrence_id FROM observed_question_occurrence
                       WHERE question_id=? AND revision_id=? AND child_id=?""",
                    (question_id, revision_id, artifact["child_id"]),
                ).fetchone()
                if not recorded:
                    continue
                occurrence_id = recorded["occurrence_id"]
            proof = proofs.get(question_text)
            if proof:
                connection.execute("INSERT OR IGNORE INTO observed_question_source_region VALUES(?,?)",
                                   (occurrence_id,json.dumps(proof,ensure_ascii=False,allow_nan=False)))
            answer_evidence = list(block.get("answer_evidence") or []) if legacy or block['source_kind'] == 'local_ocr' else []
            if facts:
                answer_evidence.extend([
                    {"source": "handwritten", "text": facts["answer_text"], "confidence": facts["confidence"]},
                    {"source": "grading_mark", "text": "cross_like", "confidence": facts["confidence"],
                     "bbox": facts.get("mark_bbox_xywh")},
                ])
            elif block['source_kind'] != 'located_question':
                answer_evidence.extend(marked_evidence.get(source_text, []))
            # Local and remote readings share a single immutable occurrence.
            # A local printed stem can acquire a missing *unverified* answer;
            # a competing remote reading never replaces an existing local role.
            roles = {item['source'] for item in DocumentMonitoringService._answer_evidence(answer_evidence)}
            answer_evidence.extend(item for item in (cloud_answers.get(printed_word_key(question_text)) or [])
                                   if item['source'] not in roles)
            disputed = bool(facts and (fingerprint in ambiguous_stems
                                      or DocumentMonitoringService._strict_answer_disputed(details, facts, comparable_answers)))
            if disputed:
                # Keep the mark for review. No guessed answer can become an
                # automatic score, graph link, or an independent retest.
                answer_evidence = [item for item in answer_evidence
                                   if isinstance(item, dict) and item.get('source') == 'grading_mark']
            DocumentMonitoringService._record_answer_evidence(
                connection, occurrence_id=occurrence_id, question_id=question_id,
                artifact=artifact, revision_id=revision_id,
                answer_evidence=answer_evidence, now=now,
            )
            if not is_marked:
                continue
            linked = connection.execute(
                "SELECT mistake_candidate_id FROM observed_question WHERE question_id=?",
                (question_id,),
            ).fetchone()[0]
            if linked:
                continue
            equivalent_fingerprints = {fingerprint, DocumentMonitoringService._question_fingerprint(source_text)}
            duplicate = next((row for row in connection.execute(
                "SELECT candidate_id,question_text FROM mistake_capture_candidate WHERE child_id=?",
                (artifact["child_id"],),
            ).fetchall() if DocumentMonitoringService._question_fingerprint(row["question_text"]) in equivalent_fingerprints), None)
            candidate_id = duplicate["candidate_id"] if duplicate else str(uuid4())
            if not duplicate:
                bbox = facts.get("crop_bbox_xywh") if facts else block.get("bbox_xywh")
                region = dict(zip(("x", "y", "width", "height"), bbox[:4])) if (
                    isinstance(bbox, list) and len(bbox) >= 4
                    and all(isinstance(value, (int, float)) and math.isfinite(value) for value in bbox[:4])
                ) else None
                connection.execute(
                    """INSERT INTO mistake_capture_candidate(
                         candidate_id,artifact_id,child_id,question_index,question_text,
                         region_json,confidence,status,created_at,updated_at
                       ) VALUES(?,?,?,?,?,?,?,'pending',?,?)""",
                    (candidate_id, artifact["artifact_id"], artifact["child_id"], index,
                     question_text, json.dumps(region, ensure_ascii=False) if region else None,
                     min(confidence, .69) if block.get("needs_manual_boundary_check") else confidence, now, now),
                )
                connection.execute(
                    """INSERT INTO mistake_capture_candidate_event(
                         event_id,candidate_id,child_id,event_type,payload_json,created_at,client_action_id
                       ) VALUES(?,?,?,'prepared',?,?,?)""",
                    (str(uuid4()), candidate_id, artifact["child_id"],
                     json.dumps({"question_text": question_text, "source": "continuous_document_monitor",
                                 **({"review_reason": "conflicting_answer_readings"} if disputed else {}),
                                 "correctness": "unverified_mark_for_review"}, ensure_ascii=False),
                     now, f"auto-marked:{revision_id}:{fingerprint[:16]}"),
                )
            connection.execute(
                "UPDATE observed_question SET mistake_candidate_id=? WHERE question_id=?",
                (candidate_id, question_id),
            )

    @staticmethod
    def _change_summary(previous: str, current: str) -> dict:
        previous_lines = previous.splitlines()
        current_lines = current.splitlines()
        matcher = SequenceMatcher(None, previous_lines, current_lines, autojunk=False)
        added: list[str] = []
        removed: list[str] = []
        for tag, left_start, left_end, right_start, right_end in matcher.get_opcodes():
            if tag in {"insert", "replace"}:
                added.extend(current_lines[right_start:right_end])
            if tag in {"delete", "replace"}:
                removed.extend(previous_lines[left_start:left_end])
        return {
            "similarity": round(matcher.ratio(), 4),
            "added_lines": added[:20],
            "removed_lines": removed[:20],
            "changed": previous != current,
        }

    @staticmethod
    def _study_signal(
        connection: Any,
        monitor_id: str,
        previous: Any,
        change_summary: dict[str, Any],
        confidence: float,
        review_required: bool,
        observed_at: str,
    ) -> dict[str, Any]:
        if review_required:
            return {
                "kind": "needs_review",
                "confidence": confidence,
                "may_prompt_child": False,
                "reason": "OCR或公式手写证据不足，不能判断学习进展。",
            }
        if not previous:
            return {
                "kind": "baseline",
                "confidence": confidence,
                "may_prompt_child": False,
                "reason": "已建立本页基线，尚无前后变化可比较。",
            }
        if change_summary["changed"]:
            return {
                "kind": "progress_observed",
                "confidence": confidence,
                "may_prompt_child": False,
                "reason": "页面文字发生变化，只记录可观察进展，不判断正误。",
            }
        # OCR revisions are isolated observations.  Their timestamps cannot
        # establish that a page remained visible, much less that a child was
        # stuck: the camera may have been paused, blocked, or off in between.
        # Do not turn the gap into a duration or a behavioral intervention.
        return {
            "kind": "observation_incomplete",
            "confidence": confidence,
            "may_prompt_child": False,
            "reason": "两次识别未发现可靠文字变化；无法确认期间页面持续可见或孩子是否需要帮助。",
        }

    @staticmethod
    def _event(connection: Any, event_id: str) -> dict:
        row = connection.execute("SELECT * FROM document_monitor_event WHERE event_id=?", (event_id,)).fetchone()
        result = dict(row)
        result["event_type"] = normalize_document_frame_state(result["event_type"])
        result["metrics"] = json.loads(result.pop("metrics_json"))
        return result

    @staticmethod
    def _revision(connection: Any, revision_id: str) -> dict:
        row = connection.execute(
            f"""SELECT r.*,a.extracted_text,a.details_json AS artifact_details,
                      a.local_path AS artifact_local_path,a.artifact_id AS linked_artifact
               FROM document_page_revision r {_REVISION_SCOPE}
               LEFT JOIN {_REVISION_ARTIFACT} WHERE r.revision_id=?""",
            (revision_id,),
        ).fetchone()
        if not row:
            raise ValueError("document revision ownership mismatch")
        result = dict(row)
        from .mistake_capture import MistakeCaptureService
        details = result.pop('artifact_details')
        artifact_local_path = result.pop('artifact_local_path')
        result['observation_counts_verified'] = bool(result.pop('linked_artifact')) and (
            DocumentMonitoringService._accepted_text_matches(result))
        if not result['observation_counts_verified']:
            # Keep the revision receipt recoverable without displaying the
            # wrong text, even indirectly through old diffs or image links.
            result.pop('change_summary_json')
            result.pop('study_signal_json')
            result.update(extracted_text='', observed_questions=[], observed_question_count=0,
                          marked_question_count=0, observed_answer_evidence_count=0,
                          observed_handwritten_question_count=0, queued_mistake_candidate_count=0,
                          auto_saved_mistakes=[], review_required=True, raw_image_transmitted=False,
                          change_summary=DocumentMonitoringService._change_summary('', ''),
                          study_signal=dict(kind='needs_review', may_prompt_child=False, confidence=0,
                                            reason='原页与保存记录不一致，请重新核对。'))
            return result
        # A marker only routes a local confirmation; it never proves an error.
        try:
            details = json.loads(details or '{}')
        except (ValueError, TypeError):
            details = {}
        page_source = details.get('page_source') if isinstance(details, dict) else None
        if isinstance(page_source, dict):
            allowed = {
                key: page_source[key] for key in (
                    'version', 'status', 'sha256', 'byte_length', 'media_type', 'encrypted',
                    'local_only', 'cloud_transmission_allowed', 'retention_reason'
                ) if key in page_source
            }
            if not artifact_local_path:
                allowed['status'] = 'deleted'
            result['page_source'] = allowed
        text = DocumentMonitoringService._normalized_text(result['extracted_text'] or '')
        from .textbook_content import textbook_content
        book = textbook_content(text)
        if book:
            result['textbook'] = book
        from .observed_question_regions import locally_restricted
        if locally_restricted(details):
            # Preserve the locally readable page even when replaying a receipt
            # created before the restriction. Never infer questions or progress.
            result.pop('change_summary_json')
            result.pop('study_signal_json')
            result.update(observed_questions=[], observed_question_count=0,
                          marked_question_count=0, observed_answer_evidence_count=0,
                          observed_handwritten_question_count=0, queued_mistake_candidate_count=0,
                          auto_saved_mistakes=[], paper_work_readings=[], paper_inventory=None,
                          review_required=True, raw_image_transmitted=False,
                          change_summary=DocumentMonitoringService._change_summary('', ''),
                          study_signal=dict(kind='needs_review', may_prompt_child=False, confidence=0,
                                            reason='纸面倾斜，文字已保存在本机，题目和书写位置待核对。'))
            return result
        try:
            candidates = MistakeCaptureService._marked_wrong_questions(details) if isinstance(details, dict) else []
        except (ValueError, TypeError, OverflowError):
            candidates = []
        result['marked_question_count'] = sum(
            DocumentMonitoringService._normalized_text(item['question_text']) in text for item in candidates)
        from .observed_question_regions import verified_sheet
        bound, visible, readings, review = verified_sheet(
            connection, revision_id, result['artifact_id'], result['child_id'])
        result['paper_work_readings'] = readings
        # One occurrence per (question, revision) and at most one immutable
        # evidence row per occurrence. Two lines of writing still mean one
        # question. A grading mark by itself never counts as handwriting.
        rows = connection.execute(
            """SELECT o.occurrence_id,o.marked_for_review,q.question_fingerprint,q.canonical_text,
                      candidate.status,e.evidence_kind,e.answer_text
               FROM observed_question_occurrence o
               JOIN observed_question q ON q.question_id=o.question_id AND q.child_id=o.child_id
               LEFT JOIN mistake_capture_candidate candidate ON candidate.candidate_id=q.mistake_candidate_id
                    AND candidate.child_id=o.child_id
               LEFT JOIN observed_answer_evidence e ON e.occurrence_id=o.occurrence_id
                    AND e.question_id=o.question_id AND e.revision_id=o.revision_id
                    AND e.child_id=o.child_id AND e.artifact_id=o.artifact_id AND e.session_id=?
               WHERE o.revision_id=? AND o.child_id=? AND o.artifact_id=?""",
            (result['session_id'], revision_id, result['child_id'], result['artifact_id']),
        )
        observed = [r for r in rows
                    if (r['occurrence_id'] not in bound or r['occurrence_id'] in visible)
                    and isinstance(r['canonical_text'], str)
                    and DocumentMonitoringService._question_fingerprint(r['canonical_text']) == r['question_fingerprint']]
        result['observed_questions'] = sorted(visible.values(), key=lambda item: (
            item['number'] is None, item['number'] or 0, item['region']['xyxy'][1]))
        result['observed_question_count'] = len(observed)
        result['marked_question_count'] = max(result['marked_question_count'], sum(r['marked_for_review'] == 1 for r in observed))
        result['queued_mistake_candidate_count'] = sum(r['status'] == 'pending' for r in observed)
        result['observed_answer_evidence_count'] = sum(r['evidence_kind'] is not None for r in observed)
        handwriting = [
            r for r in observed if
            r['evidence_kind'] in ('handwritten', 'mixed') and isinstance(r['answer_text'], str)
            and bool(r['answer_text'].strip())]
        result['observed_handwritten_question_count'] = len(handwriting)
        # Historical occurrences include generic OCR blocks. Only a matching
        # printed region is suitable for the child's "how many questions" UI.
        if review is not None:
            result['paper_inventory'] = dict(**review, located_questions=len(visible),
                located_handwriting=sum(r['occurrence_id'] in visible for r in handwriting))
            if isinstance(details, dict) and isinstance(details.get('monitor_paper_window'), dict):
                from .document_work_alignment import formal_suggestion
                match = formal_suggestion(connection, result['child_id'], result['session_id'], result['artifact_id'])
                if match:
                    result['suggested_work'] = match
        elif bound or (isinstance(details, dict) and isinstance(details.get('local_pipeline'), dict)
                       and details['local_pipeline'].get('text_geometry')):
            # Never revert to counting raw text blocks after source loss.
            result['paper_inventory'] = None
        result['auto_saved_mistakes'] = []
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mistake_question_crop'").fetchone():
            result['auto_saved_mistakes'] = [dict(mistake_id=row['mistake_id'], crop_available=True)
                for row in connection.execute('''SELECT crop.mistake_id FROM mistake_question_crop AS crop
                    JOIN mistake_case AS mistake USING(mistake_id,child_id)
                    WHERE crop.revision_id=? AND crop.child_id=? AND mistake.status<>'excluded'
                    ORDER BY crop.mistake_id''', (revision_id, result['child_id']))]
        result["change_summary"] = json.loads(result.pop("change_summary_json"))
        result["study_signal"] = json.loads(result.pop("study_signal_json"))
        result["review_required"] = bool(result["review_required"])
        result["raw_image_transmitted"] = False
        return result
