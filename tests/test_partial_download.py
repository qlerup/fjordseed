from pathlib import Path
import os
from unittest.mock import Mock

import pytest

import download_storage as storage
import partial_download as partial
import qbit_rpc
from test_app import FakeRuntime, create_app, login


HASH = 'd'*40


def test_approval_requires_confirmation_and_only_forwards_token(tmp_path):
    app = create_app(tmp_path, testing=True, runtime_factory=FakeRuntime)
    client, headers = login(app)
    app.extensions['state'].save('vpn', True)
    rpc = app.extensions['runtime'].rpc
    url = '/api/torrents/'+HASH+'/partial-approve'
    for payload in ({}, {'confirm':True}, {'token':'b'*64}, {'token':'b'*64, 'confirm':1}):
        assert client.post(url, headers=headers, json=payload).status_code == 400
    rpc.assert_not_called()
    data = {'token':'b'*64, 'confirm':True}
    assert client.post(url, headers=headers, json={**data,'target':'/tmp','discard':['x']}).status_code == 200
    rpc.assert_called_once_with('library-partial-approve', {'hash':HASH,**data})


@pytest.fixture
def download(tmp_path,monkeypatch):
    if os.name != 'posix':
        pytest.skip('Production qBittorrent uses Linux directory descriptors')
    stage = tmp_path/'stage'
    target = tmp_path/'Series'/'Show'
    stage.mkdir()
    (stage/'one').write_bytes(b'done')
    (stage/'two').write_bytes(b'part')
    with storage.transaction() as entries:
        entries[HASH] = {'stage':str(stage),'target':str(target),'published':False}
    monkeypatch.setattr(storage,'managed_directory',lambda p: bool(p) and Path(p).is_relative_to(tmp_path))
    monkeypatch.setattr(storage,'file_deletion_plan',lambda *args: [])
    row = {'hash':HASH,'save_path':str(stage),'state':'stoppedDL','progress':.999959}
    files = [{'name':'one','progress':1,'piece_range':[0,0],'size':4},
             {'name':'two','progress':.999959,'piece_range':[1,2],'size':4}]
    states = [2,2,0]
    def call(path, data=None):
        replies = {'app/preferences':{'current_network_interface':'tun0','upnp':False},
                   'torrents/info?hashes='+HASH:[row], 'torrents/info':[row],
                   'torrents/files?hash='+HASH:files, 'torrents/pieceStates?hash='+HASH:states}
        if path in ('torrents/setLocation','torrents/delete'):
            return Mock()
        return Mock(json=lambda: replies[path])
    api = Mock(side_effect=call)
    monkeypatch.setattr(qbit_rpc,'call',api)
    return api,stage,target,row,files,states


def preview():
    return qbit_rpc.execute('library-partial-preview',{'hash':HASH})


def approve(token):
    return qbit_rpc.execute('library-partial-approve',{'hash':HASH,'token':token,'confirm':True})


def test_waits_until_files_arrive_and_keeps_unrelated_files(download):
    api,stage,target,row,files,states = download
    result = preview()
    assert result['keep']==[{'name':'one','size':4}]
    assert result['discard']==[{'name':'two','size':4}]
    assert not target.exists()
    approve(result['token'])
    api.assert_called_with('torrents/setLocation',{'hashes':HASH,'location':str(target)})
    with pytest.raises(ValueError):
        qbit_rpc.execute('start',{'hash':HASH})
    row['state']='moving'
    assert qbit_rpc.sync_share_limits(api)==[]
    assert (stage/'two').exists()
    for f in stage.iterdir():
        f.rename(target/f.name)
    (target/'other').touch()
    row.update(state='stoppedDL',save_path=str(target))
    assert qbit_rpc.sync_share_limits(api)==[]
    assert (target/'one').read_bytes()==b'done'
    assert sorted(p.name for p in target.iterdir())==['one','other']
    assert HASH not in storage.read(storage.CONFIG/'download-storage.json',{})
    assert any(c.args==('torrents/delete',{'hashes':HASH,'deleteFiles':'false'}) for c in api.call_args_list)


@pytest.mark.parametrize('change',['running','missing','symlink','occupied','finished','rounded','none','stale'])
def test_invalid_or_changed_preview_never_removes_files(download,change):
    api,stage,target,row,files,states = download
    token = preview()['token']
    if change=='running': row['state']='stalledDL'
    if change=='missing': (stage/'one').rename(stage/'moved')
    if change=='symlink':
        (stage/'two').rename(stage/'real')
        (stage/'two').symlink_to(stage/'real')
    if change=='occupied':
        target.mkdir(parents=True)
        (target/'unrelated').touch()
    if change=='finished':
        states[-1]=2
        files[-1]['progress']=1
    if change=='rounded': files[-1]['progress']=1
    if change=='none':
        states[0]=0
        files[0]['progress']=0
    if change=='stale': token='0'*64
    with pytest.raises(ValueError):
        approve(token)
    assert (stage/'two').read_bytes()==b'part'
    assert all(c.args[0] not in ('torrents/delete','torrents/setLocation') for c in api.call_args_list)


def test_revalidate_after_move_before_deleting(download):
    api,stage,target,row,files,states = download
    approve(preview()['token'])
    for f in stage.iterdir():
        f.rename(target/f.name)
    row.update(save_path=str(target))
    (target/'one').write_bytes(b'x')
    assert qbit_rpc.sync_share_limits(api)
    assert (target/'two').read_bytes()==b'part'
    assert (target/storage.PUBLISHING_MARKER).exists()
    assert not any(c.args[0]=='torrents/delete' for c in api.call_args_list)
    assert storage.read(storage.CONFIG/'download-storage.json',{})[HASH]['partial']['error']
