import {insightHTML} from './insight.js?v=135';

export function mountWorkbench(root,{delivery,source,api,esc,save,analyze,resume,requestProduct}){
 const get=s=>root.querySelector(s);
 const tabs=[...root.querySelectorAll('[role=tab]')], panes=[...root.querySelectorAll('[role=tabpanel]')];
 const [,editor,results]=panes,status=get('[data-status]'),start=get('[data-start]');
 const expired=()=>Date.parse(delivery.expires_at)<=Date.now();
 const reason=()=>expired()?'交付已过期，请重新查询。':delivery.can_research?'':delivery.overview.notice||'本次交付未开放分析，请核对上方限制和可申请范围。';
 let parent='',revision,busy=false,goal='',manual=false;
 const call=(action,args={})=>api('/api/portal/sandbox/'+action,{...source,parent,revision,...args});
 const opt=(id,name)=>'<option value="'+esc(id)+'">'+esc(name)+'</option>';
 function select(i,focus=true){
  tabs.forEach((t,j)=>{
   t.setAttribute('aria-selected',String(i===j));t.tabIndex=i===j?0:-1;panes[j].hidden=i!==j;
  });
  if(focus)tabs[i].focus();
  start.hidden=i!==0||!!reason();
  get('[data-requery]').closest('.actions').hidden=i!==0;
  status.textContent=reason()===delivery.grading?.decision?.message?"":reason();
  if(reason())editor.textContent=results.textContent='当前数据集无法分析或下载结果。';
 }
 async function task(message,fn){
  if(busy)return;
  if(reason()){select(0);return}
  busy=true;status.textContent=message;
  root.setAttribute('aria-busy','true');
  const active=document.activeElement;
  panes.forEach(p=>p.inert=true);
  try{await fn();status.textContent=reason()}
  catch(e){status.textContent=e.message||'操作失败，请重试。'}
  finally{
   panes.forEach(p=>p.inert=false);busy=false;root.removeAttribute('aria-busy');
   if(root.isConnected&&root.contains(active)&&document.activeElement===document.body)
    active.focus({preventScroll:true});
   if(expired())select(0);
  }
 }
 function open(i){
  if(busy)return;
  select(i);
  if(!i||reason())return;
  task('正在核对授权与历史版本…',()=>load(i));
 }
 tabs.forEach((t,i)=>{
  t.onclick=()=>open(i);
  t.onkeydown=e=>{
   const next={ArrowRight:(i+1)%3,ArrowLeft:(i+2)%3,Home:0,End:2}[e.key];
   if(next!==undefined){e.preventDefault();open(next)}
  };
 });
 start.onclick=()=>open(1);
 root.addEventListener('analysis-result',e=>{parent=e.detail;revision=undefined;open(2)});
 select(0,false);
 if(resume&&!reason()){
  parent=sessionStorage.getItem('mf-sandbox:'+source.delivery+':')||'';
  open(parent?2:1);
 }
 if(reason()){
  tabs.slice(1).forEach(t=>{t.disabled=true;t.title=reason()});
  status.setAttribute('role','status');
 }
 const history=r=>'<label>起始版本<select data-history>'+opt('','原查询')+
  r.versions.map((v,i)=>opt(v.id,'V'+(i+1)+' · '+v.label)).join('')+'</select></label>';
 async function load(i){
  const pane=panes[i];
  pane.replaceChildren();
  let r;
  try{r=await call('options')}catch(e){parent='';revision=undefined;throw e}
  revision=r.revision;
  if(i===2&&!parent&&r.versions.length){
   parent=r.versions.at(-1).id;
   r=await call('options');revision=r.revision;
  }
  pane.innerHTML=history(r).replace('起始版本',i===2?'历史分析记录':'起始版本');
  const picker=pane.querySelector('select');
  picker.value=parent;
  picker.onchange=()=>{
   parent=picker.value;
   open(parent?i:1);
  };
  if(i===1){renderEditor(r);return}
  if(!parent){
   pane.insertAdjacentHTML('beforeend','<p>尚未生成分析结果。</p><button class="button primary">开始数据分析</button>');
   pane.querySelector('button').onclick=()=>open(1);return;
  }
  renderResult(await call('product'));
 }
 function renderEditor(r){
  const smart='skill:smart-analysis';
  editor.insertAdjacentHTML('beforeend',`
   <p>仅展示授权汇总，少于 ${r.minimum} 条的分组会隐藏。</p>
   ${Object.keys(r.unavailable||{}).length?`<details class="details"><summary>哪些方法暂时不可用？</summary>${Object.values(r.unavailable).map(msg=>'<p>'+esc(msg)+'</p>').join('')}</details>`:''}
   <div class="sb-modes"><button class="button" data-ai>智能分析</button><button class="button" data-manual>自主分析</button></div>
   <div data-prompt><label>你希望如何分析这份数据？<textarea rows="3" maxlength="1200" placeholder="例如，按整行去重，或计算某个数值字段的均值"></textarea></label>
   <div class="actions"><button class="button" data-plan>生成分析方案</button>${r.methods[smart]?'<button class="button primary" data-smart>直接运行智能综合分析</button>':''}</div></div>
   <div data-config hidden><label>分析方法<select data-method>${Object.entries(r.methods).map(([k,v])=>opt(k,v)).join('')}</select></label>
   <div data-fields></div><button class="button primary" data-run>确认并运行</button></div>
   <details class="details"><summary>原查询的其他操作</summary><div class="actions"><button class="button" data-save>保存到我的分析</button><button class="button" data-more>更多统计方法</button></div></details>`);
  const q=s=>editor.querySelector(s),method=q('[data-method]'),fields=q('[data-fields]'),input=q('textarea');
  input.value=goal;
  input.oninput=()=>{goal=input.value;q('[data-config]').hidden=true};
  const mode=value=>{
   manual=value;q('[data-prompt]').hidden=value;q('[data-config]').hidden=!value;
   q('[data-ai]').setAttribute('aria-pressed',String(!value));q('[data-manual]').setAttribute('aria-pressed',String(value));
  };
  q('[data-ai]').onclick=()=>mode(false);q('[data-manual]').onclick=()=>mode(true);mode(manual);
  q('[data-save]').onclick=()=>task('正在保存…',save);q('[data-more]').onclick=()=>analyze();
  method.value=r.methods.profile?'profile':Object.keys(r.methods)[0];
  method.onchange=()=>{
   const op=method.value,cols=['trim','drop_missing'].includes(op)?r.columns:r.numbers;
   const n=['correlation','regression'].includes(op)?2:['trim','drop_missing','median','scale','summary'].includes(op)?1:0;
   fields.innerHTML=Array.from({length:n},(_,j)=>'<label>字段 '+(j?'Y':'X')+'<select>'+cols.map(c=>opt(c,c)).join('')+'</select></label>').join('');
   if(n===2)fields.querySelectorAll('select')[1].selectedIndex=1;
  };
  method.onchange();
  q('[data-plan]').onclick=()=>task('正在生成方案…',async()=>{
   if(!goal.trim())throw Error('请先描述分析目标。');
   const {step}=await call('plan',{goal,provider:localStorage.getItem('mf.ai.provider')||undefined});
   method.value=step.op;method.onchange();
   fields.querySelectorAll('select').forEach((c,j)=>c.value=step.fields[j]);
   q('[data-config]').hidden=false;
  });
  const run=(op,selected)=>task('正在分析数据…',async()=>{
   if(new Set(selected).size!==selected.length)throw Error('请为 X 和 Y 选择不同字段。');
   const v=await call('run',{method:op,fields:selected,confirmed:true});
   parent=v.id;goal='';select(2);await load(2);
  });
  q('[data-run]').onclick=()=>run(method.value,[...fields.querySelectorAll('select')].map(c=>c.value));
  if(q('[data-smart]'))q('[data-smart]').onclick=()=>run(smart,[]);
 }
 function renderResult(v){
  const entries=Object.entries(v.metrics);
  results.insertAdjacentHTML('beforeend',`<h3>${esc(v.label)} · 已完成</h3>
   ${v.decision?`<p>来源 L${v.decision.source_level} · 汇总产品 L${v.decision.product_level}</p>`:''}
   ${insightHTML(v.insight,esc)}
   ${entries.length?'<div class="sb-scroll"><table><thead><tr><th>统计指标</th><th>结果</th></tr></thead><tbody>'+entries.map(([k,x])=>'<tr><th>'+esc(k)+'</th><td>'+esc(String(x))+'</td></tr>').join('')+'</tbody></table></div>':''}
   <div class="actions"><button class="button" data-again>继续分析</button>
   ${v.can_export?'<button class="button primary" data-export>下载分析结果 JSON</button>':'<span>'+esc(v.export_reason||'仅允许在线查看')+'</span>'}</div>`);
  for(const group of v.insight?.groups||[]){
   const chart=document.createElement('figure');
   const max=Math.max(1,...group.bins.map(([,n])=>n));
   chart.innerHTML='<figcaption>'+esc(group.name)+' · 类别分布</figcaption>'+group.bins.map(([k,n])=>'<div>'+esc(String(k))+' <meter max="'+max+'" value="'+Number(n)+'"></meter> '+Number(n)+'</div>').join('');
   results.querySelector('.actions').before(chart);
  }
  if(!v.can_export&&requestProduct){
   const b=document.createElement('button');
   b.className='button';
   b.textContent=delivery.overview.access.choices.some(c=>c.action==='product'&&c.pending)?'查看下载审批进度':'申请下载汇总产品';
   b.onclick=()=>requestProduct(b);
   results.querySelector('.actions').append(b);
  }
  get('[data-again]').onclick=()=>open(1);
  get('[data-export]')?.addEventListener('click',()=>task('正在验证下载权限…',async()=>{
   const fresh=await call('export');
   if(!fresh.can_export||fresh.id!==v.id||expired())throw Error('下载授权或版本已变化，请重新查看结果。');
   const a=document.createElement('a');
   a.href=URL.createObjectURL(new Blob([JSON.stringify({metrics:fresh.metrics,insight:fresh.insight},null,2)],{type:'application/json'}));
   a.download='沙箱分析结果.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }));
 }
}
