"""Measure instantaneous piece coverage without requesting file data."""
import base64
import fcntl
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def probe(source, api):
    from qbit_worker import ready
    from torrent_meta import magnet_meta, torrent_magnet, torrent_meta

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
            if row.get('availability', -1) >= 1 and row.get('num_leechs', 0):
                return {'status': 'complete'}
            if row.get('availability', -1) > 0 and row.get('num_leechs', 0):
                return {'status': 'partial', 'percent': int(100 * row['availability'])}

    # Five background tests plus one slot for an explicit check.
    for slot in range(6):
        with open(f'/tmp/fjordseed-probe-{slot}.lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            ready()
            with tempfile.TemporaryDirectory(prefix='fjordseed-probe-') as folder:
                return run_probe(Path(folder), magnet)
    raise ValueError('Alle forbindelsestests er i brug. Prøv igen om lidt.')


def run_probe(root, magnet):
    from qbit_worker import ready

    # Alpine packages the bindings for its system Python, separate from the app.
    with subprocess.Popen(['/usr/bin/python3', '-I', str(Path(__file__).resolve())],
                          cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True) as process:
        try:
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline:
                ready()
                try:
                    output, _ = process.communicate(magnet, timeout=.5)
                    if process.returncode == 0:
                        ready()
                        return json.loads(output)
                    break
                except subprocess.TimeoutExpired:
                    magnet = None
        finally:
            if process.poll() is None:
                process.kill()
    raise ValueError('Kunne ikke måle tilgængeligheden. Prøv igen.')


def coverage(counts):
    # Count distinct pieces, never add up peer percentages or different samples.
    if not counts:
        return {'status': 'peer'}
    available = sum(count > 0 for count in counts)
    if available == len(counts):
        return {'status': 'complete'}
    return {'status': 'partial', 'percent': 100 * available // len(counts)}


def scan(magnet):
    import libtorrent as lt

    session = lt.session({'listen_interfaces': 'tun0:0', 'outgoing_interfaces': 'tun0',
                          'enable_lsd': False, 'enable_upnp': False, 'enable_natpmp': False,
                          'connections_limit': 60, 'close_redundant_connections': False,
                          'ssrf_mitigation': True})
    params = lt.parse_magnet_uri(magnet)
    params.save_path = str(Path.cwd())
    # Upload mode allows metadata and bitfields only. Auto-management can clear it.
    params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
    params.flags |= lt.torrent_flags.upload_mode
    params.url_seeds = []
    params.http_seeds = []
    handle = session.add_torrent(params)
    deadline = time.monotonic() + 30
    result = {'status': 'timeout'}
    while time.monotonic() < deadline:
        status = handle.status()
        if status.has_metadata and status.num_seeds > 0:
            return {'status': 'seeder', 'seeds': status.num_seeds}
        if status.has_metadata and status.num_peers:
            result = coverage(handle.piece_availability())
            if result['status'] == 'complete':
                return result
        elif status.has_metadata:
            result = {'status': 'peer'}
        time.sleep(.5)
    return result


if __name__ == '__main__':
    print(json.dumps(scan(sys.stdin.read())))
