"""Request a fresh account-side check before a NordicBytes automatic deletion."""
import hashlib
import json
import logging
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from state import atomic

RETRY = 30 * 60
PROOFS = Path('/rpc/nordic-seed-checks')
HOSTS = ('nordicbytes.org', 'nordicswarm.org', 'polarswarm.org')


def is_nordic(url):
    host = urlsplit(url).hostname or ''
    return any(host == domain or host.endswith('.' + domain) for domain in HOSTS)


def confirmed(api, row, goals):
    from download_storage import CONFIG
    # Enrolled installations keep enforcing the check even during browser outages.
    if not (CONFIG / 'nordic-seed-check.enabled').exists():
        return True
    # qBittorrent torrents/info includes tracker, even when its value is empty.
    # The active tracker alone can omit a second announce URL.
    if 'tracker' not in row:
        return False
    if not is_nordic(row['tracker']):
        trackers = api('torrents/trackers', {'hash':row['hash']}).json()
        urls = [t['url'] for t in trackers if t.get('url','').startswith(('https://','http://','udp://'))]
        if not urls:
            return False
        if not any(is_nordic(url) for url in urls):
            return True
    ident = row['hash'].lower()
    if not re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', ident) or not row.get('added_on'):
        return False
    key = hashlib.sha256(f"{ident}:{row['added_on']}".encode()).hexdigest()
    queue = CONFIG / 'nordic-seed-checks'
    queue.mkdir(parents=True, exist_ok=True)
    request = queue / (key + '.json')
    now = time.time()
    previous = json.loads(request.read_text()) if request.exists() else {}
    if previous.get('goals') != goals or now - request.stat().st_mtime > 120:
        atomic(request, json.dumps({'hash':ident, 'name':row['name'], 'at':now, 'goals':goals}), mode=0o644)
        return False
    if now - request.stat().st_mtime > 30:
        request.touch()
    try:
        reply = json.loads((PROOFS / request.name).read_text())
        return (reply['approved'] is True and reply.get('goals') == goals and reply['request_at'] == previous['at']
                and 0 <= now - reply['at'] < 120)
    except (OSError, KeyError, ValueError, TypeError):
        return False


def run(root, runtime, trackers, stop):
    queue = root / 'qbit/nordic-seed-checks'
    answers = root / 'rpc/nordic-seed-checks'
    answers.mkdir(parents=True, exist_ok=True)
    while not stop.is_set():
        for request in queue.glob('*.json'):
            if stop.is_set():
                return
            if not re.fullmatch(r'[0-9a-f]{64}\.json', request.name):
                continue
            try:
                if time.time() - request.stat().st_mtime > 120:
                    continue
                data = json.loads(request.read_text())
                result = answers / request.name
                if result.exists():
                    previous = json.loads(result.read_text())
                    if (previous['request_at'] == data['at'] and previous.get('goals') == data.get('goals')
                            and 0 <= time.time()-previous['at'] < RETRY):
                        continue
                try:
                    approved = check_one(runtime, trackers, data)
                except Exception:
                    logging.getLogger(__name__).warning('NordicBytes seed check unavailable')
                    approved = False
                atomic(result, json.dumps({'request_at':data['at'], 'goals':data.get('goals'),
                       'approved':approved, 'at':time.time()}), mode=0o644)
            except (OSError, ValueError, KeyError, TypeError):
                logging.getLogger(__name__).warning('Could not process a NordicBytes seed check')
        stop.wait(10)


def check_one(runtime, trackers, data):
    entries = [e for e in trackers.entries() if e['provider']=='nordicbytes']
    matches = trackers.benefits.lookup([data['hash']], data['name'], entries)['matches']
    if len(matches) != 1:
        return False
    match = matches[0]
    with trackers.lock:
        username = trackers.cache.get(match['tracker_id'], {}).get('username')
    if not username or not str(match.get('torrent_id','')).isdigit():
        return False
    browser = runtime.client.containers.get('fjordseed-nordicbytes-browser')
    script = Path(__file__).with_name('nordic_browser.py').read_text(encoding='utf-8')
    from nordic_login import browser_lock, run_check
    with browser_lock:
        response = run_check(browser, ['python3','-c',script,username,str(match['torrent_id']),match['title'],
                                 json.dumps(data['goals'])], trackers.path.parent)
    return response.exit_code == 0 and response.output.strip() == b'confirmed'
