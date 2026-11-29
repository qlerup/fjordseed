from datetime import datetime, timezone
from unittest.mock import Mock

from tracker_warnings import TrackerWarnings


def test_worker_finds_active_seeder_added_since_last_snapshot(monkeypatch):
    import qbit_rpc
    ident='b'*40
    prefs={'current_network_interface':'tun0','upnp':False}
    active={'hash':'a'*40,'infohash_v1':ident.upper(),'state':'stalledUP'}
    responses={'app/preferences':prefs,'torrents/info':[active]}
    monkeypatch.setattr(qbit_rpc,'call',lambda path:Mock(json=lambda:responses[path]))
    result=qbit_rpc.execute('add',{'magnet':'magnet:?xt=urn:btih:'+ident,'only_if_missing':True})
    assert result == {'ok':True,'already_present':True}


def test_recovery_adds_once_and_waits_for_active_seed_time(tmp_path, monkeypatch):
    import json
    import time
    warnings = TrackerWarnings(tmp_path,None)
    created = int(time.time()) - 3*86400
    warnings.store('a',[('a','notice','Episode',created)],'notice')
    ident = 'a'*40
    read = Mock(return_value={'data':[{'attributes':{'name':'Episode','info_hash':ident,'download_link':'link'}}]})
    payload = Mock(return_value='verified torrent')
    monkeypatch.setattr(warnings,'torrent_payload',payload)
    runtime = Mock()
    runtime.status.return_value = {'torrents_available':True,'torrents':[]}
    entry = {'id':'a'}
    warnings.recover(entry,read,runtime)
    warnings.recover(entry,read,runtime)
    warnings.store('a',[('a','another-notice','Episode',created+1)],'another-notice')
    TrackerWarnings(tmp_path,None).recover(entry,read,runtime)
    runtime.rpc.assert_called_once_with('add',dict(torrent='verified torrent',ratio_action='automatic',ratio_limit=1,only_if_missing=True))
    payload.assert_called_once_with(entry,'link',ident)
    assert json.loads(warnings.holds.read_text()) == [ident]
    assert warnings.recent('a')  # Still open after the old 24-hour display window.
    row=dict(hash=ident,progress=1,added_on=created+1,seeding_time=48*3600-1)
    runtime.status.return_value['torrents']=[row]
    warnings.recover(entry,read,runtime)
    assert warnings.recent('a')
    row['seeding_time']+=1
    warnings.recover(entry,read,runtime)
    assert not warnings.recent('a') and json.loads(warnings.holds.read_text()) == []


def test_recovery_reuses_existing_torrent_and_ignores_ambiguous_title(tmp_path):
    warnings=TrackerWarnings(tmp_path,None)
    warnings.store('a',[('a','notice','Episode',100)],'notice')
    entry={'id':'a'}
    attrs=lambda h:{'attributes':{'name':'Episode','info_hash':h*40,'download_link':'link'}}
    read=Mock(return_value={'data':[attrs('a'),attrs('b')]})
    runtime=Mock()
    row=dict(hash='a'*40,state='stoppedUP',progress=1,seeding_time=999999,added_on=50)
    runtime.status.return_value={'torrents_available':True,'torrents':[row]}
    warnings.recover(entry,read,runtime)
    runtime.rpc.assert_not_called()
    read.return_value={'data':[attrs('a')]}
    warnings.recover(entry,read,runtime)
    warnings.recover(entry,read,runtime)
    runtime.rpc.assert_called_once_with('start',{'hash':'a'*40})
    assert warnings.recent('a')


def test_pagination_and_restart_retry(tmp_path):
    hub = Mock(enabled=True)
    warnings = TrackerWarnings(tmp_path, hub)
    entry = {'id': 'account'}
    stamp = datetime.now(timezone.utc).isoformat()
    def notice(ident, kind):
        return dict(id=ident, type=kind, created_at=stamp,
                    body='Hit and run pre-warning on Example.S01E02. Start seeding it.')
    def read(entry, url, params):
        page = params['page']
        rows = [notice('3', 'forum')] if page == 1 else [notice('2', 'user_pre_warning')]
        return {'data': dict(current_page=page, last_page=2, data=rows)}
    warnings.store('account', *warnings.fetch(entry, read))
    assert [row['filename'] for row in warnings.recent('account')] == ['Example.S01E02']
    hub.call.return_value = {'queued': False}
    warnings.deliver()
    first = hub.call.call_args
    restarted = TrackerWarnings(tmp_path, hub)
    assert restarted.fetch(entry, read) == ([], '3')
    hub.call.return_value = {'queued': True}
    restarted.deliver()
    restarted.deliver()
    assert hub.call.call_count == 2 and first == hub.call.call_args
