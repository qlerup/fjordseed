# VERSION: 1.0
import json
from pathlib import Path
from urllib.parse import unquote, urlencode
from urllib.request import urlopen
from novaprinter import prettyPrinter


class jackett:
    name = 'Jackett'
    url = 'http://127.0.0.1:9117'
    supported_categories = {'all': '0'}

    def search(self, what, cat='all'):
        config = Path(__file__).with_suffix('.json')
        if not config.is_file():
            return
        settings = json.loads(config.read_text(encoding='utf-8'))
        key = settings.get('api_key')
        if not key or key == 'YOUR_API_KEY_HERE':
            return
        query = urlencode({'Query': unquote(what), 'apikey': key})
        server = settings.get('url', self.url).rstrip('/')
        with urlopen(server + '/api/v2.0/indexers/all/results?' + query, timeout=25) as response:
            result = json.load(response)
        for item in result.get('Results', []):
            # Jackett's proxy links include credentials. Only pass magnets to the browser.
            magnet = item.get('MagnetUri') or ''
            if not magnet.startswith('magnet:?') or key in magnet:
                continue
            seeds = item.get('Seeders')
            peers = item.get('Peers')
            prettyPrinter({
                'name': item['Title'], 'link': magnet, 'engine_url': self.url,
                'size': item.get('Size', -1), 'seeds': seeds if seeds is not None else -1,
                'leech': max(0, peers - seeds) if peers is not None and seeds is not None else -1,
            })
