import {api,init,$,esc,form,message,show} from './ui.js?v=0.1.28';
import {allowed} from '/static/shared/access.js?v=0.1.104';
const labels={draft:'待确认',confirmed:'已确认',review_required:'待复核',retired:'已停用'};
let rows=[],selected=null;
async function main(){
 if(!await init('字段定义库','按来源表维护字段的中文名称、定义和别名。模型自动补全字段含义，低置信度建议需复核。已确认的名称与别名用于自然语言匹配。'))return;
 const toolbar=$('#subtabs');
 toolbar.innerHTML='<label>来源表 <select id="table-filter"><option value="">全部表</option></select></label><label>审核状态 <select id="state-filter"><option value="">全部状态</option>'+Object.entries(labels).map(([v,t])=>`<option value="${v}">${t}</option>`).join('')+'</select></label>';
 const actions=$('#actions');
 const panel=document.createElement('section');
 panel.className='mf-panel';
 panel.style.cssText='padding:16px 20px;margin:12px 0;line-height:1.8';
 panel.hidden=true;
 toolbar.before(panel);
 panel.innerHTML=`<div style="display:flex;align-items:center;flex-wrap:wrap;gap:12px">
 <strong>后台模型任务</strong>
 <select aria-label="运行模式"><option value="eco">节能</option><option value="balanced">均衡</option><option value="performance">高性能</option></select>
 <button type="button" class="mf-button"></button><span role="status"></span></div>
 <div data-counts></div><small data-note></small>`;
 const mode=panel.querySelector('select'),pause=panel.querySelector('button');
 let saving=false, ticket=0;
 async function refreshRuntime(change){
  if(saving)return;
  const req=++ticket;
  if(change){saving=true;mode.disabled=pause.disabled=true}
  try{
   if(change)await api('/field-library/runtime',change);
   const data=await api('/field-library/runtime');
   if(ticket!==req)return;
   panel.hidden=false;
   if(change||document.activeElement!==mode)mode.value=data.mode;
   pause.textContent=data.paused?'恢复后台任务':'暂停后台任务';
   pause.onclick=()=>refreshRuntime({paused:!data.paused});
   panel.querySelector('[role=status]').textContent=!data.worker?'字段任务未启动':(data.paused?'已暂停 · ':'')+(data.active?'正在处理'+data.active:data.cooldown?'后台冷却 '+data.cooldown+' 秒':'当前空闲')+(data.waiting.length?' · 排队中 '+data.waiting.join('、'):'');
   panel.querySelector('[data-counts]').textContent='字段定义　模型已确认 '+data.completed+'　待处理 '+data.remaining+'（含重试 '+data.retry+'）　失败待复核 '+data.failed;
   panel.querySelector('[data-note]').textContent=data.paused?'当前批次结束后暂停自动推理，用户查询不受影响。':{eco:'仅手动触发模型任务，自动补全已暂停。',balanced:'优先响应用户查询，后台分批处理，批次间自动休息。',performance:'后台连续处理，适合集中运行。'}[data.mode];
  }catch(e){if(change||!panel.hidden)message(e.message,true)}
  finally{if(change){saving=false;mode.disabled=pause.disabled=false}}
 }
 mode.onchange=()=>refreshRuntime({mode:mode.value});
 if(allowed('object.annotate')){
  await refreshRuntime();
  if(!panel.hidden)setInterval(()=>{if(!document.hidden)refreshRuntime()},15000);
 }
 function button(text,fn,write=false){if(write&&!allowed('object.annotate'))return;const b=document.createElement('button');b.className='mf-button';b.textContent=text;b.onclick=async()=>{b.disabled=true;try{await fn();}catch(e){message(e.message,true);}finally{b.disabled=false;}};actions.append(b);}
 function need(){if(!selected)throw Error('请先选择一个字段');return selected;}
 button('同步新增字段',async()=>{await api('/field-library/sync',{});await load();},true);
 button('智能补全与重试',async()=>{const r=await api('/field-library/enrich',{});await load();message('已安排 '+r.queued+' 个字段，后台按表处理，保留人工定义。');},true);
 button('编辑定义',async()=>{const r=need();const body=await form(r.status==='confirmed'?'编辑并发布定义':'编辑字段定义（保存后需重新确认）',[
 ['label','中文名称'],['definition','业务定义','textarea'],['aliases','别名与常用说法（逗号分隔）','list'],['unit','单位与口径'],['notes','取值规则、限制及歧义','textarea'],['basis','定义依据','textarea']],r);
 if(body){await api(`/field-library/${r.id}/save`,{...body,expected_version:r.version});await load();}},true);
 button('确认当前字段',async()=>{const r=need();if(r.status==='retired')throw Error('停用字段不能确认');show(r,'请核对当前字段定义');const body=await form(`确认 ${r.source_id} / ${r.table} / ${r.name}`,[['definition_review','待确认定义','textarea'],['confirmation_note','确认依据（请核对定义后填写）']],{definition_review:r.definition});if(body){if(body.definition_review!==r.definition)throw Error('定义有改动，请先通过“编辑定义”保存后再确认');await api(`/field-library/${r.id}/confirm`,{confirmation_note:body.confirmation_note,expected_version:r.version});await load();}},true);
 button('历史版本',async()=>show(await api(`/field-library/${need().id}/history`),'字段定义历史'));
 button('试匹配需求',async()=>{const b=await form('用已确认字段试匹配',[['text','自然语言需求','textarea']]);if(b){const result=await api('/field-library/match',b);show(result,'已确认字段匹配候选');message(`匹配到 ${result.items.length} 个候选；同名字段需结合来源表确认`);}});
 button('导出字段库',async()=>{const url=URL.createObjectURL(new Blob([JSON.stringify({schema_version:1,items:rows},null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='field-library.json';a.click();URL.revokeObjectURL(url);});
 async function load(){const id=selected?.id;const data=await api('/field-library');rows=data.items;for(const b of actions.querySelectorAll('button'))if(b.textContent==='智能补全与重试')b.hidden=!data.semantic_worker;selected=rows.find(x=>x.id===id)||null;const old=$('#table-filter').value;$('#table-filter').innerHTML='<option value="">全部表</option>'+[...new Set(rows.filter(x=>x.status!=='retired').map(r=>r.source_id+' / '+r.table))].sort().map(t=>`<option>${esc(t)}</option>`).join('');$('#table-filter').value=old;render();if(selected)show(selected,selected.label);}
 function render(){const q=$('#search').value.trim().toLowerCase(),table=$('#table-filter').value,state=$('#state-filter').value;const filtered=rows.filter(r=>(!table||r.source_id+' / '+r.table===table)&&(!state||r.status===state)&&(!q||JSON.stringify(r).toLowerCase().includes(q))).sort((a,b)=>`${a.source_id}/${a.table}/${a.name}`.localeCompare(`${b.source_id}/${b.table}/${b.name}`));
 $('#list').innerHTML='<thead><tr><th>来源表 / 字段</th><th>中文名称与定义</th><th>审核</th></tr></thead><tbody>'+filtered.map(r=>`<tr><td><button class="mf-button mf-link" data-id="${esc(r.id)}">${esc(r.name)}</button><div>${esc(r.source_id)} / ${esc(r.semantic_table||r.table)}</div><small>${esc(r.data_type)}</small></td><td>${esc(r.label)}<br><small>${esc(r.definition||'待补充定义')}</small>
 ${r.semantic_state==='review'&&r.semantic_error?'<div role="status">'+esc(r.semantic_error)+' · 已停止自动重试</div>':r.semantic_state==='retry'?'<div role="status">'+esc(r.semantic_error||'等待重试')+' · 自动重试</div>':''}
 ${r.semantic_confidence!=null&&r.semantic_state!=='manual'?`<details><summary>模型建议 · 置信分 ${esc(r.semantic_confidence)}/100</summary><small>${esc([r.semantic_model,r.business_type,r.usage,'单位 '+(r.unit||r.suggested_unit||'未确定'),'敏感度建议 '+r.sensitivity_suggestion,'别名 '+r.aliases.join('、'),'候选关联（未授权） '+(r.relation_candidates?.join('、')||'无')].join(' · '))}</small></details>`:''}</td><td>${r.definition_origin==='connector'?'等待模型理解':r.definition_origin==='semantic_ai'&&r.status==='confirmed'?'模型自动确认':labels[r.status]} · v${r.version}</td></tr>`).join('')+'</tbody>';$('#empty').hidden=filtered.length>0;
 $('#list').querySelectorAll('[data-id]').forEach(b=>b.onclick=()=>{selected=rows.find(r=>r.id===b.dataset.id);show(selected,selected.label);});
 const active=rows.filter(r=>r.status!=='retired');message(`${new Set(active.map(r=>r.source_id+'/'+r.table)).size} 张表 · ${active.length} 个字段 · 已确认 ${active.filter(r=>r.status==='confirmed').length} · 待处理 ${active.filter(r=>r.status!=='confirmed').length} · 当前显示 ${filtered.length}`);}
 setInterval(()=>{if(!document.hidden&&!document.querySelector('dialog[open]')&&rows.some(r=>(['connector','pending_ai'].includes(r.definition_origin)&&r.status!=='confirmed')||['pending','retry'].includes(r.semantic_state)))load().catch(()=>{});},12000);
 $('#refresh').onclick=()=>load().catch(e=>message(e.message,true));$('#search').oninput=render;$('#table-filter').onchange=render;$('#state-filter').onchange=render;await load();
}
main().catch(e=>message(e.message,true));
