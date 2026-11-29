"""Read NordicBytes notifications and retain reminders until Matrix queues them."""
from contextlib import closing
import base64
from datetime import datetime
import hashlib
import json
import logging
import re
import sqlite3
import time
from urllib.parse import urlsplit

import requests
from state import atomic
from torrent_meta import torrent_meta

from tracker_providers import PROVIDERS


class TrackerWarnings:
    def __init__(self, root, hub):
        self.path = root / 'tracker-warnings.sqlite3'
        self.hub = hub
        self.holds = root / 'rpc' / 'prewarning-holds.json'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS cursors(account TEXT PRIMARY KEY, newest TEXT)')
            db.execute('''CREATE TABLE IF NOT EXISTS reminders(
                account TEXT, notification TEXT, filename TEXT, created REAL, queued INTEGER DEFAULT 0,
                PRIMARY KEY(account, notification))''')
            db.execute('''CREATE TABLE IF NOT EXISTS recovery(
                account TEXT, notification TEXT, hash TEXT, added INTEGER, baseline REAL,
                submitted INTEGER DEFAULT 0, resolved INTEGER DEFAULT 0, PRIMARY KEY(account,notification))''')
            db.execute('''INSERT OR IGNORE INTO recovery(account,notification) SELECT account,notification
                          FROM reminders WHERE created>=?''', (time.time()-86400,))
        self.publish_holds()

    def clear(self, account):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DELETE FROM reminders WHERE account=?', (account,))
            db.execute('DELETE FROM cursors WHERE account=?', (account,))
            db.execute('DELETE FROM recovery WHERE account=?', (account,))
        self.publish_holds()

    def fetch(self, entry, read):
        with closing(sqlite3.connect(self.path)) as db:
            saved = db.execute('SELECT newest FROM cursors WHERE account=?', (entry['id'],)).fetchone()
        url = PROVIDERS['nordicbytes']['notifications_url']
        newest, warnings, page = '', [], 1
        cutoff = time.time() - 86400
        while True:
            batch = read(entry, url, {'page': page})['data']
            if batch['current_page'] != page:
                raise ValueError('Unexpected notification page')
            for item in batch['data']:
                ident = str(item['id'])
                newest = newest or ident
                created = datetime.fromisoformat(item['created_at'].replace('Z', '+00:00')).timestamp()
                if (saved and ident == saved[0]) or (not saved and created < cutoff):
                    return warnings, newest
                if item['type'] == 'user_pre_warning':
                    body = ' '.join(str(item.get('body') or '').split())
                    match = re.search(r'hit and run pre-warning on (.+?)\. Start seeding', body, re.I)
                    filename = match[1] if match else body or 'Se forvarslet hos NordicBytes'
                    warnings.append((entry['id'], ident, filename, created))
            if page >= batch['last_page']:
                return warnings, newest
            page += 1

    def store(self, account, warnings, newest):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany('INSERT OR IGNORE INTO reminders(account,notification,filename,created) VALUES(?,?,?,?)', warnings)
            db.executemany('INSERT OR IGNORE INTO recovery(account,notification) VALUES(?,?)',
                           [(row[0],row[1]) for row in warnings])
            if newest:
                db.execute('INSERT OR REPLACE INTO cursors VALUES(?,?)', (account, newest))

    def recent(self, account):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('''SELECT filename,created FROM reminders JOIN recovery USING(account,notification)
                                 WHERE account=? AND resolved=0 ORDER BY created DESC''', (account,))
            return [dict(filename=name, created_at=created) for name, created in rows]

    def publish_holds(self):
        with closing(sqlite3.connect(self.path)) as db:
            hashes = [row[0] for row in db.execute('SELECT DISTINCT hash FROM recovery WHERE resolved=0 AND hash IS NOT NULL ORDER BY hash')]
        self.holds.parent.mkdir(parents=True,exist_ok=True)
        content = json.dumps(hashes)
        if not self.holds.exists() or self.holds.read_text()!=content:
            atomic(self.holds,content,mode=0o644)

    @staticmethod
    def match(entry, title, read):
        params = {'name':title,'perPage':50}
        matches = {}
        for _ in range(5):
            page = read(entry,PROVIDERS['nordicbytes']['torrents_url'],params)
            for row in page['data']:
                attrs = row['attributes']
                ident = str(attrs.get('info_hash','')).lower()
                if attrs.get('name') == title and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}',ident):
                    matches[ident] = (attrs.get('download_link'),row.get('id'))
            cursor = (page.get('meta') or {}).get('next_cursor')
            if not cursor:
                if len(matches)!=1:
                    return None,None
                ident,(link,torrent_id) = next(iter(matches.items()))
                if not link and str(torrent_id).isdigit():
                    detail=read(entry,f'https://nordicbytes.org/api/torrents/{torrent_id}')
                    attrs=detail.get('data',{}).get('attributes',{})
                    if str(attrs.get('info_hash','')).lower()==ident:
                        link=attrs.get('download_link')
                return ident,link
            params = {**params,'cursor':cursor}
        return None,None

    @staticmethod
    def torrent_payload(entry, link, ident):
        url = urlsplit(link or '')
        if url.scheme!='https' or url.netloc!='nordicbytes.org' or 'download' not in url.path.split('/'):
            raise ValueError('Unexpected download link')
        with requests.Session() as client:
            client.trust_env = False
            headers = {'Authorization':'Bearer '+entry['api_key']} if url.path.startswith('/api/') else {}
            with client.get(link,headers=headers,stream=True,allow_redirects=False,timeout=(3,10)) as response:
                if response.status_code!=200:
                    raise ValueError('Download unavailable')
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    raw.extend(chunk)
                    if len(raw)>4*1024*1024:
                        raise ValueError('Torrent too large')
        if ident not in torrent_meta(bytes(raw))['hashes']:
            raise ValueError('Torrent identity mismatch')
        return base64.b64encode(raw).decode('ascii')

    def recover(self, entry, read, runtime):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('''SELECT * FROM recovery JOIN reminders USING(account,notification)
                WHERE account=? AND resolved=0 ORDER BY created''',(entry['id'],)).fetchall()
            if not rows:
                return
            status = runtime.status()
            if not status.get('torrents_available'):
                return
            live = {str(row[k]).lower():row for row in status['torrents']
                    for k in ('hash','infohash_v1','infohash_v2') if row.get(k)}
            for warning in rows:
                try:
                    self.recover_one(db, entry, read, runtime, live, warning)
                except Exception:
                    logging.getLogger(__name__).warning('Prewarning recovery pending; will retry')

    def recover_one(self, db, entry, read, runtime, live, warning):
        key = entry['id'],warning['notification']
        ident, link = warning['hash'], None
        if not ident or (ident not in live and not warning['submitted']):
            matched,link = self.match(entry,warning['filename'],read)
            if not matched or (ident and ident!=matched):
                return
            ident = matched
            with db:
                db.execute('UPDATE recovery SET hash=? WHERE account=? AND notification=?',(ident,*key))
        self.publish_holds()
        row = live.get(ident)
        if row is None:
            if warning['submitted']:
                return
            pending = db.execute('''SELECT 1 FROM recovery WHERE hash=? AND submitted=1
                                    AND added IS NULL AND resolved=0 LIMIT 1''', (ident,)).fetchone()
            if pending:
                return
            payload = self.torrent_payload(entry,link,ident)
            result = runtime.rpc('add',dict(torrent=payload,ratio_action='automatic',ratio_limit=1,only_if_missing=True))
            live[ident] = {'state':'pending'}
            if result.get('already_present') is True:
                return
        else:
            added,seconds = row.get('added_on'),row.get('seeding_time')
            if type(added) not in (int,float) or added<=0 or type(seconds) not in (int,float) or seconds<0:
                return
            baseline = warning['baseline']
            if warning['added']!=added or baseline is None or seconds<baseline:
                baseline = 0 if added>=warning['created'] else seconds
                with db:
                    db.execute('UPDATE recovery SET added=?,baseline=? WHERE account=? AND notification=?',
                               (added,baseline,*key))
            if row.get('progress')==1 and seconds-baseline>=48*3600:
                with db:
                    db.execute('UPDATE recovery SET resolved=1 WHERE account=? AND notification=?',key)
                self.publish_holds()
                return
            if not warning['submitted'] and row.get('state') in ('pausedUP','stoppedUP','pausedDL','stoppedDL'):
                runtime.rpc('start',{'hash':row['hash']})
        with db:
            db.execute('UPDATE recovery SET submitted=1 WHERE account=? AND notification=?',key)

    def deliver(self):
        if not self.hub or not self.hub.enabled:
            return
        with closing(sqlite3.connect(self.path)) as db:
            pending = db.execute('SELECT account,notification,filename FROM reminders WHERE queued=0 ORDER BY created LIMIT 100').fetchall()
            for account, ident, filename in pending:
                event_id = hashlib.sha256(f'nordicbytes:{account}:{ident}'.encode()).hexdigest()
                try:
                    result = self.hub.call('/api/hub/apps/notifications', {
                        'event_id': event_id, 'type': 'tracker_prewarning', 'filename': filename})
                    if not result.get('queued'):
                        return
                except Exception:
                    logging.getLogger(__name__).warning('NordicBytes reminder retained for bot delivery')
                    return
                with db:
                    db.execute('UPDATE reminders SET queued=1 WHERE account=? AND notification=?', (account, ident))
