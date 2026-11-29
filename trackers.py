"""Private tracker credentials and cached, read-only account statistics."""
import json
import logging
import math
import re
import sqlite3
import threading
import time
import uuid

import requests

from state import atomic
from benefits import Benefits
from tracker_providers import PROVIDERS, ACCOUNT_REFRESH_SECONDS
from tracker_history import TrackerHistory

STAT_FIELDS = ('uploaded','downloaded','ratio','buffer','seeding','leeching','seedbonus',
               'hit_and_runs','seeding_size','total_uploads')


class TrackerError(ValueError):
    pass


class Trackers:
    def __init__(self, root, hub=None, runtime=None):
        from tracker_warnings import TrackerWarnings
        self.prewarnings = TrackerWarnings(root, hub)
        self.runtime = runtime
        self.recovery_lock = threading.Lock()
        self.path = root / 'trackers.json'
        self.history = TrackerHistory(root / 'tracker-history.sqlite3')
        self.lock = threading.RLock()
        self.cache = {}
        self.wake = threading.Event()
        self.benefits = Benefits(self)
        if not self.path.exists():
            atomic(self.path, '[]')
        self.path.chmod(0o600)

    def entries(self):
        return json.loads(self.path.read_text(encoding='utf-8'))

    def badge_ready(self,ident):
        with self.lock:
            status=self.cache.get(ident,{})
            return (status.get('status')=='ok' and 0<=time.time()-status.get('updated_at',0)<ACCOUNT_REFRESH_SECONDS
                    and any(e['id']==ident and e['provider'] in PROVIDERS and e.get('api_key') for e in self.entries()))

    def public(self):
        with self.lock:
            return {'providers':[{'id':key,'name':value['name']} for key,value in PROVIDERS.items()],
                    'trackers':[{'id':entry['id'],'provider':entry['provider'],'name':entry['name'],
                                 'has_key':True, **self.cache.get(entry['id'], {'status':'pending'}),
                                 'badge_ready':self.badge_ready(entry['id'])}
                                for entry in self.entries()]}

    def save(self, data):
        if not isinstance(data, dict):
            raise ValueError('Ugyldig trackeropsætning.')
        provider = data.get('provider')
        name = data.get('name', '')
        key = data.get('api_key', '')
        ident = data.get('id', '')
        if (not isinstance(provider,str) or provider not in PROVIDERS or not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
                or not isinstance(key, str) or not isinstance(ident, str)):
            raise ValueError('Vælg en understøttet tracker og et navn.')
        key = key.strip()
        if key and not re.fullmatch(r'[A-Za-z0-9_-]{16,512}', key):
            raise ValueError('API-nøglen har et ugyldigt format.')
        with self.recovery_lock, self.lock:
            entries = self.entries()
            existing = next((entry for entry in entries if entry['id'] == ident), None)
            if ident and existing is None:
                raise ValueError('Trackeren findes ikke længere.')
            if not existing and len(entries) >= 10:
                raise ValueError('Du kan tilføje op til 10 trackerkonti.')
            if not key:
                if not existing or existing['provider'] != provider:
                    raise ValueError('Indtast en API-nøgle.')
                key = existing['api_key']
            entry = {'id':ident or uuid.uuid4().hex,'provider':provider,'name':name.strip(),'api_key':key}
            changed = not existing or existing['api_key'] != key or existing['provider'] != provider
            entries = [entry if item['id'] == ident else item for item in entries] if existing else entries+[entry]
            atomic(self.path, json.dumps(entries))
            if changed:
                self.cache.pop(entry['id'], None)
                self.history.clear(entry['id'])
                self.prewarnings.clear(entry['id'])
            self.wake.set()
        return entry['id']

    def remove(self, ident):
        with self.recovery_lock, self.lock:
            entries = self.entries()
            if not any(entry['id'] == ident for entry in entries):
                raise ValueError('Trackeren findes ikke længere.')
            atomic(self.path, json.dumps([entry for entry in entries if entry['id'] != ident]))
            self.cache.pop(ident, None)
            self.history.clear(ident)
            self.prewarnings.clear(ident)

    @staticmethod
    def read_json(entry, url, params=None):
        provider = PROVIDERS.get(entry.get('provider'))
        detail = entry.get('provider')=='nordicbytes' and re.fullmatch(r'https://nordicbytes\.org/api/torrents/[0-9]+',url)
        if not provider or (not detail and url not in [provider[key] for key in ('url','torrents_url','notifications_url') if key in provider]):
            raise TrackerError('API-adressen passer ikke til den valgte tracker.')
        with requests.Session() as client:
            client.trust_env = False
            with client.get(url, params=params,
                    headers={'Authorization':'Bearer '+entry['api_key'], 'Accept':'application/json'},
                    timeout=(3,5), allow_redirects=False, stream=True) as response:
                if response.status_code in (401,403):
                    raise TrackerError('API-nøglen mangler adgang til kontodata. Kontrollér dens rettigheder.')
                if response.status_code == 429:
                    raise TrackerError('Trackeren begrænser API-kald. Prøver igen automatisk.')
                if response.status_code != 200:
                    raise TrackerError('Trackeren kunne ikke levere kontodata. Prøver igen automatisk.')
                raw = bytearray()
                for chunk in response.iter_content(8192):
                    raw.extend(chunk)
                    if len(raw) > 1024*1024:
                        raise TrackerError('Trackeren returnerede et for stort svar.')
                data = json.loads(raw)
        return data

    @staticmethod
    def fetch(entry):
        data = Trackers.read_json(entry, PROVIDERS[entry['provider']]['url'])
        if not isinstance(data,dict) or not isinstance(data.get('stats'),dict):
            raise TrackerError('Trackeren returnerede et ukendt dataformat.')
        stats = {}
        for field in STAT_FIELDS:
            value = data['stats'].get(field)
            stats[field] = value if type(value) in (int,float) and math.isfinite(value) else None
        warnings = data['stats'].get('warnings', {})
        if not isinstance(warnings,dict):
            warnings = {}
        stats['warnings'] = sum(v for k,v in warnings.items() if k in ('hnr','manual') and type(v) is int and v >= 0)
        if entry['provider'] == 'nordicbytes':
            hnr = warnings.get('hnr')
            stats['hit_and_runs'] = hnr if type(hnr) is int and hnr >= 0 else None
        events = data.get('events', {})
        events = events.get('global', []) if isinstance(events,dict) else []
        return {'username':str(data.get('username',''))[:80], 'stats':stats,
                'events':[{'title':str(event.get('title') or ('Global freeleech' if event.get('type')=='global_freeleech' else ''))[:200],
                           'type':str(event.get('type',''))[:80],
                           'starts_at':str(event.get('starts_at',''))[:40],
                           'ends_at':str(event.get('ends_at',''))[:40]}
                          for event in events[:20] if isinstance(event,dict)] if isinstance(events,list) else []}

    def refresh(self):
        with self.lock:
            entries = self.entries()
        for entry in entries:
            try:
                result = {**self.fetch(entry), 'status':'ok','error':None,'updated_at':time.time()}
            except Exception as exc:
                # Never expose remote response bodies, headers or exception URLs.
                result = {'status':'error', 'error':str(exc) if isinstance(exc,TrackerError)
                          else 'Trackeren er ikke tilgængelig. Prøver igen automatisk.'}
            if entry['provider'] == 'nordicbytes':
                try:
                    warnings, cursor = self.prewarnings.fetch(entry, self.read_json)
                    with self.lock:
                        if entry in self.entries():
                            self.prewarnings.store(entry['id'], warnings, cursor)
                    result['prewarning_error'] = None
                except Exception:
                    result['prewarning_error'] = 'NordicBytes-forvarsler kunne ikke hentes. Prøver igen ved næste opdatering.'
            if self.runtime and entry['provider']=='nordicbytes':
                with self.recovery_lock:
                    if entry not in self.entries():
                        continue
                    try:
                        self.prewarnings.recover(entry,self.read_json,self.runtime)
                    except Exception:
                        logging.getLogger(__name__).warning('Prewarning recovery unavailable this refresh')
            with self.lock:
                if entry not in self.entries():
                    continue
                result['prewarnings'] = self.prewarnings.recent(entry['id'])
                self.cache[entry['id']] = {**self.cache.get(entry['id'], {}), **result}
                if result['status']=='ok':
                    stats=result.get('stats',{})
                    try:
                        self.history.record(entry['id'],{'ratio':stats.get('ratio'),'seedbonus':stats.get('seedbonus'),
                            'credited_uploaded':stats.get('uploaded'),'credited_downloaded':stats.get('downloaded')},result['updated_at'])
                    except (OSError,ValueError,sqlite3.Error):
                        logging.getLogger(__name__).exception('Could not save tracker chart history')

        self.prewarnings.deliver()

    def run(self, stop):
        while not stop.is_set():
            self.wake.clear()
            self.refresh()
            self.wake.wait(ACCOUNT_REFRESH_SECONDS)
