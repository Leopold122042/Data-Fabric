import {inline} from './inline.js';
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const button=(k,t,i='',primary=false)=>`<button class="button small ${primary?'primary':''}" type="button" data-act="${k}" data-id="${esc(i)}">${esc(t)}</button>`;
const ref=j=>({id:j.id,version:j.version});
const date=v=>new Date(v).toLocaleString('zh-CN',{hour12:false});
async function call(action,data={}){
 const response=await fetch('/api/portal/resident/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
 if(!response.ok){const err=await response.json().catch(()=>({}));throw Error(err.error||err.detail||'请求未完成，请确认平台已更新。')}
 return action==='product-export'?response.blob():response.json()
}
const css=`<style>
dialog.weave{width:min(920px,95vw);max-height:90vh;overflow:auto;border:none;border-radius:20px;margin:auto;padding:24px;color:#173b36}
.weave .wp-event{padding:14px 18px;margin:10px 0;border:1px solid #dce3ed;border-radius:12px}
.weave .wp-event summary{cursor:pointer;color:#343264}
.weave .wp-event summary div{margin:4px 0 0 16px;color:#546675}
.weave .wp-event[open]{background:#f7f8fc}
dialog.weave::backdrop{background:#102e3366}
.weave{line-height:1.65;font-size:14px;min-width:0;overflow-wrap:anywhere}
.weave .wp-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:14px;margin:16px 0}
.weave article,.weave .wp-head{background:white;border:1px solid #dae6e1;border-radius:16px;padding:18px;min-width:0}
.weave h3{font-size:17px;margin:6px 0;color:#173c35}.weave p{margin:8px 0 12px;color:#536b66}
.weave .wp-grid .wp-empty{grid-column:1/-1;margin:0;padding:28px 16px;text-align:center;background:white;border:1px solid var(--qj-border,#dae6e1);border-radius:var(--qj-radius-panel,8px)}
.weave .wp-head{background:#ecf6f0;margin:12px 0}
.weave .wp-row{display:flex;flex-wrap:wrap;align-items:center;gap:9px}
.weave .wp-row label{flex:1;min-width:130px}
.weave :is(select,textarea,input){font:inherit;width:100%;background:white;color:#183932;border:1px solid #ccdcd6;border-radius:9px;padding:8px;box-sizing:border-box}
.weave .wp-tag{font-size:12px;color:#136752;background:#e3f3ec;border-radius:7px;padding:4px 8px;display:inline-block}
.weave summary{cursor:pointer;color:#12604e;padding:9px 0}
.weave .wp-scroll{overflow:auto;max-height:330px;margin:10px 0}
.weave table{white-space:nowrap;width:100%;font-variant-numeric:tabular-nums;border-collapse:collapse}
.weave :is(th,td){text-align:right;padding:8px 11px;border-bottom:1px solid #e7ede9}.weave th{background:#edf4f0}
.weave .wp-alert{color:#984a16;background:#fff4df;padding:12px;border-radius:10px;margin:8px 0}
.weave .wp-alert:empty{display:none}
.weave a{color:#086e58}
.weave .wp-chart{display:flex;height:104px;gap:6px;align-items:flex-end;margin:8px 0}
.weave .wp-chart span{background:#3b907c;flex:1;border-radius:4px 4px 0 0;min-height:1px}
.weave small{color:#527169}
</style>`;
function table(rows,cols){
 if(!rows?.length)return '';
 const keys=Object.keys(rows[0]);
 return `<div class="wp-scroll"><table><thead><tr>${keys.map(k=>'<th>'+esc(cols[k]||k)+'</th>').join('')}</tr></thead><tbody>${rows.map(r=>'<tr>'+keys.map(k=>'<td>'+esc(typeof r[k]==='number'?+r[k].toFixed(4):r[k]??'—')+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`
}
function plot(rows,cols){
 const key=['estimate','target','pm','coverage'].find(k=>k in rows[0]);if(!key)return '';
 const max=Math.max(1,...rows.map(r=>r[key]));
 return `<b>${esc(cols[key])} · 按下表顺序</b><div class="wp-chart">${rows.map(r=>`<span title="${esc(r.day||r.district||r.source)} · ${r[key]}" style="height:${100*r[key]/max}%"></span>`).join('')}</div>`
}
function trace(p){
 return `<div class="wp-row">${[p.table,...p.steps,p.algorithm].map(t=>'<span class="wp-tag">'+esc(t)+'</span>').join(' → ')}</div><details><summary>查看输入字段与版本</summary>${esc(p.fields.join(' · '))}<p>来源版本 ${p.source_version} · 算法 v${p.revision} · ${esc(p.location)}</p></details>`
}
function report(j,c){
 const r=j.result;if(!r)return '';
 return `<p>${esc(j.plan.recipe)}</p>${r.note?'<p>'+esc(r.note)+'</p>':''}${r.forecast?'<h3>未来七天 · '+esc(r.validation[0].model)+'</h3>'+plot(r.forecast,c)+table(r.forecast,c)+'<details><summary>六种方法的两轮七天验证 · MAE 越小越好</summary>'+table(r.validation,c)+'</details><h3>最近 14 个观测日</h3>':''}${plot(r.summary,c)}${table(r.summary,c)}<small>模拟研究场景 · 不用于真实风险判断。相关性不代表因果。</small>`
}
function historyCard(item){
 const t=item.trace, tables=t?.tables||[];
 const names=tables.map(x=>x.source+' / '+x.table).join('、');
 const row=document.createElement('details');
 row.className='wp-event';
 row.innerHTML=`<summary><strong>${esc(item.title)}</strong> · ${esc(date(item.at))}
 <div>${esc(names||'暂无可展示的来源字段')} · 查看血缘图</div></summary>
 <section></section>
 ${tables.length&&!t.pinned?'<small>旧记录未保存目录版本，字段信息按现有目录解析。</small>':''}
 <p>原始查询 · ${esc(item.delivery||"旧记录未保存编织编号")}${item.parent&&item.parent!==item.delivery?'<br>直接上游 · '+esc(item.parent):''}
 ${item.kind!=='delivery'?'<br>本次加工 · '+esc(item.id):''}
 </p>`;
 row.ontoggle=async()=>{
  if(!row.open||row.dataset.drawn)return;
  const container=row.querySelector('section');
  try{
   const {showLineage}=await import('./processing.js?v=weave1');
   container.replaceChildren();
   showLineage({grading:{lineage:t}},{container,sandbox:item.path||[]});
   row.dataset.drawn='1';
  }catch(e){container.textContent='血缘图加载失败，请重新展开。'}
 };
 return row;
}
async function mountHistory(root){
 const {removed,erase}=await import('/static/shared/history.js');
 const hidden=await removed();
 root.insertAdjacentHTML('afterbegin',`<section><h3>编织与加工记录</h3><p>按执行时间倒序排列，点击记录查看血缘图。</p>
 <div data-events></div><button type="button" class="button small">加载更多</button>
 <p role="status"></p></section><h3>其他数据产品</h3>`);
 const panel=root.firstElementChild,button=panel.querySelector('button'),msg=panel.querySelector('[role=status]');
 const pins=document.createElement('div');panel.before(pins);
 async function pinned(){
  const res=await fetch('/api/portal/my-analysis/list',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
  if(!res.ok)return;
  const list=(await res.json()).items.filter(t=>t.name);
  pins.innerHTML=list.length?'<h3>已保存的交付版本</h3>':'';
  for(const t of list){
   const card=document.createElement('article'),link=document.createElement('a'),del=document.createElement('button');
   link.textContent=t.name;link.href='/user?'+new URLSearchParams({page:t.page,flow:t.flow,delivery:t.delivery});
   del.className='button small';del.textContent='取消保存';
   del.onclick=async()=>{
    if(!confirm('取消保存此交付版本？原交付及其血缘仍会保留。'))return;
    const r=await fetch('/api/portal/my-analysis/remove',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({flow:t.flow,delivery:t.delivery})});
    if(r.ok)card.remove();else alert('取消保存失败，请刷新重试。');
   };
   card.append(link,' · '+(t.expires?'授权至 '+date(t.expires):'按交付权限查看')+' ',del);pins.append(card);
  }
 }
 pinned().catch(()=>pins.textContent='已保存版本暂时无法加载');
 let offset=0;
 button.onclick=async()=>{
  button.disabled=true;msg.textContent='正在读取血缘…';
  try{
   const response=await fetch('/api/portal/lineage-history?offset='+offset,{cache:'no-store'});
   if(!response.ok)throw Error(response.status===403?'当前账号无权查看血缘':'血缘记录读取失败，请重试');
   const {items,more}=await response.json();
   for(const item of items){
    const key='lineage:'+item.kind+':'+item.id;
    if(hidden.has(key))continue;
    const row=historyCard(item),del=document.createElement('button');
    del.className='button small';del.textContent='删除记录';
    del.onclick=async()=>{if(await erase(key))row.remove()};
    row.append(del);panel.querySelector('[data-events]').append(row);
   }
   offset+=items.length;button.hidden=!more;msg.textContent=offset?'':'暂无已完成的编织记录';
  }catch(e){msg.textContent=e.message;button.textContent='重新加载'}finally{button.disabled=false}
 };
 await button.onclick();
}

export async function openProducts(goal='',mode='products',skill=''){
 const d=document.createElement('dialog');d.className='weave';document.body.append(d);d.onclose=()=>d.remove();inline(d);
 await mount(d,mode,goal,true,skill)
}
export async function mount(root,mode='products',goal='',modal=false,skill=''){
 root.classList.add('weave');
 root.innerHTML=css+(modal?'<button type="button" class="button small" style="float:right" data-close>关闭</button>':'')+`<h3>${mode==='tasks'?'我的加工任务':mode==='graph'?'产品血缘':'产品加工'}</h3><div role="status" class="wp-alert">正在核对目录与权限…</div><div data-content></div>`;
 if(modal)root.querySelector('[data-close]').onclick=()=>root.close();
 if(mode==='graph'){
  const history=document.createElement('div');
  root.insertBefore(history,root.querySelector('[role=status]'));
  const plans=document.createElement('section'),saved=document.createElement('section');history.before(plans,saved);
  import('./composer.js?v=training-flow5').then(m=>{
   m.history(plans).catch(()=>plans.textContent='编织历史加载失败，请刷新。');
   m.savedResults(saved);
  });
  void mountHistory(history);
 }
 const box=root.querySelector('[data-content]'),status=root.querySelector('[role=status]'),q=s=>box.querySelector(s);
 let info,source,planned;
 async function busy(fn){
  box.inert=true;status.textContent='正在处理，请稍候…';
  try{await fn();status.textContent=''}catch(e){status.textContent=e.message;status.scrollIntoView({block:'nearest'})}finally{box.inert=false}
 }
 function card(j,i){
  if(j.status==='stale')return mode==='tasks'?'<article>来源结构、授权或策略已变更，请重新规划。<p>'+esc(j.id)+'</p></article>':'';
  const p=j.plan,ready=j.status==='ready',next=j.daily&&j.next?date(j.next*1000):'';
  if(mode==='graph')return `<article><h3>${esc(p.algorithm)}</h3><small>v${esc(j.edition)} · ${esc(date(j.updated_at))}</small>${button('erase','删除记录',i)}${trace(p)}${j.result?.validation?'模型 → '+esc(j.result.validation[0].model):''}<details data-editions="${i}"><summary>查看历次加工</summary><div></div></details></article>`;
  return `<article><small>${esc(p.source)} · v${j.edition||'—'} · ${date(j.updated_at)}</small><h3>${j.favorite?'★ ':''}${esc(p.algorithm)}</h3>
  <span class="wp-tag">${ready?'已生成':j.status==='pending'?'待确认':'未通过验收'}</span> ${j.paused?'已暂停':next?'下次检查 '+next:''}
  ${j.warning?'<div class="wp-alert">'+(ready?'最新验收未通过，保留上次结果。':'')+esc(j.warning.join('；'))+'</div>':''}
  ${j.result?'<details><summary>查看报告与图表</summary>'+report(j,info.columns)+'</details>':''}
  <details><summary>方案与血缘</summary>${trace(p)}<p>${esc(p.recipe)}</p>${criteria(p)}<small>${esc(j.id)} ${j.origin?' · 上游 '+esc(j.origin.id)+' v'+j.origin.edition:''}</small></details>
  <div class="wp-row">${j.daily?'':button('erase','删除记录',i)}${button('review',ready?'刷新':'核对方案',i,!ready)}${ready?button('history','历史对比',i)+button('favorite',j.favorite?'取消收藏':'收藏',i):''}${j.daily?button('stop','停止更新',i):''}${ready&&j.export?button('export',p.op==='fusion'?'导出区日数据集':'导出 Excel',i)+button('word','Word 报告',i)+button('print','打印 / PDF',i):''}${ready&&p.op==='fusion'?button('derive','继续关联分析',i):''}</div></article>`
 }
 function criteria(p){
  const x=p.params;return '<p>'+[x.coverage!=null?'最低有效率 '+x.coverage+'%':'',x.repeat!=null?'最大重复率 '+x.repeat+'%':'',x.days!=null?'最少 '+x.days+' 天':'',x.period===-1?'源表变化后重新加工，至少每日检查一次':x.period?'每 '+x.period+' 天更新':'单次执行'].filter(Boolean).join(' · ')+'</p>'
 }
 async function load(){
  info=await call('product-list');
  const {removed}=await import('/static/shared/history.js'),hidden=await removed();
  info.jobs=info.jobs.filter(j=>!hidden.has('product_'+mode+':'+j.id));

  if(skill&&!['renew','discover'].includes(skill)){
   info.sources=info.sources.map(s=>({...s,choices:Object.fromEntries(Object.entries(s.choices).filter(([,v])=>v.steps.includes(info.skills[skill])))})).filter(s=>Object.keys(s.choices).length)
  }
  const jobs=info.jobs.map((j,i)=>({j,i})).filter(({j})=>mode==='tasks'?j.status!=='ready'||j.daily||j.paused:j.status==='ready').sort((a,b)=>Number(!!b.j.favorite)-Number(!!a.j.favorite));
  const opts=info.sources.map(s=>`<option value="${esc(s.id)}">${esc(s.name)}</option>`).join('');
  box.innerHTML=`<div data-planner></div><div data-out></div><div class="wp-grid">${jobs.map(({j,i})=>card(j,i)).join('')||'<p class="wp-empty">暂无记录</p>'}</div><div data-recipes></div>`;
  if(mode==='graph')box.querySelectorAll('[data-editions]').forEach(el=>{
   el.ontoggle=async()=>{
    if(!el.open||el.dataset.loaded)return;
    const area=el.querySelector('div');area.textContent='正在读取…';
    try{
     const r=await call('history',{...ref(info.jobs[el.dataset.editions]),lineage_only:true});
     area.innerHTML=r.items.map(x=>`<details><summary>v${esc(x.edition)} · ${esc(date(x.updated_at))}</summary>${trace(x.plan)}</details>`).join('')||'暂无版本';
     el.dataset.loaded='1';
    }catch(e){area.textContent=e.message}
   }
  });
  if(mode!=='products')return;
  if(!opts){
   if(jobs.length)q('[data-planner]').textContent='当前没有符合模板结构和权限的 PostgreSQL 来源。';
   return
  }
  q('[data-planner]').innerHTML=`<section class="wp-head"><div class="wp-row"><label>数据来源<select id="wp-source">${opts}</select></label><label>更新周期<select id="wp-period"><option value="">根据需求，默认单次</option><option value="0">仅一次</option><option value="1">每天</option><option value="7">每周</option><option value="-1">扫描发现变化后更新</option></select></label></div>
  <label>研究目标<textarea id="wp-goal" rows="2" maxlength="600" placeholder="例如，生成空气质量与呼吸系统就诊关联分析报告">${esc(goal)}</textarea></label>
  <details><summary>设置质量验收条件</summary><div class="wp-row">${[['coverage','最低有效率 / 覆盖率 %'],['repeat','最大重复率 %'],['days','最少有效天数']].map(([k,n])=>`<label>${n}<input type="number" min="0" id="wp-${k}"></label>`).join('')}</div><small>质量报告按各表最差值验收。融合按区日覆盖率验收。预测与周报仅支持有效天数。</small></details>
  ${button('plan','智能生成方案','auto',true)} <small>仅向本机模型发送目标和模板说明。选择固定模板时仅使用上方数值条件和周期。</small></section>`;
  if(!modal&&!goal&&!skill){
   const fold=document.createElement('details');
   fold.className='product-builder';
   fold.innerHTML='<summary>创建产品或设置定期更新</summary>';
   box.prepend(fold);
   fold.append(q('[data-planner]'),q('[data-recipes]'));
  }
  if(skill==='renew')q('#wp-period').value='1';
  if(source&&info.sources.some(s=>s.id===source))q('#wp-source').value=source;
  function discover(){
   source=q('#wp-source').value;
   const choices=info.sources.find(s=>s.id===source).choices;
   q('[data-recipes]').innerHTML='<h3>可加工的产品 · 根据当前结构与权限推荐</h3><div class="wp-grid">'+Object.entries(choices).map(([k,v])=>`<article><small>${esc(v.inputs.join(' + '))}</small><h3>${esc(v.title)}</h3><p>${esc(v.info)}</p><p>${esc(v.steps.join(' → '))}</p>${button('plan','按模板生成方案',k)}</article>`).join('')+'</div>'
  }
  discover();q('#wp-source').onchange=discover;
  q('[data-planner]').oninput=()=>{q('[data-out]').replaceChildren();planned=null}
 }
 function display(html){
  const out=q('[data-out]');out.innerHTML='<article>'+html+'</article>';out.scrollIntoView({block:'nearest'})
 }
 function review(j){
  planned=j;const p=j.plan;
  display(`<h3>确认加工方案 · ${esc(p.algorithm)}</h3>${trace(p)}<p>${esc(p.recipe)}</p>${criteria(p)}<p>按以上范围运行，方案外的条件不会执行。结果仅本人可见。</p>${button('execute','确认并执行','',true)}`)
 }
 box.onclick=e=>{
  const el=e.target.closest('[data-act]');if(!el)return;
  const {act,id}=el.dataset,j=info.jobs[id];
  busy(async()=>{
   if(act==='erase'){
    const {erase}=await import('/static/shared/history.js');
    if(await erase('product_'+mode+':'+j.id))await load();
    return;
   }
   if(act==='plan'||act==='derive'){
    const params={};
    if(act==='plan')for(const k of ['coverage','repeat','days','period']){const v=q('#wp-'+k).value;if(v!=='')params[k]=Number(v)}
    review(await call('product-plan',{origin:j?.id,edition:j?.edition,source:j?.plan.source||source,op:act==='derive'?'association':id,params,skill,goal:q('#wp-goal')?.value||''}))
   }else if(act==='review')review(j);
   else if(act==='execute'){
    const r=await call('product-execute',{...ref(planned),confirmed:true});await load();
    display('<h3>'+esc(r.plan.algorithm)+'</h3>'+(r.warning?'<div class="wp-alert">'+esc(r.warning.join('；'))+'</div>':'')+report(r,info.columns))
   }else if(act==='history'){
    const r=await call('history',ref(j));display('<h3>历史版本对比</h3>'+r.items.map(x=>`<details><summary>v${x.edition} · ${date(x.updated_at)} · ${x.result.checks.days} 天</summary>${report(x,info.columns)}</details>`).join(''))
   }else if(act==='export'||act==='word'){
    const blob=await call('product-export',{...ref(j),format:act==='word'?'docx':'xlsx'}),a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=j.plan.algorithm+'-v'+j.edition+(act==='word'?'.docx':'.xlsx');a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
   }else if(act==='print'){
    const frame=document.createElement('iframe');frame.style.cssText='position:fixed;width:1px;height:1px;border:0';document.body.append(frame);
    frame.onload=()=>{frame.contentWindow.print();setTimeout(()=>frame.remove(),30000)};
    frame.srcdoc=css+'<style>.weave .wp-scroll{max-height:none;overflow:visible}@page{size:A4 landscape}</style><main class="weave"><h3>'+esc(j.plan.algorithm)+'</h3>'+report(j,info.columns)+'</main>'
   }else if(act==='stop'||act==='favorite'){await call(act==='stop'?'pause':'product-favorite',ref(j));await load()}
  })
 };
 await busy(async()=>{await load();if(goal&&info.sources.length===1&&!['discover','renew'].includes(skill))review(await call('product-plan',{source,op:'auto',goal,skill}))})
}
