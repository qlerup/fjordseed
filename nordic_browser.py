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
    if any(label in ('IKKE OPFYLDT','UNMET','HIT AND RUN','HIT-AND-RUN') for label in card['labels']):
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


def browser_session():
    sessions = [slot['session']['sessionId'] for node in driver('/status')['nodes']
                for slot in node['slots'] if slot.get('session')]
    if not sessions:
        session = driver('/session', {'capabilities':{'alwaysMatch':{'browserName':'chrome',
                         'goog:chromeOptions':{'args':['--user-data-dir=/home/seluser/profile','--lang=da']}}}})
        sessions = [session['sessionId']]
    if len(sessions) != 1:
        return False
    return '/session/'+sessions[0]


def inspect(session, username, ident, title, goals):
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
            const fields=Array.from(card.querySelectorAll('dl dt')).filter(dt=>
                ['rang','ratio'].includes(dt.textContent.trim().toLowerCase()));
            const dd=fields.length===1?fields[0].nextElementSibling:null;
            const ratio=dd?.tagName==='DD'?dd.textContent.trim():null;
            const durations=Array.from(card.querySelectorAll('[title],[aria-label]')).map(e=>
               (e.title||e.getAttribute('aria-label')||'').trim());
            return {labels,ratio,durations};""", ident)
        if result is not None:
            return meets_goals(result, goals)
        time.sleep(0.5)
    return False


ORIGIN = 'https://nordicbytes.org'


def submit(session, action, credentials=None):
    return driver(session+'/execute/sync', {'script': """
        if (location.origin !== arguments[0]) return false;
        const form = [...document.forms].find(f =>
            f.action === arguments[0] + arguments[1] && f.method === 'post');
        if (!form) return false;
        if (arguments[2]) {
            if (location.pathname !== '/login') return false;
            form.elements.username.value = arguments[2][0];
            form.elements.password.value = arguments[2][1];
            if (form.elements.remember) form.elements.remember.checked = false;
        }
        HTMLFormElement.prototype.submit.call(form);
        return true;
    """, 'args':[ORIGIN, action, credentials]})


def logout(session):
    driver(session+'/url', {'url':ORIGIN+'/account/settings'})
    if driver(session+'/url').split('?')[0] == ORIGIN+'/login':
        return True
    if not submit(session, '/logout'):
        return False
    for _ in range(20):
        if driver(session+'/url').split('?')[0] != ORIGIN+'/account/settings':
            break
        time.sleep(0.25)
    driver(session+'/url', {'url':ORIGIN+'/account/settings'})
    return driver(session+'/url').split('?')[0] == ORIGIN+'/login'


def perform(arguments):
    session = browser_session()
    if not session:
        return False
    validating = arguments[0] == 'validate' and len(arguments) == 2
    if not validating:
        username, ident, title, raw_goals = arguments[:4]
        goals = json.loads(raw_goals)
        if len(arguments) == 4:
            return inspect(session, username, ident, title, goals)
    from pathlib import Path
    temporary = Path(arguments[-1])
    credentials = json.loads(temporary.read_bytes())
    temporary.unlink()
    try:
        if not logout(session) or not submit(session, '/login', credentials):
            return False
        for _ in range(20):
            if driver(session+'/url').split('?')[0] != ORIGIN+'/login':
                break
            time.sleep(0.25)
        if validating:
            driver(session+'/url', {'url':ORIGIN+'/account/settings'})
            approved = driver(session+'/url').split('?')[0] == ORIGIN+'/account/settings'
        else:
            approved = inspect(session, username, ident, title, goals)
    finally:
        signed_out = logout(session)
    return signed_out and approved


if __name__ == '__main__':
    print('confirmed' if perform(sys.argv[1:]) else 'waiting')
