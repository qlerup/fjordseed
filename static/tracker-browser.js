const status=document.querySelector('#status');
const csrf=document.querySelector('meta[name=csrf]').content;
const headers={'X-CSRF-Token':csrf,'Content-Type':'application/octet-stream'};
let active=true;

async function connect(){
 const {default:RFB}=await import('/tracker-browser/client/core/rfb.js');
 const opened=await fetch('/api/tracker-browser/open',{method:'POST',headers});
 if(!opened.ok)throw Error('Kunne ikke åbne serverbrowseren. Kontrollér administratoradgang og serverbrowserens status.');
 headers['X-Desktop']=(await opened.json()).token;
 const pending=[];
 const channel={
  readyState:'open',binaryType:'arraybuffer',protocol:'binary',
  onerror:null,onmessage:null,onopen:null,onclose:null,
  send(bytes){pending.push(new Uint8Array(bytes).slice());},
  close(){active=false;this.readyState='closed';}
 };
 const rfb=new RFB(document.querySelector('#desktop'),channel);
 rfb.scaleViewport=true;
 rfb.addEventListener('connect',()=>{status.textContent='Forbundet · Du kan lukke fanen efter login.';});
 rfb.addEventListener('disconnect',()=>{active=false;status.textContent='Forbindelsen er lukket. Genindlæs for at åbne den igen.';});
 window.addEventListener('pagehide',()=>{
  active=false;
  fetch('/api/tracker-browser/frame',{method:'POST',headers:{...headers,'X-Close':'1'},keepalive:true}).catch(()=>{});
 },{once:true});
 while(active){
  const packets=pending.splice(0);
  const response=await fetch('/api/tracker-browser/frame',{method:'POST',headers,body:new Blob(packets)});
  if(!response.ok)throw Error('Forbindelsen er lukket. Genindlæs for at åbne serverbrowseren igen.');
  const data=await response.arrayBuffer();
  if(active && data.byteLength)channel.onmessage?.({data});
 }
}
connect().catch(e=>{status.textContent=e instanceof TypeError?'Serverbrowserens klient kunne ikke indlæses. Kontrollér forbindelsen til FjordSeed.':e.message;});
