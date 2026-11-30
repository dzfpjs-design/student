"""Never reinterpret an observed but unread nonempty WAL as safely absent."""
import os
from pathlib import Path
import threading
import time

import pytest

from home_study_agent.database import Database
from home_study_agent import registered_asset_snapshot as snapshot
from home_study_agent.restore_publication import initialization_preflight, RestorePublicationError
from test_smtp_owned_journal import settle_synthetic_wal


def test_nonempty_wal_disappearing_before_inspection_is_fail_closed(tmp_path, monkeypatch):
    db = Database(tmp_path / 'synthetic.db')
    db.initialize()
    settle_synthetic_wal(db)
    wal = Path(str(db.path) + '-wal')
    content = b'synthetic nonempty uninspected WAL; never treat it as absent' * 4
    wal.write_bytes(content)
    original = snapshot.HeldFile
    attempts = []
    def disappear(root, relative, policy):
        if relative.endswith('-wal'):
            attempts.append(relative)
            raise FileNotFoundError('synthetic previously observed WAL disappeared')
        return original(root, relative, policy)
    monkeypatch.setattr(snapshot, 'HeldFile', disappear)
    with pytest.raises(RestorePublicationError, match='RESTORE_PUBLICATION_ADMISSION_UNCONFIRMED'):
        with initialization_preflight(db):
            pytest.fail('an unread nonempty WAL was silently ignored')
    assert len(attempts) == 1 and wal.read_bytes() == content


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing')
@pytest.mark.parametrize('mode', ['release', 'deadline', 'direct'])
def test_windows_preflight_waits_only_with_startup_budget_for_sharing_conflict(tmp_path, monkeypatch, mode):
    database = Database(tmp_path / 'synthetic.db')
    database.initialize()
    original = snapshot.HeldFile
    kernel = snapshot._CheckedWin32()
    handle = kernel.dll.CreateFileW(str(database.path), 0x80000000, 0, None, 3, 0, None)
    assert handle not in (None, 0, kernel.ct.c_void_p(-1).value)
    conflict = threading.Event()
    closed = threading.Event()

    class ObservedFile(original):
        def __enter__(self):
            try:
                return super().__enter__()
            except PermissionError as error:
                if getattr(error, 'winerror', None) == 32:
                    conflict.set()
                raise

    def release_after_contention():
        if conflict.wait(2):
            kernel.close(handle)
            closed.set()

    monkeypatch.setattr(snapshot, 'HeldFile', ObservedFile)
    worker = threading.Thread(target=release_after_contention) if mode == 'release' else None
    if worker:
        worker.start()
    try:
        if mode == 'release':
            with initialization_preflight(database, deadline=time.monotonic() + 3) as connection:
                assert connection.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0] > 0
        else:
            with pytest.raises(RestorePublicationError, match=(
                'RESTORE_PUBLICATION_BUSY' if mode == 'deadline' else 'RESTORE_PUBLICATION_ADMISSION_UNCONFIRMED'
            )):
                with initialization_preflight(database, deadline=time.monotonic() + .1 if mode == 'deadline' else None):
                    pytest.fail('admitted a database whose sharing conflict did not clear')
        assert conflict.is_set()
    finally:
        if worker:
            worker.join(3)
        if not closed.is_set():
            kernel.close(handle)
