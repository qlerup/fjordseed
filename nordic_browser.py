"""Read the operator's dedicated NordicBytes browser through its local WebDriver."""
import json
import math
import re
import sys
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


def driver(path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    request = Request('http://127.0.0.1:4444'+path, body, {'Content-Type':'application/json'})
    with urlopen(request, timeout=25) as response:
        return json.load(response)['value']


def meets_goals(card, goals):
    if card['warned']:
        return False
    def reached(value, target):
        return (type(target) in (int, float) and math.isfinite(target) and target > 0
                and value is not None and value >= target)
    ratio = card['ratio']
    if ratio and re.fullmatch(r'\d+(?:[.,]\d+)?', ratio):
        if reached(float(ratio.replace(',', '.')), goals['ratio']):
            return True
    for label in card['durations']:
        match = re.match(r'^(?:Seedet|Seeded) ((?:\d+[dhms]\s*)+) (?:i alt|in total|total)\b', label, re.I)
        if match:
            seconds = sum(int(n)*{'d':86400,'h':3600,'m':60,'s':1}[unit]
                          for n,unit in re.findall(r'(\d+)([dhms])', match[1].lower()))
            return reached(seconds / 60, goals['minutes'])
    return False


def inspect(username, ident, title, goals):
    sessions = [slot['session']['sessionId'] for node in driver('/status')['nodes']
                for slot in node['slots'] if slot.get('session')]
    if not sessions:
        session = driver('/session', {'capabilities':{'alwaysMatch':{'browserName':'chrome',
                         'goog:chromeOptions':{'args':['--user-data-dir=/home/seluser/profile','--lang=da']}}}})
        sessions = [session['sessionId']]
    if len(sessions) != 1:
        return False
    session = '/session/'+sessions[0]
    profile = '/u/'+quote(username, safe='')
    page = 'https://nordicbytes.org'+profile+'/torrents'
    if driver(session+'/url').split('?')[0] == 'https://nordicbytes.org/login':
        return False
    driver(session+'/url', {'url':page+'?filterBy=seeding'})
    def script(source, *args):
        return driver(session+'/execute/sync', {'script':source,'args':args})
    if not script("""return location.origin+location.pathname===arguments[0] &&
        Array.from(document.querySelectorAll('nav')).some(nav=>
          nav.querySelector('a[href$="/account/settings"]') &&
          Array.from(nav.querySelectorAll('a')).some(a=>a.origin===location.origin && a.pathname===arguments[1]))""", page, profile):
        return False
    element = script("""return Array.from(document.querySelectorAll('input')).find(e=>
        ['søg torrents','search torrents'].includes((e.placeholder||'').toLowerCase()))||null""")
    if element:
        key = next(iter(element.values()))
        driver(session+'/element/'+key+'/value', {'text':title})
    for _ in range(10):
        result = script("""const cards=Array.from(document.querySelectorAll('article')).filter(c=>
            Array.from(c.querySelectorAll('a')).some(a=>a.origin===location.origin &&
            a.pathname==='/torrents/'+arguments[0]));
            if(cards.length!==1)return null;
            const card=cards[0];
            const labels=card.innerText.toUpperCase().split(/\\n/).map(t=>t.trim());
            const warned=labels.some(t=>['IKKE OPFYLDT','UNMET','FORVARSLET','PREWARNED','HIT AND RUN','HIT-AND-RUN'].includes(t));
            const fields=Array.from(card.querySelectorAll('dl dt')).filter(dt=>
                ['rang','ratio'].includes(dt.textContent.trim().toLowerCase()));
            const dd=fields.length===1?fields[0].nextElementSibling:null;
            const ratio=dd?.tagName==='DD'?dd.textContent.trim():null;
            const durations=Array.from(card.querySelectorAll('[title],[aria-label]')).map(e=>
               (e.title||e.getAttribute('aria-label')||'').trim());
            return {warned,ratio,durations};""", ident)
        if result is not None:
            return meets_goals(result, goals)
        time.sleep(0.5)
    return False


if __name__ == '__main__':
    print('confirmed' if inspect(*sys.argv[1:4], json.loads(sys.argv[4])) else 'waiting')
