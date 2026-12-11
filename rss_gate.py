"""Check RSS publication dates before adding torrents inside the VPN."""
import base64
import hashlib
import io
import ipaddress
import json
from pathlib import Path
import re
import socket
import time
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from rss import PREFIX, validate_feed, folder_path, date_matches, title_matches, size_matches, article_timestamp
from state import atomic
from torrent_meta import magnet_meta, torrent_meta
from tracker_providers import PROVIDERS
from qbit_rpc import seed_ratio, initial_managed_ratio
from benefits import effective_freeleech


def budget_message(budget):
    return {
        'measurement_error':'RSS afventer, at det midlertidige lager kan måles sikkert.',
        'unknown_size':'RSS-posten afventer kendt størrelse i torrentmetadata. Intet indhold er startet.',
        'too_large':'RSS-posten er større end den samlede lagergrænse og springes over.',
        'candidate_space':'RSS-posten afventer tilstrækkelig plads under den samlede lagergrænse.',
        'pending':'Dette feed afventer en ny måling af det midlertidige lager.',
        'limit':'Dette feed afventer plads: den samlede lagergrænse er nået. Ved genoptagelse hentes kun nye poster fra genaktiveringstidspunktet.',
    }.get(budget.get('reason'), 'Dette feed afventer plads til nye feedposter.')


def fingerprint(feed):
    return hashlib.sha256(json.dumps(feed,sort_keys=True).encode()).hexdigest()


def article_size(article):
    """Optional advertised payload size. Metadata still decides final admission."""
    value=article.get('contentlength')
    if isinstance(value,str) and re.fullmatch(r'[0-9]{1,16}',value):
        value=int(value)
    return value if type(value) is int and value>0 else None


def feed_space(candidates, feed, budget):
    """Assess this feed's eligible unread items, including when the cap is full."""
    sizes=[article_size(c[3]) for c in candidates]
    sizes=[size for size in sizes if size is None or feed.get('max_size_bytes') is None
           or size<=feed['max_size_bytes']]
    known=[size for size in sizes if size is not None]
    available=budget.get('available_bytes',0)
    fits=sum(size<=available for size in known)
    unknown=len(sizes)-len(known)
    return {'eligible':len(sizes), 'fits':fits, 'unknown':unknown,
            'smallest_bytes':min(known) if known else None, 'available_bytes':available,
            'paused':bool(sizes and not fits and (not unknown or budget.get('reason')=='limit'))}


def feed_space_message(assessment):
    def gb(value):return f'{value/1024**3:.2f}'.replace('.',',')+' GB'
    text=f"Ingen af feedets {assessment['eligible']} aktuelle poster kan være under grænsen. "
    if assessment['smallest_bytes'] is not None:
        text+='Mindste oplyste størrelse: '+gb(assessment['smallest_bytes'])+'. '
    text+='Plads til nye downloads: '+gb(assessment['available_bytes'])+'. '
    return text+'Ved genoptagelse hentes kun nye poster; andre feeds vurderes hver for sig.'


def badges_match(result,feed,now=None):
    """Every selected badge must be verified on the same exact-hash tracker match."""
    badges=feed.get('required_badges',[])
    if not badges:
        return True
    now=time.time() if now is None else now
    stamp=result.get('checked_at')
    if result.get('status')!='matched' or type(stamp) not in (int,float) or not 0<=now-stamp<30:
        return False
    return any(m.get('tracker_id')==feed['tracker_id'] and all(
        type(effective_freeleech(m,now)) in (int,float) and effective_freeleech(m,now)==100 if b=='freeleech' else m.get(b) is True
        for b in badges) for m in result.get('matches',[]))


def read_json(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def fetch_metadata(url):
    """Only metadata, never torrent payload. Runs in the VPN container."""
    with requests.Session() as client:
        client.trust_env=False
        for _ in range(5):
            if url.startswith('magnet:?'):
                return magnet_meta(url), {'magnet':url}
            validate_feed(dict(name='metadata',url=url,enabled=False,ratio_limit=1))
            parsed=urlsplit(url)
            addresses=socket.getaddrinfo(parsed.hostname,parsed.port or (443 if parsed.scheme=='https' else 80),type=socket.SOCK_STREAM)
            if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
                raise ValueError('Torrent metadata must be public')
            with client.get(url,timeout=(3,5),allow_redirects=False,stream=True) as response:
                if response.is_redirect:
                    url=urljoin(url,response.headers['Location'])
                    continue
                response.raise_for_status()
                chunks=[]
                total=0
                for chunk in response.iter_content(65536):
                    total+=len(chunk)
                    if total>4*1024*1024:
                        raise ValueError('Torrent metadata too large')
                    chunks.append(chunk)
                raw=b''.join(chunks)
                return torrent_meta(raw), {'torrent':base64.b64encode(raw).decode()}
    raise ValueError('Too many metadata redirects')


def gate_rpc(action,data,api,root=Path('/config'),*,since=None):
    from rss_budget import admission_lock
    with admission_lock(root):
        return _gate_rpc(action, data, api, root, since)


def _gate_rpc(action,data,api,root,since):
    ident=data.get('feed_id','')
    if not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident):
        raise ValueError('Invalid feed')
    source=next((e for e in read_json(root/'fjord-rss.json',[]) if e['id']==ident),None)
    if not source or fingerprint(source)!=data.get('revision'):
        raise ValueError('Feed changed')
    feed={**validate_feed(source),'id':ident}
    if not feed['enabled']:
        raise ValueError('Download gate inactive')
    name=PREFIX+ident
    rule=api('rss/rules').json().get(name)
    if not rule or rule.get('enabled') is not False or rule.get('mustContain')!='' or rule.get('affectedFeeds')!=[feed['url']]:
        raise ValueError('RSS rules not synchronized')
    pending_path=root/('rss-pending-'+ident+'.json')
    history_path=root/('rss-history-'+ident+'.json')
    history=read_json(history_path,{'done':[], 'retry':{}})
    pending=read_json(pending_path,{})

    def pause_storage():
        if not history.get('storage_paused'):
            history['storage_paused']=True
            atomic(history_path,json.dumps(history))

    def after_resume(article):
        stamp=article_timestamp(article.get('date'))
        # A saved feed date permits catch-up across app and VPN restarts.
        recovery_cutoff = None if feed.get('download_from') else since
        return all(cutoff is None or (stamp is not None and stamp>=cutoff)
                   for cutoff in (recovery_cutoff, history.get('resumed_after')))

    now=time.time()
    if pending and (pending['revision']!=data['revision'] or not 0<=now-pending['created_at']<600
                    or not after_resume(pending)):
        pending_path.unlink(missing_ok=True)
        pending={}
    if action=='rss_prepare':
        from rss_budget import status
        budget = status(api, root)
        if budget['paused'] and budget.get('reason')!='limit':
            pause_storage()
            return {'storage_blocked': True, 'storage_budget': budget}
        size_skipped=0
        storage_skipped=0
        if not pending or budget['paused'] or history.get('storage_paused'):
            item=api('rss/items?withData=true').json().get(name,{})
            if item.get('url')!=feed['url'] or item.get('hasError'):
                raise ValueError('RSS feed unavailable')
            articles=item.get('articles',[])
            candidates=[]
            for article in articles:
                url=article.get('torrentURL') or article.get('link','')
                if (article.get('isRead') is True or not date_matches(article,feed) or not after_resume(article) or not title_matches(article,feed)
                        or not isinstance(url,str) or not url):
                    continue
                token=hashlib.sha256((str(article.get('id',''))+'\n'+url).encode()).hexdigest()
                if token not in history['done']:
                    candidates.append((history['retry'].get(token,0),token,url,article))
            if budget.get('near_limit'):
                assessment=feed_space(candidates,feed,budget)
                if assessment['paused']:
                    pause_storage()
                    # Pause this feed only. Re-evaluate the current feed and free
                    # space on the next tick, without changing its enabled flag.
                    return {'storage_skipped':assessment['eligible'], 'storage_paused':True,
                            'storage_assessment':assessment}
                if budget['paused']:
                    pause_storage()
                    # Empty/already-consumed feeds have no pending payload to
                    # pause. Still keep a previously prepared add behind the cap.
                    return {}
            if history.get('storage_paused'):
                # Durable boundary: discard backlog and any pre-pause preparation.
                history.update(storage_paused=False,resumed_after=now)
                atomic(history_path,json.dumps(history))
                pending_path.unlink(missing_ok=True)
                pending={}
                candidates=[c for c in candidates if after_resume(c[3])]
            # Oldest attempts first: busy feeds must not starve later entries.
            deadline=time.monotonic()+8
            for _,token,url,article in sorted(candidates,key=lambda c:c[0]):
                if token in history['done'] or history['retry'].get(token,0)>now:
                    continue
                if time.monotonic()>=deadline:
                    break
                advertised=article_size(article)
                if advertised is not None:
                    if feed.get('max_size_bytes') is not None and advertised>feed['max_size_bytes']:
                        size_skipped+=1
                        continue
                    if budget['limit_bytes'] is not None and advertised>budget.get('available_bytes',0):
                        storage_skipped+=1
                        continue
                # A broken item must not starve later articles.
                history['retry'][token]=now+300
                active_tokens={c[1] for c in candidates}
                history['retry']={k:v for k,v in history['retry'].items() if k in active_tokens}
                atomic(history_path,json.dumps(history))
                meta,payload=fetch_metadata(url)
                if not size_matches(meta,feed):
                    size_skipped+=1
                    continue
                if not meta.get('name'):
                    meta['name']=str(article.get('title',''))[:200]
                pending={'token':token,'meta':meta,'payload':payload,'date':article.get('date'),'title':article.get('title'),'article_id':article.get('id'),
                         'revision':data['revision'],'created_at':now}
                atomic(pending_path,json.dumps(pending))
                break
        return ({k:pending[k] for k in ('token','meta') if k in pending} if pending else
                {'storage_skipped':storage_skipped} if storage_skipped else
                {'size_skipped':size_skipped} if size_skipped else {})
    if action!='rss_resolve' or not pending or pending['token']!=data.get('token'):
        raise ValueError('Candidate expired')
    if data.get('approved') is True:
        if not badges_match(data.get('benefits',{}),feed):
            raise ValueError('Selected badges not verified')
        if history.get('storage_paused') or not after_resume(pending) or not date_matches(pending,feed):
            raise ValueError('Article predates feed start or has no date')
        if not title_matches(pending,feed):
            raise ValueError('Article does not match title filters')
        if not size_matches(pending['meta'],feed):
            raise ValueError('Torrent exceeds maximum size or size is unknown')
        hashes=pending['meta']['hashes']
        if sorted(hashes)!=sorted(data.get('hashes',[])):
            raise ValueError('Torrent identity changed')
        keys=[pending['token'],*hashes]
        existing=api('torrents/info?'+urlencode({'hashes':'|'.join(hashes)})).json()
        already_added=existing or any(h in history['done'] for h in hashes)
        if not already_added and feed.get('convert'):
            from conversion import require_enabled
            require_enabled()  # Do not consume RSS history while disabled/offline.
            feed={**feed,'ratio_limit':1,'ratio_action':'delete'}
        if not already_added:
            from rss_budget import status, release
            budget = status(api, root, candidate=pending['meta'], reserve=True)
            if budget.get('fits') is False:
                pause_storage()
                if not budget['paused']:
                    history['retry'][pending['token']]=now+60
                    atomic(history_path,json.dumps(history))
                    pending_path.unlink(missing_ok=True)
                return {'storage_blocked': True, 'storage_budget': budget}
            from download_storage import prepare
            try:
                path=prepare(hashes, feed['folder'],name=pending['meta'].get('name') or pending.get('title',''),convert=feed.get('convert',False))
            except Exception:
                release(root, hashes)
                raise
        # Record intent before POST: an ambiguous timeout must not start it twice.
        history['done']=list(dict.fromkeys([*history['done'],*keys]))
        atomic(history_path,json.dumps(history))
        if not already_added:
            options={'savepath':str(path),'stopped':'false','forceStart':'false','autoTMM':'false',
                     'tags':'FjordSeed-RSS-'+ident,'ratioLimit':initial_managed_ratio(hashes,seed_ratio(feed['ratio_limit']),ratio_only=feed['ratio_action']=='delete_ratio',adaptive=feed['ratio_action']=='automatic',stop_on_complete=feed['ratio_action']=='stop_keep'),
                     'seedingTimeLimit':-1,'inactiveSeedingTimeLimit':-1,
                     'shareLimitAction':'RemoveWithContent' if feed['ratio_action'] not in ('keep','stop_keep') else 'Stop'}
            payload=pending['payload']
            if payload.get('magnet'):
                response=api('torrents/add',{**options,'urls':payload['magnet']})
            else:
                raw=base64.b64decode(payload['torrent'],validate=True)
                response=api('torrents/add',options,{'torrents':('rss.torrent',io.BytesIO(raw),'application/x-bittorrent')})
            if response.text.strip()!='Ok.':
                result=response.json()
                if result.get('failure_count',0) or result.get('success_count',0)+result.get('pending_count',0)<1:
                    from rss_budget import release
                    release(root, hashes)
                    history['done']=[k for k in history['done'] if k not in keys]
                    atomic(history_path,json.dumps(history))
                    raise ValueError('Torrent rejected')
        if not already_added or any('FjordSeed-RSS-'+ident in str(row.get('tags','')).split(',') for row in existing):
            from green_credit import CreditLedger
            with CreditLedger().transaction() as ledger:
                ledger.record_rss_title(ident, hashes[0], pending['meta'].get('name') or pending.get('title'))
        # Share read history with native RSS when the user switches to "All".
        # Never omit articleId: qBittorrent would mark the entire feed as read.
        if isinstance(pending.get('article_id'),str) and pending['article_id']:
            api('rss/markAsRead',{'itemPath':name,'articleId':pending['article_id']})
    else:
        history['retry'][pending['token']]=now+300
        atomic(history_path,json.dumps(history))
    pending_path.unlink(missing_ok=True)
    return {'ok':True}


class RssGate:
    def __init__(self,rss,runtime,state,benefits=None):
        self.rss,self.runtime,self.state=rss,runtime,state
        self.benefits=benefits
        self.reports={}
        self.storage_paused=set()
        self.started_at=time.time()

    def tick(self):
        with self.rss.lock:
            entries=self.rss.entries()
        for feed in entries:
            self.storage_paused.discard(feed['id'])
            if not feed['enabled']:
                continue
            try:
                if not self.state.get()['enabled']:
                    continue
                required=bool(feed.get('required_badges'))
                trackers=self.benefits.trackers if self.benefits is not None else None
                tracker=None
                if required:
                    if trackers is None or not trackers.badge_ready(feed['tracker_id']):
                        self.reports[feed['id']]='Afventer aktiv tracker-API. Valgte badges skal bekræftes før download.'
                        continue
                    with trackers.lock:
                        tracker=next((e for e in trackers.entries() if e['id']==feed['tracker_id']),None)
                    provider=PROVIDERS.get(tracker['provider']) if tracker else None
                    if not provider or urlsplit(feed['url']).hostname not in provider['hosts']:
                        self.reports[feed['id']]='RSS-feedet og den valgte tracker passer ikke sammen. Ret trackerkontoen før download.'
                        continue
                request={'feed_id':feed['id'],'revision':fingerprint(feed),'app_started_at':self.started_at}
                candidate=self.runtime.rpc('rss_prepare',request)
                if candidate and candidate.get('storage_blocked'):
                    self.reports[feed['id']]=budget_message(candidate['storage_budget'])
                    continue
                if candidate and candidate.get('storage_skipped'):
                    if candidate.get('storage_paused'):
                        self.storage_paused.add(feed['id'])
                    self.reports[feed['id']]=(feed_space_message(candidate['storage_assessment']) if candidate.get('storage_assessment') else
                        'Feedet er automatisk på lagerpause: ingen af de aktuelle feedposter kan være under grænsen. Andre feeds fortsætter, og dette feed genoptager med nye poster, når der er plads.' if candidate.get('storage_paused') else
                        'RSS-poster afventer plads under den samlede lagergrænse. Størrelsen er læst direkte fra feedet; intet indhold er startet.')
                    continue
                if candidate and candidate.get('size_skipped'):
                    self.reports[feed['id']]='Feedposter sprunget over: for store eller med ukendt størrelse. Kontrolleres igen senere.'
                    continue
                if not candidate:
                    self.reports[feed['id']]=('Afventer nye feedposter, der matcher titelfilteret og startdatoen.'
                                             if feed.get('title_include') or feed.get('title_exclude') else
                                             'Afventer nye feedposter fra den valgte startdato. Poster uden dato springes over.'
                                             if feed.get('download_from') else 'Afventer nye feedposter.')
                    continue
                result={}
                if not size_matches(candidate['meta'],feed):
                    self.runtime.rpc('rss_resolve',{'feed_id':feed['id'],'revision':fingerprint(feed),
                        'token':candidate['token'],'approved':False})
                    self.reports[feed['id']]='Torrent sprunget over: for stor eller med ukendt størrelse.'
                    continue
                if required:
                    # Fresh request rather than the frozen display snapshot.
                    result=self.benefits.request(candidate['meta'],feed['tracker_id'],priority=1,max_age=30)
                    if result.get('status')=='pending':
                        self.reports[feed['id']]='Kontrollerer de valgte badges hos trackeren…'
                        continue
                elif self.benefits is not None:
                    self.benefits.snapshot(candidate['meta'])
                approved=badges_match(result,feed)
                # Serialize with edits and connection changes. Recheck immediately before add.
                with self.state.lock, self.rss.lock:
                    current=next((e for e in self.rss.entries() if e['id']==feed['id']),None)
                    if current!=feed or not self.state.get()['enabled']:
                        continue
                    if required:
                        with trackers.lock:
                            if tracker not in trackers.entries() or not trackers.badge_ready(feed['tracker_id']):
                                continue
                            if approved:
                                self.benefits.remember(candidate['meta'],result)
                            resolved=self.runtime.rpc('rss_resolve',{**request,
                                'token':candidate['token'],'hashes':candidate['meta']['hashes'],
                                'approved':approved,'benefits':result})
                    else:
                        resolved=self.runtime.rpc('rss_resolve',{**request,
                            'token':candidate['token'],'hashes':candidate['meta']['hashes'],'approved':True})
                self.reports[feed['id']]=(budget_message(resolved['storage_budget']) if resolved.get('storage_blocked') else
                    'Feedpost tilføjet.' if approved else 'Valgte badges er ikke alle bekræftet. Torrenten springes over og kontrolleres igen senere.')
            except Exception:
                self.reports[feed['id']]='Afventer VPN eller feedsynkronisering.'

    def run(self,stop):
        while not stop.is_set():
            self.tick()
            stop.wait(10)
