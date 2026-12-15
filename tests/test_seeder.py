import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from storage import Storage
from storage_browser import seeder


def test_app_creates_seeder_without_changing_existing_files(tmp_path):
    seeder(tmp_path)
    movie = tmp_path / 'Seeder' / 'original.mkv'
    movie.write_bytes(b'keep original')
    seeder(tmp_path)
    assert movie.read_bytes() == b'keep original'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['Seeder']


def test_existing_file_is_not_replaced(tmp_path):
    (tmp_path / 'Seeder').write_bytes(b'keep')
    with pytest.raises(OSError):
        seeder(tmp_path)
    assert (tmp_path / 'Seeder').read_bytes() == b'keep'


@pytest.fixture
def local_storage(tmp_path, monkeypatch):
    clock = [10]
    monkeypatch.setattr('storage.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('storage.SEEDER_DIR', tmp_path / 'Seeder')

    def probe(command, *, user):
        assert command == ['python', '-I', '/app/storage_browser.py', 'seeder', '']
        assert user == '1234:2345'
        return SimpleNamespace(exit_code=0, output=json.dumps(seeder(tmp_path)).encode())

    # No Docker client or host path: creating a temporary container would fail.
    runtime = SimpleNamespace(uid=1234, gid=2345, parent=Mock())
    runtime.parent.exec_run.side_effect = probe
    return Storage(runtime), clock, runtime.parent.exec_run


def test_unchanged_folder_uses_only_local_checks_between_hourly_probes(local_storage):
    storage, clock, probe = local_storage
    storage.ensure_seeder()
    for _ in range(59):
        clock[0] += 60
        Storage(storage.runtime).ensure_seeder()
    assert probe.call_count == 1
    clock[0] += 60
    storage.ensure_seeder()
    assert probe.call_count == 2


def test_missing_folder_and_permission_changes_trigger_new_probes(local_storage, tmp_path):
    storage, clock, probe = local_storage
    storage.ensure_seeder()
    folder = tmp_path / 'Seeder'
    folder.rmdir()
    clock[0] += 59
    storage.ensure_seeder()
    assert not folder.exists()
    clock[0] += 1
    storage.ensure_seeder()
    assert folder.is_dir()
    folder.chmod(0o711)
    clock[0] += 60
    storage.ensure_seeder()
    assert probe.call_count == 3


def test_failed_creation_is_retried_without_waiting(local_storage):
    storage, clock, probe = local_storage
    success = probe.side_effect
    probe.side_effect = None
    probe.return_value = SimpleNamespace(exit_code=1, output=b'')
    with pytest.raises(ValueError, match='rettigheder'):
        storage.ensure_seeder()
    probe.side_effect = success
    storage.ensure_seeder()
    storage.ensure_seeder()
    assert probe.call_count == 2


def test_link_is_rejected_without_writing_to_target(local_storage, tmp_path):
    storage, clock, probe = local_storage
    target = tmp_path / 'elsewhere'
    target.mkdir()
    (tmp_path / 'Seeder').symlink_to(target)
    with pytest.raises(ValueError, match='links'):
        storage.ensure_seeder()
    with pytest.raises(ValueError, match='link'):
        seeder(tmp_path)
    assert not list(target.iterdir())
    probe.assert_not_called()


def test_failed_stat_invalidates_previous_write_probe(local_storage, monkeypatch):
    storage, clock, probe = local_storage
    storage.ensure_seeder()
    clock[0] += 60
    with monkeypatch.context() as patch:
        patch.setattr('storage.SEEDER_DIR', Mock(lstat=Mock(side_effect=PermissionError)))
        with pytest.raises(ValueError, match='kontrolleres'):
            storage.ensure_seeder()
    storage.ensure_seeder()
    assert probe.call_count == 2
