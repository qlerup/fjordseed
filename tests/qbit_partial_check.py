"""Run in a disposable FjordSeed container with --network none and empty mounts."""
import hashlib
import io
from pathlib import Path
import subprocess
import time

import download_storage as storage
from green_credit import CreditLedger
from partial_download import review, reconcile
from qbit_rpc import call
from qbit_worker import configure, stop_process


def bencode(value):
    if isinstance(value, dict):
        return b'd'+b''.join(bencode(k)+bencode(v) for k,v in sorted(value.items()))+b'e'
    if isinstance(value, list):
        return b'l'+b''.join(map(bencode,value))+b'e'
    if isinstance(value, int):
        return b'i'+str(value).encode()+b'e'
    if isinstance(value, str):
        value=value.encode()
    return str(len(value)).encode()+b':'+value


def wait_for(predicate):
    for _ in range(120):
        if predicate():
            return
        time.sleep(.1)
    raise AssertionError('qBittorrent timed out')


def check(buffered):
    storage.SETTINGS.parent.mkdir(exist_ok=True)
    storage.SETTINGS.write_text('{"streaming_enabled":'+str(buffered).lower()+'}')
    name = 'Show'+str(buffered)
    data = b'a'*16384
    info = {'name':name, 'piece length':len(data),
            'files':[{'length':len(data),'path':[f]} for f in ('one.mkv','two.mkv')],
            'pieces':hashlib.sha1(data).digest()+hashlib.sha1(b'b'*len(data)).digest()}
    ident = hashlib.sha1(bencode(info)).hexdigest()
    stage = Path(storage.prepare([ident],name=name,retained='Series'))
    (stage/name).mkdir()
    (stage/name/'one.mkv').write_bytes(data)
    (stage/name/'two.mkv').write_bytes(b'wrong')
    (stage/'unrelated').write_text('keep')
    call('torrents/add',{'savepath':str(stage),'autoTMM':'false','stopped':'false'},
         {'torrents':('fixture.torrent',io.BytesIO(bencode({'info':info})),'application/x-bittorrent')})
    def rows():
        return call('torrents/info?hashes='+ident).json()
    wait_for(lambda: rows() and rows()[0]['progress']==.5)
    call('torrents/stop',{'hashes':ident})
    wait_for(lambda: rows()[0]['state']=='stoppedDL')
    args={'hash':ident}
    preview=review(call,args,approve=False)
    assert preview['keep']==[{'name':name+'/one.mkv','size':len(data)}]
    assert preview['discard']==[{'name':name+'/two.mkv','size':len(data)}]
    assert (stage/name/'two.mkv').exists()
    review(call,dict(args,confirm=True,token=preview['token']),approve=True)
    target=Path('/downloads/Series')/name
    wait_for(lambda: rows()[0]['state']=='stoppedDL' and rows()[0]['save_path']==str(target))
    assert (target/storage.PUBLISHING_MARKER).exists()
    with CreditLedger().transaction() as ledger:
        errors=reconcile(call,rows(),storage.read(storage.CONFIG/'download-storage.json',{}),ledger)
        assert not errors,errors
    wait_for(lambda: not rows())
    assert (target/name/'one.mkv').read_bytes()==data
    assert not (target/name/'two.mkv').exists()
    assert not (target/storage.PUBLISHING_MARKER).exists()
    assert (stage/'unrelated').read_text()=='keep'
    assert ident not in storage.read(storage.CONFIG/'download-storage.json',{})
    print('PASS paused partial download, buffered =',buffered)


configure(45001)
process=subprocess.Popen(['qbittorrent-nox','--profile=/config','--webui-port=8080','--confirm-legal-notice'],
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
try:
    for _ in range(60):
        try:
            call('app/version')
            break
        except OSError:
            time.sleep(.1)
    call('app/setPreferences',{'json':'{"current_network_interface":"lo","dht":false,"pex":false,"lsd":false}'})
    check(True)
    check(False)
finally:
    stop_process(process)
