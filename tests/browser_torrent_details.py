"""Verify independent torrent disclosure through status refreshes and mobile layout."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect
root=Path(__file__).resolve().parents[1]
source=(root/'static/app.js').read_text(encoding='utf-8')
start=source.index('function torrentStatus(')
end=source.index('function renderFlow(')
code="const current={ready:true}; const $=s=>document.querySelector(s); function node(tag,cls,text){const n=document.createElement(tag);n.className=cls||'';if(text!==undefined)n.textContent=text;return n;} function benefitView(){return node('div');}"+source[start:end]
code+=source[source.index('function size(n,'):source.index('function benefitView(')]
torrents=[{'hash':str(i)*40,'name':('Very.long.torrent.name.'*8 if i==1 else 'Linux ISO '+str(i)),
           'state':'uploading','upspeed':1024,'progress':1,'size':1024**3,'uploaded':1024**2,
           'ratio':.25,'ratio_limit':1,'seeding_time':3600,'seeding_time_limit':3000,
           'green_active':True,'green_until':1791633600,'green_uploaded':1024**2,
           'credited_uploaded':512*1024,'credited_ratio':.125,
           'rss_feed':'Feed' if i==3 else None,'added_on':i} for i in [1,2,3]]
with sync_playwright() as p:
 browser=p.chromium.launch()
 for width in [390,900,1440,1920]:
  page=browser.new_page(viewport={'width':width,'height':1000});errors=[]
  page.on('pageerror',lambda e:errors.append(str(e)))
  page.set_content('<main><div id="torrent-list"></div><p id="empty"></p><div id="rss-torrent-list"></div><p id="rss-empty"></p><span id="rss-count"></span><span id="dl"></span><span id="ul"></span><span id="rss-dl"></span><span id="rss-ul"></span></main>')
  page.add_style_tag(content=(root/'static/style.css').read_text(encoding='utf-8'));page.add_script_tag(content=code)
  page.evaluate('window.activityClock=0;performance.now=()=>activityClock')
  page.evaluate('torrents=>renderDownloadLists({torrents})',torrents)
  expect(page.locator('.torrent-extra:visible')).to_have_count(0)
  expect(page.locator('.torrent-progress:visible')).to_have_count(3)
  button=page.locator('#torrent-list .torrent-toggle').first
  row=page.locator('#torrent-list .torrent').first
  assert row.locator('.torrent-summary').evaluate("e=>e.parentElement.classList.contains('torrent-head')")
  if width>=1440:
   title=row.locator('h3').bounding_box();summary=row.locator('.torrent-summary').bounding_box()
   assert abs(title['y']-summary['y'])<6
  collapsed=row.bounding_box()['height']
  button.focus();page.keyboard.press('Enter')
  expect(button).to_have_attribute('aria-expanded','true')
  assert row.locator('.torrent-summary').evaluate("e=>e.parentElement.classList.contains('torrent') && e.previousElementSibling.classList.contains('torrent-head')")
  expect(page.locator('.torrent-extra:visible')).to_have_count(1)
  assert page.locator('#torrent-list .torrent').first.bounding_box()['height']>collapsed
  page.evaluate('torrents=>renderDownloadLists({torrents:[...torrents].reverse()})',torrents)
  expect(button).to_have_attribute('aria-expanded','true');expect(button).to_be_focused()
  rss=page.locator('#rss-torrent-list .torrent-toggle');rss.click()
  expect(page.locator('.torrent-extra:visible')).to_have_count(2)
  manual_details=page.locator('#torrent-list .torrent').first.locator('.torrent-details')
  rss_details=page.locator('#rss-torrent-list .torrent-details')
  expect(rss_details).to_contain_text('Green:')
  assert manual_details.inner_text()==rss_details.inner_text()
  button.click();expect(page.locator('.torrent-extra:visible')).to_have_count(1)
  assert row.locator('.torrent-summary').evaluate("e=>e.parentElement.classList.contains('torrent-head')")
  title_button=row.locator('.torrent-title-toggle')
  expect(title_button).to_have_attribute('aria-expanded','false')
  page.wait_for_timeout(220)
  closed_arrow=title_button.locator('.torrent-chevron').evaluate('e=>getComputedStyle(e).transform')
  title_button.click()
  expect(title_button).to_have_attribute('aria-expanded','true')
  expect(button).to_have_attribute('aria-expanded','true')
  page.wait_for_timeout(220)
  assert title_button.locator('.torrent-chevron').evaluate('e=>getComputedStyle(e).transform')!=closed_arrow
  page.evaluate('torrents=>renderDownloadLists({torrents})',torrents)
  expect(title_button).to_be_focused()
  expect(title_button).to_have_attribute('aria-expanded','true')
  page.keyboard.press('Space')
  expect(title_button).to_have_attribute('aria-expanded','false')
  expect(button).to_have_attribute('aria-expanded','false')
  page.keyboard.press('Enter')
  expect(title_button).to_have_attribute('aria-expanded','true')
  title_button.click()
  expect(rss).to_have_attribute('aria-expanded','true')
  page.evaluate('torrents=>renderDownloadLists({torrents})',torrents)
  expect(rss).to_have_attribute('aria-expanded','true')
  # An expanded card retains its details when it moves between activity groups.
  migrating=[{**t,'upspeed':0,'dlspeed':0} if t['rss_feed'] else t for t in torrents]
  page.evaluate('torrents=>renderDownloadLists({torrents})',migrating)
  page.evaluate('activityClock+=30000')
  page.evaluate('torrents=>renderDownloadLists({torrents})',migrating)
  expect(page.locator('#rss-inactive-summary')).to_have_text('Inaktive torrents (1)')
  expect(page.locator('#rss-inactive-list .torrent-toggle')).to_have_attribute('aria-expanded','true')
  page.locator('#rss-inactive-summary').click()
  expect(page.locator('#rss-inactive-list .torrent-extra')).to_be_visible()
  page.evaluate('torrents=>renderDownloadLists({torrents})',torrents)
  expect(rss).to_have_attribute('aria-expanded','true')
  expect(page.locator('#rss-inactive')).to_be_hidden()
  # Capture the complete real card layout with both active and idle torrents.
  idle=[{**t,'hash':'idle'+t['hash'],'name':'Waiting '+t['name'],
         'state':'stalledUP','upspeed':0,'dlspeed':0} for t in torrents]
  page.evaluate('torrents=>renderDownloadLists({torrents})',torrents+idle)
  page.locator('#manual-inactive-summary').click()
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
  assert page.locator('.torrent').evaluate_all('rows=>rows.every(e=>e.scrollWidth<=e.clientWidth+1)')
  assert not errors,errors
  folder=root/'test-results';folder.mkdir(exist_ok=True)
  page.screenshot(path=str(folder/f'torrent-details-{width}.png'),full_page=True)
  if width==390:
   page.evaluate('''() => {
    document.documentElement.dataset.theme='nordic';
    document.querySelector('main').className='downloads-page';
   }''')
   page.add_style_tag(content=(root/'static/nordic.css').read_text(encoding='utf-8'))
   page.evaluate('''() => {
    const torrents=Array.from({length:218},(_,i)=>({hash:String(i),name:'Mobile '+i,
     state:'metaDL',progress:0,dlspeed:0,upspeed:0,added_on:i}));
    renderDownloadLists({torrents});
    const list=document.querySelector('#manual-inactive-list');
    const banners=[...list.children],observer=new MutationObserver(()=>{});
    observer.observe(list,{childList:true});
    for(let i=1;i<=5;i++){
     torrents[217].progress=i/10;
     renderDownloadLists({torrents});
    }
    if(banners.length!==5 || observer.takeRecords().length || banners.some((b,i)=>b!==list.children[i]))
     throw Error('A status poll detached a mobile banner');
    observer.disconnect();
   }''')
   expect(page.locator('#manual-inactive-list .torrent-progress').first).to_contain_text('50.0 %')
  page.close()
 browser.close()
print('PASS collapsed defaults, independent manual/RSS disclosure, refresh persistence, keyboard/focus, and mobile/desktop layout')
