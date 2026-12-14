(() => {
 'use strict';
 let token=null,offset=0,timer=null,generation=0,pollSequence=0,loading=false,loaded=false,installing=false;
 const PAGE_SIZE=10;
 const downloads=new Map();
 const message=text=>{$('#search-status').textContent=text;};
 const fail=e=>error('#search-error',e);
 const post=(url,data)=>api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 function thinking(value){$('#search-thinking').hidden=!value;$('#search-results').setAttribute('aria-busy',String(value));}
 function running(value){$('#search-stop').hidden=!value;thinking(value);}
 function updateDownloadButton(button){const status=downloads.get(button.dataset.downloadKey);button.disabled=!!status;button.textContent=status==='added'?'Tilføjet':status==='pending'?'Henter…':'Hent';}
 const reports=new Map();
 let testing=null,selectedDownload=null;
 const folderDialog=$('#search-folder-dialog'),folderForm=$('#search-folder-form');
 const save=$('#search-folder-save');
 function updateProbe(button,report){
  button.disabled=!!testing;
  report.textContent=reports.get(button.dataset.probe)||'';
  report.hidden=!report.textContent;
 }
 function refreshProbes(){
  for(const button of document.querySelectorAll('#search-results [data-probe]')){
   updateProbe(button,button.closest('.search-result').querySelector('.search-probe'));
  }
 }
 const coverage=$('#search-coverage'),override=$('#search-override'),accept=$('#search-accept-risk');
 function describe(result){
  if(result.status==='seeder')return 'Forbundet til '+result.seeds+(result.seeds===1?' seeder':' seeders')+' med hele pakken.';
  if(result.status==='complete')return 'Alle dele findes tilsammen hos de tilsluttede brugere. Ingen enkelt seeder er bekræftet.';
  if(result.status==='partial')return 'Kun '+result.percent+' % af pakken blev fundet hos de tilsluttede brugere.';
  if(result.status==='peer')return 'Kontakt opnået. Det kunne ikke bekræftes, at alle dele er tilgængelige.';
  return 'Ingen bekræftet kontakt inden for 30 sekunder.';
 }
 async function scan(item){
  const {job,resultOffset,downloadKey}=item;
  // Share an in-flight test of this result. A closed dialog must never update its successor.
  while(testing){
   if(testing.key===downloadKey)return testing.promise;
   await testing.promise;
   if(item!==selectedDownload||!folderDialog.open)return;
  }
  reports.set(downloadKey,'Tjekker tilgængelighed via VPN…');
  const promise=post('/api/search/'+job+'/test',{offset:resultOffset})
   .then(result=>({safe:['seeder','complete'].includes(result.status),text:describe(result)}))
   .catch(e=>({safe:false,text:'Kunne ikke bekræfte hele pakken. '+e.message}))
   .then(report=>{
    if(job===token)reports.set(downloadKey,report.text);
    return report;
   }).finally(()=>{testing=null;refreshProbes();});
  testing={key:downloadKey,promise};
  refreshProbes();
  return promise;
 }
 async function checkDownload(item){
  save.disabled=true;
  coverage.textContent='Tjekker, om hele pakken er tilgængelig… Scanningen kan tage 30 sekunder.';
  override.hidden=true;
  accept.checked=false;
  const report=await scan(item);
  if(!report||selectedDownload!==item||!folderDialog.open)return;
  coverage.textContent=report.text;
  override.hidden=report.safe;
  save.disabled=!report.safe;
 }
 accept.onchange=()=>{if(!override.hidden)save.disabled=!accept.checked;};
 folderDialog.onclose=()=>{selectedDownload=null;delete $('#search-retained').dataset.loaded;};
 folderDialog.oncancel=event=>{if(downloads.get(selectedDownload?.downloadKey)==='pending')event.preventDefault();};
 folderForm.onsubmit=async event=>{
  event.preventDefault();
  if(save.disabled||!selectedDownload)return;
  const {job,resultOffset,downloadKey}=selectedDownload;
  const retained=retainedValue('search');
  if(!retained){error('#search-folder-error',new Error('Vælg en mappe.'));return;}
  save.disabled=true;
  folderForm.querySelectorAll('.close').forEach(button=>button.disabled=true);
  accept.disabled=true;
  downloads.set(downloadKey,'pending');
  try{
   const result=await post('/api/search/'+job,{action:'download',offset:resultOffset,
    retained,plex_library:retainedPlexLibrary('search')});
   downloads.set(downloadKey,'added');
   folderDialog.close();
   toast(result.already_present||result.already_added?'Torrenten er allerede tilføjet.':'Download tilføjet i '+retained+'.');
   refresh().catch(e=>toast(e.message));
  }catch(e){downloads.delete(downloadKey);error('#search-folder-error',e);}
  finally{
   accept.disabled=false;
   save.disabled=false;
   folderForm.querySelectorAll('.close').forEach(button=>button.disabled=false);
   $('#search-results').querySelectorAll('button[data-download-key]').forEach(updateDownloadButton);
  }
 };
 async function engines(){
  const data=await api('/api/search/plugins');
  const select=$('#search-engine'),selected=select.value;
  select.replaceChildren(new Option('Alle søgemaskiner på én gang','enabled'));
  const active=(data.plugins||[]).filter(p=>p.enabled);
  for(const p of active)select.append(new Option(p.fullName||p.name,p.name));
  if([...select.options].some(p=>p.value===selected))select.value=selected;
  $('#search-engine-status').textContent=active.length?active.map(p=>p.fullName||p.name).join(' · '):'Ingen aktive søgemaskiner endnu. Vælg “Tilføj alle søgemaskiner” for at komme i gang.';
  const catalog=$('#search-install-engine');catalog.replaceChildren();
  for(const [name,label] of Object.entries(data.catalog||{}))catalog.append(new Option(label,name));
  if(!active.length){$('#search-engines').hidden=false;$('#search-engines-toggle').setAttribute('aria-expanded','true');}
  loaded=true;
  return data;
 }
 function render(data){
  const target=$('#search-results');target.replaceChildren();
  for(const [index,result] of (data.results||[]).entries()){
   const row=node('article','search-result'),info=node('div','search-result-info'),meta=node('div','search-result-meta');
   info.append(node('h3','',result.fileName||'Unavngivet torrent'));
   for(const text of [result.fileSize>0?size(result.fileSize,true):'Ukendt størrelse',
    (result.nbSeeders>=0?result.nbSeeders:'?')+' seeders',(result.nbLeechers>=0?result.nbLeechers:'?')+' leechers',result.engineName||result.siteUrl||'Ukendt kilde'])meta.append(node('span','',text));
   info.append(meta);const button=node('button','secondary','Hent');button.type='button';
   button.setAttribute('aria-label','Hent '+(result.fileName||'torrent'));
   const job=token,resultOffset=Number.isInteger(result.result_index)?result.result_index:offset+index;
   const downloadKey=job+':'+resultOffset;
   button.dataset.downloadKey=downloadKey;updateDownloadButton(button);
   button.onclick=()=>{
    if(downloads.has(downloadKey))return;
    folderForm.reset();
    selectedDownload={job,resultOffset,downloadKey};
    $('#search-folder-name').textContent=result.fileName;
    $('#search-folder-error').hidden=true;
    folderDialog.showModal();
    retainedFields('search',true);
    checkDownload(selectedDownload);
   };
   const test=node('button','secondary','Test forbindelse');
   test.type='button';
   test.dataset.probe=downloadKey;
   const report=node('p','small search-probe');
   report.setAttribute('role','status');
   info.append(report);
   updateProbe(test,report);
   test.onclick=()=>{if(!testing)scan({job,resultOffset,downloadKey});};
   const copy=node('button','secondary','Kopiér magnetlink');copy.type='button';
   copy.setAttribute('aria-label','Kopiér magnetlink til '+(result.fileName||'torrent'));
   copy.onclick=async()=>{
    copy.disabled=true;copy.textContent='Henter link…';$('#search-error').hidden=true;
    try{
     const data=await post('/api/search/'+job,{action:'magnet',offset:resultOffset});
     if(typeof data.magnet!=='string'||!data.magnet.startsWith('magnet:?'))throw Error('Magnetlinket kunne ikke hentes.');
     $('#search-copy-fallback')?.remove();
     try{if(!navigator.clipboard?.writeText)throw Error('Clipboard unavailable');await navigator.clipboard.writeText(data.magnet);}
     catch(_){
      const field=node('textarea','search-magnet-fallback');field.value=data.magnet;field.readOnly=true;
      const label='Magnetlink til '+(result.fileName||'torrent');field.setAttribute('aria-label',label);
      const holder=node('div','search-copy-fallback');holder.id='search-copy-fallback';holder.append(node('p','small',label),field);
      $('#search-results').before(holder);field.focus();field.select();
      let copied=false;try{copied=document.execCommand('copy');}catch(_){}
      if(!copied){toast('Markér og kopiér magnetlinket fra feltet.');return;}
      holder.remove();
     }
     toast('Magnetlink kopieret');
    }catch(e){fail(e);}finally{copy.disabled=false;copy.textContent='Kopiér magnetlink';}
   };
   const actions=node('div','search-result-actions');actions.append(copy,test,button);
   row.append(info,actions);target.append(row);
  }
  const total=Number(data.total)||0,isRunning=data.status==='Running';
  running(isRunning);
  const count=data.min_seeders?`${total} af ${Number(data.unfiltered_total)||0} resultater har mindst ${data.min_seeders} seeders.`:`${total} resultater fundet.`;
  message(isRunning?'Søger… '+count:total?count:data.min_seeders?'Ingen resultater opfylder minimum for seeders. Sænk minimum, eller prøv en ny søgning.':'Ingen resultater. Prøv et andet navn eller en anden søgemaskine.');
  $('#search-prev').hidden=offset===0;$('#search-next').hidden=offset+PAGE_SIZE>=total;
  $('#search-page').textContent=total?'Side '+(offset/PAGE_SIZE+1)+' af '+Math.ceil(total/PAGE_SIZE):'';
  return isRunning;
 }
 async function poll(version=generation){
  clearTimeout(timer);
  if(!token||version!==generation)return;
  const sequence=++pollSequence;
  const minimum=Number($('#search-min-seeders').value);
  if(!$('#search-min-seeders').checkValidity()){$('#search-min-seeders').reportValidity();return;}
  try{const data=await api('/api/search/'+token+'?offset='+offset+'&min_seeders='+minimum);if(version!==generation||sequence!==pollSequence)return;
   if(render(data))timer=setTimeout(()=>poll(version),2000);
  }catch(e){if(version===generation&&sequence===pollSequence){running(false);message('Søgningen kunne ikke opdateres.');fail(e);}}
 }
 $('#search-engines-toggle').onclick=()=>{const panel=$('#search-engines');panel.hidden=!panel.hidden;$('#search-engines-toggle').setAttribute('aria-expanded',String(!panel.hidden));if(!loaded)engines().catch(fail);};
 $('#search-reload').onclick=()=>engines().catch(fail);
 async function install(name){
  if(installing||loading)return;installing=true;$('#search-error').hidden=true;
  for(const id of ['search-install','search-install-all','search-submit','search-reload','search-engine','search-install-engine'])$('#'+id).disabled=true;
  try{
   const result=await post('/api/search/plugins',{name});
   const requested=result.requested||[name];
   if(name==='all')$('#search-engine').value='enabled';
   let missing=requested;
   for(let attempt=0;attempt<20;attempt++){
    const data=await engines(),ready=new Set((data.plugins||[]).filter(p=>p.enabled).map(p=>p.name));
    missing=requested.filter(n=>!ready.has(n));
    message(missing.length?`Tilføjer søgemaskiner… ${requested.length-missing.length} af ${requested.length} klar.`:name==='all'?'Alle søgemaskiner er klar. Din næste søgning søger i dem alle.':'Søgemaskinen er klar.');
    if(!missing.length)break;
    await new Promise(resolve=>setTimeout(resolve,1000));
   }
   if(missing.length)throw Error('Disse søgemaskiner er endnu ikke klar: '+missing.join(', ')+'. Opdatér listen, eller prøv at tilføje dem igen.');
  }catch(e){fail(e);}finally{
   installing=false;for(const id of ['search-install','search-install-all','search-submit','search-reload','search-engine','search-install-engine'])$('#'+id).disabled=false;
  }
 }
 $('#search-install').onclick=()=>install($('#search-install-engine').value);
 $('#search-install-all').onclick=()=>install('all');
 $('#search-form').onsubmit=async event=>{
  event.preventDefault();if(loading||installing)return;loading=true;$('#search-submit').disabled=true;$('#search-error').hidden=true;
  const version=++generation;clearTimeout(timer);token=null;offset=0;downloads.clear();reports.clear();running(false);thinking(true);
  $('#search-copy-fallback')?.remove();
  $('#search-results').replaceChildren();$('#search-prev').hidden=true;$('#search-next').hidden=true;$('#search-page').textContent='';message('Starter søgning…');
  try{const data=await post('/api/search',{pattern:$('#search-query').value,plugin:$('#search-engine').value});token=data.token;await poll(version);}
  catch(e){running(false);fail(e);message('Søgningen kunne ikke startes.');}finally{loading=false;$('#search-submit').disabled=false;}
 };
 $('#search-stop').onclick=async()=>{const job=token;$('#search-stop').disabled=true;try{await post('/api/search/'+job,{action:'stop'});await poll();}catch(e){fail(e);}finally{$('#search-stop').disabled=false;}};
 $('#search-prev').onclick=()=>{offset=Math.max(0,offset-PAGE_SIZE);poll();};
 $('#search-next').onclick=()=>{offset+=PAGE_SIZE;poll();};
 $('#search-min-seeders').onchange=()=>{if(!$('#search-min-seeders').checkValidity()){$('#search-min-seeders').reportValidity();return;}offset=0;if(token)poll();};
 function enter(){if(location.hash==='#search'&&!loaded)engines().catch(fail);}
 window.addEventListener('hashchange',enter);enter();
})();
