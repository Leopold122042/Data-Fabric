import {ready,headers,bindRole,enterPage,readable,allowed,currentAccess,showAccess} from '/static/shared/access.js?v=0.1.104';
import {managementRule,presentation,pageResource,buttonState,paginationState} from '/static/shared/access-model.js?v=0.1.28';
import {record as renderRecord} from '/static/platform/common.js?v=0.1.28';
export const $=s=>document.querySelector(s);
export const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export let selected=null;
let entries=[],currentKind=pageResource(location.href),actionEntries=[];
export function refreshActions(){actionEntries=actionEntries.filter(x=>x.button.isConnected);for(const entry of actionEntries){const d=typeof entry.descriptor==='function'?entry.descriptor():entry.descriptor;const state=buttonState(presentation(currentAccess(),d,currentKind,selected),entry);entry.button.hidden=state.hidden;entry.button.disabled=state.disabled;}}
export function setActionDisabled(button,disabled){const entry=actionEntries.find(x=>x.button===button);if(entry)entry.businessDisabled=!!disabled;refreshActions();}
export function message(text,error=false){$('#status').textContent=text;$('#status').classList.toggle('error',error);}
export async function api(path,body){
 await ready();
 const r=await fetch('/api/management'+path,{method:body===undefined?'GET':'POST',headers:headers({'Content-Type':'application/json'}),...(body===undefined?{}:{body:JSON.stringify(body)})});
 const responseText=await r.text();
 let value;
 try{value=responseText?JSON.parse(responseText):{};}
 catch{
  if(!r.ok)throw Error(`接口请求失败（HTTP ${r.status} ${r.statusText||''}）；服务端返回了非JSON错误，请查看启动平台的终端日志。`.trim());
  throw Error(`接口返回格式无效（HTTP ${r.status}）；请检查平台服务日志。`);
 }
 if(!r.ok)throw Error(value.error||value.detail||`请求失败（HTTP ${r.status}）`);
 return value;
}
export function show(value,title='详情'){$('#detail-title').textContent=title;$('#detail').textContent=typeof value==='string'?value:JSON.stringify(value,null,2);if(!location.pathname.includes('/management/'))return;let host=$('#record-preview');if(!host){host=document.createElement('div');host.id='record-preview';$('#detail').before(host);}host.replaceChildren(renderRecord(value));$('#detail').hidden=true;const b=document.createElement('button');b.className='mf-button';b.textContent='查看完整记录';b.onclick=()=>{$('#detail').hidden=!$('#detail').hidden;b.textContent=$('#detail').hidden?'查看完整记录':'收起完整记录';};host.append(b);}
export function action(label,handler,target='#actions',descriptor=null){const b=document.createElement('button');b.type='button';b.className='mf-button';b.textContent=label;b.hidden=true;const resolve=descriptor||(()=>target==='#pager'?{key:currentKind+'.read'}:managementRule(label,currentKind));const entry={button:b,descriptor:resolve,businessDisabled:false,busy:false};actionEntries.push(entry);b.addEventListener('click',async()=>{const rule=typeof resolve==='function'?resolve():resolve;const permission=presentation(currentAccess(),rule,currentKind,selected);if(buttonState(permission,entry).disabled)return;entry.busy=true;refreshActions();try{await handler();}catch(e){message(e.message,true);}finally{entry.busy=false;refreshActions();}});$(target).append(b);refreshActions();return b;}
export async function list(kind){
 if(!readable(kind))throw Error('当前身份不能查看此目录');currentKind=kind;selected=null;showAccess(kind);refreshActions();
 const {items}=await api('/items/'+kind+'?q='+encodeURIComponent($('#search').value));
 const removable=['feedback','improvement','case','pair'].includes(kind);
 const history=removable?await import('/static/shared/history.js'):null;
 const hidden=history?await history.removed():new Set();
 entries=items.filter(r=>!hidden.has('admin_'+kind+':'+r.id)).sort((a,b)=>kind==='object'?`${a.source_id}/${a.table}/${a.name}`.localeCompare(`${b.source_id}/${b.table}/${b.name}`):b.updated_at.localeCompare(a.updated_at));selected=null;let page=0;const size=12;
 const labels={active:'有效',deleted:'已删除',draft:'草稿',confirmed:'已确认',published:'已发布',review:'审核中',trial:'试用',adjusting:'调整中',retired:'已退出',open:'待处置',closed:'已关闭',review_required:'待复核',field:'字段',table:'数据表'};
 let pager=$('#pager');if(!pager){pager=document.createElement('div');pager.id='pager';pager.className='management-toolbar';$('#list').parentElement.after(pager);}
 function render(){const shown=entries.slice(page*size,(page+1)*size);$('#list').innerHTML='<thead><tr><th>对象</th><th>状态 / 版本</th><th>更新</th></tr></thead><tbody>'+shown.map((r,i)=>`<tr><td><button class="mf-button mf-link" data-index="${page*size+i}">${esc(r.name||r.title||r.id)}</button><div class="management-tag">${esc(r.source_id?`${r.source_id} / ${r.table} · ${labels[r.kind]||r.kind}`:r.id)}</div></td><td>${esc(labels[r.lifecycle||r.status||r.state||r.kind]||r.lifecycle||r.status||r.state||r.category||'已记录')}<br>v${esc(r.version)}</td><td>${esc(new Date(r.updated_at).toLocaleString())}${removable&&(kind!=='case'||r.status==='closed')?` <button class="mf-button" data-delete="${page*size+i}">删除记录</button>`:''}</td></tr>`).join('')+'</tbody>';$('#empty').hidden=!!entries.length;
 $('#list').querySelectorAll('[data-delete]').forEach(b=>b.onclick=async()=>{if(await history.erase('admin_'+kind+':'+entries[b.dataset.delete].id))await list(kind)});
 $('#list').querySelectorAll('[data-index]').forEach(b=>b.onclick=()=>{selected=entries[+b.dataset.index];$('#list').querySelectorAll('tr').forEach(r=>r.classList.remove('is-selected'));b.closest('tr').classList.add('is-selected');show(selected);refreshActions();});
 pager.innerHTML='';const pageState=paginationState(page,entries.length,size);const prev=action('上一页',()=>{page--;render();},'#pager');setActionDisabled(prev,pageState.previousDisabled);const label=document.createElement('span');label.textContent=`第 ${page+1} / ${Math.max(1,Math.ceil(entries.length/size))} 页，共 ${entries.length} 条`;pager.append(label);const next=action('下一页',()=>{page++;render();},'#pager');setActionDisabled(next,pageState.nextDisabled);
 }
 render();const deep=new URLSearchParams(location.search).get('selected');if(deep){selected=entries.find(r=>r.id===deep)||null;if(selected)show(selected);}refreshActions();message(`已加载 ${items.length} 条记录`);
}
export function need(){if(!selected)throw Error('请先在列表中选择一条记录');return selected;}
// field: [key,label,type,options,default]. JSON is reserved for schema/advanced expressions.
export function form(title,fields,initial={}){return new Promise(resolve=>{const dlg=$('#editor');$('#editor-title').textContent=title;const panel=$('#fields');panel.innerHTML='';for(const [key,label,type='text',options=[],fallback=''] of fields){const wrapper=document.createElement('label');wrapper.textContent=label;let input=document.createElement(type==='select'?'select':type==='textarea'||type==='json'?'textarea':'input');input.name=key;input.dataset.kind=type;if(type==='select')for(const choice of options){const o=document.createElement('option');o.value=Array.isArray(choice)?choice[0]:choice;o.textContent=Array.isArray(choice)?choice[1]:choice;input.append(o);}else if(!['textarea','json'].includes(type))input.type=type==='list'?'text':type;if(type==='number')input.step='any';const val=initial[key]??fallback;if(type==='checkbox')input.checked=!!val;else if(type==='select'&&val==='')input.selectedIndex=0;else input.value=type==='json'?JSON.stringify(val||{},null,2):Array.isArray(val)?val.join(','):val;if(['textarea','json'].includes(type))wrapper.className='wide';wrapper.append(input);panel.append(wrapper);}$('#form-error').textContent='';const finish=v=>{dlg.close();resolve(v);};$('#editor-cancel').onclick=()=>finish(null);dlg.oncancel=e=>{e.preventDefault();finish(null);};$('#edit-form').onsubmit=e=>{e.preventDefault();try{const data={};for(const el of panel.querySelectorAll('input,select,textarea')){let v=el.value;if(el.dataset.kind==='json')v=JSON.parse(v||'{}');if(el.dataset.kind==='number')v=v===''?null:Number(v);if(el.dataset.kind==='checkbox')v=el.checked;if(el.dataset.kind==='list')v=v.split(',').map(s=>s.trim()).filter(Boolean);data[el.name]=v;}finish(data);}catch(error){$('#form-error').textContent=error.message;}};dlg.showModal();});}
export async function edit(kind,path,title,fields,existing=null){const b=await form(title,fields,existing||{});if(!b)return;const r=await api(path,{...(existing||{}),...b,...(existing?{id:existing.id,expected_version:existing.version}:{})});await list(kind);show(r);message('已保存，历史版本仍可查询');}
export function history(kind){action('查看历史版本',async()=>show(await api('/items/'+kind+'/'+need().id+'/history'),'历史版本'));}
export function tabs(options,callback){for(const [value,label] of options){if(!readable(value))continue;const b=action(label,async()=>{selected=null;currentKind=value;await callback(value);refreshActions();},'#subtabs',{key:value+'.read'});b.dataset.kind=value;}}
export async function init(title,help){bindRole();if(!await enterPage())return false;$('#page-title').textContent=title;$('#page-help').textContent=help;$('#search').addEventListener('keydown',e=>{if(e.key==='Enter')$('#refresh').click();});return true;}
