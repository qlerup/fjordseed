# VERSION: 1.0
import re
from html import unescape
from urllib.parse import quote, unquote
from helpers import retrieve_url
from novaprinter import prettyPrinter


class knaben:
    name = 'Knaben'
    url = 'https://knaben.org'
    supported_categories = {'all': '0'}

    def search(self, what, cat='all'):
        query = quote(unquote(what), safe='')
        page = retrieve_url(f'{self.url}/search/{query}/0/1/seeders')
        for row in re.findall(r'<tr\b[^>]*>(.*?)</tr>', page, re.S):
            magnet = re.search(r'<a title="([^"]+)" href="(magnet:\?[^"]+)"', row)
            size = re.search(r'title="(\d+) Bytes"', row)
            counts = re.findall(r'<td[^>]*>\s*([\d,]+)\s*</td>', row)
            if magnet and size and len(counts) >= 2:
                prettyPrinter({
                    'name': unescape(magnet[1]), 'link': unescape(magnet[2]),
                    'size': size[1], 'seeds': counts[-2].replace(',', ''),
                    'leech': counts[-1].replace(',', ''), 'engine_url': self.url,
                })
