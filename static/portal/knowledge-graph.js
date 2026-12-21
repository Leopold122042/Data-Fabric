import {ready} from '/static/shared/access.js?v=0.1.45';
import {icon} from '/static/shared/icons.js?v=0.1.28';
import {renderKnowledgeGraph} from '/static/report/topic1.js?v=network4';

const host=document.querySelector('#knowledge-graph');
const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const connection=document.querySelector('#connection');
const refresh=document.querySelector('#refresh');

refresh?.querySelector('[data-icon]')?.replaceChildren(icon('refresh'));
document.querySelector('#wp-trace')?.addEventListener('click',async()=>{const m=await import('./weave.js?v=training-flow5');await m.openProducts('','graph')});
refresh?.addEventListener('click',()=>renderKnowledgeGraph(host));

try{
 await ready();
 if(connection)connection.innerHTML='<span class="status-dot"></span>工作空间已连接';
 renderKnowledgeGraph(host);
 if(new URLSearchParams(location.search).get('view')==='history')document.querySelector('#wp-trace')?.click();
}catch(error){
 if(connection)connection.textContent='连接暂不可用';
 if(host)host.innerHTML=`<div class="notice error" role="alert">${esc(error.message||error)}</div>`;
}
