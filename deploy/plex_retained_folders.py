"""Reconcile FjordSeed folder choices with the local Plex Media Server."""
import json
import logging
import os
from pathlib import Path
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(os.environ.get('FJORDSEED_MEDIA_ROOT', '/srv/fjordflix-media'))
PREFS = Path('/var/lib/plexmediaserver/Library/Application Support/Plex Media Server/Preferences.xml')
SECTIONS = '/library/sections'


def reconcile(root, assignments, request):
    for name, mode in assignments.items():
        if (not name or name.startswith('.') or '/' in name or '\\' in name
                or mode not in ('movie', 'show', 'new-movie', 'new-show')):
            raise ValueError('Invalid library folder assignment')
        path = root/name
        if path.is_symlink() or not path.is_dir():
            continue
        kind = mode.removeprefix('new-')
        sections = ET.fromstring(request(SECTIONS))
        def locations(section):
            return [node.get('path') for node in section.findall('Location')]
        if any(section.get('type') == kind and str(path) in locations(section) for section in sections):
            continue
        if any(str(path) in locations(section) for section in sections):
            logging.warning('Folder already assigned to a different library: %s', name)
            continue
        anchor = str(root/('Movie' if kind == 'movie' else 'Series'))
        matches = [s for s in sections if s.get('type') == kind and anchor in locations(s)]
        if len(matches) != 1:
            raise ValueError('Cannot identify the base library for '+kind)
        base = matches[0]
        params = {k:base.attrib[k] for k in ('type','agent','scanner','language')}
        if mode.startswith('new-'):
            if any(s.get('title','').casefold()==name.casefold() for s in sections):
                logging.warning('Library name already in use: %s', name)
                continue
            params.update(name=name, location=str(path))
            request(SECTIONS, 'POST', params)
        else:
            params.update(name=base.attrib['title'], location=locations(base)+[str(path)])
            request(SECTIONS+'/'+base.attrib['key'], 'PUT', params)


def main():
    manifest = ROOT/'.fjordseed-plex-folders.json'
    if not manifest.exists():
        return
    if manifest.is_symlink() or not manifest.is_file():
        raise ValueError('Invalid folder manifest')
    assignments = json.loads(manifest.read_text())
    token = ET.parse(PREFS).getroot().attrib['PlexOnlineToken']
    def request(path, method='GET', params=None):
        url = 'http://127.0.0.1:32400'+path
        if params:
            url += '?'+urllib.parse.urlencode(params,doseq=True)
        req = urllib.request.Request(url,method=method,headers={'X-Plex-Token':token})
        with urllib.request.urlopen(req,timeout=15) as response:
            return response.read()
    reconcile(ROOT, assignments, request)


if __name__ == '__main__':
    main()
