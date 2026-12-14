"""Explicitly finish a paused multi-file download, using qBittorrent's native move."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time

import download_storage as storage


def available(row, record):
    return bool(row.get('state') in ('stoppedDL', 'pausedDL')
                and record.get('target') and record.get('stage')
                and row.get('save_path') in (record['stage'], record['target'])
                and not any(record.get(k) for k in ('published', 'files_deleted', 'convert',
                                                   'manual_seed_target', 'sorting', 'library_replaced'))
                and (not record.get('partial') or record['partial'].get('error')))


def plan(api, row, record):
    from merge_media import buffered_in_use
    ident = row['hash']
    if (not available(row, {**record, 'partial': None}) or ident in buffered_in_use()
            or row.get('download_path') not in (None, '', row['save_path'])):
        raise ValueError('Sæt en ufærdig download på pause først. Filer i brug kan ikke flyttes.')
    for folder in (record['stage'], record['target']):
        path = Path(folder)
        if (not storage.managed_directory(folder) or not path.name
                or any(p.is_symlink() for p in (path, *path.parents))):
            raise ValueError('Downloadmappen er ugyldig.')
    files = api('torrents/files?hash='+ident).json()
    storage.file_deletion_plan(row, files, {})
    pieces = api('torrents/pieceStates?hash='+ident).json()
    if not isinstance(pieces, list) or not pieces:
        raise ValueError('qBittorrent mangler oplysninger om filernes datastykker.')
    keep, discard, names = [], [], set()
    suffix = api('app/preferences').json().get('incomplete_files_ext') is True
    for f in files:
        name, size = f['name'], f.get('size')
        if (name.casefold() in names or Path(name).name == storage.PUBLISHING_MARKER
                or type(size) is not int or size < 0):
            raise ValueError('Fillisten indeholder en ugyldig fil.')
        names.add(name.casefold())
        span = f.get('piece_range')
        if size and (not isinstance(span, list) or len(span) != 2 or not all(type(n) is int for n in span)
                     or not 0 <= span[0] <= span[1] < len(pieces)):
            raise ValueError('Filens datastykker kunne ikke kontrolleres.')
        verified = not size or all(pieces[i] == 2 for i in range(span[0], span[1]+1))
        progress = f.get('progress')
        if type(progress) not in (int, float) or not 0 <= progress <= 1:
            raise ValueError('Ukendt filstatus.')
        if (progress == 1) != verified:
            raise ValueError('En fil afventer kontrol i qBittorrent. Prøv igen efter en filkontrol.')
        (keep if verified else discard).append({'name':name, 'size':size})
    if not keep:
        raise ValueError('Ingen filer er hentet 100 % endnu.')
    if not discard:
        raise ValueError('Alle filer er færdige. Brug den normale afslutning.')
    # Never use the rounded torrent progress or allocated file length as proof of completion.
    for item in keep:
        try:
            with storage.file_parent(row['save_path'], item['name']) as (fd, name):
                info = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_size != item['size']:
                    raise ValueError('En færdig fil har forkert størrelse eller type.')
        except OSError as exc:
            raise ValueError('En færdig fil kunne ikke åbnes. Kontrollér lageret.') from exc
    deletion = [(row['save_path'], item['name']) for item in discard]
    if suffix:
        for item in discard:
            extra = item['name']+'.!qB'
            if extra.casefold() in names:
                raise ValueError('En midlertidig fil har samme navn som en anden fil.')
            deletion.append((row['save_path'], extra))
    storage.check_file_plan(deletion)
    token = hashlib.sha256(json.dumps([ident, row.get('added_on'), record['stage'], record['target'],
                                       keep, discard, suffix], sort_keys=True).encode()).hexdigest()
    target = Path(record['target'])
    return {'keep':keep, 'discard':discard, 'folder':target.parent.name+'/'+target.name,
            'token':token}, deletion


def review(api, data, *, approve):
    ident = data['hash']
    if not re.fullmatch('[a-f0-9]{40}|[a-f0-9]{64}', ident):
        raise ValueError('Ugyldig torrent.')
    with storage.transaction() as entries:
        rows = api('torrents/info?hashes='+ident).json()
        record = entries.get(ident, {})
        if len(rows) != 1 or rows[0].get('hash') != ident or not available(rows[0], record):
            raise ValueError('Downloaden er ikke længere klar. Opdater oversigten.')
        row = rows[0]
        preview, _ = plan(api, row, record)
        if not approve:
            return preview
        if data.get('confirm') is not True or data.get('token') != preview['token']:
            raise ValueError('Fillisten eller mappen har ændret sig. Gennemgå filerne igen.')
        target = Path(record['target'])
        marker = target/storage.PUBLISHING_MARKER
        if row['save_path'] != str(target):
            if target.exists() and any(p != marker for p in target.iterdir()):
                raise ValueError('Målmappen indeholder allerede filer.')
            target.mkdir(parents=True, exist_ok=True)
            if marker.is_symlink():
                raise ValueError('Ugyldig flyttemarkering.')
            marker.touch(exist_ok=True)
            api('torrents/setLocation', {'hashes':ident, 'location':str(target)})
        record['partial'] = {'token':preview['token'], 'started':time.time(),
                             'status':'Afslutter download og flytter færdige filer…'}
        return {'ok':True}


def reconcile(api, rows, records, ledger):
    """Run under the policy lock. Wait for a later poll confirming the move and pause."""
    errors = []
    for row in rows:
        ident = row['hash']
        record = records.get(ident, {})
        job = record.get('partial')
        if not job or job.get('error') or row.get('state') in ('moving', 'checkingResumeData', 'checkingDL'):
            continue
        try:
            if row.get('save_path') != record['target']:
                if time.time()-job['started'] < 60:
                    continue
                raise ValueError('Flytningen blev ikke gennemført. Kontrollér lagerplads og prøv igen.')
            latest = api('torrents/info?hashes='+ident).json()
            if len(latest) != 1 or latest[0].get('hash') != ident or latest[0].get('save_path') != record['target']:
                raise ValueError('Torrentens placering er ændret.')
            preview, deletion = plan(api, latest[0], record)
            if preview['token'] != job['token']:
                raise ValueError('Fillisten er ændret. Gennemgå den igen.')
            # All complete files have been verified at the destination. Only unlink the
            # approved incomplete entries, never directories or unlisted neighbours.
            storage.check_file_plan(deletion, remove=True)
            (Path(record['target'])/storage.PUBLISHING_MARKER).unlink(missing_ok=True)
            api('torrents/delete', {'hashes':ident, 'deleteFiles':'false'})
            storage.forget([ident])
            for key in ('hash','infohash_v1','infohash_v2'):
                ledger.entries.pop(row.get(key), None)
        except (ValueError, OSError) as exc:
            message = str(exc) if isinstance(exc, ValueError) else 'Kontrollér lager og skriverettigheder.'
            errors.append(message)
            with storage.transaction() as entries:
                if entries.get(ident, {}).get('partial') == job:
                    entries[ident]['partial'].update(error=True, status=message)
    return errors
