const $ = s => document.querySelector(s);
const csrf = $('meta[name="csrf-token"]').content;
let current, busy = false, refreshing = false, deleting, stopping, editingRatio, toastTimer;
function node(tag, cls, text) {const n=document.createElement(tag);if(cls)n.className=cls;if(text!==undefined)n.textContent=text;return n;}
function toast(text){$('#toast').textContent=text;$('#toast').hidden=false;clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').hidden=true,4000);}
function error(selector,e){$(selector).textContent=e.message;$(selector).hidden=false;}
async function api(url, options={}){const r=await fetch(url,{...options,headers:{'X-CSRF-Token':csrf,...options.headers}});if(r.status===401){location.href='/login';throw Error('Log ind igen.');}const d=await r.json();if(!r.ok)throw Error(d.error||'Handlingen kunne ikke udføres.');return d;}
function size(n,precise=false){n=Number(n)||0;const units=precise?['B','KiB','MiB','GiB','TiB']:['B','KB','MB','GB','TB'];for(const unit of units){if(n<1024||unit===units[4])return n.toFixed(precise?(unit==='B'?0:2):(n<10?1:0))+' '+unit;n/=1024;}}
function renderTorrentIdentity(target,data={},fallback='',heading='h3'){
 const media=data.torrent||{},title=media.title||fallback||'Afventer torrentens titel';
 const cover=node('div','torrent-identity-cover'),info=node('div','torrent-identity-info');
 const placeholder=()=>cover.replaceChildren(node('span','',media.cover_pending||data.status==='pending'?'Henter cover…':'Intet cover'));
 placeholder();
 if(typeof media.cover==='string'&&/^\/api\/covers\/[a-f0-9]{64}$/.test(media.cover)){
  const image=node('img');image.src=media.cover;image.alt='Cover til '+title;image.width=80;image.height=120;image.decoding='async';
  image.onerror=()=>{cover.replaceChildren(node('span','','Intet cover'));};cover.replaceChildren(image);
 }
 info.append(node(heading,'torrent-identity-title',title));
 target.replaceChildren(cover,info);return info;
}
function renderSingleTorrentIdentity(data={}){
 const source=$('#ratio-source'),fallback=source.textContent;
 const info=renderTorrentIdentity($('#ratio-identity'),data,fallback);
 info.append(source);source.hidden=!!data.torrent?.title&&data.torrent.title===fallback;
}
function benefitView(data,showSeeders=false){
 const wrap=node('div','torrent-benefits');
 if(!data||data.status!=='matched'){wrap.append(node('span','muted small',data?.message||'Trackerfordele ukendte'));return wrap;}
 for(const match of data.matches||[]){
  const group=node('div','benefit-group');group.append(node('span','benefit-tracker',match.tracker_name));
  if(showSeeders){
   const seeders=Number.isSafeInteger(match.seeders)&&match.seeders>=0?match.seeders:null;
   group.append(node('span','muted small',seeders===null?'Antal seeders ukendt':seeders+' seeders'));
   if(seeders===0){
    const warning=node('p','error seeders-warning','Advarsel: Trackeren melder 0 seeders. Downloaden kan gå i stå eller vente, til en seeder kommer online. Du kan stadig starte den.');
    warning.setAttribute('role','status');group.append(warning);
   }
  }
  if(match.freeleech>0)group.append(node('span','benefit-badge',match.freeleech+' % Freeleech'));
  if(match.global_freeleech===true){
   const until=new Date(match.global_freeleech_ends_at);
   group.append(node('span','benefit-badge','Global freeleech'));
   if(!Number.isNaN(until.getTime()))group.append(node('span','muted small','Gælder indtil '+until.toLocaleString('da-DK')));
  }
  if(match.global_freeleech===null)group.append(node('span','muted small','Global freeleech kunne ikke bekræftes.'));
  if(match.double_upload===true)group.append(node('span','benefit-badge double','Dobbelt upload'));
  if(match.featured)group.append(node('span','benefit-badge','Featured'));
  if(match.internal)group.append(node('span','benefit-badge subtle','Internal'));
  if(match.refundable)group.append(node('span','benefit-badge subtle','Refundable'));
  if(match.freeleech===0&&match.double_upload===false&&!match.featured)group.append(node('span','muted small','Ingen freeleech eller dobbelt upload'));
  if(match.freeleech===null||match.double_upload===null)group.append(node('span','muted small','Nogle fordele er ukendte'));
  wrap.append(group);
 }
 return wrap;
}
function renderRatioPreview(data,target=$('#preview-ratio')){
 target.replaceChildren();
 if(data.status==='pending'){target.append(node('p','muted small','Beregner forventet tracker-ratio...'));return;}
 const estimates=data.ratio_estimates||[];
 if(!estimates.length){target.append(node('p','muted small','Forventet ratio er ukendt. Vælg en tracker med kontotal, og brug en torrentfil eller et magnetlink, der kan slås op.'));return;}
 const number=n=>n===null?'Ukendt':Number(n).toLocaleString('da-DK',{maximumFractionDigits:6});
 for(const estimate of estimates){
  const section=node('div','ratio-estimate'+(estimate.warning?' ratio-warning':''));
  section.append(node('strong','',estimate.tracker_name));
  if(estimate.status!=='ok'){section.append(node('p','muted small',estimate.message));target.append(section);continue;}
  section.append(node('p','ratio-value','Forventet tracker-ratio: '+(estimate.infinite?'∞':number(estimate.projected_ratio))),
   node('p','muted small','Nuværende: '+number(estimate.current_ratio)+' · Torrent: '+size(estimate.torrent_size)+' · Tæller som download: '+size(estimate.charged_download)));
  if(estimate.assumed_no_freeleech)section.append(node('p','muted small','Freeleech er ukendt. Beregningen tæller derfor hele downloadet.'));
  if(estimate.warning){const warning=node('p','ratio-warning-text','Advarsel: din tracker-ratio bliver 0,5 eller lavere efter denne download.');warning.setAttribute('role','alert');section.append(warning);}
  section.append(node('p','muted small','Baseret på kontotal fra '+new Date(estimate.updated_at*1000).toLocaleTimeString('da-DK',{hour:'2-digit',minute:'2-digit'})+'. Hele torrenten downloades; ny upload og andre igangværende downloads er ikke medregnet. Dobbelt upload giver først kredit, når du uploader.'));
  target.append(section);
 }
}
function torrentStatus(t) {
 if(t.files_deleted)return 'Filer slettet – torrent stoppet';
 if(t.seeding_auto_extended)return 'Seeder videre – ekstra upload forventes';
 if(t.waiting_for_downloaders)return t.seeding_peer_status_known
  ?'Seeder videre \u2013 venter p\u00e5 aktive downloadere'
  :'Seeder videre \u2013 afventer peer-status';
 const states = {
  uploading:'Seeder \u2013 uploader', stalledUP:'Seeder \u2013 venter p\u00e5 downloadere',
  forcedUP:'Seeder \u2013 tvunget start', queuedUP:'I k\u00f8 til seeding',
  pausedUP:'Seeding sat p\u00e5 pause', stoppedUP:'Seeding stoppet', checkingUP:'Kontrollerer filer f\u00f8r seeding',
  downloading:'Downloader', stalledDL:'Download \u2013 venter p\u00e5 peers', forcedDL:'Downloader \u2013 tvunget start',
  queuedDL:'Download i k\u00f8', pausedDL:'Download sat p\u00e5 pause', stoppedDL:'Download stoppet',
  checkingDL:'Kontrollerer download', metaDL:'Henter torrentoplysninger', forcedMetaDL:'Henter torrentoplysninger',
  checkingResumeData:'Kontrollerer gemt fremdrift', moving:'Flytter filer', missingFiles:'Filer mangler', error:'Fejl'
 };
 return states[t.state] || 'Ukendt status';
}
function seedingProgress(t) {
 const ratio = Math.max(0, Number(t.ratio) || 0);
 const target = Number(t.ratio_limit) > 0 ? Number(t.ratio_limit) : 1;
 const seconds = Math.max(0, Number(t.seeding_time) || 0);
 const minutes = !t.ratio_only && Number(t.seeding_time_limit) > 0 ? Number(t.seeding_time_limit) : 0;
 const fraction = Math.min(1, t.seed_minutes ? seconds/(Number(t.seed_minutes)*60) : Math.max(ratio / target, minutes ? seconds / (minutes * 60) : 0));
 return {ratio, target, seconds, minutes, fraction, active:['uploading','stalledUP','forcedUP'].includes(t.state)};
}
function torrentMetrics(t) {
 const seed=seedingProgress(t),values=node('dl','torrent-metrics');
 const number=n=>n.toLocaleString('da-DK',{maximumFractionDigits:2});
 const fields=[['Download',size(t.dlspeed)+'/s'],['Upload',size(t.upspeed)+'/s'],
  ['Ratio',number(seed.ratio)+(t.seeding_unlimited||t.seed_minutes?'':' / '+number(seed.target))],
  ['Seedtid',number(seed.seconds/3600)+(!t.seeding_unlimited&&seed.minutes?' / '+number(seed.minutes/60):'')+' timer'],
  ['Uploadet i alt',typeof t.uploaded==='number'&&Number.isFinite(t.uploaded)&&t.uploaded>=0?size(t.uploaded,true):'—']];
 for(const [label,value] of fields){const item=node('div');item.append(node('dt','',label),node('dd','',value));values.append(item);}
 if(t.green_until||t.green_pending){const item=node('div');item.append(node('dt','','Krediteret upload (konto)'),node('dd','',size(t.credited_uploaded,true)));values.append(item);}
 return values;
}
function torrentDetails(t) {
 const details=node('div','torrent-details');details.append(benefitView(t.benefits));
 const retry=node('button','secondary torrent-metadata-refresh','Hent trackerdata igen');retry.type='button';
 retry.disabled=t.benefits?.status==='pending';
 retry.setAttribute('aria-label','Hent trackerdata igen for '+t.name);
 retry.onclick=async()=>{retry.disabled=true;try{await api(`/api/torrents/${t.hash}/refresh-metadata`,{method:'POST'});toast('Nyt trackeropslag er sat i kø. Oplysninger og plakat opdateres automatisk.');await refresh();}catch(e){toast(e.message);}finally{retry.disabled=false;}};
 details.append(retry);
 if(t.green_active)details.append(node('p','torrent-rule','Green: halv uploadkredit indtil '+new Date(t.green_until*1000).toLocaleString('da-DK')+(t.tracker_double_upload?' · dobbelt upload giver samlet ×1.':' (×0,5).')+' Torrentens ratio og seedingmål bruger reel upload/download.'));
 else if(t.tracker_double_upload)details.append(node('p','torrent-rule','Dobbelt upload: ny upload krediteres ×2. Torrentens ratio og seedingmål bruger reel trafik.'));
 else if(t.green_until&&t.green_uploaded>0)details.append(node('p','torrent-rule','Green-perioden er slut. Upload efter perioden t\u00e6ller 100 %. Den viste total tager h\u00f8jde for, at upload under Green-perioden blev krediteret med 50 %.'));
 else if(t.green_date_unavailable)details.append(node('p','torrent-rule','Green-dato ukendt. Kontoens uploadkredit er et estimat. Torrentens ratio og seedingmål bruger reel upload/download.'));
 else if(t.green_pending)details.append(node('p','torrent-rule','Afventer trackerens oprettelsesdato til kontoens uploadkredit. Det ændrer ikke torrentens ratio eller seedingmål.'));
 if(t.green_history_estimated)details.append(node('p','torrent-rule','Tidligere upload kan ikke fordeles pr\u00e6cist. Ukendt uploadhistorik er forsigtigt regnet som halv kredit.'));
 if(t.conversion_enabled){details.append(node('p','torrent-rule','Kun den konverterede udgave gemmes i biblioteket. Originalen slettes efter godkendt konvertering og ratio 1:1 eller 50 timers aktiv seeding. Ved fejl beholdes originalen.'));return details;}
 if(t.seed_minutes){details.append(node('p','torrent-rule',`Seed i ${Number(t.seed_minutes).toLocaleString('da-DK')} min. Torrenten og filerne slettes efter denne aktive seedtid, uanset ratio og aktive downloadere. Pauser og registrerede net-/VPN-udfald tæller ikke med.`));return details;}
 if(t.stop_on_complete)details.append(node('p','torrent-rule','Seeding stoppes efter download. Torrenten og filerne beholdes. Der kan uploades under download.'));
 else if(t.seeding_unlimited)details.append(node('p','torrent-rule','Filerne beholdes. Seeding fortsætter, indtil du stopper den manuelt.'));
 if(t.seeding_auto_extended)details.append(node('p','torrent-rule seed-extension',
  'Automatisk forlænget: forventet ekstra reel upload på ca. '+size(t.seeding_predicted_upload)+
  ' (+'+Number(t.seeding_predicted_ratio_gain).toLocaleString('da-DK',{maximumFractionDigits:2})+
  ' i ratio) de næste '+Math.round(t.seeding_forecast_seconds/60)+' minutter. Estimatet opdateres løbende ud fra nylig upload og efterspørgsel.'));
 else if(t.adaptive_seeding)details.append(node('p','torrent-rule','Automatisk: den valgte målratio eller 50 timers aktiv seeding. Tidsgrænsen kan nås før målratioen. Fortsætter efter målet, hvis der forventes mere upload, og sletter derefter torrent og filer.'));
 if(!t.seeding_unlimited&&t.ratio_limit!==undefined&&t.ratio_limit!==null&&Number(t.ratio_limit)>=0){
  const seed=seedingProgress(t);
  details.append(node('p','torrent-rule','Automatisk stop ved ratio '+seed.target.toLocaleString('da-DK')+
   (seed.minutes?' eller '+(seed.minutes/60).toLocaleString('da-DK')+' timers seeding':'')+
   ', n\u00e5r ingen tilsluttede downloadere mangler data, og upload er afsluttet. '+(t.share_limit_action==='RemoveWithContent'?'Filer slettes automatisk.':'Filer beholdes.')));
 }
 return details;
}
function torrentProgress(t) {
 if(t.state==='moving'){
  const wrap=node('div','torrent-progress is-moving'),caption=node('div','progress-caption');
  const status=node('div','seed-caption');
  status.append(node('strong','seed-state','Flytter filer – seeding er sat på pause'));
  wrap.append(status);
  const measured=typeof t.move_progress==='number'&&Number.isFinite(t.move_progress);
  const percent=measured?Math.floor(Math.max(0,Math.min(.99,t.move_progress))*100):null;
  caption.append(node('strong','',measured?(percent===0?'Flytning: under 1 %':'Flytning: ca. '+percent+' %'):'Flytning i gang - procent ukendt'),node('span','muted small','Seedtiden er sat på pause'));
  const track=node('div','torrent-progress-track'),bar=node('progress','progress move-progress');
  bar.max=1;if(measured)bar.value=percent/100;
  bar.setAttribute('aria-label','Flytning af '+t.name);
  if(measured)bar.setAttribute('aria-valuetext',percent===0?'Under 1 % flyttet':'Anslået '+percent+' % flyttet');
  if(!measured)track.classList.add('move-unmeasured');
  track.append(bar);wrap.append(caption,track);return wrap;
 }
 const fraction = Math.max(0, Math.min(1, Number(t.progress) || 0));
 const remaining = t.amount_left ?? (t.size - (t.completed ?? NaN));
 const complete = fraction >= 1 && !(remaining > 0);
 const nearEnd = !complete && fraction >= .9995;
 const seed = seedingProgress(t);
 const wrap = node('div','torrent-progress'+(complete?' is-seeding':'')+(seed.active&&complete?' seed-active':''));
 const caption = node('div','progress-caption');
 const downloaded = size(t.completed??Math.round((Number(t.size)||0)*fraction))+' af '+size(t.size);
 const text = complete && t.stop_on_complete ? 'Download færdig · filer beholdes' : complete && t.seeding_unlimited ? 'Seeding uden grænse' : complete ? 'Seeding: '+Math.floor(seed.fraction*100)+' %' : nearEnd ? 'Over 99,9 %' : (fraction*100).toFixed(1)+' %';
 caption.append(node('strong','',text),node('span','muted small',(nearEnd && remaining>0 ? 'Mangler '+size(remaining,true).replace('.',',') : downloaded)+' \u00b7 '+(complete?'Download f\u00e6rdig':eta(t.eta))));
 if (!complete && t.stop_on_complete && !t.partial_pending) {
  wrap.append(node('p','torrent-policy','Behold filer \u00b7 stop efter download'));
 }
 if (complete) {
  const status = node('div','seed-caption');
  status.append(node('strong','seed-state',torrentStatus(t)));
  wrap.append(status);
  if(!t.seeding_unlimited&&seed.fraction>=1)wrap.append(node('p','seed-complete',t.seeding_auto_extended?'Seedingmål opfyldt · fortsætter for bedre ratio':'Seedingm\u00e5l opfyldt'));
 } else {
  const status=node('div','seed-caption');
  status.append(node('strong','seed-state',torrentStatus(t)));
  wrap.append(status);
 }
 wrap.append(caption);
 const track=node('div','torrent-progress-track');
 const download=node('progress','progress download-progress');download.max=1;download.value=fraction;
 download.setAttribute('aria-label','Download af '+t.name);
 if(complete)download.setAttribute('aria-hidden','true');
 track.append(download);
 if(complete&&!t.seeding_unlimited){
  const overlay=node('progress','progress seed-progress');overlay.max=1;overlay.value=seed.fraction;
  overlay.setAttribute('aria-label','Seeding af '+t.name);
  overlay.setAttribute('aria-valuetext',Math.floor(seed.fraction*100)+' % af seedingm\u00e5let. Ratio '+seed.ratio+' af '+seed.target+
   (seed.minutes?' eller '+seed.minutes/60+' timer.':''));
  if(t.seed_minutes)overlay.setAttribute('aria-valuetext',`${Math.floor(seed.fraction*100)} % af ${t.seed_minutes} minutters aktiv seeding.`);
  track.append(overlay);
 }
 wrap.append(track);
 const voyage=node('div','nordic-voyage');voyage.setAttribute('aria-hidden','true');
 for(const [direction,rate,label] of [['download',t.dlspeed,'HENTER'],['upload',t.upspeed,'DELER']]){
  const lane=node('div','nordic-voyage-lane');lane.dataset.direction=direction;
  const moving=current?.ready&&Number(rate)>0&&!/^(paused|stopped|checking|moving)/.test(t.state||'');
  lane.dataset.moving=String(moving);
  // Cards are rebuilt by status polling. Anchor every crossing to the page
  // clock so replacing a card cannot send its ship back to the starting bank.
  // A fixed duration also avoids jumps whenever the transfer rate changes.
  const duration=8000;
  const elapsed=typeof performance!=='undefined'?performance.now():0;
  lane.style.setProperty('--voyage-duration',duration+'ms');
  lane.style.setProperty('--voyage-delay',-(elapsed%duration)+'ms');
  const water=node('span','nordic-voyage-water');
  for(let shipIndex=0;shipIndex<2;shipIndex++)water.append(node('i','nordic-voyage-ship'));
  lane.append(node('span','nordic-voyage-label',label),water);voyage.append(lane);
 }
 wrap.append(voyage);return wrap;
}
const expandedTorrents = new Set();
function torrentBannerVariant(t){
 // Stable across polls, sorting and RSS/manual views; never reshuffle live cards.
 let hash=0;
 for(const character of String(t.hash||t.name||''))hash=(Math.imul(hash,31)+character.codePointAt(0))|0;
 return (hash>>>0)%10+1;
}
function card(t,row){
 // Keep the article and its masked ::before banner mounted during status polls.
 if(!row){
  row=node('article','torrent');
  row.dataset.banner=String(torrentBannerVariant(t));
  row.dataset.torrentKey=t.hash||t.name;
 }else{
  row.replaceChildren();
  row.classList.remove('has-cover','torrent-exact-match');
 }
 const head=node('div','torrent-head');
 if(t.cover&&/^\/api\/covers\/[a-f0-9]{64}$/.test(t.cover)){const cover=node('img','torrent-cover');cover.src=t.cover;cover.alt='';cover.width=64;cover.height=96;cover.loading='lazy';cover.decoding='async';cover.onerror=()=>{if(cover.parentNode===row){cover.remove();row.classList.remove('has-cover');}};row.classList.add('has-cover');row.append(cover);}
 const heading=node('h3'),titleToggle=node('button','torrent-title-toggle');titleToggle.type='button';
 const arrow=node('span','torrent-chevron');arrow.setAttribute('aria-hidden','true');
 titleToggle.append(arrow,node('span','torrent-name',t.name));heading.append(titleToggle);head.append(heading);const actions=node('div','torrent-actions');for(const [action,label] of [(['pausedUP','pausedDL','stoppedUP','stoppedDL'].includes(t.state)?['start','Start']:['stop','Pause']),['ratio','Ratio'],['delete','Fjern']]){const b=node('button','secondary',label);b.type='button';b.dataset.torrentAction=action;b.disabled=!current.ready||(action==='start'||action==='stop')&&t.state==='moving';b.setAttribute('aria-label',label+' '+t.name);b.onclick=async()=>{if(action==='ratio'){openRatioEditor(t);return;}if(action==='delete'){openDeleteEditor(t);return;}if(action==='stop'&&t.seeding_requirement_met!==true){stopping=t;$('#stop-name').textContent=t.name;$('#stop-warning').textContent=seedingWarning(t);$('#stop-error').hidden=true;$('#stop-dialog').showModal();return;}b.disabled=true;try{await api(`/api/torrents/${t.hash}/${action}`,{method:'POST'});await refresh();}catch(e){toast(e.message);}finally{b.disabled=false;}};actions.append(b);}const key=t.hash||t.name;
 const panel=node('div','torrent-extra');panel.id='torrent-details-'+key;
 panel.append(torrentMetrics(t),torrentDetails(t));
 if(t.rss_feed)panel.append(node('p','torrent-policy','RSS: '+t.rss_feed));
 const toggle=node('button','secondary torrent-toggle');toggle.type='button';toggle.dataset.torrentAction='details';toggle.dataset.torrentToggle=key;toggle.dataset.torrentToggleControl='details';
 titleToggle.dataset.torrentToggle=key;titleToggle.dataset.torrentToggleControl='title';titleToggle.setAttribute('aria-controls',panel.id);
 toggle.setAttribute('aria-controls',panel.id);
 const summary=node('div','torrent-summary');
 summary.append(node('span','','Download: '+size(t.dlspeed)+'/s'),node('span','','Upload: '+size(t.upspeed)+'/s'));
 function updateExpanded(){const expanded=expandedTorrents.has(key);panel.hidden=!expanded;row.classList.toggle('is-expanded',expanded);if(expanded)head.after(summary);else head.insertBefore(summary,actions);toggle.textContent=expanded?'Skjul detaljer':'Vis detaljer';toggle.setAttribute('aria-expanded',String(expanded));toggle.setAttribute('aria-label',toggle.textContent+' for '+t.name);titleToggle.setAttribute('aria-expanded',String(expanded));titleToggle.setAttribute('aria-label',toggle.textContent+' for '+t.name);}
 toggle.onclick=()=>{if(expandedTorrents.has(key))expandedTorrents.delete(key);else expandedTorrents.add(key);updateExpanded();};
 titleToggle.onclick=toggle.onclick;
 if(t.partial_available){
  const review=node('button','secondary','Behold færdige filer');
  review.type='button';review.dataset.torrentAction='partial';review.disabled=!current.ready;
  review.onclick=()=>openPartialEditor(t);actions.append(review);
 }
 if(t.partial_pending)for(const button of actions.children)button.disabled=true;
 actions.prepend(toggle);head.append(actions);
 row.append(head,torrentProgress(t));
 if(t.partial_status)row.append(node('p',t.partial_pending?'torrent-policy':'error',t.partial_status));
 if(t.conversion){
  const c=t.conversion;row.append(node('p',c.state==='error'?'error small':'torrent-policy conversion-status',c.detail+(['encoding','remote'].includes(c.state)?' · '+Number(c.progress||0).toFixed(1)+' %':'')));
  if(c.state==='error'){
   const retry=node('button','secondary','Prøv konvertering igen');retry.type='button';
   retry.onclick=async()=>{retry.disabled=true;try{await api(`/api/torrents/${t.hash}/conversion-retry`,{method:'POST'});await refresh();}catch(e){toast(e.message);}finally{retry.disabled=false;}};
   panel.append(retry);
  }
 }
 row.append(panel);updateExpanded();return row;}
function eta(seconds){if(!Number.isFinite(Number(seconds))||Number(seconds)<0||Number(seconds)>=8640000)return 'Ukendt tid tilbage';seconds=Math.round(seconds);if(seconds<60)return seconds+' sek. tilbage';if(seconds<3600)return Math.ceil(seconds/60)+' min. tilbage';return Math.floor(seconds/3600)+' t. '+Math.ceil((seconds%3600)/60)+' min. tilbage';}
function renderDownloadLists(data,filter='manual'){
 const normalize=value=>String(value||'').toLocaleLowerCase('da-DK').replace(/[._-]+/g,' ').replace(/\s+/g,' ').trim();
 const query=normalize($('#download-search')?.value);
 const exactQuery=String($('#download-search')?.value||'').trim().toLocaleLowerCase('da-DK');
 const terms=query.split(' ').filter(Boolean);
 const matches=t=>terms.every(term=>normalize(t.name).includes(term));
 const context=JSON.stringify([data.id||'',data.profile_id||'']);
 let activity=renderDownloadLists.activity;
 if(!activity||activity.context!==context)activity=renderDownloadLists.activity={context,rows:new Map()};
 // Pagination reuses the same snapshot and must not advance the idle clock.
 if(activity.snapshot!==data){activity.snapshot=data;activity.sampleAt=performance.now();}
 const now=activity.sampleAt;
 const present=new Set(),activeKeys=new Set();
 const keyOf=t=>t.hash||t.name;
 for(const torrent of data.torrents){
  const key=keyOf(torrent);present.add(key);
  let state=activity.rows.get(key);
  if(data.torrents_available===false){
   // Cached samples cannot prove a continuous idle period. Keep the displayed
   // group and require a fresh 30 seconds after status becomes available again.
   if(state?.active){state.idleSince=null;activeKeys.add(key);}
   continue;
  }
  const transferring=Number(torrent.dlspeed)>0||Number(torrent.upspeed)>0||['queued','encoding','remote','verifying','waiting_space','error'].includes(torrent.conversion?.state);
  if(!state){state={active:transferring,idleSince:null};activity.rows.set(key,state);}
  if(transferring){state.active=true;state.idleSince=null;}
  else if(state.active){
   state.idleSince??=now;
   if(now-state.idleSince>=30000)state.active=false;
  }
  if(state.active)activeKeys.add(key);
 }
 if(data.torrents_available!==false)for(const key of activity.rows.keys())if(!present.has(key))activity.rows.delete(key);
 const pages=renderDownloadLists.pages??={manual:1,rss:1};
 function renderPage(items,key,listId){
  const pageCount=Math.max(1,Math.ceil(items.length/5));
  pages[key]=Math.max(1,Math.min(pages[key]??1,pageCount));
  const start=(pages[key]-1)*5,list=$('#'+listId);
  const visible=items.slice(start,start+5);
  visible.forEach((t,index)=>{
   const previous=list.children[index];
   const row=card(t,previous?.dataset.torrentKey===keyOf(t)?previous:null);
   if(exactQuery&&String(t.name||'').trim().toLocaleLowerCase('da-DK')===exactQuery){
    row.classList.add('torrent-exact-match');
    const heading=row.querySelector('.torrent-head h3')||row;
    heading.prepend(node('span','torrent-exact-badge','Pr\u00e6cist match'));
   }
   if(!previous)list.append(row);
   else if(previous!==row)previous.replaceWith(row);
  });
  while(list.children.length>visible.length)list.lastElementChild.remove();
  if(typeof document==='undefined')return;
  let pager=$('#'+key+'-pagination');
  if(!pager&&pageCount<=1)return;
  if(!pager){pager=node('nav','torrent-pagination');pager.id=key+'-pagination';pager.setAttribute('aria-label','Sider med '+(key.startsWith('rss')?'RSS-downloads':'manuelle downloads')+(key.endsWith('-inactive')?' uden aktivitet':' med aktivitet'));list.after(pager);}
  const focused=document.activeElement?.dataset?.pageControl;
  const previous=node('button','secondary','← Forrige'),next=node('button','secondary','Næste →');
  previous.type=next.type='button';previous.disabled=pages[key]===1;next.disabled=pages[key]===pageCount;
  previous.dataset.pageControl=key+'-previous';next.dataset.pageControl=key+'-next';
  previous.onclick=()=>{pages[key]--;renderDownloadLists(data,filter);};
  next.onclick=()=>{pages[key]++;renderDownloadLists(data,filter);};
  const label=node('span','muted small','Side '+pages[key]+' af '+pageCount+' · '+(items.length?start+1:0)+'–'+Math.min(start+5,items.length)+' af '+items.length);
  label.setAttribute('aria-live','polite');
  pager.replaceChildren(previous,label,next);pager.hidden=pageCount<=1;
  if(focused===previous.dataset.pageControl||focused===next.dataset.pageControl){
   const target=focused===previous.dataset.pageControl?previous:next;
   (target.disabled?(target===previous?next:previous):target).focus({preventScroll:true});
  }
 }
 function renderGroup(items,key,listId){
  const list=$('#'+listId);
  let inactive=$('#'+key+'-inactive');
  if(!inactive){
   const heading=node('h3','torrent-active-heading');heading.id=key+'-active-heading';list.before(heading);
   const idle=node('p','muted torrent-active-empty','Ingen torrents downloader eller uploader lige nu.');idle.id=key+'-active-empty';list.before(idle);
   inactive=node('details','torrent-inactive');inactive.id=key+'-inactive';
   const summary=node('summary');summary.id=key+'-inactive-summary';
   const help=node('p','muted small torrent-inactive-help','Venter på peers eller downloadere, er i kø, på pause eller har ingen overførsel lige nu.');
   const content=node('div');content.id=key+'-inactive-list';
   inactive.append(summary,help,content);list.after(inactive);
  }
  const active=items.filter(t=>activeKeys.has(keyOf(t)));
  const waiting=items.filter(t=>!activeKeys.has(keyOf(t)));
  $('#'+key+'-active-heading').textContent='Aktive torrents ('+active.length+')';
  $('#'+key+'-active-heading').hidden=!items.length;
  $('#'+key+'-active-empty').hidden=!items.length||active.length>0;
  $('#'+key+'-inactive-summary').textContent='Inaktive torrents ('+waiting.length+')';
  inactive.hidden=!waiting.length;
  const searchOpen=renderDownloadLists.searchOpen??=new Map();
  if(query){
   if(!searchOpen.has(key))searchOpen.set(key,inactive.open);
   if(waiting.length)inactive.open=true;
  }else if(searchOpen.has(key)){
   inactive.open=searchOpen.get(key);searchOpen.delete(key);
  }
  renderPage(active,key,listId);
  renderPage(waiting,key+'-inactive',key+'-inactive-list');
 }
 const queue=data.download_queue||{active:data.torrents.filter(t=>['downloading','stalledDL','forcedDL','metaDL','forcedMetaDL'].includes(t.state)).length,
  waiting:data.torrents.filter(t=>t.state==='queuedDL').length,limit:8};
 if($('#shared-download-count')){
  $('#shared-download-count').textContent=queue.active+' / '+queue.limit;
  $('#shared-queue-count').textContent=queue.waiting+' i kø';
  const rssActive=queue.rss_active??data.torrents.filter(t=>t.rss_feed&&['downloading','stalledDL','forcedDL','metaDL','forcedMetaDL'].includes(t.state)).length;
  $('#shared-queue-breakdown').textContent=rssActive+' RSS · '+(queue.manual_active??queue.active-rssActive)+' manuelle aktive';
 }
 const focusedToggle=typeof document!=='undefined'?document.activeElement?.dataset?.torrentToggle:undefined;
 const focusedControl=typeof document!=='undefined'?document.activeElement?.dataset?.torrentToggleControl:undefined;
 const newestFirst=data.torrents.slice().sort((a,b)=>(Number(b.added_on)||0)-(Number(a.added_on)||0));
 const manual=newestFirst.filter(t=>!t.rss_feed),rss=newestFirst.filter(t=>t.rss_feed);
 const combined=(filter==='all'?newestFirst:manual).filter(matches),rssMatches=rss.filter(matches);
 renderGroup(combined,'manual','torrent-list');$('#empty').hidden=combined.length>0||!!query;
 renderGroup(rssMatches,'rss','rss-torrent-list');$('#rss-empty').hidden=rssMatches.length>0||!!query;$('#rss-count').textContent=rss.length;
 const searchStatus=$('#download-search-status'),clearSearch=$('#download-search-clear');
 if(searchStatus){
  const total=filter==='all'?newestFirst.length:filter==='rss'?rss.length:manual.length;
  const found=filter==='rss'?rssMatches.length:combined.length;
  searchStatus.hidden=!query;
  searchStatus.textContent=found?found+' af '+total+' torrents matcher din s\u00f8gning.':'Ingen downloads matcher din s\u00f8gning.';
 }
 if(clearSearch)clearSearch.hidden=!query;
 if(focusedToggle)for(const button of document.querySelectorAll('[data-torrent-toggle]'))if(button.dataset.torrentToggle===focusedToggle&&button.dataset.torrentToggleControl===focusedControl){button.focus({preventScroll:true});break;}
 for(const [items,prefix] of [[manual,''],[rss,'rss-']])for(const [field,id] of [['dlspeed','dl'],['upspeed','ul']])$('#'+prefix+id).textContent=size(items.reduce((sum,t)=>sum+(Number(t[field])||0),0))+'/s';
 if(data.torrents_available===false){
  $('#empty').hidden=true;$('#rss-empty').hidden=true;
  for(const id of ['dl','ul','rss-dl','rss-ul','shared-download-count','shared-queue-count'])$('#'+id).textContent='—';
  $('#shared-queue-breakdown').textContent='Afventer aktuelle downloadtal';
  if(!data.torrents.length){$('#count').textContent='—';$('#rss-count').textContent='—';}
 }
}
function renderPublicAddress(data){
 const address=$('#public-address');
 if(!data.public_ip){address.replaceChildren();return;}
 const endpoint=node('span','vpn-endpoint',`${data.public_ip}:${data.port}${data.torrent_mode==='gateway'?' · Delt gateway-VPN · Åben torrentport':''}`);
 address.replaceChildren(endpoint,countryInfo(data.country),node('span','vpn-interface','Netkort: tun0'));
}
function preserveTorrentSnapshot(data,previous){
 if(data.torrents_available!==false)return data;
 const sameProfile=previous&&previous.profile_id===data.profile_id&&previous.id===data.id;
 return {...data,ready:false,transfer:{},torrents:sameProfile?previous.torrents:[],
  message:data.message+' Torrentstatus er utilgængelig.'+(sameProfile&&previous.torrents.length?' Viser senest kendte oplysninger; de er ikke live.':'')};
}
let transferFlow=null;
function renderFlow(data){
 const state=data.ready?'active':'blocked',flow=$('#traffic-flow');
 flow.dataset.state=state;
 const rates=[data.transfer?.dl_info_speed,data.transfer?.up_info_speed].map(value=>
  typeof value==='number'&&Number.isFinite(value)&&value>=0?value:null);
 for(const [index,direction] of [[0,'download'],[1,'upload']]){
  const rate=rates[index];
  $('#flow-'+direction+'-rate').textContent=data.ready&&rate!==null?size(rate)+'/s':'—';
  flow.dataset[direction]=data.ready&&rate>0?'moving':'idle';
  const summary=$('#download-summary');if(summary)summary.dataset[direction]=flow.dataset[direction];
 }
 if(!transferFlow&&window.FjordTransferFlow)transferFlow=new window.FjordTransferFlow(flow);
 transferFlow?.update({ready:data.ready,download:rates[0],upload:rates[1]});
 $('#flow-note').textContent=!data.ready?'Afventer bekræftet forbindelse og trafikstatus.':rates.some(rate=>rate===null)?'Forbindelsen er klar. Afventer trafikdata.':rates.every(rate=>rate===0)?'Forbindelsen er klar. Ingen download eller upload lige nu.':'Samlet download og upload fra dine manuelle downloads og RSS.';
 $('#flow-status').textContent=data.ready?'VPN aktiv':!data.enabled?'Seedbox stoppet':data.torrents_available===false?'Afventer status':'Forbindelse blokeret';
 const code=data.ready?countryCode(data.country):null;
 $('#flow-country').textContent=data.ready?(countryName(data.country)||'Ukendt land'):'Afventer forbindelse';
 $('#flow-vpn-label').textContent=data.ready?'Krypteret via VPN':'VPN afventer';
 const icon=$('#flow-vpn-icon'),key=code||'unknown';
 if(icon.dataset.country!==key){icon.dataset.country=key;const content=code?node('img'):node('span','','VPN');if(code){content.src='/static/flags/'+code.toLowerCase()+'.svg';content.alt='';content.width=32;content.height=24;}icon.replaceChildren(content);}
}
function render(data){current=data;renderOriginals();renderSeeder();renderFlow(data);$('#vpn-message').textContent=data.message;$('#vpn-badge').textContent=data.ready?'VPN aktiv':data.torrents_available===false?'Afventer status':'Blokeret';$('#vpn-badge').className='badge'+(data.ready?' ready':'');$('#new-torrent').disabled=false;$('#add-save').disabled=!data.ready||(addMethod==='file'&&window.TorrentBatch?.selecting);$('#stop').hidden=!data.enabled;$('#connect').textContent=data.enabled?'Gem VPN-valg':'Start seedbox';$('#dl').textContent=size(data.transfer?.dl_info_speed)+'/s';$('#ul').textContent=size(data.transfer?.up_info_speed)+'/s';$('#count').textContent=data.torrents.filter(t=>!t.rss_feed).length;$('#download-path').textContent='Downloadmappe: '+data.download_path;$('#qbit-version').textContent=data.version?'qBittorrent '+data.version:'qBittorrent inkluderet';renderPublicAddress(data);
 const select=$('#profile'),chosen=select.value||data.profile_id;const options=[node('option','','Vælg VPN')];options[0].value='';for(const p of data.profiles){const o=node('option','',p.name+(p.gateway_enabled?' · delt VPN, egen torrentport':p.relay_enabled?' · bruges til TCP':p.desired?' · egen torrent-VPN, startet':' · slukket'));o.value=p.id;o.disabled=p.relay_enabled&&!p.gateway_enabled;options.push(o);}if(data.profile_id&&!data.profiles.some(p=>p.id===data.profile_id)){const o=node('option','','Valgt VPN er ikke tilgængelig');o.value=data.profile_id;options.push(o);}select.replaceChildren(...options);select.value=chosen;renderDownloadLists(data,downloadFilter);renderDownloadSummary(data);$('#updated').textContent='Opdateret '+new Date().toLocaleTimeString('da-DK',{hour:'2-digit',minute:'2-digit'});}
async function refresh(){
 if(busy||refreshing)return;
 refreshing=true;
 try{
  const data=preserveTorrentSnapshot(await api('/api/status'),current);
  render(data);
  $('#error').hidden=data.torrents_available!==false;
  if(data.torrents_available===false)error('#error',new Error(data.message));
 }catch(e){
  if(current)render(preserveTorrentSnapshot({...current,torrents_available:false,message:'Status kunne ikke hentes.'},current));
  error('#error',e);$('#new-torrent').disabled=false;$('#add-save').disabled=true;renderFlow({ready:false,enabled:true});$('#flow-status').textContent='Status utilgængelig';
 }finally{refreshing=false;}
}
async function settings(enabled){busy=true;$('#connect').disabled=true;$('#stop').disabled=true;try{await api('/api/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({profile_id:$('#profile').value,enabled})});toast(enabled?'VPN-valget er gemt. Starter når VPN er klar.':'Seedbox stoppes.');}catch(e){toast(e.message);}finally{busy=false;$('#connect').disabled=false;$('#stop').disabled=false;}await refresh();}
$('#settings-form').onsubmit=e=>{e.preventDefault();settings(true);};$('#stop').onclick=()=>settings(false);
let addMethod='file';
function chooseMethod(method){
 if(typeof rssBusy!=='undefined'&&rssBusy)return;
 addMethod=method;
 $('#add-form').hidden=method==='rss';$('#rss-form').hidden=method!=='rss';
 $('#magnet-fields').hidden=method!=='magnet';$('#file-fields').hidden=method!=='file';
 for(const name of ['magnet','file','rss'])$('#method-'+name).setAttribute('aria-pressed',method===name);
 $('#add-error').hidden=true;
}
$('#method-magnet').onclick=()=>chooseMethod('magnet');$('#method-file').onclick=()=>chooseMethod('file');
$('#method-rss').onclick=()=>{chooseMethod('rss');updateRssDestination();};
$('#new-torrent').onclick=()=>{
 window.TorrentBatch?.reset();
 $('#add-form').reset();resetRssForm();loadRssTrackers('');chooseMethod('file');
 $('#add-title').textContent='Tilføj download';$('.unified-add .add-method').hidden=false;
 $('#add-dialog').showModal();$('#torrent-file').focus();
};
document.querySelectorAll('.close').forEach(b=>b.onclick=()=>b.closest('dialog').close());
let pendingTorrent;
$('#add-form').onsubmit=e=>{
 e.preventDefault();$('#add-error').hidden=true;
 try{
  if(addMethod==='file'&&window.TorrentBatch?.selecting)throw Error('Vent et øjeblik, mens torrentfilerne læses.');
  const body=new FormData(),magnet=$('#magnet').value.trim();
  const files=addMethod==='file'?(window.TorrentBatch?.files()||[...$('#torrent-file').files]):[];
  if(addMethod==='magnet'){
   if(!magnet.startsWith('magnet:?'))throw Error('Indtast et gyldigt magnetlink.');body.set('magnet',magnet);
  }else{
   if(!files.length)throw Error('Vælg mindst én .torrent-fil.');body.set('torrent',files[0]);
  }
  pendingTorrent=files.length>1?null:body;
  $('#ratio-form').reset();$('#ratio-error').hidden=true;$('#ratio-delete-notice').hidden=true;
  $('#add-dialog').close();$('#ratio-dialog').showModal();
  if(files.length>1)window.TorrentBatch.open(files);
  else{
   window.TorrentBatch?.resetView();
   $('#ratio-source').textContent=addMethod==='file'?files[0].name:'Torrent fra magnetlink';prepareBenefits();
  }
  updateSeedingFields('ratio');$('#ratio-action').focus();
 }catch(e){error('#add-error',e);}
};
let previewTimer,previewGeneration=0;
function prepareBenefits(){
 renderSingleTorrentIdentity({status:'pending'});
 const select=$('#benefit-tracker');select.replaceChildren(node('option','','Find automatisk blandt mine trackere'));select.firstChild.value='';
 for(const tracker of typeof trackerData==='undefined'?[]:trackerData){const option=node('option','',tracker.name);option.value=tracker.id;select.append(option);}
 loadPreviewBenefits();
}
async function loadPreviewBenefits(){
 clearTimeout(previewTimer);const generation=++previewGeneration;
 let pendingChecks=0,coverChecks=0;
 $('#preview-benefits').replaceChildren(benefitView({status:'pending',message:'Slår trackerfordele op...'}));
 renderRatioPreview({status:'pending'});
 async function check(){
  if(!pendingTorrent||!$('#ratio-dialog').open||generation!==previewGeneration)return;
  try{const body=new FormData();for(const [key,value] of pendingTorrent)if(key==='magnet'||key==='torrent')body.append(key,value);body.set('tracker_id',$('#benefit-tracker').value);
   const result=await api('/api/torrents/preview',{method:'POST',body});
   if(generation!==previewGeneration||!$('#ratio-dialog').open)return;
   $('#preview-benefits').replaceChildren(benefitView(result,true));
   renderSingleTorrentIdentity(result);
   renderRatioPreview(result);
   if(result.status==='pending'||result.ratio_estimates?.some(e=>e.status==='pending')||(result.torrent?.cover_pending&&++coverChecks<=20))previewTimer=setTimeout(check,++pendingChecks<=12?500:1500);
  }catch(e){if(generation===previewGeneration){$('#preview-benefits').replaceChildren(benefitView({status:'unknown',message:'Trackerfordele ukendte — '+e.message}));renderRatioPreview({status:'unknown'});}}
 }
 await check();
}
$('#benefit-tracker').onchange=loadPreviewBenefits;
$('#ratio-dialog').addEventListener('close',()=>{clearTimeout(previewTimer);previewGeneration++;});
function seedingExplanation(action,hours=50){
 const time=hours.toLocaleString('da-DK')+' timers aktiv seeding';
 const wait=' Sletter først, når ingen tilsluttede downloadere mangler data, og upload er nul. Ukendt peer-status udsætter sletningen.';
 if(action==='keep')return 'Efter download fortsætter seeding uden tids- eller ratiogrænse. Du stopper selv. Torrenten og filerne beholdes.';
 if(action==='stop_keep')return 'Stopper seeding, så snart download er færdig. Torrenten og filerne beholdes. Der kan uploades under download. Dette valg venter ikke på ratio 1 eller 50 timers seeding.';
 if(action==='delete_time')return 'Downloader færdig og seeder i det antal minutter, du vælger. Derefter slettes torrenten og filerne. Ratio forkorter ikke tiden, og aktive downloadere forlænger den ikke.';
 if(action==='delete_ratio')return 'Downloader og seeder, indtil din målratio er nået. Der er ingen tidsgrænse: 50 timer udløser ikke sletning. Derefter fjernes både torrenten og filerne.'+wait;
 const goal='Downloader og seeder indtil målratioen eller '+time+' — det, der sker først. Tiden kan derfor udløse oprydning, før målratioen er nået.';
 if(action==='automatic')return goal+' Seeder videre efter målet, så længe beregningen viser ekstra uploadpotentiale. Når potentialet falder, fjernes torrenten og filerne.'+wait;
 return goal+' Derefter fjernes både torrenten og filerne.'+wait;
}
function retainedValue(prefix){
 const select=$('#'+prefix+'-retained');
 return select.value==='/new'?$('#'+prefix+'-retained-name').value.trim():select.value;
}
function retainedPlexLibrary(prefix){
 return $('#'+prefix+'-retained').value==='/new'?$('#'+prefix+'-plex-library').value:'';
}
function updateDownloadButton(){
 const needsFolder=!$('#ratio-retained-fields').hidden;
 const missingFolder=needsFolder&&(!retainedValue('ratio')||($('#ratio-retained').value==='/new'&&!retainedPlexLibrary('ratio')));
 const batch=window.TorrentBatch;
 $('#ratio-save').disabled=missingFolder||$('#ratio-back').disabled||(batch?.active&&(batch.submitting||!batch.hasPending));
}
$('#ratio-retained-name').addEventListener('input',updateDownloadButton);
$('#ratio-plex-library').addEventListener('change',updateDownloadButton);
function retainedFields(prefix,visible){
 const box=$('#'+prefix+'-retained-fields'),select=$('#'+prefix+'-retained'),input=$('#'+prefix+'-retained-name');
 box.hidden=!visible;select.disabled=!visible;select.required=visible;
 const creating=visible&&select.value==='/new';
 const library=$('#'+prefix+'-plex-library');
 library.closest('label').hidden=!creating;library.disabled=!creating;library.required=creating;
 input.closest('label').hidden=!creating;input.disabled=!creating;input.required=creating;
 select.onchange=()=>retainedFields(prefix,visible);
 if(prefix==='ratio')updateDownloadButton();
 if(!visible||!box.closest('dialog').open||select.dataset.loaded)return;
 select.dataset.loaded='true';
 api('/api/retained-folders').then(({folders})=>{
  const selected=select.value||select.dataset.savedFolder;
  delete select.dataset.savedFolder;
  for(const option of [...select.options])if(option.value && option.value!=='/new' && !folders.includes(option.value))option.remove();
  for(const name of folders)if(![...select.options].some(o=>o.value===name))select.add(new Option(name,name),select.lastElementChild);
  if([...select.options].some(o=>o.value===selected))select.value=selected;
  if(prefix==='ratio')updateDownloadButton();
  $('#'+prefix+'-retained-status').textContent=selected&&!select.value?'Den tidligere mappe er ikke registreret i FjordSeed. Vælg en mappe.':'';
 }).catch(e=>{delete select.dataset.loaded;$('#'+prefix+'-retained-status').textContent=e.message;});
}
function updateSeedingFields(prefix){
 const action=$('#'+prefix+'-action').value;const deleting=!['keep','stop_keep'].includes(action);
 if(prefix!=='rss')retainedFields(prefix,!deleting&&!$('#'+prefix+'-convert').checked);
 const timed=prefix==='ratio'&&action==='delete_time';
 if(prefix==='ratio'){$('#ratio-time-fields').hidden=!timed;$('#ratio-seed-minutes').disabled=!timed;$('#ratio-seed-minutes').required=timed;}
 $('#'+prefix+'-keep-info').textContent=seedingExplanation(action);
 $('#'+prefix+'-ratio-label').textContent='Målratio (reel upload/download)';
 $('#'+prefix+'-limits').hidden=!deleting||timed;
 $('#'+prefix+'-keep-info').hidden=false;
 $('#'+prefix+'-delete-notice').hidden=!deleting;
 const input=$('#'+prefix+(prefix==='ratio'?'-limit':'-ratio'));
 input.disabled=!deleting||timed;input.required=deleting&&!timed;if((!deleting||timed)&&!(Number(input.value)>=1))input.value=1;
}
$('#ratio-action').onchange=()=>updateSeedingFields('ratio');
updateSeedingFields('ratio');
$('#ratio-dialog').addEventListener('cancel',e=>{if(window.TorrentBatch?.active?window.TorrentBatch.submitting:$('#ratio-back').disabled)e.preventDefault();});
$('#ratio-back').onclick=()=>{$('#ratio-dialog').close();if(!window.TorrentBatch?.packaged)$('#add-dialog').showModal();};
$('#ratio-form').onsubmit=async e=>{e.preventDefault();if($('#ratio-save').disabled)return;if(window.TorrentBatch?.active){await window.TorrentBatch.submit();return;}if(!pendingTorrent)return;$('#ratio-save').disabled=true;$('#ratio-back').disabled=true;$('#ratio-dialog .close').disabled=true;$('#ratio-error').hidden=true;try{pendingTorrent.set('convert',String($('#ratio-convert').checked));pendingTorrent.set('retained',retainedValue('ratio'));pendingTorrent.set('plex_library',retainedPlexLibrary('ratio'));pendingTorrent.set('ratio_limit',$('#ratio-limit').value);pendingTorrent.set('ratio_action',$('#ratio-action').value);pendingTorrent.set('seed_minutes',$('#ratio-seed-minutes').value);await api('/api/torrents',{method:'POST',body:pendingTorrent});pendingTorrent=null;$('#ratio-dialog').close();toast('Torrent tilføjet');await refresh();}catch(e){error('#ratio-error',e);}finally{$('#ratio-back').disabled=false;updateDownloadButton();$('#ratio-dialog .close').disabled=false;}};
async function openPartialEditor(t){
 const dialog=$('#partial-dialog'),form=$('#partial-form'),save=$('#partial-save');
 const confirm=$('#partial-confirm'),cancel=dialog.querySelector('.close');
 const lists=$('#partial-lists'),folder=$('#partial-folder'),warning=$('#partial-warning');
 const request=(action,body)=>api('/api/torrents/'+t.hash+'/partial-'+action,{
  method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)
 });
 const session=Symbol();
 dialog.session=session;
 form.reset();save.disabled=true;cancel.disabled=false;form.onsubmit=e=>e.preventDefault();
 dialog.onclose=()=>{if(!dialog.open)dialog.session=null;};
 dialog.oncancel=e=>{if(cancel.disabled)e.preventDefault();};
 lists.replaceChildren();folder.textContent='Kontrollerer filerne…';
 $('#partial-error').hidden=true;$('#partial-confirmation').hidden=true;warning.hidden=true;
 dialog.showModal();
 try{
  const result=await request('preview',{});
  if(!dialog.open||dialog.session!==session)return;
  folder.textContent='Flyttes til Behold / '+result.folder;
  for(const [title,items,open] of [['Slettes',result.discard,true],['Beholdes',result.keep,false]]){
   const details=node('details'),list=node('ul');
   details.open=open;
   for(const file of items)list.append(node('li','',file.name));
   details.append(node('summary','',title+' ('+items.length+')'),list);lists.append(details);
  }
  warning.hidden=t.seeding_requirement_met===true;
  warning.textContent=seedingWarning(t);
  $('#partial-confirmation').hidden=false;
  confirm.onchange=()=>{save.disabled=!confirm.checked;};
  form.onsubmit=async e=>{
   e.preventDefault();
   if(save.disabled||!confirm.checked)return;
   save.disabled=true;confirm.disabled=true;cancel.disabled=true;
   try{
    await request('approve',{token:result.token,confirm:true});
    dialog.close();toast('Godkendt. Filerne kontrolleres igen efter flytning.');await refresh();
   }catch(err){error('#partial-error',err);}
   finally{cancel.disabled=false;confirm.disabled=false;}
  };
 }catch(err){
  if(dialog.session===session){folder.textContent=t.name;error('#partial-error',err);}
 }
}
function openDeleteEditor(t,original=false){
 deleting=t;$('#delete-form').reset();$('#delete-name').textContent=t.name;
 $('#delete-choice').hidden=original;
 if(original)$('#delete-files').value='delete';
 $('#delete-error').hidden=true;$('#delete-warning').hidden=t.seeding_requirement_met===true;
 $('#delete-warning').textContent=seedingWarning(t);updateDeleteChoice();
 $('#delete-dialog').showModal();
 if(original)$('#delete-dialog .close').focus();else $('#delete-files').focus();
}
function updateDeleteChoice(){
 const choice=$('#delete-files').value;
 $('#delete-description').textContent=choice==='files'?'De downloadede filer slettes permanent. Torrenten beholdes stoppet. Starter du den igen, kan filerne blive hentet på ny.':choice==='delete'?'Torrenten fjernes fra qBittorrent, og de downloadede filer slettes permanent.':'Torrenten fjernes fra qBittorrent. Downloadede filer bevares.';
 $('#delete-description').className=choice==='keep'?'muted':'error';
 $('#delete-save').textContent=choice==='files'?'Slet kun filer':choice==='delete'?'Fjern torrent og slet filer':'Fjern kun torrenten';
}
$('#delete-files').onchange=updateDeleteChoice;
$('#delete-dialog').addEventListener('cancel',e=>{if($('#delete-save').disabled)e.preventDefault();});
$('#delete-form').onsubmit=async e=>{
 e.preventDefault();if(!deleting||$('#delete-save').disabled)return;
 const torrent=deleting,choice=$('#delete-files').value,files=choice==='delete';
 const controls=[...$('#delete-form').querySelectorAll('button,select')];
 controls.forEach(control=>control.disabled=true);$('#delete-error').hidden=true;
 try{
  await api(`/api/torrents/${torrent.hash}/${choice==='files'?'delete-files':'delete'}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({saved_original:$('#delete-choice').hidden,confirm_early_stop:torrent.seeding_requirement_met!==true,...(choice==='files'?{}:{delete_files:files})})});
  $('#delete-dialog').close();await refresh();toast(choice==='files'?'Filerne er slettet. Torrenten er beholdt stoppet.':files?'Torrent og downloadede filer er slettet.':'Torrenten er fjernet. Downloadede filer er bevaret.');
 }catch(e){error('#delete-error',e);}finally{controls.forEach(control=>control.disabled=false);}
};

function renderSortQueue(torrents,available){
 const queue=torrents.filter(t=>t.sort_queue).sort((a,b)=>a.sort_queue.position-b.sort_queue.position);
 const empty=$('#flytning-queue-empty');
 empty.hidden=queue.length>0;
 empty.textContent=available?'Ingen flytninger i kø.':'Afventer forbindelse til qBittorrent.';
 $('#flytning-queue').replaceChildren(...queue.map(t=>{
  const item=node('li'),job=t.sort_queue;
  item.append(node('strong','',t.name),node('p','muted small','Til '+job.folder+' · '+(job.error|| (job.active?'Flytning bestilt hos qBittorrent':'Venter i kø'))));
  if(job.active&&!job.error)item.append(torrentProgress({...t,state:'moving'}));
  return item;
 }));
}
function sourceFolder(t){
 if(t.seeder_state!=='library')return t.seeder_state;
 return t.retained_folder?'folder/'+t.retained_folder:'root';
}
function updateSourceFolders(torrents){
 const select=$('#flytning-folder');
 const selected=select.value;
 const names=new Set(torrents.map(t=>t.retained_folder).filter(Boolean));
 if(selected.startsWith('folder/'))names.add(selected.slice(7));
 names.delete('Movie');names.delete('Series');
 const folders=[...names].sort((a,b)=>a.localeCompare(b,'da'));
 const signature=JSON.stringify(folders);
 if(select.dataset.folders!==signature){
  select.querySelectorAll('[data-extra-folder]').forEach(option=>option.remove());
  for(const name of folders){
   const option=new Option(name,'folder/'+name);option.dataset.extraFolder='true';select.add(option);
  }
  select.value=selected;select.dataset.folders=signature;
 }
 return selected;
}
function renderSeeder(){
 const sorting=!$('#flytning-view').hidden;
 if(!sorting&&$('#seeder-view').hidden)return;
 const prefix=sorting?'flytning':'seeder';
 const list=$('#'+prefix+'-list'),available=current?.ready&&current.torrents_available!==false;
 const torrents=available?current.torrents.filter(t=>t.seeder_state):[];
 if(sorting)renderSortQueue(torrents,available);
 const normalize=name=>name.toLocaleLowerCase('da').replace(/[._-]+/g,' ');
 const words=normalize($('#'+prefix+'-search').value).split(/\s+/).filter(Boolean);
 const folder=sorting?updateSourceFolders(torrents):'';
 const candidates=torrents.filter(t=>(!sorting||!t.sort_queue)&&(!folder||sourceFolder(t)===folder));
 const matches=candidates.filter(t=>words.every(word=>normalize(t.name).includes(word)));
 const signature=JSON.stringify(matches.map(t=>[t.hash,t.name,t.size,t.seeder_state,t.retained_folder]));
 $('#'+prefix+'-detail').textContent=!available?'Afventer forbindelse til qBittorrent.':!torrents.length?'Ingen færdige torrents at vise.':!candidates.length&&folder?'Ingen torrents i den valgte mappe.':!matches.length?'Ingen torrents matcher søgningen.':matches.length+' af '+candidates.length+' torrents';
 if(signature===list.dataset.signature)return;
 list.dataset.signature=signature;
 const focused=list.contains(document.activeElement)?document.activeElement.dataset.hash:null;
 list.replaceChildren(...matches.map(t=>{
  const row=node('li'),info=node('div'),action=node('button','secondary');
  const state={library:'Bibliotek',moving:'Flytter',seeded:'Seeder'}[t.seeder_state];
  info.append(node('strong','',t.name),node('small','muted',size(t.size)+' · '+state+(t.retained_folder?' / '+t.retained_folder:'')));
  action.type='button';action.dataset.hash=t.hash;
  action.textContent=sorting?(t.seeder_state==='moving'?'Flytter…':'Vælg mappe'):t.seeder_state==='seeded'?'Vælg seedingregel':t.seeder_state==='moving'?'Flytter…':'Flyt til Seeder';
  action.disabled=t.seeder_state==='moving';
  action.setAttribute('aria-label',action.textContent+' · '+t.name);
  row.append(info,action);
  return row;
 }));
 if(focused)Array.from(list.querySelectorAll('button')).find(b=>b.dataset.hash===focused)?.focus({preventScroll:true});
}
$('#flytning-folder').onchange=renderSeeder;
$('#flytning-search').oninput=renderSeeder;
$('#seeder-search').oninput=renderSeeder;
$('#flytning-list').onclick=$('#seeder-list').onclick=event=>{
 const button=event.target.closest('button[data-hash]');
 if(!button||button.disabled||!current?.ready||current.torrents_available===false)return;
 const torrent=current.torrents.find(t=>t.hash===button.dataset.hash);
 if(event.currentTarget.id==='flytning-list' && torrent){
  const form=$('#sort-form');form.reset();form.dataset.hash=torrent.hash;
  $('#sort-name').textContent=torrent.name;$('#sort-error').hidden=true;
  $('#sort-retained').required=true;$('#sort-dialog').showModal();retainedFields('sort',true);return;
 }
 if(torrent?.seeder_state==='seeded'){openRatioEditor(torrent,false,true);return;}
 if(torrent?.seeder_state!=='library')return;
 openRatioEditor(torrent,false,false,true);
};
$('#sort-dialog .close').onclick=()=>$('#sort-dialog').close();
$('#sort-form').onsubmit=async event=>{
 event.preventDefault();
 const button=$('#sort-save');button.disabled=true;
 try{
  const result=await api('/api/torrents/'+event.currentTarget.dataset.hash+'/sort-retained',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({retained:retainedValue('sort'),plex_library:retainedPlexLibrary('sort')})});
  $('#sort-dialog').close();toast(result.state==='sorted'?'Torrenten ligger allerede i mappen.':'Torrenten er føjet til flyttekøen.');await refresh();
 }catch(e){error('#sort-error',e);}finally{button.disabled=false;}
};
for(const prefix of ['sort','rss','ratio']){
 const select=$('#'+prefix+'-retained');
 select.closest('dialog').addEventListener('close',()=>{delete select.dataset.loaded;});
}
let downloadFilter='all';
function showView(focus=false){
 const requested=location.hash==='#settings'?'connection':location.hash.slice(1);
 const view=['overview','torrents','search','streaming','storage','connection','trackers','rss','conversion','seeder','flytning','appearance'].includes(requested)?requested:'overview';
 $('#search-view').hidden=view!=='search';
 const downloads=view==='torrents'||view==='rss';
 const settings=['connection','streaming','storage','trackers','conversion','seeder','flytning','appearance'].includes(view);
 $('#settings-tabs').hidden=!settings;
 $('#appearance-view').hidden=view!=='appearance';
 document.querySelectorAll('#settings-tabs a').forEach(link=>{
  if(link.hash==='#'+view)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');
 });
 if(view==='rss')downloadFilter='rss';
 document.body.classList.toggle('downloads-page',downloads);
 $('#download-toolbar').hidden=!downloads;$('#download-summary').hidden=!downloads;
 document.querySelectorAll('[data-download-filter]').forEach(button=>button.setAttribute('aria-pressed',button.dataset.downloadFilter===downloadFilter));
 const overview=view==='overview';$('#overview-view').hidden=!overview;
 const streaming=view==='streaming';$('#streaming-view').hidden=!streaming;$('#conversion-view').hidden=view!=='conversion';
 const vpn=view==='connection',trackers=view==='trackers',rss=view==='rss',storage=view==='storage';
 $('#storage-view').hidden=!storage;
 $('#seeder-view').hidden=view!=='seeder';
 $('#flytning-view').hidden=view!=='flytning';
 if(view==='seeder'||view==='flytning')renderSeeder();
 // Keep the shared queue above the list it describes in each download view.
 $('#download-toolbar').after($('#download-queue'));
 $('#download-queue').hidden=view!=='torrents'&&!rss;
 $('#connection').hidden=!vpn;$('#downloads-view').hidden=!downloads||downloadFilter==='rss';$('#trackers-view').hidden=!trackers;$('#new-torrent').hidden=!downloads;$('#rss-view').hidden=!downloads||downloadFilter!=='rss';
 $('#breadcrumb').textContent='Seedbox / '+(storage?'Lager og mapper':vpn?'VPN-forbindelse':trackers?'Trackere':rss?'RSS-feeds':'Downloads');
 $('#page-title').textContent=storage?'Lager og mapper':vpn?'Din VPN-forbindelse':trackers?'Dine trackere':rss?'Dine RSS-feeds':'Manuelle downloads';
 $('#page-description').textContent=storage?'Fra buffer til dit mediebibliotek.':vpn?'Vælg VPN-profil, og se seedboxens forbindelse og beskyttelse.':trackers?'Forbind dine trackerkonti, og saml statistikken i FjordSeed.':rss?'Automatiske downloads med dine egne regler for mapper og seeding.':'qBittorrent samlet ét sted, med trafik gennem din VPN.';
 if(streaming){$('#breadcrumb').textContent='Seedbox / Streaming';$('#page-title').textContent='Streaming';$('#page-description').textContent='Vælg buffer og forbind dine færdige downloads til FjordFlix.';}
 if(overview){$('#breadcrumb').textContent='Seedbox / Oversigt';$('#page-title').textContent='Din seedbox i overblik';$('#page-description').textContent='Følg din VPN-forbindelse, dine trackerkonti og din udvikling over tid.';}
 if(view==='search'){$('#breadcrumb').textContent='Seedbox / Søg';$('#page-title').textContent='Find dit næste download';$('#page-description').textContent='Søg, vælg og hent direkte i FjordSeed.';}
 document.querySelectorAll('.nav').forEach(link=>{const active=link.hash==='#'+(settings?'settings':downloads?'torrents':view);link.classList.toggle('active',active);if(active)link.setAttribute('aria-current','page');else link.removeAttribute('aria-current');});
 if(settings){$('#breadcrumb').textContent='Seedbox / Indstillinger / '+({connection:'VPN-forbindelse',streaming:'Streaming',storage:'Lager og mapper',trackers:'Trackere',conversion:'Konvertering',seeder:'Seeder',flytning:'Flytning',appearance:'Tema'}[view]);$('#page-title').textContent='Indstillinger';}
 if(view==='flytning')$('#page-description').textContent='Sortér færdige downloads i mapper under Behold.';
 if(view==='seeder')$('#page-description').textContent='Flyt færdige torrents og vælg, hvordan de skal seedes.';
 if(view==='appearance')$('#page-description').textContent='Dit tema, din stemning. Vælg udseende og bevægelse.';
 if(view==='conversion')$('#page-description').textContent='Vælg GPU-konvertering på serveren eller en tilsluttet pc.';
 if(downloads){$('#breadcrumb').textContent='Seedbox / Downloads';$('#page-title').textContent='Dine downloads';$('#page-description').textContent='Manuelle downloads og automatiske feeds. Samlet ét sted, gennem din VPN.';}
 $('#torrents h2').textContent=downloadFilter==='all'?'Alle downloads':'Manuelle downloads';
 if(downloads&&current){renderDownloadLists(current,downloadFilter);renderDownloadSummary(current);}
 if(focus)$('#page-title').focus({preventScroll:true});
}
function renderDownloadSummary(data){
 const items=data.torrents.filter(t=>downloadFilter==='all'||(downloadFilter==='rss'?!!t.rss_feed:!t.rss_feed));
 for(const [field,id] of [['dlspeed','dl'],['upspeed','ul']])$('#'+id).textContent=data.torrents_available===false?'—':size(items.reduce((sum,t)=>sum+(Number(t[field])||0),0))+'/s';
 $('#count').textContent=data.torrents_available===false&&!items.length?'—':items.length;
}
document.querySelectorAll('[data-download-filter]').forEach(button=>button.onclick=()=>{downloadFilter=button.dataset.downloadFilter;renderDownloadLists.pages={manual:1,rss:1,'manual-inactive':1,'rss-inactive':1};if(location.hash==='#rss')history.replaceState(null,'','#torrents');showView();});
function updateDownloadSearch(){
 renderDownloadLists.pages={manual:1,rss:1,'manual-inactive':1,'rss-inactive':1};
 if(current)renderDownloadLists(current,downloadFilter);
}
$('#download-search').addEventListener('input',updateDownloadSearch);
$('#download-search-clear').onclick=()=>{$('#download-search').value='';updateDownloadSearch();$('#download-search').focus();};
$('#downloads-manage-feeds').onclick=()=>$('#rss-manage').click();
window.addEventListener('hashchange',()=>showView(true));
showView();refresh();setInterval(refresh,1000);

function seedingWarning(t){return (t.stop_reason||'Torrenten har endnu ikke opfyldt kravet om ratio 1:1 eller 50 timers seeding. Trackeren kan registrere et tidligt stop som hit-and-run.')+' Aktuelt: ratio '+Number(t.ratio??0).toFixed(2)+' og '+(Math.max(0,Number(t.seeding_time)||0)/3600).toLocaleString('da-DK',{maximumFractionDigits:1})+' timers seeding.';}
$('#stop-form').onsubmit=async e=>{e.preventDefault();if(!stopping)return;$('#stop-save').disabled=true;$('#stop-error').hidden=true;try{await api(`/api/torrents/${stopping.hash}/stop`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm_early_stop:true})});$('#stop-dialog').close();await refresh();toast('Torrent sat på pause.');}catch(e){error('#stop-error',e);}finally{$('#stop-save').disabled=false;}};

function ratioAction(t){
 return t.seed_minutes?'delete_time':t.stop_on_complete?'stop_keep':t.share_limit_action==='RemoveWithContent'?(t.adaptive_seeding?'automatic':t.ratio_only?'delete_ratio':'delete'):'keep';
}
function renderOriginals(){
 const panel=$('#originals-panel');
 if(!panel||panel.hidden)return;
 const list=$('#originals-list');
 const available=current?.ready&&current.torrents_available!==false;
 const torrents=available?current.torrents.filter(t=>t.saved_original):[];
 if(!torrents.length){
  list.textContent=available?'Ingen gemte torrentoriginaler i Seeder.':'Afventer forbindelse til qBittorrent.';
  return;
 }
 const cards=torrents.map(t=>{
  const card=node('article','cw-review-item'),actions=node('div','torrent-actions');
  const label=$('#edit-ratio-action option[value="'+ratioAction(t)+'"]').textContent;
  card.append(node('h3','',t.name),node('p','muted',size(t.size)+' · Ratio '+Number(t.ratio||0).toLocaleString('da-DK',{maximumFractionDigits:2})),node('p','',label));
  for(const [text,handler] of [['Vælg seedingregel',()=>openRatioEditor(t,true)],['Slet original',()=>openDeleteEditor(t,true)]]){
   const b=node('button','secondary',text);b.type='button';b.onclick=handler;
   b.dataset.focusKey=t.hash+text;actions.append(b);
  }
  card.append(actions);return card;
 });
 const focused=list.contains(document.activeElement)&&document.activeElement.dataset.focusKey;
 list.replaceChildren(...cards);
 if(focused)Array.from(list.querySelectorAll('button')).find(b=>b.dataset.focusKey===focused)?.focus({preventScroll:true});
}
$('#originals-open').onclick=()=>{
 $('#cw-cards').hidden=true;$('#originals-panel').hidden=false;renderOriginals();$('#originals-back').focus();refresh();
};
$('#originals-back').onclick=()=>{
 $('#originals-panel').hidden=true;$('#cw-cards').hidden=false;$('#originals-open').focus();
};
function openRatioEditor(t,original=false,inSeeder=false,move=false) {
 if(t.conversion_enabled){toast('Originalen beholdes indtil godkendt konvertering og ratio 1:1 eller 50 timers seeding.');return;}
 $('#edit-ratio-form').dataset.move=String(move);
 $('#edit-ratio-heading').textContent=move?'Flyt til Seeder og vælg seedingregel':'Rediger seedingindstillinger';
 $('#edit-ratio-save').textContent=move?'Flyt med valgt regel':'Gem indstillinger';
 editingRatio=t;$('#edit-ratio-form').dataset.inSeeder=String(inSeeder);$('#edit-ratio-form').dataset.original=String(original);
 $('#edit-ratio-name').textContent=t.name;
 $('#edit-ratio-limit').value=seedingProgress(t).target;
 $('#edit-extra-seed-hours').value=t.extra_seed_hours||0;
 const timedOption=$('#edit-ratio-action option[value="delete_time"]');
 timedOption.hidden=(!t.seed_minutes&&!original)||!!t.rss_feed;timedOption.disabled=timedOption.hidden;
 $('#edit-seed-minutes').value=t.seed_minutes||60;
 $('#edit-ratio-action').value=ratioAction(t);
 $('#edit-ratio-error').hidden=true;
 updateRatioEditWarning();
 $('#edit-ratio-dialog').showModal();
}
function updateRatioEditWarning() {
 const timed=$('#edit-ratio-action').value==='delete_time';
 $('#edit-seed-minutes-field').hidden=!timed;$('#edit-seed-minutes').disabled=!timed;$('#edit-seed-minutes').required=timed;
 $('#edit-ratio-label').textContent='Målratio (reel upload/download)';
 const value=Number($('#edit-ratio-limit').value);
 const hours=50+Math.max(0,Number($('#edit-extra-seed-hours').value)||0);
 $('#edit-extra-seed-info').textContent='Samlet tidsgrænse: '+hours.toLocaleString('da-DK')+' timer (50 timer + tillæg). Ratio-målet kan stadig afslutte seeding tidligere.';
 const ratioOnly=$('#edit-ratio-action').value==='delete_ratio';
 const met=(Number(editingRatio?.ratio)||0)>=value||(!ratioOnly&&(Number(editingRatio?.seeding_time)||0)>=hours*3600);
 const deleting=!['keep','stop_keep'].includes($('#edit-ratio-action').value);
 $('#edit-extra-seed-hours').closest('label').hidden=ratioOnly;$('#edit-extra-seed-info').hidden=ratioOnly;
 $('#edit-extra-seed-hours').disabled=!deleting||ratioOnly;$('#edit-ratio-limits').hidden=!deleting;$('#edit-ratio-limit').disabled=!deleting;$('#edit-ratio-limit').required=deleting;if(!deleting&&!(value>=1))$('#edit-ratio-limit').value=1;
 $('#edit-ratio-info').textContent=seedingExplanation($('#edit-ratio-action').value,hours);
 if(timed){
  $('#edit-ratio-limits').hidden=true;$('#edit-ratio-limit').disabled=true;$('#edit-ratio-limit').required=false;$('#edit-extra-seed-hours').disabled=true;
  const minutes=Number($('#edit-seed-minutes').value);
  $('#edit-ratio-warning').hidden=!(minutes>=1&&(Number(editingRatio?.seeding_time)||0)>=minutes*60);
  $('#edit-ratio-warning').textContent='Den valgte seedtid er allerede nået. Torrenten og filerne slettes automatisk efter gem, også ved aktive downloadere.';
  return;
 }
 const warning=$('#edit-ratio-warning');
 warning.hidden=!deleting||!met||value<1;
 warning.textContent=deleting?'M\u00e5let er allerede n\u00e5et. Torrenten og filerne kan blive slettet automatisk efter gem, n\u00e5r aktive downloadere er f\u00e6rdige.':'M\u00e5let er allerede n\u00e5et. Seeding kan stoppe automatisk efter gem, n\u00e5r aktive downloadere er f\u00e6rdige.';
}
$('#edit-extra-seed-hours').oninput=updateRatioEditWarning;
$('#edit-seed-minutes').oninput=updateRatioEditWarning;
$('#edit-ratio-limit').oninput=updateRatioEditWarning;
$('#edit-ratio-action').onchange=updateRatioEditWarning;
$('#edit-ratio-form').onsubmit=async event=>{
 event.preventDefault();if(!editingRatio)return;
 const button=$('#edit-ratio-save');button.disabled=true;$('#edit-ratio-error').hidden=true;
 try{
  const move=$('#edit-ratio-form').dataset.move==='true';
  await api(`/api/torrents/${editingRatio.hash}/${move?'move-to-seeder':'ratio'}`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({in_seeder:$('#edit-ratio-form').dataset.inSeeder==='true',saved_original:$('#edit-ratio-form').dataset.original==='true',ratio_limit:Number($('#edit-ratio-limit').value),ratio_action:$('#edit-ratio-action').value,seed_minutes:Number($('#edit-seed-minutes').value),extra_seed_hours:Number($('#edit-extra-seed-hours').value)})});
  $('#edit-ratio-dialog').close();
  if(move)$('#seeder-message').textContent='Flytning bestilt. Den valgte regel træder i kraft, når '+editingRatio.name+' er klar i Seeder.';
  await refresh();toast(move?'Flytning og seedingregel er gemt.':'Seedingindstillingerne er opdateret.');
 }catch(e){error('#edit-ratio-error',e);}finally{button.disabled=false;}
};

// Older installed Safari scripts add this redundant notice after handing off a torrent.
function watchSafariNotice(notice){
 const shadow=notice.shadowRoot;
 if(!shadow)return;
 const removeReadyNotice=()=>{
  if(shadow.querySelector('[role="status"]')?.textContent==='Torrenten er klar. Vælg indstillinger, og tryk Start download.'){
   observer.disconnect();
   notice.remove();
  }
 };
 const observer=new MutationObserver(removeReadyNotice);
 observer.observe(shadow,{childList:true,characterData:true,subtree:true});
 removeReadyNotice();
}
const safariNoticeTag='fjordseed-userscript-status';
new MutationObserver(records=>{
 for(const record of records)for(const child of record.addedNodes){
  if(child.localName===safariNoticeTag)watchSafariNotice(child);
 }
}).observe(document.documentElement,{childList:true});
document.querySelectorAll(safariNoticeTag).forEach(watchSafariNotice);
