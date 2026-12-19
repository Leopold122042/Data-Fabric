import {ready} from '/static/shared/access.js?v=0.1.45';
import {icon} from '/static/shared/icons.js?v=0.1.28';
import {renderKnowledgeGraph} from '/static/report/topic1.js?v=0.1.146-er4';

const host=document.querySelector('#knowledge-graph');
const esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
const connection=document.querySelector('#connection');
const refresh=document.querySelector('#refresh');

refresh?.querySelector('[data-icon]')?.replaceChildren(icon('refresh'));
document.querySelector('#wp-trace')?.addEventListener('click',async()=>{const m=await import('./weave.js?v=7');await m.openProducts('','graph')});
const flowButton=document.createElement('button');
flowButton.className='button small';flowButton.textContent='操作血缘';refresh?.before(flowButton);
flowButton.onclick=async()=>{const m=await import('./composer.js?v=14');const d=document.createElement('dialog');d.style.cssText='width:min(850px,90vw);max-height:86vh;margin:auto;border:none;padding:24px;border-radius:16px';d.innerHTML='<button class="button small">关闭</button><div></div>';d.querySelector('button').onclick=()=>d.close();d.onclose=()=>d.remove();document.body.append(d);const {inline}=await import('./inline.js');inline(d);await m.history(d.querySelector('div'))};
refresh?.addEventListener('click',()=>renderKnowledgeGraph(host));

try{
 await ready();
 if(connection)connection.innerHTML='<span class="status-dot"></span>工作空间已连接';
 renderKnowledgeGraph(host);
}catch(error){
 if(connection)connection.textContent='连接暂不可用';
 if(host)host.innerHTML=`<div class="notice error" role="alert">${esc(error.message||error)}</div>`;
}
