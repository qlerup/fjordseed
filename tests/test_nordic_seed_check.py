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
        reply.write_text(json.dumps(dict(approved=approved, at=stamp, request_at=1000,
                                        goals=json.loads(req.read_text())['goals'])))
    write(False, 1000)
    assert not delete_completed(api, row, credit, converted=True)
    write(True, 800)
    assert not delete_completed(api, row, credit)
    api.assert_not_called()
    write(True, 1000)
    assert delete_completed(api, row, credit)
    api.assert_called_once_with('torrents/delete', {'hashes': row['hash'],'deleteFiles':'true'})
    assert not delete_completed(api, dict(row, added_on=2), credit)
    assert not delete_completed(api, row, dict(credit, ratio_only=True, ratio_limit=3))
    assert json.loads(req.read_text())['goals'] == {'minutes':None,'ratio':3}
    assert not delete_completed(api, row, dict(credit, seed_minutes=75))
    assert json.loads(req.read_text())['goals'] == {'minutes':75,'ratio':None}


def test_tracker_confirmation_respects_selected_goals():
    from nordic_browser import meets_goals
    card = dict(labels=[], ratio='1,25', durations=['Seedet 2d 3h i alt · Seeding'])
    assert meets_goals(card, dict(minutes=None, ratio=1.25))
    assert not meets_goals(card, dict(minutes=None, ratio=1.5))
    assert meets_goals(card, dict(minutes=51*60, ratio=None))
    assert not meets_goals(card, dict(minutes=52*60, ratio=None))
    assert meets_goals(card, dict(minutes=52*60, ratio=1.25))
    assert meets_goals(card, dict(minutes=51*60, ratio=2))
    for label in ('FORVARSLET','PREWARNED'):
        marked = dict(card, labels=[label])
        assert meets_goals(marked, dict(minutes=None,ratio=1))
        assert meets_goals(marked, dict(minutes=3000,ratio=None))
        assert not meets_goals(marked, dict(minutes=4000,ratio=2))
        assert not meets_goals(dict(marked,labels=[label,'IKKE OPFYLDT']), dict(minutes=1,ratio=1))
    assert not meets_goals(dict(card,ratio=None,durations=[]), dict(minutes=1,ratio=1))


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


def test_managed_login_logs_out_after_scrape_failure(tmp_path, monkeypatch):
    import nordic_browser as browser
    import pytest
    secret = tmp_path/'credentials'
    secret.write_text('["test-user","test-only"]')
    logout = Mock(return_value=True)
    monkeypatch.setattr(browser, 'browser_session', lambda: '/session/test')
    monkeypatch.setattr(browser, 'logout', logout)
    monkeypatch.setattr(browser, 'submit', Mock(return_value=True))
    monkeypatch.setattr(browser, 'driver', Mock(return_value=browser.ORIGIN+'/home'))
    monkeypatch.setattr(browser, 'inspect', Mock(side_effect=RuntimeError()))
    with pytest.raises(RuntimeError):
        browser.perform(['user', '1', 'title', '{}', str(secret)])
    assert logout.call_count == 2
    assert not secret.exists()
