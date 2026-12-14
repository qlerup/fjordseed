"""Isolated seeding bar UI; no downloads or backend needed."""
from pathlib import Path
from playwright.sync_api import sync_playwright
root=Path(__file__).resolve().parents[1]
source=(root/'static/app.js').read_text(encoding='utf-8')
start=source.index('function torrentStatus(')
end=source.index('\nfunction ',source.index('function card(')+1)
code="const current={ready:true}; function node(tag,cls,text){const n=document.createElement(tag);n.className=cls||'';if(text!==undefined)n.textContent=text;return n;}  function benefitView(){return node('div');} function eta(){return '10 minutter';}"+source[start:end]
code += source[source.index('function size(n,'):source.index('\nfunction ',source.index('function size(n,')+1)]
code += source[source.index('async function openPartialEditor('):source.index('function openDeleteEditor(')]
code += "const $=s=>document.querySelector(s); function seedingWarning(){return 'Advarsel';} function refresh(){} function toast(){} function error(s,e){throw e;}"
code += '''const sent=[];async function api(url,opts){
 sent.push([url,JSON.parse(opts.body)]);
 return {folder:'Series/Example',token:'approved',keep:[{name:'one.mkv'}],discard:[{name:'two.mkv'}]};
}'''
with sync_playwright() as p:
 browser=p.chromium.launch()
 page=browser.new_page()
 errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
 for width in [390,1440]:
  if width==1440:
   page.close();page=browser.new_page();page.on('pageerror',lambda e:errors.append(str(e)))
  page.set_viewport_size({'width':width,'height':900})
  page.set_content('<main></main>');page.add_style_tag(content=(root/'static/style.css').read_text(encoding='utf-8'));page.add_script_tag(content=code)
  page.evaluate("html=>document.body.insertAdjacentHTML('beforeend',html)",(root/'templates/_partial_download.html').read_text(encoding='utf-8'))
  page.evaluate("()=>document.querySelector('main').replaceChildren(card({hash:'abc',name:'Series',state:'stoppedDL',partial_available:true,progress:.9}))")
  page.locator('[data-torrent-action=partial]').click()
  assert page.locator('#partial-save').is_disabled()
  assert page.locator('#partial-lists li').all_text_contents()==['two.mkv','one.mkv']
  assert 'Series/Example' in page.locator('#partial-folder').inner_text()
  assert page.locator('#partial-dialog').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
  page.keyboard.press('Escape')
  assert page.evaluate('sent.length')==1
  page.locator('[data-torrent-action=partial]').click()
  page.locator('#partial-confirm').check()
  page.locator('#partial-save').click()
  assert page.evaluate('sent.at(-1)')==['/api/torrents/abc/partial-approve',{'token':'approved','confirm':True}]
  assert not page.locator('#partial-dialog').is_visible()
  for extra in [{}, {'amount_left':2336998, 'progress':1}]:
   page.evaluate("t=>document.querySelector('main').replaceChildren(card(t))",{
    'name':'Series','state':'stalledDL','progress':.9999590081737386,'size':57011316966,
    'completed':57008979968,'stop_on_complete':True,'upspeed':0,'dlspeed':0,**extra})
   progress=page.locator('.torrent-progress').inner_text()
   assert 'Over 99,9 %' in progress and 'Mangler 2,23 MiB' in progress
   assert 'stop efter download' in progress and '100.0 %' not in progress
   assert page.locator('.seed-progress').count()==0
  for state,ratio,target,seconds,expected in [('stalledUP',1,2,0,.5),('uploading',1,5,0,.2),('stoppedUP',1,5,0,.2),('stalledUP',0,5,180000,1),('downloading',0,1,0,None),('stalledDL',0,1,0,None)]:
   page.evaluate("t=>document.querySelector('main').replaceChildren(card(t))",{'name':'Test Linux ISO','state':state,'progress':.42 if expected is None else 1,'size':1000,'ratio':ratio,'ratio_limit':target,'upspeed':0,'dlspeed':0,'seeding_time':seconds,'seeding_time_limit':3000,'uploaded':1024**3})
   bar=page.locator('.seed-progress')
   if expected is None:
    assert bar.count()==0
    assert page.locator('.torrent-progress .seed-state').inner_text() == ('Download \u2013 venter p\u00e5 peers' if state=='stalledDL' else 'Downloader')
    assert page.locator('.download-progress').evaluate('e=>e.value')==.42
   else:
    assert bar.evaluate('e=>e.value')==expected
    assert page.locator('.torrent-metrics dd').nth(2).inner_text() == str(ratio)+' / '+str(target)
    assert page.locator('.torrent-metrics dd').count()==5
    assert page.locator('.torrent-metrics dd').nth(4).inner_text()=='1.00 GiB'
    assert page.locator('.torrent-meta').count()==0
    assert page.locator('.torrent').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
    assert page.locator('.seed-active').count()==(0 if state=='stoppedUP' else 1)
    assert bar.get_attribute('aria-label').startswith('Seeding')
    assert page.locator('.torrent-progress-track').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
    if expected==.5:
     folder=root/'test-results';folder.mkdir(exist_ok=True)
     page.screenshot(path=str(folder/f'seeding-bar-{width}.png'))
  page.evaluate("t=>document.querySelector('main').replaceChildren(card(t))",{
   'name':'Green Linux ISO','state':'stalledUP','progress':1,'size':1024**3,
   'ratio':1,'credited_ratio':.5,'ratio_limit':1,'uploaded':1024**3,'credited_uploaded':1024**3/2,
   'green_until':1900000000,'green_active':True,'seeding_time_limit':3000})
  assert page.locator('.seed-progress').evaluate('e=>e.value')==1
  assert page.locator('.torrent-metrics dt').nth(2).inner_text()=='Ratio'
  assert page.locator('.torrent-metrics dd').nth(2).inner_text()=='1 / 1'
  assert page.locator('.torrent-metrics dd').nth(4).inner_text()=='1.00 GiB'
  assert page.locator('.torrent-metrics dd').nth(5).inner_text()=='512.00 MiB'
  assert 'reel upload/download' in page.locator('.torrent-details').inner_text()
  assert page.locator('.torrent').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
  page.screenshot(path=str(root/'test-results'/f'green-credit-{width}.png'))
 for known in [True,False]:
  page.evaluate("known=>document.querySelector('main').replaceChildren(card({name:'Waiting for peers',state:'uploading',progress:1,ratio:3,ratio_limit:3,seeding_time_limit:3000,waiting_for_downloaders:true,seeding_peer_status_known:known}))",known)
  status=page.locator('.torrent-progress .seed-state').inner_text()
  assert ('aktive downloadere' if known else 'peer-status') in status
  assert page.locator('.seed-progress').evaluate('e=>e.value')==1
 for power,unit in [(1,'KiB'),(2,'MiB'),(3,'GiB'),(4,'TiB')]:
  page.evaluate("uploaded=>document.querySelector('main').replaceChildren(card({name:'Upload check',state:'stalledUP',progress:1,uploaded}))",1024**power)
  assert page.locator('.torrent-metrics dd').nth(4).inner_text()=='1.00 '+unit
 for width in [390,1440]:
  page.set_viewport_size({'width':width,'height':900})
  page.evaluate("t=>document.querySelector('main').replaceChildren(card(t))",{
   'name':'Adaptive seeding example','state':'stalledUP','progress':1,'size':10*1024**3,
   'ratio':1,'credited_ratio':1,'ratio_limit':1,'seeding_time_limit':3000,
   'share_limit_action':'RemoveWithContent',
   'seeding_auto_extended':True,'seeding_predicted_upload':1024**3,
   'seeding_predicted_ratio_gain':.1,'seeding_forecast_seconds':1800,
   'upspeed':0,'dlspeed':0})
  assert 'ekstra upload forventes' in page.locator('.seed-state').inner_text()
  assert 'fortsætter for bedre ratio' in page.locator('.seed-complete').inner_text()
  page.locator('.torrent-toggle').click()
  assert '1.0 GB' in page.locator('.seed-extension').inner_text()
  assert '+0,1 i ratio' in page.locator('.seed-extension').inner_text()
  assert '30 minutter' in page.locator('.seed-extension').inner_text()
  assert page.locator('.torrent').evaluate('e=>e.scrollWidth<=e.clientWidth+1')
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  page.screenshot(path=str(root/'test-results'/f'adaptive-seeding-{width}.png'),full_page=True)
 assert not errors,errors
 browser.close()
 print('PASS layered progress, configured targets, time alternative, active/paused and downloads at 390/1440px')
