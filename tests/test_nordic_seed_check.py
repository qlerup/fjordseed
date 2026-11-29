import json
from unittest.mock import Mock

import download_storage
import nordic_seed_check as checks
from deletion_events import delete_completed


def test_local_goal_never_deletes_before_fresh_confirmation(tmp_path, monkeypatch):
    monkeypatch.setattr(download_storage, 'CONFIG', tmp_path)
    (tmp_path/'nordic-seed-check.enabled').touch()
    monkeypatch.setattr(checks, 'PROOFS', tmp_path/'answers')
    checks.PROOFS.mkdir()
    now = [1000]
    monkeypatch.setattr(checks.time, 'time', lambda: now[0])
    row = dict(hash='a'*40, added_on=1, tracker='https://t.nordicbytes.org/announce',
               name='Example.S01E01')
    api = Mock()
    credit = dict(ratio=2, ratio_limit=1)
    assert not delete_completed(api, row, credit)
    req, = (tmp_path/'nordic-seed-checks').glob('*.json')
    reply = checks.PROOFS/req.name
    def write(approved, stamp):
        reply.write_text(json.dumps(dict(approved=approved, at=stamp, request_at=1000)))
    write(False, 1000)
    assert not delete_completed(api, row, credit, converted=True)
    write(True, 800)
    assert not delete_completed(api, row, credit)
    api.assert_not_called()
    write(True, 1000)
    assert delete_completed(api, row, credit)
    api.assert_called_once_with('torrents/delete', {'hashes': row['hash'],'deleteFiles':'true'})
    assert not delete_completed(api, dict(row, added_on=2), credit)


def test_negative_check_is_retried_after_half_an_hour(tmp_path, monkeypatch):
    queue = tmp_path/'qbit/nordic-seed-checks'
    queue.mkdir(parents=True)
    req = queue/('a'*64+'.json')
    req.write_text(json.dumps({'at':1000}))
    check = Mock(side_effect=[False, True])
    monkeypatch.setattr(checks, 'check_one', check)
    stop = Mock()
    for now in (1000, 2799, 2800):
        monkeypatch.setattr(checks.time, 'time', lambda: now)
        stop.is_set.side_effect = [False, False, True]
        checks.run(tmp_path, None, None, stop)
        result = json.loads((tmp_path/'rpc/nordic-seed-checks'/req.name).read_text())
        assert result['approved'] == (now == 2800)
    assert check.call_count == 2
