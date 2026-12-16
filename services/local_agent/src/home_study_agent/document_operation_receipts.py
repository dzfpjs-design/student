"""Read-only delivery recovery; intermediate OCR rows are not completion receipts."""
import hashlib
import json
from contextlib import nullcontext

from .document_monitoring import DocumentMonitoringService
from .repository import utc_now


# Older installs recorded the preparation time but not the camera generation.
# Missing or ambiguous ownership must continue to block automatic retries.
_PREVIOUS_GENERATION = """COALESCE(
    d.monitor_generation < m.generation,
    julianday(d.prepared_at) < julianday(m.generation_started_at), 0)"""
_JOIN_MONITOR = """LEFT JOIN document_monitor_session m
    ON m.session_id=d.session_id AND m.child_id=d.child_id"""

class DocumentFrameAlreadySubmitted(ValueError):
    code = 'DOCUMENT_OCR_FRAME_ALREADY_SUBMITTED'

    def __init__(self, original_action_id):
        self.original_action_id = original_action_id
        super().__init__(self.code)


class DocumentOperationReceipts:
    def __init__(self, database):
        self.database = database
        with database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute('''CREATE TABLE IF NOT EXISTS document_operation_receipt (
                client_action_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES daily_session(session_id) ON DELETE CASCADE,
                child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                operation TEXT NOT NULL CHECK(operation IN ('ocr','revision')),
                artifact_id TEXT NOT NULL REFERENCES capture_artifact(artifact_id) ON DELETE CASCADE,
                revision_id TEXT REFERENCES document_page_revision(revision_id) ON DELETE CASCADE,
                content_sha256 TEXT NOT NULL, completed_at TEXT NOT NULL,
                CHECK((operation='ocr' AND revision_id IS NULL) OR (operation='revision' AND revision_id IS NOT NULL)))''')
            c.execute('''CREATE TABLE IF NOT EXISTS document_operation_delivery (
                client_action_id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES daily_session(session_id) ON DELETE CASCADE,
                child_id TEXT NOT NULL REFERENCES child_profile(child_id) ON DELETE CASCADE,
                operation TEXT NOT NULL CHECK(operation IN ('ocr','revision')),
                acknowledged INTEGER NOT NULL DEFAULT 0 CHECK(acknowledged IN (0,1)),
                prepared_at TEXT NOT NULL, monitor_generation INTEGER,
                dispatched INTEGER NOT NULL DEFAULT 0, superseded_by TEXT, frame_sha256 TEXT,
                supersedes_json TEXT)''')
            columns = {row['name'] for row in c.execute('PRAGMA table_info(document_operation_delivery)')}
            for name, definition in [('monitor_generation', 'INTEGER'), ('dispatched', 'INTEGER NOT NULL DEFAULT 0'),
                                     ('superseded_by', 'TEXT'), ('frame_sha256', 'TEXT'), ('supersedes_json', 'TEXT')]:
                if name not in columns:
                    c.execute(f'ALTER TABLE document_operation_delivery ADD COLUMN {name} {definition}')
            c.execute('''CREATE INDEX IF NOT EXISTS idx_document_delivery_pending
                         ON document_operation_delivery(session_id, operation, superseded_by, acknowledged)''')
            c.commit()

    def prepare(self, session_id, action_id, operation, supersedes=()):
        if (not isinstance(supersedes, (list, tuple)) or len(supersedes) > 128
                or any(not isinstance(old, str) or not 1 <= len(old) <= 200 or old == action_id for old in supersedes)):
            raise ValueError('DOCUMENT_RECEIPT_SUPERSESSION_INVALID')
        self.read(session_id, action_id, operation)
        with self.database.connect() as c:
            c.execute('BEGIN IMMEDIATE')
            session = c.execute('SELECT child_id FROM daily_session WHERE session_id=?', (session_id,)).fetchone()
            if not session:
                raise ValueError('DOCUMENT_RECEIPT_SESSION_MISSING')
            identity = (session_id, session['child_id'], operation)
            old = c.execute('SELECT session_id,child_id,operation,superseded_by FROM document_operation_delivery WHERE client_action_id=?', (action_id,)).fetchone()
            if old and tuple(old)[:3] != identity:
                raise ValueError('DOCUMENT_RECEIPT_IDENTITY_CONFLICT')
            if old and old['superseded_by'] is not None:
                raise ValueError('DOCUMENT_DELIVERY_SUPERSEDED')
            if not old:
                # Only a new, independent action can retire the named uncertain
                # attempts. A lost prepare response may be retried harmlessly.
                # An OCR already executing can still record its real result.
                known = []
                if supersedes:
                    placeholders = ','.join('?' for _ in supersedes)
                    known = [r[0] for r in c.execute(f'''SELECT client_action_id FROM document_operation_delivery
                        WHERE session_id=? AND child_id=? AND operation=? AND client_action_id IN ({placeholders})''',
                        (*identity, *supersedes))]
                    c.execute(f'''UPDATE document_operation_delivery SET superseded_by=?
                        WHERE session_id=? AND child_id=? AND operation=? AND acknowledged=0 AND superseded_by IS NULL
                        AND client_action_id IN ({placeholders})
                        ''', (action_id, *identity, *supersedes))
                if c.execute(f"""SELECT count(*) FROM document_operation_delivery d {_JOIN_MONITOR}
                        WHERE d.session_id=? AND d.operation=? AND d.acknowledged=0 AND d.superseded_by IS NULL
                        AND NOT {_PREVIOUS_GENERATION} AND NOT EXISTS (
                            SELECT 1 FROM document_operation_receipt r WHERE r.client_action_id=d.client_action_id)""",
                        (session_id, operation)).fetchone()[0] >= 128:
                    raise ValueError('DOCUMENT_RECOVERY_QUEUE_FULL')
                c.execute("""INSERT INTO document_operation_delivery
                    (client_action_id, session_id, child_id, operation, prepared_at, supersedes_json, monitor_generation)
                    VALUES (?,?,?,?,?,?,(SELECT generation FROM document_monitor_session WHERE session_id=? AND child_id=?))""",
                    (action_id, *identity, utc_now(), json.dumps(known) if known else None, session_id, session['child_id']))
            c.commit()
        return dict(session_id=session_id, client_action_id=action_id, operation=operation, status='prepared')

    def pending(self, session_id):
        # Current unresolved actions must be visible to be superseded. Older
        # unresolved actions can never be acknowledged; sort saved receipts
        # ahead of them so a backlog cannot hide a committed page forever.
        with self.database.connect() as c:
            c.execute('BEGIN')
            rows = c.execute(f"""WITH pending AS (
                    SELECT d.client_action_id,d.operation,d.prepared_at,{_PREVIOUS_GENERATION} AS historical,
                           r.client_action_id IS NOT NULL AS saved
                    FROM document_operation_delivery d JOIN daily_session s
                      ON s.session_id=d.session_id AND s.child_id=d.child_id
                    {_JOIN_MONITOR} LEFT JOIN document_operation_receipt r ON r.client_action_id=d.client_action_id
                    WHERE d.session_id=? AND d.acknowledged=0 AND (d.superseded_by IS NULL OR r.client_action_id IS NOT NULL)
                ) SELECT client_action_id,operation,historical FROM pending
                ORDER BY historical,CASE WHEN historical THEN NOT saved ELSE saved END,
                    ROW_NUMBER() OVER(PARTITION BY operation ORDER BY historical,saved,prepared_at DESC,client_action_id),
                    client_action_id LIMIT 128""",
                (session_id,)).fetchall()
            result = []
            for row in rows:
                receipt = self.read(session_id, row['client_action_id'], row['operation'], connection=c)
                if row['historical'] and receipt['status'] == 'unconfirmed':
                    receipt['previous_monitor_generation'] = True
                result.append(receipt)
        return result

    def require_current_delivery(self, session_id, action_id, operation, *, claim=False, frame_sha256=None, connection=None):
        with (nullcontext(connection) if connection is not None else self.database.connect()) as c:
            if claim and connection is None:
                c.execute('BEGIN IMMEDIATE')
            row = c.execute(f"""SELECT d.session_id,d.operation,d.superseded_by,d.supersedes_json,d.dispatched,m.generation,
                EXISTS(SELECT 1 FROM document_operation_receipt r WHERE r.client_action_id=d.client_action_id) AS completed,
                {_PREVIOUS_GENERATION} AS historical
                FROM document_operation_delivery d {_JOIN_MONITOR} WHERE d.client_action_id=?""", (action_id,)).fetchone()
            if row:
                if (row['session_id'], row['operation']) != (session_id, operation):
                    raise ValueError('DOCUMENT_RECEIPT_IDENTITY_CONFLICT')
                if row['historical']:
                    raise ValueError('DOCUMENT_DELIVERY_PREVIOUS_GENERATION')
                if row['superseded_by'] is not None and (claim or not row['completed']):
                    raise ValueError('DOCUMENT_DELIVERY_SUPERSEDED')
                if claim and not row['completed']:
                    if row['dispatched']:
                        raise ValueError('DOCUMENT_OPERATION_RESULT_UNCONFIRMED')
                    c.execute('''UPDATE document_operation_delivery SET dispatched=1,frame_sha256=?,
                        monitor_generation=COALESCE(monitor_generation,?) WHERE client_action_id=?''',
                        (frame_sha256, row['generation'], action_id))
                    if operation == 'ocr' and frame_sha256 and row['supersedes_json']:
                        prior = c.execute('''SELECT d.client_action_id FROM document_operation_delivery d
                            LEFT JOIN document_operation_receipt r ON r.client_action_id=d.client_action_id
                            WHERE d.session_id=? AND d.operation='ocr' AND d.client_action_id IN (SELECT value FROM json_each(?))
                            AND d.monitor_generation=? AND d.dispatched=1 AND d.frame_sha256=?
                            ORDER BY (r.client_action_id IS NULL), d.prepared_at, d.client_action_id LIMIT 1''',
                            (session_id, row['supersedes_json'], row['generation'], frame_sha256)).fetchone()
                        if prior:
                            # The replacement's body really did arrive. Retain its
                            # digest too, so replacing this rejected ID alone
                            # cannot re-submit the same image one attempt later.
                            if connection is None:
                                c.commit()
                            raise DocumentFrameAlreadySubmitted(prior['client_action_id'])
            if claim and connection is None:
                c.commit()

    def acknowledge(self, session_id, action_id, operation):
        receipt = self.read(session_id, action_id, operation)
        if receipt['status'] != 'saved':
            raise ValueError('DOCUMENT_RECEIPT_NOT_CONFIRMED')
        with self.database.connect() as c:
            c.execute('''UPDATE document_operation_delivery SET acknowledged=1
                WHERE session_id=? AND client_action_id=? AND operation=?''', (session_id, action_id, operation))
            c.commit()
        return receipt

    def record(self, session_id, action_id, operation, artifact_id, revision_id=None, *, connection=None):
        if operation not in {'ocr', 'revision'}:
            raise ValueError('DOCUMENT_RECEIPT_OPERATION_INVALID')
        with (nullcontext(connection) if connection is not None else self.database.connect()) as c:
            if connection is None:
                c.execute('BEGIN IMMEDIATE')
            row = c.execute('''SELECT a.child_id,a.extracted_text FROM capture_artifact a
                JOIN daily_session s USING(session_id) WHERE a.artifact_id=? AND a.session_id=?
                AND a.child_id=s.child_id AND a.artifact_type='document_ocr'
                AND a.status IN ('completed','quality_warning')''', (artifact_id, session_id)).fetchone()
            if not row:
                raise ValueError('DOCUMENT_RECEIPT_SOURCE_INVALID')
            digest = hashlib.sha256(DocumentMonitoringService._normalized_text(row['extracted_text'] or '').encode()).hexdigest()
            if operation == 'ocr':
                source = c.execute('SELECT 1 FROM capture_artifact WHERE artifact_id=? AND client_action_id=?',
                                   (artifact_id, action_id)).fetchone()
            else:
                source = c.execute('''SELECT 1 FROM document_monitor_request q JOIN document_page_revision r USING(revision_id)
                    WHERE q.client_action_id=? AND q.session_id=? AND q.child_id=? AND q.operation='revision'
                    AND r.revision_id=? AND r.artifact_id=? AND r.session_id=q.session_id AND r.child_id=q.child_id
                    AND r.content_sha256=?''', (action_id, session_id, row['child_id'], revision_id, artifact_id, digest)).fetchone()
            if not source:
                raise ValueError('DOCUMENT_RECEIPT_SOURCE_INVALID')
            identity = (session_id, row['child_id'], operation, artifact_id, revision_id, digest)
            old = c.execute('''SELECT session_id,child_id,operation,artifact_id,revision_id,content_sha256
                FROM document_operation_receipt WHERE client_action_id=?''', (action_id,)).fetchone()
            if old and tuple(old) != identity:
                raise ValueError('DOCUMENT_RECEIPT_IDENTITY_CONFLICT')
            if not old:
                c.execute('INSERT INTO document_operation_receipt VALUES (?,?,?,?,?,?,?,?)',
                          (action_id, *identity, utc_now()))
            if connection is None:
                c.commit()

    def read(self, session_id, action_id, operation, connection=None):
        if operation not in {'ocr', 'revision'} or not isinstance(action_id, str) or not 1 <= len(action_id) <= 200:
            raise ValueError('DOCUMENT_RECEIPT_IDENTITY_INVALID')
        result = dict(session_id=session_id, client_action_id=action_id, operation=operation,
                      status='unconfirmed', local_only=True, replay_allowed=False)
        with (nullcontext(connection) if connection is not None else self.database.connect()) as c:
            row = c.execute('''SELECT r.*,a.extracted_text,a.status AS artifact_status,a.artifact_type,
                a.client_action_id AS capture_action
                FROM document_operation_receipt r JOIN daily_session s USING(session_id)
                JOIN capture_artifact a ON a.artifact_id=r.artifact_id
                WHERE r.client_action_id=? AND r.session_id=? AND r.operation=?
                AND r.child_id=s.child_id AND a.session_id=r.session_id AND a.child_id=r.child_id''',
                (action_id, session_id, operation)).fetchone()
            # A completed OCR delivered before the page moved remains
            # acknowledgeable, but can never satisfy a revision receipt.
            if (not row or row['artifact_status'] not in {'completed', 'quality_warning'}
                    or not (row['artifact_type'] == 'document_ocr'
                            or (operation == 'ocr' and row['artifact_type'] == 'document_ocr_history'))):
                return result
            digest = hashlib.sha256(DocumentMonitoringService._normalized_text(row['extracted_text'] or '').encode()).hexdigest()
            if digest != row['content_sha256']:
                return result
            if operation == 'ocr' and action_id != row['capture_action']:
                return result
            if operation == 'revision' and not c.execute('''SELECT 1 FROM document_page_revision r
                JOIN document_monitor_request q ON q.revision_id=r.revision_id AND q.session_id=r.session_id
                    AND q.child_id=r.child_id AND q.operation='revision'
                WHERE r.revision_id=? AND r.artifact_id=? AND r.child_id=? AND r.session_id=?
                    AND r.content_sha256=? AND q.client_action_id=?''',
                (row['revision_id'], row['artifact_id'], row['child_id'], session_id, digest, action_id)).fetchone():
                return result
            return dict(result, status='saved', artifact_id=row['artifact_id'], revision_id=row['revision_id'])
