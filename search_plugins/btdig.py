# VERSION: 1.0
import re
from html import unescape
from urllib.parse import unquote, urlencode
from helpers import retrieve_url
from novaprinter import prettyPrinter


class btdig:
    name = 'BTDig'
    url = 'https://btdig.com'
    supported_categories = {'all': '0'}

    def search(self, what, cat='all'):
        page = retrieve_url(self.url + '/search?' + urlencode({'q': unquote(what)}))
        for block in page.split('<div class="one_result"')[1:]:
            title = re.search(r'class="torrent_name"[^>]*>\s*<a[^>]*>(.*?)</a>', block, re.S)
            size = re.search(r'class="torrent_size"[^>]*>([^<]+)', block)
            magnet = re.search(r'href="(magnet:\?[^"]+)"', block)
            if title and magnet and size:
                prettyPrinter({
                    'name': unescape(re.sub('<[^>]*>', '', title[1])).strip(),
                    'link': unescape(magnet[1]), 'engine_url': self.url,
                    'size': unescape(size[1]).replace(chr(160), ' '),
                    'seeds': -1, 'leech': -1,
                })
