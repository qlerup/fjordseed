"""Check peer reachability in a short-lived, metadata-only VPN client."""
import base64
import fcntl
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from torrent_meta import magnet_meta, torrent_magnet, torrent_meta


def probe(source, api):
    from qbit_worker import ready

    magnet = source.get('magnet')
    if not magnet:
        raw = base64.b64decode(source['torrent'], validate=True)
        if torrent_meta(raw, include_info=True)['info'].get(b'private'):
            raise ValueError('Private torrentfiler kan ikke testes via offentlig peersøgning.')
        magnet = torrent_magnet(raw)
    hashes = magnet_meta(magnet)['hashes']
    for row in api('torrents/info').json():
        if any(row.get(k) in hashes for k in ('hash', 'infohash_v1', 'infohash_v2')):
            if row.get('num_seeds', 0) > 0:
                return {'status': 'seeder', 'seeds': row['num_seeds']}
            if row.get('num_leechs', 0) > 0:
                return {'status': 'peer'}

    with open('/tmp/fjordseed-probe.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('En forbindelsestest kører allerede. Prøv igen om lidt.') from None
        ready()
        with tempfile.TemporaryDirectory(prefix='fjordseed-probe-') as folder:
            return run_probe(Path(folder), magnet)


def run_probe(root, magnet):
    from qbit_worker import configure, ready

    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    configure(0, root=root, web_port=port, save_path=str(root))
    base = f'http://127.0.0.1:{port}/'
    process = subprocess.Popen(['qbittorrent-nox', f'--profile={root}', f'--webui-port={port}'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with requests.Session() as client:
            client.trust_env = False
            client.headers['Referer'] = base

            def request(path, data=None):
                if process.poll() is not None:
                    raise ValueError('Testklienten stoppede. Prøv igen.')
                response = client.request('GET' if data is None else 'POST', base+'api/v2/'+path,
                                          data=data, timeout=2, allow_redirects=False)
                response.raise_for_status()
                return response

            startup = time.monotonic() + 5
            while True:
                try:
                    prefs = request('app/preferences').json()
                    break
                except requests.ConnectionError:
                    if time.monotonic() >= startup:
                        raise ValueError('Testklienten kunne ikke starte.') from None
                    time.sleep(.15)
            if prefs.get('current_network_interface') != 'tun0' or prefs.get('upnp') is not False:
                raise ValueError('Testklienten mangler en sikker VPN-forbindelse.')
            ready()
            # Even a .torrent is tested as a magnet. Stop before fetching any file pieces.
            request('torrents/add', {'urls': magnet, 'savepath': str(root),
                                     'stopCondition': 'MetadataReceived', 'stopped': 'false'})
            deadline = time.monotonic() + 30
            observed = False
            while time.monotonic() < deadline:
                ready()
                rows = request('torrents/info').json()
                if rows:
                    observed = True
                    row = rows[0]
                    if row['num_seeds'] > 0:
                        return {'status': 'seeder', 'seeds': row['num_seeds']}
                    if row['size'] > 0 or row['num_leechs'] > 0:
                        return {'status': 'peer'}
                    if row['state'] in ('error', 'missingFiles'):
                        raise ValueError('Testklienten kunne ikke åbne torrenten.')
                time.sleep(.5)
            if not observed:
                raise ValueError('Testklienten kunne ikke tilføje magnetlinket.')
            return {'status': 'timeout'}
    except requests.RequestException:
        raise ValueError('Forbindelsen til testklienten blev afbrudt.') from None
    finally:
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
