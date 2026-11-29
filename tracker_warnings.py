"""Read NordicBytes notifications and retain reminders until Matrix queues them."""
from contextlib import closing
from datetime import datetime
import hashlib
import logging
import re
import sqlite3
import time

from tracker_providers import PROVIDERS


class TrackerWarnings:
    def __init__(self, root, hub):
        self.path = root / 'tracker-warnings.sqlite3'
        self.hub = hub
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS cursors(account TEXT PRIMARY KEY, newest TEXT)')
            db.execute('''CREATE TABLE IF NOT EXISTS reminders(
                account TEXT, notification TEXT, filename TEXT, created REAL, queued INTEGER DEFAULT 0,
                PRIMARY KEY(account, notification))''')

    def clear(self, account):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('DELETE FROM reminders WHERE account=?', (account,))
            db.execute('DELETE FROM cursors WHERE account=?', (account,))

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
                    warnings.append((entry['id'], ident, filename[:200], created))
            if page >= batch['last_page']:
                return warnings, newest
            page += 1

    def store(self, account, warnings, newest):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany('INSERT OR IGNORE INTO reminders(account,notification,filename,created) VALUES(?,?,?,?)', warnings)
            if newest:
                db.execute('INSERT OR REPLACE INTO cursors VALUES(?,?)', (account, newest))

    def recent(self, account):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute('SELECT filename,created FROM reminders WHERE account=? AND created>=? ORDER BY created DESC',
                              (account, time.time() - 86400))
            return [dict(filename=name, created_at=created) for name, created in rows]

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
