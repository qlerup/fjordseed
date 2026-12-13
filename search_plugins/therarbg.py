# VERSION: 1.0
import json
from urllib.parse import unquote, urlencode
from helpers import retrieve_url
from novaprinter import prettyPrinter


class therarbg:
    name = 'TheRARBG'
    url = 'https://therarbg.com'
    supported_categories = {'all': '0'}

    def search(self, what, cat='all'):
        query = urlencode({'clean': 1, 'sort': 'seeders', 'limit': 100, 'page': 1, 'q': unquote(what)})
        data = json.loads(retrieve_url(self.url + '/api/v1/search?' + query))
        for item in data.get('results', []):
            if (item.get('magnet') or '').startswith('magnet:?') and item.get('name'):
                prettyPrinter({
                    'name': item['name'], 'link': item['magnet'], 'engine_url': self.url,
                    'size': item.get('size', -1), 'seeds': item.get('seeders', -1),
                    'leech': item.get('leechers', -1),
                })
