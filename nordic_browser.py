"""Read the operator's dedicated NordicBytes browser through its local WebDriver."""
import json
import sys
import time
from urllib.parse import quote
from urllib.request import Request, urlopen


def driver(path, payload=None):
    body = None if payload is None else json.dumps(payload).encode()
    request = Request('http://127.0.0.1:4444'+path, body, {'Content-Type':'application/json'})
    with urlopen(request, timeout=25) as response:
        return json.load(response)['value']


def inspect(username, ident, title):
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
            if(labels.some(t=>['IKKE OPFYLDT','FORVARSLET','PREWARNED','UNMET'].includes(t)))return false;
            const durations=Array.from(card.querySelectorAll('[title],[aria-label]')).map(e=>
               (e.title||e.getAttribute('aria-label')||'').trim());
            return durations.some(t=>{
               const m=t.match(/^(?:Seedet|Seeded) (?:(\\d+)d\\s*)?(?:(\\d+)h)? (?:i alt|in total|total)\\b/i);
               return m && Number(m[1]||0)*24+Number(m[2]||0)>=48;
            });""", ident)
        if result is not None:
            return result is True
        time.sleep(0.5)
    return False


if __name__ == '__main__':
    print('confirmed' if inspect(*sys.argv[1:]) else 'waiting')
