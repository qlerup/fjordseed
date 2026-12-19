"""Sequential library review queue; preserve originals with or without torrents."""
import json
import os
from pathlib import Path
import subprocess
import time
import uuid

import download_storage as storage
import library_conversion as library
from conversion_media import original_video_kbps
from conversion_options import MODES, normalize
from state import atomic


def ledger(): return storage.CONFIG/'conversion-workflow.json'

def read(): return storage.read(ledger(), {'jobs': [], 'skipped': {}})

def save(data): atomic(ledger(), json.dumps(data))


def browser_fingerprint(stamp):
    # Nanosecond timestamps exceed JavaScript's safe integer range. Keep the
    # internal integer representation, but send decimal strings to browsers.
    return [str(part) for part in stamp]


def fingerprint_matches(received, stamp):
    # Accept exact legacy integers as well; never round away real file changes.
    return (isinstance(received, list) and len(received) == len(stamp)
            and all(type(part) in (str, int) for part in received)
            and browser_fingerprint(received) == browser_fingerprint(stamp))


def media_info(path):
    stamp = library.fingerprint(path)
    cache = storage.CONFIG/'conversion-media'/ (library.key(path)+'.json')
    stored = storage.read(cache, {})
    if stored.get('fingerprint') == stamp: return stored['media']
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-show_chapters',
                             '-of', 'json', str(path)], capture_output=True, text=True, check=True, timeout=8)
    media = json.loads(result.stdout)
    if not any(s.get('codec_type') == 'video' for s in media.get('streams', [])):
        raise ValueError('Filen indeholder ikke et videospor.')
    cache.parent.mkdir(parents=True, exist_ok=True)
    atomic(cache, json.dumps({'fingerprint':stamp, 'media':media}))
    return media


def details(api, ident):
    # Reading one header does not require re-querying every torrent/owner. The
    # actual queue still validates ownership through the complete inventory.
    root = library.checked(storage.download_root())
    found = None
    seen = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in ('Seeder', 'seedingmappe')
                         and not (Path(folder) == root and d == 'Originals')
                         and not (Path(folder)/d).is_symlink())
        for name in sorted(names):
            path = Path(folder)/name
            if path.suffix.lower() not in library.VIDEO or path.is_symlink(): continue
            seen += 1
            if library.key(path) == ident:
                found = library.checked(path); break
        if found or seen >= 5000: break
    if not found: raise ValueError('Filmen findes ikke længere i biblioteket.')
    try: media = media_info(found)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise ValueError('Medieoplysninger kunne ikke læses. Prøv igen; filmen er ikke ændret.') from None
    try:
        rate = original_video_kbps(media)
    except ValueError:  # Multiple video tracks cannot use the single-track target.
        rate = None
    return {'original_kbps': rate, 'media': media, 'fingerprint': browser_fingerprint(library.fingerprint(found))}


def skipped_modes(state, ident, stamp):
    stamps = state.get('skip_fingerprints', {})
    return [mode for mode, ids in state['skipped'].items() if ident in ids
            and stamps.get(mode, {}).get(ident, stamp) == stamp]


def completed_modes(flag, jobs):
    if not flag: return []
    job = jobs.get(flag.get('id'), {})
    mode = flag.get('conversion_mode') or job.get('options', {}).get('mode') or job.get('conversion_mode', 'video')
    return ['full', 'video', 'audio'] if mode == 'full' else [mode] if mode in MODES else []


def listing(api):
    result = library.inventory(api)
    state = read()
    library_jobs = storage.read(library.ledger(), {})
    for item in result['items']:
        row = item.pop('_row', None) or {}
        path = Path(item.pop('_path'))
        item.pop('_prior', None)
        item['hash'] = row.get('hash')
        item['title'] = row.get('name') or path.stem
        stamp = library.fingerprint(path)
        item['fingerprint'] = browser_fingerprint(stamp)
        item['skipped_modes'] = skipped_modes(state, item['id'], stamp)
        item['completed_modes'] = completed_modes(item['converted'], library_jobs)
        item['source'] = 'converted' if item['converted'] else 'torrent' if row else 'manual'
        if item.get('manual_eligible'):
            item['eligible'] = True
            item['reason'] = ('Originalen bevares på sin plads, da flere torrents kan bruge filen.'
                if item['torrent_status'] == 'ambiguous' else 'Originalen gemmes i Originals, medmindre du vælger sletning efter konvertering.')
        for job in library_jobs.values():
            if (job.get('manual') and job.get('phase') == 'published' and job.get('source') == str(path)
                    and job.get('source_fingerprint') == stamp):
                item['completed_modes'] = sorted(set(item['completed_modes'] + completed_modes(
                    {'conversion_mode':job['options']['mode']}, {})))
        item['reviewed_modes'] = sorted(set(item['skipped_modes'] + item['completed_modes']))
        cache = storage.read(storage.CONFIG/'conversion-media'/(item['id']+'.json'), {})
        if cache.get('fingerprint') == library.fingerprint(path): item['media'] = cache['media']
    active = [j for j in state['jobs'] if j['state'] not in ('done', 'cancelled')]
    history = [j for j in state['jobs'] if j['state'] == 'done'][-20:]
    result['jobs'] = [{k:v for k,v in j.items() if k != 'fingerprint'} for j in active+history]
    return result


def skip(api, data):
    mode = data.get('mode')
    identities = data.get('ids', [data.get('id')])
    if (mode not in MODES or type(data.get('skip')) is not bool or not isinstance(identities, list)
            or not 1 <= len(identities) <= 5000 or any(not isinstance(i, str) for i in identities)
            or len(set(identities)) != len(identities)):
        raise ValueError('Ugyldigt spring over-valg.')
    inventory = {i['id']:i for i in library.inventory(api)['items']}
    if any(i not in inventory for i in identities): raise ValueError('En valgt film findes ikke længere.')
    fingerprints = {i:library.fingerprint(Path(inventory[i]['_path'])) for i in identities}
    with storage.transaction():
        state = read(); ids = set(state['skipped'].get(mode, []))
        stamps = state.setdefault('skip_fingerprints', {}).setdefault(mode, {})
        for ident, stamp in fingerprints.items():
            if data['skip']: ids.add(ident); stamps[ident] = stamp
            else: ids.discard(ident); stamps.pop(ident, None)
        state['skipped'][mode] = sorted(ids)
        save(state)
    return {'ok': True}


def enqueue(api, data):
    from qbit_rpc import share_policy
    choices = data.get('items')
    if not isinstance(choices, list) or not 1 <= len(choices) <= 100:
        raise ValueError('Vælg mellem 1 og 100 film.')
    # Probe before the commit; enqueue is all-or-nothing and creates no media files.
    inventory = {i['id']: i for i in library.inventory(api)['items']}
    prepared = []
    for choice in choices:
        if not isinstance(choice, dict): raise ValueError('Ugyldigt filmvalg.')
        item = inventory.get(choice.get('id'))
        if not item or not (item['eligible'] or item.get('manual_eligible')): raise ValueError((item or {}).get('reason') or 'Filmen findes ikke.')
        path = Path(item['_path'])
        options = normalize(choice.get('options'), media_info(path))
        if options['delete_original'] and item.get('torrent_status') != 'missing':
            raise ValueError('Originaler knyttet til torrents skal håndteres gennem seeding og oprydning.')
        if item.get('manual_eligible') and path.with_name(path.stem + '.converted-' + options['mode'] + '.mkv').exists():
            raise ValueError('En separat konverteret fil findes allerede. Ingen filer overskrives.')
        if not fingerprint_matches(choice.get('fingerprint'), library.fingerprint(path)):
            raise ValueError('Filmen er ændret. Genåbn filmvalget.')
        policy = share_policy(choice.get('policy', {}), manual=True)
        if item.get('manual_eligible') and policy['ratio_action'] != 'keep':
            raise ValueError('Film uden torrent bruger valget for originalfilen, ikke seeding og automatisk torrentoprydning.')
        if policy['ratio_action'] not in ('keep', 'stop_keep') and policy['ratio_limit'] < 1:
            raise ValueError('Målratio skal være mindst 1.')
        prepared.append({'id': uuid.uuid4().hex, 'file_id': item['id'], 'hash': (item['_row'] or {}).get('hash'),
                         'torrent_status':item.get('torrent_status'),
                         'name': item['name'], 'options': options, 'policy': policy,
                         'fingerprint': library.fingerprint(path), 'state': 'queued', 'created_at': time.time()})
    with storage.transaction():
        state = read()
        if sum(j['state'] not in ('done', 'cancelled') for j in state['jobs']) + len(prepared) > 500:
            raise ValueError('Køen kan højst indeholde 500 ventende film.')
        hashes = {j['file_id'] for j in state['jobs'] if j['state'] not in ('done', 'cancelled')}
        policies = {j['hash']: j['policy'] for j in state['jobs'] if j.get('hash') and j['state'] not in ('done', 'cancelled')}
        for job in prepared:
            if job.get('hash') and job['hash'] in policies and policies[job['hash']] != job['policy']:
                raise ValueError('Film i samme torrent skal have samme seedingvalg. qBittorrent flytter og rydder op i hele torrenten.')
            if job.get('hash'): policies[job['hash']] = job['policy']
            if job['file_id'] in hashes: raise ValueError('Filmen er allerede valgt eller i kø.')
            if job['options']['mode'] in skipped_modes(state, job['file_id'], job['fingerprint']): raise ValueError('Filmen er sprunget over. Gendan den først.')
            hashes.add(job['file_id'])
        state['jobs'].extend(prepared); save(state)
    return {'ok': True, 'jobs': [j['id'] for j in prepared]}


def pending(ident):
    return any(j['hash'] == ident and j['state'] not in ('done', 'cancelled') for j in read()['jobs'])


def cancel(ident):
    with storage.transaction():
        state = read(); job = next((j for j in state['jobs'] if j['id'] == ident), None)
        if not job or job['state'] not in ('queued', 'error') or job.get('library_id'):
            raise ValueError('Kun ventende film kan fjernes fra køen.')
        job['state'] = 'cancelled'; save(state)
    return {'ok': True}


def tick(api, rows, credit=None):
    """Prepare on the maintenance RPC, outside VPN supervision and credit locks."""
    state = read()
    job = next((j for j in state['jobs'] if j['state'] not in ('done', 'cancelled')), None)
    if not job or job.get('phase') == 'refresh': return
    try:
        jobs = storage.read(library.ledger(), {})
        # Recover a crash between queue creation and recording its returned ID.
        current = jobs.get(job.get('library_id')) or next((j for j in jobs.values() if
            j.get('workflow_id') == job['id']), None)
        if current:
            job['library_id'] = current['id']; job['state'] = 'running'
            if current.get('phase') == 'preparing':
                library.prepare_review_job(current, Path(current['seed'] if current.get('reuse_seeding') else current['original']))
                current = storage.read(library.ledger(), {})[current['id']]
            public = library.public_job(current)
            job.update(progress=public['progress'], detail=public['detail'], phase=public['state'])
            for field in ('stage','stage_started_at','at','phase_progress','eta_seconds'):
                job[field] = public.get(field)
            if current.get('phase') == 'published':
                if current.get('manual'):
                    if current.get('result_verify_required'):
                        library.verify_manual_result(current)
                        current = storage.read(library.ledger(), {})[current['id']]
                    if current.get('archive_copy_required'):
                        library.archive_manual_original(current)
                        current = storage.read(library.ledger(), {})[current['id']]
                    if current.get('original_pending') or current.get('result_verify_required'):
                        job.update(state='error' if current.get('error') else 'running',
                            detail=current.get('error') or 'Resultatet er gemt · gemmer originalen i Originals')
                    else:
                        original = 'originalen er slettet' if current.get('original_deleted') else 'originalen er gemt i Originals' if current.get('original_archived') else 'originalen er bevaret'
                        job.update(state='running', phase='refresh', progress=None, refresh_started_at=time.time(), stage="refresh", phase_progress=None, eta_seconds=None,
                            detail=original+' - opdaterer FjordFlix og Plex')
                    with storage.transaction():
                        latest = read()
                        for i, other in enumerate(latest['jobs']):
                            if other['id'] == job['id']: latest['jobs'][i] = job
                        save(latest)
                    return
                if credit is None:
                    from green_credit import CreditLedger
                    with CreditLedger().transaction() as locked_credit:
                        return tick(api, rows, locked_credit)
                row = next((r for r in rows if r['hash'] == job['hash']), None)
                if not row: raise ValueError('Originalens torrent mangler efter flytningen.')
                from qbit_rpc import apply_limits
                policy = job['policy']; credit.update(row)
                entry = credit.entries[job['hash']]
                entry.update(target=max(1,policy['ratio_limit']), ratio_only=policy['ratio_action']=='delete_ratio',
                    adaptive_seeding=policy['ratio_action']=='automatic', stop_on_complete=policy['ratio_action']=='stop_keep',
                    seed_minutes=policy.get('seed_minutes'))
                credit.save()
                action = 'Stop' if policy['ratio_action'] in ('keep','stop_keep') else 'RemoveWithContent'
                apply_limits(api,row,action=action)
                row['share_limit_action'] = action
                job.update(state='running', phase='refresh', progress=None, refresh_started_at=time.time(), stage="refresh", phase_progress=None, eta_seconds=None, detail='Originalen ligger i Seeder - opdaterer FjordFlix og Plex')
            elif current.get('phase') == 'cancelled': job['state'] = 'cancelled'
            elif public['state'] == 'error': job['state'] = 'error'
        elif job['state'] in ('queued', 'starting'):
            # This queue waits for any earlier library work before starting.
            if any(j['phase'] not in ('published','cancelled') for j in jobs.values()): return
            item = next((i for i in library.inventory(api)['items'] if i['id'] == job['file_id']), None)
            if not item or library.fingerprint(Path(item['_path'])) != job['fingerprint']:
                raise ValueError('Filmen er ændret efter dit valg. Originalen er bevaret.')
            if job.get('torrent_status') and (item.get('torrent_status') != job['torrent_status']
                    or (item.get('_row') or {}).get('hash') != job.get('hash')):
                raise ValueError('Filmens torrentforbindelse er ændret. Genåbn filmvalget; originalen er bevaret.')
            with storage.transaction():
                latest = read()
                live = next(j for j in latest['jobs'] if j['id'] == job['id'])
                if live['state'] not in ('queued', 'starting'): return
                live['state'] = 'starting'; save(latest)
            result = library.queue(api, job['file_id'], job['options']['bitrate'], options=job['options'], workflow_id=job['id'])
            job.update(library_id=result['id'], state='running')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        linked = next((j for j in storage.read(library.ledger(), {}).values() if j.get('workflow_id') == job['id']), None)
        if linked: job['library_id'] = linked['id']
        job.update(state='error', detail=str(exc))
    # Merge this job only: skip/enqueue actions may have occurred while probing.
    with storage.transaction():
        latest = read()
        for i, other in enumerate(latest['jobs']):
            if other['id'] == job['id']: latest['jobs'][i] = job
        save(latest)


def retry(ident):
    state = read(); job = next((j for j in state['jobs'] if j['id'] == ident), None)
    if not job or job['state'] != 'error': raise ValueError('Jobbet er ikke fejlet.')
    if job.get('phase') == 'refresh':
        with storage.transaction():
            state = read(); job = next(j for j in state['jobs'] if j['id'] == ident)
            job.update(state='running', refresh_started_at=time.time(), stage="refresh", phase_progress=None, eta_seconds=None, detail='Opdaterer FjordFlix og Plex')
            save(state)
        return {'ok':True}
    if job.get('library_id'):
        current = storage.read(library.ledger(), {}).get(job['library_id'], {})
        if current.get('phase') == 'queued': library.retry(job['library_id'])
    with storage.transaction():
        state = read(); job = next(j for j in state['jobs'] if j['id'] == ident)
        job.update(state='running' if job.get('library_id') else 'queued', detail=''); save(state)
    return {'ok':True}


def refresh_pending():
    publications = storage.read(library.ledger(), {})
    pending = []
    for row in read()['jobs']:
        legacy = row['state'] == 'done' and row.get('phase') == 'published' and not row.get('refresh_started_at')
        if not legacy and (row['state'] != 'running' or row.get('phase') != 'refresh'):
            continue
        publication = publications.get(row.get('library_id'), {})
        if publication.get('phase') != 'published':
            continue
        target = (Path(publication['destination']) if publication.get('manual')
                  else Path(publication['original']) / publication['output'])
        target = library.checked(target)
        flag = library.converted(target) if target.is_file() else None
        if not flag or flag.get('id') != publication['id']:
            if legacy:
                continue
            refresh_update({'id':row['id'], 'refresh':row.get('refresh', {}), 'error':True,
                            'detail':'Resultatfilen mangler eller er ændret. Kontrollér filen før biblioteksopdatering.'})
            continue
        if legacy:
            with storage.transaction():
                state = read()
                current = next((job for job in state['jobs'] if job['id'] == row['id']), None)
                if not current or current['state'] != 'done' or current.get('refresh_started_at'):
                    continue
                current.update(state='running', phase='refresh', stage='refresh', progress=None,
                               phase_progress=None, eta_seconds=None, refresh_started_at=time.time(),
                               detail='Opdaterer FjordFlix og Plex')
                save(state)
                row = current
        pending.append({'id':row['id'], 'relative':target.relative_to(publication['root']).as_posix(),
                        'refresh':row.get('refresh', {}), 'started_at':row['refresh_started_at']})
    return {'jobs':pending}


def refresh_update(data):
    with storage.transaction():
        state = read()
        row = next((job for job in state['jobs'] if job['id'] == data.get('id')), None)
        if not row or row['state'] != 'running' or row.get('phase') != 'refresh':
            return {'ok':False}
        status = {key:bool(data.get('refresh', {}).get(key)) for key in ('fjordflix', 'plex')}
        done = all(status.values()) and not data.get('error')
        row.update(refresh=status, state='error' if data.get('error') else 'done' if done else 'running',
                   progress=100 if done else None, detail=str(data.get('detail', ''))[:500])
        save(state)
    return {'ok':True}
