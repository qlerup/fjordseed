"""Host-folder selection for future torrents; previous mounts remain available."""
import json
from pathlib import Path, PurePosixPath
import stat
import time
import uuid

from docker.types import Mount
from state import atomic
from storage_browser import ROOTS, seeder_signature

SEEDER_DIR = Path('/downloads/Seeder')


def buffer_enabled(streaming):
    return streaming.get('enabled',True) or streaming.get('buffer_enabled',False)


class Storage:
    def __init__(self, runtime):
        self.runtime = runtime

    def settings(self):
        return self.runtime.state.get().get('storage', {'selected':'', 'locations':[]})

    def public(self):
        settings = self.settings()
        selected = next((p for p in settings['locations'] if p['id'] == settings['selected']), None)
        path = selected['path'] if selected else str(self.runtime.host_downloads)
        enabled=buffer_enabled(self.runtime.state.get().get('streaming',{}))
        return {**settings, 'path':path, 'buffer':str(self.runtime.host_downloads).rstrip('/')+'/.incomplete' if enabled else None,
                'streaming_enabled':enabled,
                'fjordflix_enabled':self.runtime.state.get().get('streaming',{}).get('enabled',True)}

    def helper(self, action, value='', source='/'):
        r = self.runtime
        script = Path(__file__).with_name('storage_browser.py').read_text(encoding='utf-8')
        writable = action in ('writable', 'create')
        scoped = writable or action == 'usage'
        mounts=([Mount('/folder/'+str(i),path,type='bind',read_only=True) for i,path in enumerate(source)]
                if action=='temporary_usage' else
                [Mount('/folder' if scoped else '/host',source,type='bind',read_only=not writable)])
        worker = r.client.containers.create(r.image, entrypoint=['python','-c',script], command=[action,value],
            mounts=mounts,
            user=f'{r.uid}:{r.gid}' if writable else '0:0', network_disabled=True, read_only=True,
            cap_drop=['ALL'], security_opt=['no-new-privileges:true'])
        try:
            worker.start()
            status = worker.wait(timeout=30)
            result = json.loads(worker.logs().decode('utf-8').strip().splitlines()[-1])
            if status.get('StatusCode') or result.get('error'):
                raise ValueError(result.get('error') or 'Mappen kunne ikke åbnes.')
            return result
        finally:
            worker.remove(force=True)

    def ensure_seeder(self):
        """Check the existing /downloads bind without starting a Docker container."""
        r = self.runtime
        now = time.monotonic()
        last = getattr(r, '_seeder_checked_at', None)
        if isinstance(last, (int, float)) and 0 <= now - last < 60:
            return

        # A local stat is enough between write probes. Never trust a previous
        # success after replacement, permission changes or a failed check.
        verified = getattr(r, '_seeder_verified', None)
        r._seeder_checked_at = None
        r._seeder_verified = None
        try:
            info = SEEDER_DIR.lstat()
        except FileNotFoundError:
            info = None
        except OSError as exc:
            raise ValueError('Seeder-mappen kunne ikke kontrolleres.') from exc
        if info is not None and not stat.S_ISDIR(info.st_mode):
            raise ValueError('Seeder skal være en mappe uden links.')
        signature = seeder_signature(info) if info else None
        if signature and verified and signature == verified[0] and 0 <= now - verified[1] < 3600:
            r._seeder_verified = verified
            r._seeder_checked_at = now
            return

        # Run in the existing app container as the download user. The main
        # process has root privileges and could bypass write restrictions.
        result = r.parent.exec_run(
            ['python', '-I', '/app/storage_browser.py', 'seeder', ''],
            user=f'{r.uid}:{r.gid}')
        if result.exit_code != 0:
            raise ValueError('Seeder-mappen kunne ikke oprettes eller skrives til. Kontrollér rettighederne.')
        r._seeder_verified = (tuple(json.loads(result.output)['signature']), now)
        r._seeder_checked_at = now

    def temporary_usage(self, paths):
        root=self.runtime.state.root/'qbit'
        def read(name):
            path=root/name
            return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        entries=read('download-storage.json')
        ledger=read('green-credit.json')
        hashes={key for key,value in ledger.items() if isinstance(value,dict) and value.get('rss_feed_id')}
        for feed in ledger.get('_rss_upload',{}).get('feeds',{}).values():
            hashes.update(feed.get('downloads',{}))
        mappings={'/downloads':str(self.runtime.host_downloads)}
        mappings.update({v['bind']:k for k,v in self.mounts().items()})
        stages=[[] for _ in paths]
        download_stages=[[] for _ in paths]
        records={}
        for key,entry in entries.items():
            stage=PurePosixPath(entry.get('stage',''))
            for worker,host in mappings.items():
                try:relative=stage.relative_to(worker)
                except ValueError:continue
                if relative.parts and relative.parts[0] in ('.incomplete','.fjordseed-buffer') and '..' not in relative.parts:
                    index=paths.index(host)
                    if key in hashes:stages[index].append(str(relative))
                    record=records.setdefault((index,str(relative)),{'hashes':[],'converted':bool(entry.get('convert')),
                        'published':bool(entry.get('published'))})
                    if not record['hashes']:download_stages[index].append(str(relative))
                    record['hashes'].append(key)
        result=self.helper('temporary_usage',json.dumps({'rss_stages':stages,'download_stages':download_stages,
            'include_buffer_usage':True,
            'selected':paths.index(self.public()['path']),
            'rss_known':bool(ledger) or not entries}),source=paths)
        result['_release_sources']=[{**item,**records.get((item['root'],item['stage']),{})}
                                   for item in result.pop('download_stage_usage',[])]
        if result.get('buffer_usage'):
            result['buffer_usage']['path']=str(PurePosixPath(paths[0])/'.incomplete')
        return result

    def select(self, path):
        if (not isinstance(path,str) or len(path)>1024 or any(ord(c)<32 for c in path)
                or any(p in ('..','.incomplete','.fjordseed-buffer') for p in PurePosixPath(path).parts)
                or not any(path.startswith(p+'/') for p in ROOTS)):
            raise ValueError('Vælg en mediemappe under /mnt, /media eller /srv.')
        path = str(PurePosixPath(path))
        self.helper('browse',path)  # Existing directory; reject symlinks before binding.
        mount = self.helper('mount',path)
        if not mount['ready']:
            raise ValueError('Lageret skal først monteres i FjordHubs LXC.')
        self.helper('writable',source=path)  # Actual worker UID; no chmod/chown of shared media.
        r = self.runtime
        with r.state.lock:
            data = r.state.get()
            settings = self.settings()
            entry = next((p for p in settings['locations'] if p['path']==path), None)
            if entry and entry['id'] == settings['selected']:
                return self.public()
            if entry is None:
                if len(settings['locations'])>=32:
                    raise ValueError('Maksimum 32 downloadplaceringer er nået.')
                entry = {'id':uuid.uuid4().hex,'path':path}
                settings['locations'].append(entry)
            settings['selected'] = entry['id']
            data['storage'] = settings
            # Stop first, then persist: no torrent can start with stale mounts.
            r.stop(remove=True)
            atomic(r.state.path,json.dumps(data))
        return self.public()

    def create_folder(self,parent,name):
        if (not isinstance(parent,str) or not any(parent.startswith(p+'/') for p in ROOTS)
                or not isinstance(name,str) or not name or len(name)>100 or name!=name.strip()
                or name.startswith('.') or any(c in name for c in '/\\') or any(ord(c)<32 for c in name)):
            raise ValueError('Vælg en lagerplacering og et almindeligt mappenavn.')
        self.helper('browse',parent)
        if not self.helper('mount',parent)['ready']:raise ValueError('Tilslut lageret først.')
        self.helper('create',name,source=parent)
        return {'path':str(PurePosixPath(parent)/name)}

    def mounts(self):
        return {p['path']:{'bind':'/download-locations/'+p['id'],'mode':'rw'} for p in self.settings()['locations']}

    def publish(self):
        settings = self.settings()
        path = '/download-locations/'+settings['selected'] if settings['selected'] else '/downloads'
        (self.runtime.state.root/'rpc').mkdir(exist_ok=True)
        streaming=self.runtime.state.get().get('streaming',{})
        config={'path':path,'buffer_path':'/downloads','streaming_enabled':buffer_enabled(streaming),
                'buffer_roots':['/downloads', *[v['bind'] for v in self.mounts().values()]],
                'conversion_enabled':streaming.get('conversion_enabled',False),
                'conversion_bitrate':streaming.get('conversion_bitrate',30),
                'conversion_target':streaming.get('conversion_target','server'),
                'conversion_dolby_vision':streaming.get('conversion_dolby_vision','separate')}
        if (streaming.get('enabled',True) and streaming.get('move_retained') is True
                and streaming.get('library_path') and streaming.get('host_path')==self.public()['path']):
            config['retained_library_path']=path
        atomic(self.runtime.state.root/'rpc/download-settings.json',json.dumps(config),mode=0o644)
