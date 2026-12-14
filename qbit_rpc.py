"""Allowlisted qBittorrent RPC executed inside the VPN network namespace."""
import base64
from contextlib import nullcontext
import io
import json
import math
from pathlib import Path
import re
import sys
import time

import requests
from green_credit import CreditLedger, initial_ratio_limit, real_ratio

BASE = 'http://127.0.0.1:8080/api/v2/'
SEEDING_BASE_HOURS = 48
SEEDING_BUFFER_HOURS = 2
SEEDING_MINUTES = (SEEDING_BASE_HOURS + SEEDING_BUFFER_HOURS) * 60
SEEDING_SECONDS = SEEDING_MINUTES * 60
MAX_ACTIVE_DOWNLOADS = 8
DOWNLOAD_QUEUE_PREFERENCES = {
    'queueing_enabled': True,
    'max_active_downloads': MAX_ACTIVE_DOWNLOADS,
    'max_active_uploads': -1,
    'max_active_torrents': -1,
    'dont_count_slow_torrents': False,
}
ACTIVE_DOWNLOAD_STATES={'downloading','stalledDL','forcedDL','metaDL','forcedMetaDL'}
WAITING_DOWNLOAD_STATES={'queuedDL'}


def rss_download(row):
    return any(tag.strip().startswith('FjordSeed-RSS-') for tag in str(row.get('tags','')).split(','))


def download_queue_summary(rows):
    active=[r for r in rows if r.get('state') in ACTIVE_DOWNLOAD_STATES]
    waiting=[r for r in rows if r.get('state') in WAITING_DOWNLOAD_STATES]
    return {'active':len(active),'limit':MAX_ACTIVE_DOWNLOADS,'waiting':len(waiting),
            'rss_active':sum(rss_download(r) for r in active),'manual_active':sum(not rss_download(r) for r in active)}


def prioritize_rss_downloads(api,rows):
    """Stable RSS-first native queue; never start paused torrents or force downloads."""
    eligible=[r for r in rows if r.get('state') in ACTIVE_DOWNLOAD_STATES|WAITING_DOWNLOAD_STATES
              and type(r.get('priority')) is int and r['priority']>=0]
    ordered=sorted(eligible,key=lambda r:r['priority'])
    rss=[r for r in ordered if rss_download(r)]
    manual=[r for r in ordered if not rss_download(r)]
    if rss and manual and rss[-1]['priority']>manual[0]['priority']:
        # Move individually in reverse order: preserves order within RSS.
        for row in reversed(rss):
            api('torrents/topPrio',{'hashes':row['hash']})


def sync_download_queue(prefs=None, api=None):
    """Use one native queue for manual, gated RSS and native RSS downloads."""
    api = api or call
    if prefs is None:
        prefs = api('app/preferences').json()
    if any(prefs.get(key) != value for key, value in DOWNLOAD_QUEUE_PREFERENCES.items()):
        api('app/setPreferences', {'json': json.dumps(DOWNLOAD_QUEUE_PREFERENCES)})
        updated = api('app/preferences').json()
        if any(updated.get(key) != value for key, value in DOWNLOAD_QUEUE_PREFERENCES.items()):
            raise RuntimeError('Download queue settings were not applied')


def normalize_forced_downloads(api, rows):
    # Force-started incomplete torrents bypass qBittorrent's queue. Completed
    # seeders and manually stopped torrents must retain their existing state.
    hashes = [row['hash'] for row in rows if row.get('state') in ('forcedDL', 'forcedMetaDL')]
    if hashes:
        api('torrents/setForceStart', {'hashes': '|'.join(hashes), 'value': 'false'})


class SeedingRequirementError(ValueError):
    pass


def seed_ratio(value):
    try:
        ratio=float(value)
    except (ValueError,TypeError):
        return 1.0
    return max(1.0,ratio) if math.isfinite(ratio) else 1.0


def stop_requirement(row):
    target=1.0
    ratio=real_ratio(row)
    seconds=row.get('seeding_time')
    ratio_done=type(ratio) in (int,float) and math.isfinite(ratio) and ratio>=target
    time_done=type(seconds) in (int,float) and math.isfinite(seconds) and seconds>=SEEDING_SECONDS
    allowed=bool(ratio_done or time_done)
    return {'seeding_requirement_met':allowed,'required_seeding_seconds':SEEDING_SECONDS,
            'stop_reason':'' if allowed else 'Torrenten har endnu ikke opfyldt kravet om ratio 1:1 eller 50 timers seeding. Hvis du stopper eller fjerner den nu, kan trackeren registrere det som hit-and-run.'}


def sync_share_limits(api=None):
    api=api or call
    with CreditLedger().transaction() as ledger:
        rows=api('torrents/info').json()
        from deletion_events import confirm_deletions
        confirm_deletions(rows)
        normalize_forced_downloads(api, rows)
        prioritize_rss_downloads(api,rows)
        # Keep the previous removal rule from firing while qBittorrent moves
        # the files. A persisted policy also survives an app or worker restart.
        from download_storage import read as storage_read, CONFIG as storage_config, transaction
        storage_records=storage_read(storage_config/'download-storage.json',{})
        from partial_download import reconcile
        partial_errors=reconcile(api,rows,storage_records,ledger)
        rows=[r for r in rows if not storage_records.get(r['hash'],{}).get('partial')]
        pending=[r for r in rows if storage_records.get(r['hash'],{}).get('manual_seed_policy')]
        from download_storage import seeder_state, download_root
        for row in pending:
            if seeder_state(row,storage_records[row['hash']],download_root())!='seeded':
                continue
            with transaction() as entries:
                record=entries.get(row['hash'],{})
                if seeder_state(row,record,download_root())!='seeded':
                    continue
                policy=record['manual_seed_policy']
                ledger.update(row)
                apply_seeding_policy(api,ledger,row,policy,policy['extra_seed_hours'])
                for key in ('hash','infohash_v1','infohash_v2'):
                    if row.get(key) in entries: entries[row[key]].pop('manual_seed_policy',None)
        # Re-read native share actions on the next poll before enforcing them.
        pending_hashes={r['hash'] for r in pending}
        active_rows=[r for r in rows if r['hash'] not in pending_hashes]
        credits=[ledger.update(row) for row in active_rows]
        ledger.save()
        # Stop before publishing can start an asynchronous file move.
        holds=set(storage_read(Path('/rpc/prewarning-holds.json'),[]))
        eligible=[(row,credit) for row,credit in zip(active_rows,credits)
                  if not credit.get('move_pending') and not any(row.get(key) in holds for key in ('hash','infohash_v1','infohash_v2'))]
        for row,credit in eligible:
            converting=any(storage_records.get(row.get(k),{}).get('convert') for k in ('hash','infohash_v1','infohash_v2'))
            if credit.get('stop_on_complete') and not converting:
                finish_seeding(api,row,credit)
        from download_storage import publish_complete
        storage_errors = publish_complete(api, rows)
        from library_conversion import reconcile as reconcile_library
        storage_errors += reconcile_library(api, rows)
        for row in active_rows:
            apply_limits(api,row)
        for row,credit in eligible:
            converting=any(storage_records.get(row.get(k),{}).get('convert') for k in ('hash','infohash_v1','infohash_v2'))
            if (not credit.get('stop_on_complete') or converting) and finish_seeding(api,row,credit):
                from download_storage import forget
                forget([row.get(k) for k in ('hash','infohash_v1','infohash_v2')])
                for key in ('hash','infohash_v1','infohash_v2'):
                    ledger.entries.pop(str(row.get(key) or '').lower(),None)
        return storage_errors + partial_errors


def apply_limits(api,row,action=None):
    # Native limits can fire between polls and disconnect active downloaders.
    # The durable ledger owns the goal; qBittorrent retains the file action.
    if (row.get('ratio_limit')!=-1 or row.get('seeding_time_limit')!=-1
            or row.get('inactive_seeding_time_limit')!=-1
            or (action is not None and row.get('share_limit_action')!=action)):
        api('torrents/setShareLimits',{'hashes':row['hash'],'ratioLimit':-1,
            'seedingTimeLimit':-1,'inactiveSeedingTimeLimit':-1,
            'shareLimitAction':action or row.get('share_limit_action') or 'Stop'})


def apply_seeding_policy(api, ledger, row, policy, extra, change_action=True):
    entry=ledger.entries[row['hash'].lower()]
    entry['target']=policy['ratio_limit']
    if change_action:
        entry['ratio_only']=policy['ratio_action']=='delete_ratio'
        entry['adaptive_seeding']=policy['ratio_action']=='automatic'
        entry['stop_on_complete']=policy['ratio_action']=='stop_keep'
        entry['seed_minutes']=policy.get('seed_minutes')
        if policy['ratio_action']!='automatic':
            entry.pop('upload_potential',None)
    if extra is not None:
        entry['extra_seed_hours']=extra
    ledger.save()
    selected=('RemoveWithContent' if policy['ratio_action'] not in ('keep','stop_keep') else 'Stop') if change_action else None
    apply_limits(api,row,action=selected)


def initial_managed_ratio(hashes,target,ratio_only=False,adaptive=False,stop_on_complete=False,seed_minutes=None):
    initial_ratio_limit(hashes,target,ratio_only=ratio_only,adaptive=adaptive,stop_on_complete=stop_on_complete,seed_minutes=seed_minutes)  # Persist before add.
    return -1


def seeding_completion(row,credit):
    active=row.get('state') in {'uploading','stalledUP','forcedUP'}
    ratio=real_ratio(credit) if 'ratio' in credit else real_ratio(row)
    seconds=credit.get('seeding_time',row.get('seeding_time'))
    unlimited=row.get('share_limit_action') != 'RemoveWithContent'
    timed=credit.get('seed_minutes')
    valid_time=type(seconds) in (int,float) and math.isfinite(seconds)
    reached=not unlimited and (valid_time and seconds>=timed*60 if timed else
        ratio>=credit['ratio_limit'] or (not credit.get('ratio_only',False) and
        valid_time and seconds>=SEEDING_SECONDS+credit.get('extra_seed_hours',0)*3600))
    peers=row.get('num_leechs')
    speed=row.get('upspeed')
    known=(type(peers) is int and peers>=0 and type(speed) in (int,float)
           and math.isfinite(speed) and speed>=0)
    # The explicitly selected manual timer is a deadline, including during uploads.
    waiting=bool(not timed and active and reached and (not known or peers>0 or speed>0))
    extended=bool(not timed and active and reached and credit.get('adaptive_seeding') and credit.get('seeding_upload_potential'))
    return {'seeding_unlimited':unlimited,'seeding_goal_reached':bool(reached),'waiting_for_downloaders':waiting,
            'seeding_auto_extended':extended,
            'seeding_peer_status_known':known}


def finish_seeding(api,row,credit):
    from library_conversion import pending
    if pending(row['hash']):return
    from download_storage import read, CONFIG
    entries=read(CONFIG/'download-storage.json',{})
    record=next((entries.get(row.get(k)) for k in ('hash','infohash_v1','infohash_v2')
                 if entries.get(row.get(k))),None)
    if record and record.get('convert'):
        from conversion import finish
        return finish(api,row,credit,record)
    if credit.get('stop_on_complete'):
        # This explicit policy stops immediately, regardless of peers or ratio.
        # Keep the torrent, files and durable policy; never resume paused torrents.
        if (row.get('share_limit_action') == 'Stop'
                and row.get('state') in {'uploading','stalledUP','forcedUP','queuedUP'}
                and type(row.get('progress')) in (int,float) and row['progress'] >= 1):
            api('torrents/stop', {'hashes':row['hash']})
        return
    completion=seeding_completion(row,credit)
    if (row.get('state') not in {'uploading','stalledUP','forcedUP'}
            or not completion['seeding_goal_reached'] or completion['waiting_for_downloaders']
            or completion['seeding_auto_extended']):
        return
    action=row.get('share_limit_action')
    if action=='RemoveWithContent':
        from deletion_events import delete_completed
        from download_storage import transaction
        from merge_media import buffered_in_use
        with transaction():
            if row['hash'] not in buffered_in_use():
                return delete_completed(api, row, credit)


def extra_seed_hours(value):
    if type(value) not in (int,float) or not math.isfinite(value) or not 0 <= value <= 8760:
        raise ValueError('Ekstra seedtid skal være mellem 0 og 8760 timer.')
    return float(value)


def share_policy(data, *, manual=False):
    value = data.get('ratio_limit', -1)
    action = data.get('ratio_action', 'keep')
    if action == 'delete_time':
        if not manual:
            raise ValueError('Seed i X min kan kun vælges ved manuel download.')
        value = data.get('seed_minutes')
        try:
            minutes = float(value)
        except (TypeError, ValueError):
            raise ValueError('Seedtid skal være et helt antal minutter mellem 1 og 525600.') from None
        if isinstance(value, bool) or not math.isfinite(minutes) or not minutes.is_integer() or not 1 <= minutes <= 525600:
            raise ValueError('Seedtid skal være et helt antal minutter mellem 1 og 525600.')
        return {'ratio_limit':1.0, 'ratio_action':action, 'seed_minutes':int(minutes)}
    if action == 'stop_keep':
        return {'ratio_limit':1.0, 'ratio_action':action}
    try:
        ratio = float(value)
    except (TypeError, ValueError):
        raise ValueError('Vælg en gyldig stop-ratio.') from None
    if isinstance(value, bool) or not math.isfinite(ratio) or not (ratio == -1 or 0 <= ratio <= 10000):
        raise ValueError('Stop-ratio skal være mellem 0 og 10000.')
    if action not in ('keep', 'delete', 'delete_ratio', 'automatic') or (action != 'keep' and ratio < 0):
        raise ValueError('Vælg en stop-ratio og hvad der skal ske med filerne.')
    return {'ratio_limit':ratio, 'ratio_action':action}


def call(path, data=None, files=None, *, client=None):
    try:
        with (nullcontext(client) if client is not None else requests.Session()) as client:
            client.trust_env = False
            response = client.request('POST' if data is not None or files else 'GET', BASE + path,
                data=data, files=files, headers={'Referer':'http://127.0.0.1:8080/'}, timeout=5,
                allow_redirects=False)
            response.raise_for_status()
            return response
    except requests.RequestException:
        from green_credit import pause_seed_health
        pause_seed_health()
        raise


def check_original_action(data, row):
    if data.get('saved_original'):
        from download_storage import CONFIG, read, is_saved_original
        if not is_saved_original(row, read(CONFIG/'download-storage.json', {})):
            raise ValueError('Originalen er ikke længere tilgængelig i Seeder. Opdater oversigten.')


def execute(action, data):
    prefs = call('app/preferences').json()
    if prefs.get('current_network_interface') != 'tun0' or prefs.get('upnp') is not False:
        raise RuntimeError('Unsafe qBittorrent network settings')
    if action in ('search-plugins', 'search-install', 'search-start', 'search-results', 'search-stop', 'search-delete', 'search-resolve', 'search-test'):
        from torrent_search import execute as search_execute
        if action in ('search-start', 'search-install', 'search-resolve', 'search-test'):
            from qbit_worker import ready
            try:
                ready()
            except (ValueError, KeyError, TypeError, OSError):
                raise ValueError('VPN-forbindelsen er ikke klar. Søgning og hentning er blokeret, indtil VPN er aktiv igen.') from None
        # qBittorrent owns search jobs per WebUI session. Keep this job's
        # cookies across both API calls and subsequent isolated RPC processes.
        with requests.Session() as search_client:
            search_client.trust_env = False
            search_client.cookies.update(data.get('_search_session', {}))
            result = search_execute(action, data, lambda path, payload=None:
                                    call(path, payload, client=search_client))
            return {**result, '_search_session': search_client.cookies.get_dict()}
    if action in ('rss_prepare','rss_resolve'):
        from green_credit import BOOT_ID, SEED_HEALTH_TTL, seed_health
        from rss_gate import gate_rpc
        from qbit_worker import ready
        ready()
        health=seed_health()
        checked=health.get('monotonic')
        since=health.get('ready_since')
        if (health.get('ready') is not True or health.get('boot')!=BOOT_ID
                or type(checked) not in (int,float) or not 0<=time.monotonic()-checked<SEED_HEALTH_TTL
                or type(since) not in (int,float) or not math.isfinite(since)):
            raise ValueError('RSS afventer en klar qBittorrent-forbindelse.')
        return gate_rpc(action,data,call,since=max(since,data.get('app_started_at',since)))
    if action == 'rss_sync':
        from rss import sync_snapshot
        sync_snapshot()
        return {'ok':True}
    if action == 'traffic_history':
        # Once per ten minutes, independently of whether the browser is open.
        stats=call('sync/maindata?rid=0').json().get('server_state',{})
        return {key:stats.get(field) for key,field in (('real_uploaded','alltime_ul'),('real_downloaded','alltime_dl'))}
    if action in ('library-partial-preview','library-partial-approve'):
        from partial_download import review
        with CreditLedger().transaction():
            return review(call,data,approve=action=='library-partial-approve')
    if action == 'library-create-retained-folder':
        from download_storage import create_retained_folder
        return create_retained_folder(data.get('name'),data.get('plex_library',''))
    if action == 'library-retained-folders':
        from download_storage import retained_folders
        return retained_folders()
    if action == 'library-sort-retained':
        from download_storage import move_to_seeder
        if not isinstance(data.get('retained'), str) or not data['retained']:
            raise ValueError('Vælg en mappe i Behold.')
        with CreditLedger().transaction() as ledger:
            return move_to_seeder(call, data['hash'], retained=data['retained'], plex_library=data.get('plex_library',''), ledger_clock=ledger)
    if action == 'library-move-to-seeder':
        from download_storage import move_to_seeder
        with CreditLedger().transaction() as ledger:
            return move_to_seeder(call, data['hash'], data.get('policy'), ledger_clock=ledger)
    if action == 'status':
        from download_storage import seeder_state, download_root, sort_queue
        from partial_download import available
        library_root = download_root()
        from download_storage import is_saved_original, moving_progress, read as storage_read, CONFIG as storage_config
        storage_entries = storage_read(storage_config/'download-storage.json', {})
        fields = ('hash','name','size','progress','dlspeed','upspeed','state','ratio','num_seeds','num_leechs','num_complete','num_incomplete','eta',
                  'ratio_limit','share_limit_action','infohash_v1','infohash_v2','completed','amount_left','tags',
                  'seeding_time','seeding_time_limit','uploaded','downloaded','added_on','priority')
        torrents=[]
        with CreditLedger().snapshot() as ledger:
            rows = call('torrents/info').json()
            queue = {r['hash']:{'position':index, 'folder':Path(rec['target']).parent.name,
                                'active':bool(rec.get('sort_started') or r.get('state')=='moving'),
                                'error':rec.get('sort_error')}
                     for index,(r,rec) in enumerate(sort_queue(rows, storage_entries), 1)}
            credits=[ledger.update(row) for row in rows]
            for row,credit in zip(rows,credits):
                if any(storage_entries.get(row.get(k),{}).get('convert') for k in ('hash','infohash_v1','infohash_v2')):
                    credit={**credit,'ratio_limit':1,'ratio_only':False,'adaptive_seeding':False,
                            'stop_on_complete':False,'extra_seed_hours':0,'seed_minutes':None}
                storage_record = next((storage_entries[row[k]] for k in ('hash','infohash_v1','infohash_v2')
                                       if row.get(k) in storage_entries), {})
                state=seeder_state(row,storage_record,library_root)
                parent = Path(row.get('save_path') or '.').parent
                folder = str(parent.relative_to(library_root)) if state == 'library' and parent.is_relative_to(library_root) and parent != library_root else ''
                torrents.append({**{k:row.get(k) for k in fields},**credit,'retained_folder':folder,
                    'partial_available':available(row,storage_record),
                    'partial_pending':bool(storage_record.get('partial') and not storage_record['partial'].get('error')),
                    'partial_status':storage_record.get('partial',{}).get('status'),'sort_queue':queue.get(row['hash']),
                    'seeder_state':'moving' if state=='seeded' and storage_record.get('manual_seed_policy') else state,
                    'seeding_time_limit':(credit.get('seed_minutes') or SEEDING_MINUTES+credit.get('extra_seed_hours',0)*60) if row.get('share_limit_action')=='RemoveWithContent' and not credit.get('ratio_only',False) else -1,**stop_requirement({**row,**credit}),
                    'saved_original':is_saved_original(row,storage_entries), **seeding_completion(row,credit), **moving_progress(row,storage_entries)})
        return {'torrents':torrents,
                'download_queue':download_queue_summary(rows),
                'transfer':call('transfer/info').json(), 'port':prefs['listen_port'],
                'interface':prefs['current_network_interface'], 'version':call('app/version').text}
    if action in ('library-dolby-list','library-dolby-restore'):
        import dolby_jobs
        return dolby_jobs.listing() if action=='library-dolby-list' else dolby_jobs.queue(data.get('id'))
    if action=='library-shared-capacity':
        from conversion import available
        from download_storage import download_root
        return {'ready':available(download_root(),'server')}
    if action=='library-bitrates':
        from media_bitrates import listing
        return listing(data.get('files',[]))
    if action in ('library-shared-queue','library-shared-status','library-shared-complete','library-shared-cancel','library-shared-error','library-shared-fallback'):
        import shared_library
        if action=='library-shared-queue':return shared_library.queue(call,data)
        if action=='library-shared-fallback':return shared_library.fallback(call,data.get('id'),data.get('device'))
        if action=='library-shared-complete':return shared_library.complete(call,data.get('id'),data.get('device'))
        if action=='library-shared-cancel':return shared_library.cancel(call,data.get('id'),data.get('device'))
        if action=='library-shared-error':return shared_library.failed(data.get('id'),data.get('device'),data.get('detail'))
        return shared_library.status(call,data.get('id'),data.get('device'),claim=data.get('claim') is True)
    if action.startswith('library-merge-'):
        import merge_media
        return merge_media.dispatch(call, action.removeprefix('library-merge-'), data)
    if action.startswith('library-subtitle-'):
        import subtitle_media
        return subtitle_media.dispatch(call, action.removeprefix('library-subtitle-'), data)
    if action.startswith('library-workflow-'):
        import conversion_workflow as workflow
        kind = action.removeprefix('library-workflow-')
        if kind == 'tick':
            workflow.tick(call, call('torrents/info').json())
            return {'ok':True}
        if kind == 'refresh-pending': return workflow.refresh_pending()
        if kind == 'refresh-update': return workflow.refresh_update(data)
        if kind == 'list': return workflow.listing(call)
        if kind == 'media': return workflow.details(call, data.get('id'))
        if kind == 'skip': return workflow.skip(call, data)
        if kind == 'queue': return workflow.enqueue(call, data)
        if kind == 'cancel': return workflow.cancel(data.get('id'))
        if kind == 'retry': return workflow.retry(data.get('id'))
        raise ValueError('Ukendt konverteringshandling.')
    if action in ('library-list','library-convert','library-retry','library-cancel'):
        from library_conversion import listing, queue, retry, cancel
        if action == 'library-list':return listing(call)
        if action == 'library-convert':return queue(call,data.get('id'),data.get('bitrate'),conversion_mode=data.get('conversion_mode','video'),selected_audio_tracks=data.get('selected_audio_tracks'))
        if action == 'library-cancel':cancel(data.get('id'));return {'ok':True}
        retry(data.get('id'));return {'ok':True}
    if action == 'conversion-retry':
        ident=data.get('hash','')
        if not re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}',ident):raise ValueError('Invalid hash')
        from conversion import retry
        retry(ident)
        return {'ok':True}
    if action == 'add':
        from conversion import choice
        convert=choice(data.get('convert',False))
        if convert:
            data={**data,'ratio_limit':1,'ratio_action':'delete'}
        policy = share_policy(data, manual=True)
        from torrent_meta import magnet_meta, torrent_meta
        meta=magnet_meta(data['magnet']) if data.get('magnet') else torrent_meta(base64.b64decode(data['torrent'],validate=True))
        if data.get('only_if_missing') is True:
            hashes = set(meta['hashes'])
            for current in call('torrents/info').json():
                if any(str(current.get(key,'')).lower() in hashes for key in ('hash','infohash_v1','infohash_v2')):
                    return {'ok':True,'already_present':True}
        from download_storage import prepare
        options = {'savepath':prepare(meta['hashes'],name=meta.get('name',''),convert=convert,retained=data.get('retained',''),plex_library=data.get('plex_library','')), 'autoTMM':'false', 'stopped':'false', 'forceStart':'false',
                   'ratioLimit':initial_managed_ratio(meta['hashes'],seed_ratio(policy['ratio_limit']),ratio_only=policy['ratio_action']=='delete_ratio',adaptive=policy['ratio_action']=='automatic',stop_on_complete=policy['ratio_action']=='stop_keep',seed_minutes=policy.get('seed_minutes')),
                   'seedingTimeLimit':-1, 'inactiveSeedingTimeLimit':-1,
                   'shareLimitAction':'RemoveWithContent' if policy['ratio_action'] not in ('keep','stop_keep') else 'Stop'}
        if data.get('magnet'):
            response = call('torrents/add', {**options, 'urls':data['magnet']})
        else:
            raw = base64.b64decode(data['torrent'], validate=True)
            response = call('torrents/add', options,
                            {'torrents':('upload.torrent', io.BytesIO(raw), 'application/x-bittorrent')})
        if response.text.strip() != 'Ok.':
            result = response.json()
            if (result.get('failure_count', 0) or
                    result.get('success_count', 0) + result.get('pending_count', 0) < 1):
                raise ValueError('qBittorrent rejected torrent')
    elif action == 'ratio':
        ident=data.get('hash','')
        if not re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',ident):
            raise ValueError('Invalid hash')
        from download_storage import read,CONFIG
        if read(CONFIG/'download-storage.json',{}).get(ident.lower(),{}).get('convert'):
            raise ValueError('Konverterede downloads bruger ratio 1:1 eller 50 timers seeding.')
        policy=share_policy(data, manual=True)
        ratio=policy['ratio_limit']
        extra=extra_seed_hours(data['extra_seed_hours']) if 'extra_seed_hours' in data else None
        if ratio<1:
            raise ValueError('Stop-ratio skal være mindst 1.')
        with CreditLedger().transaction() as ledger:
            rows=call('torrents/info?hashes='+ident).json()
            if len(rows)!=1 or rows[0].get('hash','').lower()!=ident.lower():
                raise ValueError('Torrent not found')
            check_original_action(data, rows[0])
            if data.get('in_seeder'):
                from download_storage import seeder_state, download_root
                record = read(CONFIG/'download-storage.json', {}).get(ident.lower(), {})
                if seeder_state(rows[0], record, download_root()) != 'seeded':
                    raise ValueError('Torrenten er ikke længere klar i Seeder.')
            existing=ledger.update(rows[0])
            if policy['ratio_action']=='delete_time' and (rss_download(rows[0]) or not (existing.get('seed_minutes') or data.get('saved_original'))):
                raise ValueError('Seed i X min kan kun vælges ved manuel tilføjelse.')
            apply_seeding_policy(call, ledger, rows[0], policy, extra, 'ratio_action' in data)
    elif action in ('start','stop','delete','delete-files'):
        if not re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}', data.get('hash','')):
            raise ValueError('Invalid hash')
        from download_storage import read,CONFIG
        partial=read(CONFIG/'download-storage.json',{}).get(data['hash'].lower(),{}).get('partial')
        if partial and not partial.get('error'):
            raise ValueError('Vent på flytningen af de færdige filer.')
        payload = {'hashes':data['hash']}
        if action=='delete' and type(data.get('delete_files',False)) is not bool:
            raise ValueError('Invalid file deletion choice')
        if action in ('stop','delete','delete-files'):
            with CreditLedger().transaction() as ledger:
                rows=call('torrents/info?hashes='+data['hash']).json()
                if len(rows)!=1 or rows[0].get('hash','').lower()!=data['hash'].lower():
                    raise ValueError('Torrent not found')
                check_original_action(data, rows[0])
                credit=ledger.update(rows[0])
            requirement=stop_requirement({**rows[0],**credit})
            if not requirement['seeding_requirement_met'] and data.get('confirm_early_stop') is not True:
                raise SeedingRequirementError(requirement['stop_reason'])
        if action=='delete-files':
            from download_storage import delete_torrent_files
            # The background publisher/auto-remover uses the same ledger lock.
            with CreditLedger().transaction():
                return delete_torrent_files(call,rows[0],prefs)
        if action == 'delete':
            payload['deleteFiles'] = 'true' if data.get('delete_files',False) else 'false'
        if action=='start':
            from download_storage import files_deleted,prepare_file_restart
            if partial and partial.get('error'):
                from download_storage import transaction
                with transaction() as entries:
                    entry=entries.get(data['hash'].lower(),{})
                    if entry.get('partial')==partial:
                        entry.pop('partial')
            if files_deleted(data['hash'].lower()):
                prepare_file_restart(data['hash'].lower())
                call('torrents/recheck',payload)
        call('torrents/' + action, payload)
        if action=='start':
            from download_storage import set_files_deleted
            set_files_deleted([data['hash'].lower()],False)
        if action=='delete':
            from download_storage import forget
            forget([data['hash'].lower()])
            with CreditLedger().transaction() as ledger:
                ledger.entries.pop(data['hash'].lower(),None)
    else:
        raise ValueError('Unsupported operation')
    return {'ok':True}


if __name__ == '__main__':
    job={}
    try:
        ident = sys.argv[1]
        if not re.fullmatch('[a-f0-9]{32}', ident):
            raise ValueError()
        job = json.loads((Path('/rpc') / (ident + '.json')).read_text())
        print(json.dumps(execute(job['action'], job.get('data', {}))))
    except SeedingRequirementError as exc:
        print(json.dumps({'error':str(exc),'code':'seeding_requirement'}))
        sys.exit(1)
    except ValueError as exc:
        message=str(exc) if job.get('action','').startswith(('library-', 'search-')) else 'qBittorrent kunne ikke udføre handlingen. Kontrollér VPN-status og torrentfilen.'
        print(json.dumps({'error':message}))
        sys.exit(1)
    except Exception:
        print(json.dumps({'error':'qBittorrent kunne ikke udføre handlingen. Kontrollér VPN-status og torrentfilen.'}))
        sys.exit(1)
