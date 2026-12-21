import {inline} from './inline.js';
import {panels,editor,searchable} from './flow-panels.js?v=training-flow5';
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const opt=(v,n,x)=>`<option value="${esc(v)}" ${String(v)===String(x)?'selected':''}>${esc(n)}</option>`;
const btn=(a,n,i='',p=false)=>`<button type="button" class="button small ${p?'primary':''}" data-do="${a}" data-i="${i}">${n}</button>`;
async function call(action,b={}){
 const r=await fetch('/api/portal/resident/flow-'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});
 if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(e.error||e.detail||'无法加载方案，请检查平台版本')}
 return action==='download'?r.blob():r.json()
}
// A blocked binding has no keys. Reconstruct only its own upstream branch.
export function permissionContext(job,catalog,index){
 const needs=new Map(),roots=new Map(),include=new Set(),notes=new Set();
 const byId=new Map(job.steps.map(s=>[s.id,s]));
 function visit(s){
  if(include.has(s.id))return;
  include.add(s.id);
  s.deps.forEach(id=>visit(byId.get(id)));
 }
 if(index===undefined)job.steps.forEach(visit);else visit(job.steps[index]);
 for(const s of job.steps){
  if(!include.has(s.id))continue;
  const b=job.bindings[s.id],op=s.op,table=catalog.tables[s.table];
  const product=catalog.products?.[s.table]?.[op];
  let keys=s.deps.flatMap(id=>roots.get(id)),actions=['compute'];
  if(!s.deps.length){
   if(op.startsWith('product_')){
    if(!product&&!b.keys.length)throw Error('请刷新平台目录后重新核对产品输入字段。');
    keys=product?.keys||b.keys;actions=product?.actions||actions;
   }else{
    const names=op==='local_count'?Object.keys(table?.fields||{}):op==='local_forecast'?(catalog.forecast||['row_id','business_id','observed_at','diagnosis']):s.fields;
    keys=b.keys.length?b.keys:names.map(n=>table?.fields[n]?.id);
    if(op==='read')actions=b.protected||names.some(n=>table?.fields[n]?.access==='沙箱')?['compute','sandbox']:['view'];
    if(op==='read'&&index!==undefined&&job.bindings[s.id].blocked){
     // Include the operations that use these same fields, not unrelated inputs.
     const branch=new Set([s.id])
     for(const next of job.steps){
      if(!next.deps.some(k=>branch.has(k)))continue
      branch.add(next.id)
      actions.push('compute')
      if(next.op==='join')actions.push('join')
      if(catalog.models?.includes(next.op))actions.push('model')
     }
    }
    if(op==='local_forecast')actions.push('model');
    if(op==='local_dataset')actions.push('sandbox');
   }
  }
  if(!keys.length||keys.some(k=>!k))throw Error('字段目录已变化，请重新核对方案。');
  roots.set(s.id,[...new Set(keys)]);
  if(op==='join')actions.push('join');
  if((catalog.models||['future','classify','predict','trend','cluster','pca','text_group','importance','split','optimize']).includes(op))actions.push('model');
  if(s.deliver&&!b.visible&&(!b.protected||b.released)&&!keys.some(k=>needs.get(k)?.has('view'))&&op!=='read')actions=[...actions,'summary'];
  if(b.blocked&&b.blocked!=='上游权限不足')notes.add(b.blocked);
  for(const k of keys){
   if(!needs.has(k))needs.set(k,new Set());
   for(const a of actions)needs.get(k).add(a);
  }
 }
 return {apply:true,required:Object.fromEntries([...needs].map(([k,v])=>[k,[...v]])),notes:[...notes],reason:job.goal.slice(0,300)};
}
// Only project when every consumer names its complete input. An empty
// quality/report field list explicitly asks for the entire table.
export function projectInputs(steps,catalog){
 return steps.map(s=>{
  if(s.op!=="read"||s.deliver||catalog?.tables[s.table]?.summary||!s.fields?.length)return s;
  const uses=steps.filter(t=>String(t.input)===String(s.id)||t.op==='join'&&String(t.right)===String(s.id));
  const required=t=>t.op==='aggregate'?[...t.fields,...(t.metrics||[]).flatMap(m=>m.fields||[])]:t.fields
  if(!uses.length||!uses.every(t=>['aggregate','count','distinct_count','report','quality','select'].includes(t.op)&&required(t)?.length))return s;
  const wanted=new Set(uses.flatMap(required));
  if(![...wanted].every(k=>s.fields.includes(k)))return s;
  const fields=s.fields.filter(k=>wanted.has(k));
  return fields.length===s.fields.length?s:{...s,fields};
 });
}
const style=`<style>
.fc{color:#193f39;line-height:1.6;font-size:14px;min-width:0}
dialog.fc{width:min(990px,96vw);padding:24px;border-radius:20px;border:none;max-height:91vh;overflow:auto;margin:auto;background:#f6f9f8}
dialog.fc::backdrop{background:#102e3366}
.fc article{padding:16px;border:1px solid #d7e6df;border-radius:14px;background:white;margin:12px 0;overflow-wrap:anywhere}
.fc label{font-size:13px;flex:1;min-width:125px}
.fc :is(input:not([type=checkbox]),select,textarea){display:block;width:100%;font:inherit;box-sizing:border-box;border-radius:8px;padding:8px;background:white;color:#163934;border:1px solid #cadbd5;min-width:0;margin:3px 0}
.fc .fr{display:flex;gap:9px;align-items:center;flex-wrap:wrap}
.fc .fr>strong{margin-right:auto}
.fc p,.fc small{color:#536e67;margin:6px 0}
.fc .ft{overflow:auto;max-height:340px}
.fc table{border-collapse:collapse;white-space:nowrap;width:100%}
.fc td,.fc th{padding:7px 11px;border-bottom:1px solid #ddeae4;text-align:left}
.fc summary{cursor:pointer;color:#106a57;padding:6px 0}
.fc [role=status]:not(:empty){background:#fff3dc;padding:10px;margin:8px 0;color:#7e5119}
.fc .tag{color:#006f59;background:#e4f3ec;border-radius:6px;padding:3px 8px}
.fc .fp{position:relative;padding:12px 0;background:#f6f9f8}
</style>`;
export async function savedResults(root){
 root.classList.add('fc');
 try{
  const {items}=await call('saved');
  root.innerHTML=style+'<h3>已保存的编织成果</h3>'+(items.map((j,i)=>`<article class="fr"><strong>${esc(j.goal)}</strong><small>${j.outputs} 张结果表 · ${esc(new Date(j.saved_at).toLocaleString())}</small>${btn('view','查看结果与血缘',i)}${btn('delete','删除结果',i)}</article>`).join('')||'<p>编织完成后可在方案中保存整套结果。</p>');
  const results=document.createElement('div');root.append(results);
  import('./materials.js?v=training-flow5').then(m=>m.renderProducts(results));
  root.onclick=async e=>{
   const b=e.target.closest('[data-do]');if(!b)return;
   const id=items[b.dataset.i].id;
   if(b.dataset.do==='view')return openFlow('',id);
   if(!confirm('删除这套已保存的全部结果表？此操作无法撤销，原编织方案和血缘记录仍保留。'))return;
   try{await call('delete-saved',{id,confirmed:true});await savedResults(root)}catch(err){alert(err.message)}
  };
 }catch(e){root.textContent=e.message}
}
export async function history(root){
 const {removed,erase}=await import('/static/shared/history.js');
 const hidden=await removed();
 const items=(await call('list')).items.filter(j=>!hidden.has('recent:'+j.id));
 root.classList.add('fc');
 root.innerHTML=style+`<details ${items.length?'open':''}><summary>编织历史 · ${items.length}</summary>${items.map((j,i)=>`<article class="fr"><strong>${esc(j.goal)}</strong><small>V${Number(j.edition||1)} · ${esc(j.at.slice(0,10))} · ${({pending:'待确认',running:'执行中',done:'已完成',partial:'部分未完成'})[j.status]}</small>${btn('view','查看方案',i)}${btn('delete','删除',i)}</article>`).join('')}</details>`;
 root.onclick=async e=>{const el=e.target.closest('[data-do]');if(!el)return;
  const id=items[el.dataset.i].id;
  if(el.dataset.do==='view')return openFlow('',id);
  if(await erase('recent:'+id))await history(root);
 }
}
export async function openFlow(goal='',id='',auto=false,provider='ollama',trainingTask='',beforeTraining=null){
 const host=document.querySelector('#main')||document.body
 const page=host.querySelector('#ask-form')
 const existing=host.querySelector('dialog.fc[open]')
 const continuation=existing?.followup
 if(auto&&continuation&&goal&&!id){
  const ret=await continuation(goal)
  if(page){const q=page.querySelector('#question');q.value='';q.dispatchEvent(new Event('input',{bubbles:true}))}
  existing.scrollIntoView({block:'start'});return ret
 }
 existing?.close()
 let predicted=null,trainingPlan=null;
 let failure='';
 if(auto){try{const suggestion=await call('suggest',{goal,provider});trainingPlan=suggestion.training;predicted=suggestion.steps;if(!trainingPlan&&!predicted?.length)throw Error('请补充需求或手动选择数据表。')}
 catch(e){failure=e.message}}
 if(trainingPlan&&beforeTraining)await beforeTraining(trainingPlan);
 if(!host.isConnected||page&&!page.isConnected)return
 const d=document.createElement('dialog');d.className='fc';
 d.innerHTML=style+`<div class="fr"><strong style="font-size:20px">数据编织方案</strong>${btn('close','关闭')}</div><div role="status"></div><div class="content"></div>`;
 document.body.append(d);inline(d)
 const composer=page?.closest('.ask-workspace')
 if(composer){
  composer.before(d)
  d.querySelector('[data-do="close"]').textContent='新建编织'
  d.querySelector('[data-do="close"]').onclick=()=>{d.close();page.querySelector('#question')?.focus()}
 }
 d.onclose=()=>{if(!host.querySelector('dialog.fc[open]')&&page?.isConnected)remember(null);d.remove()}
 const box=d.querySelector('.content'),msg=d.querySelector('[role=status]');
 let catalog,steps=predicted||[],job,resume,parent=null,selected=0
 const input=host.querySelector('#question')
 const remember=(key)=>{
  if(!host.querySelector('#ask-form'))return
  const url=new URL(location.href)
  url.searchParams.delete('training');if(key)url.searchParams.set('workflow',key);else url.searchParams.delete('workflow')
  window.history.replaceState(window.history.state,'',url)
 }
 if(input&&auto&&!failure){input.value='';input.dispatchEvent(new Event('input',{bubbles:true}))}
 if(trainingTask){
  d.querySelector('[data-do="close"]').onclick=()=>d.close()
  const m=await import('./training.js?v=training-flow5')
  m.recover(box,trainingTask)
  return true
 }
 async function renderTraining(plan){
  const m=await import('./training.js?v=training-flow5');
  m.training(box,msg,plan,esc,d)
 }
 if(trainingPlan){
  d.querySelector('[data-do="close"]').onclick=()=>d.close()
  await renderTraining(trainingPlan);return true
 }
 async function busy(fn){
  msg.textContent='正在处理…';box.inert=true;
  try{await fn();if(msg.textContent==='正在处理…')msg.textContent=''}catch(e){msg.textContent=e.message;msg.scrollIntoView({block:'nearest'})}finally{box.inert=false}
 }
 function outputMap(){
  const map=new Map()
  for(const s of steps){
   const f=s.fields||[],a=map.get(String(s.input))||[],b=map.get(String(s.right))||[]
   let cols=a
   if(s.op==='read')cols=f
   else if(s.op==='select')cols=f.map(k=>s.aliases?.[k]||k)
   else if(s.op==='aggregate')cols=[...f,...(s.metrics||[]).map(m=>m.name?.trim()||[...m.fields,catalog.metrics?.[m.op]].join('·'))]
   else if(s.op==='distinct_count')cols=[...f.slice(0,-1),'去重数']
   else if(s.op==='count')cols=[...f,'记录数']
   else if(s.op==='future')cols=[f[0],'预测值']
   else if(s.op==='math')cols=[...a,s.name||'计算值']
   else if(s.op==='join')cols=[...a,...b.filter(k=>!f.some((v,i)=>i%2&&v===k&&v===f[i-1])).map(k=>a.includes(k)?k+'_右':k)]
   else if(s.op==='median'||s.op==='group_median')cols=a.concat((s.op==='median'?f:f.slice(-1)).map(k=>k+'_填补'))
   else if(s.op!=='group'&&s.op!=='chart'&&catalog.outputs?.[s.op]){
    const out=catalog.outputs[s.op]
    cols=out.startsWith('+')?a.concat(out.slice(1).split(' ')):out.split(' ')
   }
   else if(s.op==='remove_columns')cols=a.filter(k=>!f.includes(k))
   else if(s.op==='group')cols=[...f.slice(0,-1),'记录数','有效数','均值','合计']
   map.set(String(s.id),cols.filter(Boolean))
  }
  return map
 }
 function fieldPanel(s,i,map){
  const cols=map.get(String(s.input))||[],f=s.fields,op=s.op
  const source=steps.find(x=>String(x.id)===String(s.input))
  const types=catalog.tables[source?.table]?.fields||{}
  const rank=(title,k)=>/数值|统计字段|操作数/.test(title)?Number(/int|float|real|decimal|double|numeric/i.test(types[k]?.dtype)):/时间|日期/.test(title)?Number(/date|time/i.test(types[k]?.dtype)):0
  const slot=(title,values,key,value)=>`<label>${title}<select data-slot="${key}"><option value="">请选择</option>${[...new Set([...values,...(value?[value]:[])])].sort((a,b)=>rank(title,b)-rank(title,a)).map(k=>opt(k,k+(types[k]?.label&&types[k].label!==k?' · '+types[k].label:''),value)).join('')}</select></label>`
  const checks=(title,arr,role)=>`<fieldset style="border:1px solid #dce5ea;border-radius:10px;margin:10px 0;padding:12px"><legend>${title}</legend><input data-search placeholder="搜索字段"><div class="fr">${[...new Set([...cols,...arr])].map(k=>`<label><input type="checkbox" data-pick="${role}" value="${esc(k)}" ${arr.includes(k)?'checked':''}>${esc(k)}</label>`).join('')||'请先选择上游字段'}</div></fieldset>`
  if(op==='first')return ''
  const subject={distinct_count:'去重对象',group:'统计数值',group_median:'填补字段',latest:'时间字段',predict:'预测目标',classify:'分类标签',importance:'目标字段'}[op]
  if(subject)return slot(subject,cols,'subject',f.at(-1))+checks(op==='distinct_count'?'分组维度（留空统计全部）':['classify','predict','importance'].includes(op)?'输入特征':'分组维度',f.slice(0,-1),'dims')
  if(op==='aggregate'){
   s.metrics??=[{op:'rows',fields:[],name:''}]
   return checks('分组维度（可选）',f,'field')+s.metrics.map((m,j)=>{
    m.fields??=[]
    return `<div data-metric="${j}" class="fr" style="padding:8px 0;border-bottom:1px solid #ddd"><label>指标 ${j+1}<select data-prop="op">${Object.entries(catalog.metrics||{}).map(([k,v])=>opt(k,v,m.op)).join('')}</select></label>
    ${m.op==='rows'?'':m.op==='distinct'?checks('联合去重字段',m.fields,'metric'):slot('统计字段',cols,'measure',m.fields[0])}
    ${m.op==='quantile'?`<label>百分位<input type=number data-prop="percent" min=0 max=100 value="${esc(m.percent??50)}"></label>`:''}
    <label>输出名称<input data-prop="name" placeholder="自动命名" value="${esc(m.name)}"></label>
    <label>小数位<input data-prop="digits" type=number min=0 max=15 placeholder="原精度" value="${esc(m.digits)}"></label>
    ${s.metrics.length>1?btn('dropMetric','移除指标',i):''}</div>`
   }).join('')+btn('addMetric','＋ 添加指标',i)
  }
  if(op==='join')return Array.from({length:Math.max(1,Math.ceil(f.length/2))},(_,j)=>`<div class="fr" data-pair="${j}">${slot('左表字段',cols,j*2,f[j*2])}${slot('右表字段',map.get(String(s.right))||[],j*2+1,f[j*2+1])}${j?btn('dropPair','移除条件',i):''}</div>`).join('')+btn('addPair','＋ 关联条件',i)
  const roles={lag:['时间','数值','对象标识（可选）'],distance:['起点纬度','起点经度','终点纬度','终点经度'],drift:['时期','数值'],outlier:['数值字段'],scale:['数值字段'],keywords:['文本字段'],split:['分组标识'],text_group:['文本字段'],sensitivity:['数值字段'],optimize:['成本','收益'],welch:['组别','数值'],cohort:['对象','时间'],retention:['对象','时间'],contribution:['分组','时期','数值'],did:['处理组','干预后标记','结果值'],anova:['组别','数值'],network:['起点','终点'],filter:['筛选字段'],future:['日期字段','数值字段'],math:['左操作数','右操作数（可选）'],ratio:['分子','分母'],chart:['横轴','纵轴'],correlation:['变量一','变量二'],trend:['日期字段','数值字段'],monthly:['日期字段','数值字段'],rolling:['日期字段','数值字段']}
  if(roles[op])return '<div class="fr">'+roles[op].map((title,n)=>slot(title,cols,n,f[n])).join('')+'</div>'
  return checks(op==='count'?'分组维度（可选）':'选择字段 · 按勾选顺序排列',f,'field')+(op==='select'?f.map(k=>`<label>${esc(k)} → <input data-alias="${esc(k)}" value="${esc(s.aliases?.[k]||k)}"></label>`).join(''):'')
 }

 function edit(){
  const map=outputMap()
  if(job)parent=job.id
  job=null;
  box.innerHTML=`<label>研究目标<textarea data-goal rows="2">${esc(goal)}</textarea></label>
  <div class="fr">${btn('suggest','按目标规划')}<small>所选模型根据可见目录和操作安排步骤。可在下方直接修改。</small></div>
  ${steps.map((s,i)=>{
   const root=catalog.roots.includes(s.op),t=catalog.tables[s.table],prior=steps.slice(0,i);
   const inputs=(key,title)=>`<label>${title}<select data-k="${key}">${opt('','请选择',s[key])}${prior.map(p=>opt(p.id,p.id+' · '+catalog.methods[p.op],s[key])).join('')}</select></label>`;
   const params={partition:['valid','missing'],impute:['auto','mean','median','mode','constant'],filter:['=','!=','>','>=','<','<=','contains'],sort:['asc','desc'],join:['inner','left'],math:['+','-','*','/'],future:['linear','mean']}[s.op];
   const input=(k,n)=>`<label>${n}<input data-k="${k}" value="${esc(s[k])}"></label>`;
   return `<article data-step="${i}"><div class="fr"><strong>操作 ${esc(s.id)}</strong>${btn('up','↑',i)}${btn('down','↓',i)}${btn('copy','复制',i)}${btn('remove','删除',i)}</div><div class="fr">
    <label>操作<select data-k="op">${Object.entries(catalog.methods).map(([k,v])=>opt(k,v,s.op)).join('')}</select></label>
    ${root?`<label>数据表<select data-k="table">${opt('','请选择',s.table)}${Object.entries(catalog.tables).map(([k,v])=>opt(k,v.source+' / '+v.name,s.table)).join('')}</select></label>`:inputs('input','输入步骤')+(s.op==='join'?inputs('right','右表步骤'):'')}
    ${params?`<label>方式<select data-k="method">${params.map(x=>opt(x,({valid:'完整行',missing:'缺失行',auto:'自动（数值中位数，其他众数）',median:'中位数',mode:'众数',constant:'指定常数',asc:'升序',desc:'降序',left:'左关联',inner:'内关联',mean:'均值',linear:'线性趋势',contains:'包含'})[x]||x,s.method)).join('')}</select></label>`:''}
    ${['filter','math','first','future','optimize','split'].includes(s.op)?input('value',({split:'验证集比例 %（默认 20）',first:'条数',future:'预测天数',optimize:'预算',math:'常数（单列时）'})[s.op]||'值'):''}
    ${s.op==='impute'&&s.method==='constant'?input('value','填充值'):''}${s.op==='math'?input('name','新列名'):''}</div>
    ${t&&s.op==='read'?'<input data-search placeholder="搜索字段或中文释义">':''}
    ${t&&root&&!s.op.startsWith('product_')&&!['local_count','local_forecast'].includes(s.op)?`<div class="fr">${Object.entries(t.fields).map(([name,f])=>`<label><input type="checkbox" data-field="${esc(name)}" ${s.fields.includes(name)?'checked':''}> ${esc(f.label)} ${esc(f.dtype||'')} ${f.access==='明细'?'':' · '+esc(f.access)} ${f.label!==name?'('+esc(name)+')':''}</label>`).join('')}</div>`:''}
    ${t?.summary&&s.op==='read'?'<p>可交付计数 · 按 '+esc(t.summary.dimensions.join('、'))+' 分组，按 '+esc(t.summary.subject)+' 核对最小主体数。</p>'+btn('summary','统计记录数',i)+btn('distinct','统计去重主体数',i):''}
    <div data-controls>${!root?fieldPanel(s,i,map):''}</div>
    <small data-output>预计输出 · ${esc(map.get(String(s.id))?.join('、')||'待确认')}</small>
    <p>${esc(catalog.hints[s.op]||({distinct_count:'空标识不计入。联合去重可使用统计聚合。',aggregate:'不分组时输出一行。联合去重不计入含空值的组合。',join:'左表键、右表键。同名非关联列加 _右 后缀。',future:'日期列、数值列。按日均值预测。',sort:'填写排序列',math:'填写一列和常数，或两列',filter:'填写筛选列',read:'仅提取勾选字段'})[s.op])}</p>
    <label><input data-k="deliver" type="checkbox" ${s.deliver?'checked':''}> 交付这一步的结果</label></article>`
  }).join('')}
  <div class="fr">${btn('add','＋ 添加操作')}${btn('read','＋ 添加数据表')}</div>
  ${page?'':'<label>用自然语言调整现有方案<input data-change placeholder="例如，保留原始数据集，再增加一份缺失率报告"></label>'}
  <div class="fr fp">${page?'':btn('change','应用修改')}${btn('save','保存并核对方案','',true)}</div>`
  editor(box,steps,catalog,selected,i=>selected=i)
 }
 let signature='',checking=false;
 let continuing=''
 function needsCheck(j){
  if(j?.id===continuing&&j.status==='partial')return true
  return j?.status==='pending'&&j.steps.some(s=>j.bindings[s.id].blocked||s.deliver&&!j.bindings[s.id].visible&&(!j.bindings[s.id].protected||j.bindings[s.id].released));
 }
 async function recheck(force=false){
  const current=job;
  if(checking||!needsCheck(current)||box.inert||!d.open)return;
  checking=true;
  try{
   const data=await fetch('/api/portal/permissions/mine',{method:'POST',headers:{'Content-Type':'application/json'},body:'{"picker":true}'});
   if(!data.ok)throw Error('权限刷新失败，请重新登录或手动刷新权限。');
   const {resources,requests}=await data.json();
   if(current!==job||!d.open||box.inert)return;
   const required=new Set(current.steps.flatMap(s=>{
    const b=current.bindings[s.id],t=catalog.tables[s.table];
    if(b.keys.length)return b.keys;
    if(!t)return [];
    return s.op==='read'?s.fields.map(n=>t.fields[n]?.id):catalog.products?.[s.table]?.[s.op]?.keys||Object.values(t.fields).map(f=>f.id);
   }));
   const grants=requests.filter(r=>r.status==='已批准'&&!r.expired&&r.approved?.some(k=>required.has(k)));
   const special=current.steps.some(s=>current.bindings[s.id].blocked?.includes('专项'))?(await call('grants',{id:current.id})).items.filter(r=>r.channel==='plan'):[];
   if(current!==job||!d.open||box.inert)return;
   const next=JSON.stringify([special.map(r=>[r.id,r.status]),resources.filter(r=>required.has(r.id)).map(r=>[r.id,r.rights]).sort(),grants.map(r=>r.id).sort()]);
   const signatureBefore=signature,changed=signature&&next!==signature;
   signature=next;
   if(current.status==='partial'){
    if(!changed&&!approved&&!force)return
    const result=await call('continue',{id:current.id,version:current.version})
    if(!result.waiting&&current===job&&d.open){
     continuing=result.status==='partial'?result.id:''
     show(result)
     msg.textContent=result.status==='done'?'已完成授权分支。':'等待其余数据授权。'
    }
    return
   }
   const projected=projectInputs(current.steps,catalog);
   const reduced=projected.some((s,i)=>s!==current.steps[i]);
   const approved=!signatureBefore&&[...grants,...special].some(r=>r.updated_at>current.updated_at);
   if(!force&&!changed&&!reduced&&!approved)return;
   box.inert=true;
   try{
    catalog=await call('catalog');
    const updated=await call('save',{goal:current.goal,steps:projected,resume:current.resume,refresh_of:current.id,version:current.version});
    if(current!==job||!d.open)return;
    show({...updated,grants:special});
    msg.textContent=needsCheck(updated)?'已按最新授权核对，仍有步骤需要处理。':'权限已更新，请核对方案后确认执行。';
   }finally{box.inert=false}
  }catch(e){if(current===job)msg.textContent=e.message;signature='';continuing=''}
  finally{checking=false}
 }
 const refresh=()=>{if(!document.hidden)recheck()};
 const timer=setInterval(refresh,12000);
 window.addEventListener('focus',refresh);
 d.addEventListener('close',()=>{clearInterval(timer);window.removeEventListener('focus',refresh)},{once:true});
 function protectedPanel(j,s,b,i,r){
  const rule=b.contract,ready=r?.status==='done';
  const choice=channel=>{
   const item=j.grants?.filter(x=>x.key===s.id&&x.channel===channel).sort((a,b)=>b.updated_at.localeCompare(a.updated_at))[0];
   const title=channel==='preview'?'查看':'下载';
   if(item?.status==='已批准')return btn(channel,title+(channel==='preview'?'前 200 条':'完整结果'),i)+'<small>至 '+esc(new Date(item.expires).toLocaleString())+'</small>';
   if(item?.status==='待审批')return '<small>'+title+'待审批</small>';
   return (item?'<small>'+title+esc(item.status)+'</small>':'')+btn('apply-'+channel,'申请'+title,i);
  };
  return '<p>可继续加工，原始内容受保护。'+(rule?.dimensions?'安全分组为 '+esc(rule.dimensions.join('、'))+'，每组至少 '+b.minimum+' 个独立主体。':'本步骤未满足自动交付条件。')+'</p>'+
   (ready?'<div class="fr">'+btn('continue','进一步分析',i)+'<small>修改方案并确认后将重新取数</small>'+(b.review?choice('preview')+(b.raw_export?choice('download'):'')+btn('reload','刷新审批状态',i):'<small>提供方未开放专项申请</small>')+'</div><div data-preview="'+i+'"></div>':'');
 }
 function show(j){
  if(!d.open||!d.isConnected)return
  remember(j.id);parent=j.id;job=j;goal=j.goal;steps=j.steps;resume=j.status==='partial'?j.id:j.resume;
  box.innerHTML=`<div class="fr"><h3>${esc(goal)}</h3></div><div data-flow-summary></div>${steps.map((s,i)=>{
   const b=j.bindings[s.id],r=j.records[s.id],t=catalog.tables[s.table];
   const fields=catalog.roots.includes(s.op)&&s.op!=='read'?b.fields:s.fields.length?s.fields:b.fields;
   return `<article><div class="fr"><strong>${esc(s.id)} · ${esc(catalog.methods[s.op])}</strong><span class="tag">${esc(b.location)}</span>${s.deliver?esc(b.protected&&!b.visible&&!b.released?'仅可计算':!b.visible?'需申请查看':b.download?'可查看和下载':'仅查看'):''}</div>
    <p>${esc(t?t.source+' / '+t.name:'来自步骤 '+s.deps.join('、'))} → ${esc(fields.join('、'))} ${esc([s.method,s.value,s.name].filter(Boolean).join(' '))}</p>
    ${b.blocked?b.blocked==='上游权限不足'?'<small>等待上游授权</small>':'<small>🔒 权限不足</small> '+btn('rights','申请权限',i):s.deliver&&b.protected&&!b.visible&&!b.released?protectedPanel(j,s,b,i,r):s.deliver&&!b.visible?btn('rights','查看与申请权限',i):s.op.startsWith('product_')?'<p>'+esc(b.plans[0].table+' · '+b.plans[0].recipe)+'</p>':''}
    ${b.protected&&b.released&&b.visible?'<small>使用已通过分组检查的数据 · 每组至少 '+b.minimum+' 个独立主体</small>':''}
    ${s.op==='impute'||s.op==='partition'?'<p>'+esc(({auto:'数值列使用中位数，其他列使用众数，无缺失则跳过',valid:'只保留完整行',missing:'只保留含缺失的行',mean:'均值填补',median:'中位数填补',mode:'众数填补',constant:'常数填补'})[s.method])+'</p>':''}
    ${s.aliases?'<p>'+esc(Object.entries(s.aliases).map(([k,v])=>k+' → '+v).join('、'))+'</p>':''}
    ${s.metrics?'<p>'+s.metrics.map(m=>esc(m.name+' = '+catalog.metrics[m.op]+'('+m.fields.join('、')+')'+(m.percent!=null?' P'+m.percent:'')+(m.digits!=null?' · '+m.digits+' 位小数':''))).join(' · ')+'</p>':''}
    ${r?.directory_mode?'<small>'+esc(r.directory_mode)+'</small>':''}
    ${r?.imputation?'<small>'+esc(Object.entries(r.imputation).map(([k,v])=>k+' · '+v.method+' 填补 '+v.rows+' 行').join('、')||'无需填补')+'</small>':''}
    ${j.issues?.[s.id]?'<p role="alert">'+esc(j.issues[s.id])+'</p>':r?.error?'<p>'+esc(r.error)+'</p>':r?.status==='running'?'<small>正在执行…</small>':r?`<small>${r.reused?'复用已完成步骤':'完成'} · ${r.rows==null?'':r.rows+' 行 · '}${r.ms==null?'受控计算':r.ms+' ms'}</small>`:''}
    ${r?.status==='done'&&s.deliver&&b.visible?`<div class="fr">${btn('preview','查看结果',i)}${b.download?btn('download','下载 CSV',i):''}</div><div data-preview="${i}"></div>`:''}</article>`
  }).join('')}<div class="fr fp">${j.saved&&j.steps.some(s=>s.deliver&&j.bindings[s.id].download)?btn('process','继续加工'):''}${['done','partial'].includes(j.status)?'<details class="adjust-plan"><summary>调整编织方案</summary><div class="fr">'+btn('edit','手动修改')+btn('adapt','按执行反馈调整')+'</div></details>':btn('edit','调整编织方案')}${j.status==='pending'?(steps.some(s=>s.op==='join'&&j.issues?.[s.id])?'请先修改上述关联字段':btn('execute','确认并执行','',true)):j.status==='running'?'正在执行…':j.status==='partial'?'部分步骤未完成，可修改后继续':j.saved?(Object.values(j.bindings).some(x=>x.protected)?'结果保留 7 天 · 可在产品血缘中查看':'已保存全部结果 · 可在产品血缘中查看'):j.status==='done'?btn('persist','保存为数据产品','',true)+'<small>未保存结果临时保留 1 小时</small>':'部分步骤未完成，请修改后继续。'}</div>`
  panels(box,j,catalog,i=>{selected=i;edit()},key=>openFlow('',key))
  if(j.status==='done'){
   const view=box.querySelector('article:not([hidden]) [data-do="preview"]')
   if(view&&j.bindings[steps[Number(view.dataset.i)].id]?.visible)
    setTimeout(()=>{if(job===j&&!box.inert&&view.isConnected&&!view.closest('[hidden]'))view.click()},0)
  }
  if(j.status==='running'&&id===j.id)setTimeout(async()=>{
   if(!d.open||job!==j||box.inert)return
   try{const next=await call('get',{id:j.id});if(job===j&&d.open&&!box.inert)show(next)}catch(e){msg.textContent=e.message}
  },1600)
 }
 box.oninput=e=>{
  const el=e.target;if(el.hasAttribute('data-goal'))goal=el.value;
  const row=el.closest('[data-step]');if(!row)return;
  const s=steps[row.dataset.step],k=el.dataset.k;
  const m=s.metrics?.[el.closest('[data-metric]')?.dataset.metric]
  const slot=el.dataset.slot,role=el.dataset.pick
  if(el.hasAttribute('data-search')){
   el.nextElementSibling.querySelectorAll('label').forEach(l=>l.style.display=l.textContent.toLowerCase().includes(el.value.toLowerCase())?'':'none')
   return
  }
  if(el.hasAttribute('data-field'))s.fields=Array.from(row.querySelectorAll('[data-field]:checked'),f=>f.dataset.field)
  if(el.dataset.prop){
   m[el.dataset.prop]=el.value
   if(el.dataset.prop==='op'){m.fields=[];edit();return}
  }
  if(el.dataset.alias!==undefined)s.aliases={...s.aliases,[el.dataset.alias]:el.value}
  if(slot==='subject')s.fields=[...s.fields.slice(0,-1),el.value]
  else if(slot==='measure')m.fields=[el.value]
  else if(slot!==undefined){
   s.fields[Number(slot)]=el.value
   if(s.op==='math'&&!s.fields[1])s.fields.length=1
   if(s.op==='lag'&&slot==='2'&&!el.value)s.fields.length=2
  }
  if(role){
   const old=role==='metric'?m.fields:role==='dims'?s.fields.slice(0,-1):s.fields
   const next=el.checked?[...old,el.value]:old.filter(v=>v!==el.value)
   if(role==='metric')m.fields=next
   else s.fields=role==='dims'?[...next,s.fields.at(-1)||'']:next
   if(s.op==='select'){edit();return}
  }
  if(!k){updateOutputs();return}
  s[k]=k==='deliver'?el.checked:el.value;
  if(k==='name')updateOutputs();
  if(k==='method'&&s.op==='impute'){edit();return}
  if(k==='op'||k==='table'||k==='input'||k==='right'){
   delete s.aliases;delete s.metrics
   s.fields=[];
   if(k==='op'){s.method=({partition:'valid',impute:'auto',filter:'=',math:'+',join:'inner',sort:'asc',future:'linear'})[s.op]||'';s.name='';s.value='';s.table='';s.input=s.input||steps[row.dataset.step-1]?.id}
   edit()
  }
 };
 function updateOutputs(){
  const map=outputMap()
  box.querySelectorAll('[data-step]').forEach(row=>{
   const s=steps[row.dataset.step]
   row.querySelector('[data-output]').textContent='预计输出 · '+(map.get(String(s.id))?.join('、')||'待确认')
  })
 }
 box.onchange=e=>{
  const el=e.target
  if(el.matches('[data-field],[data-pick],[data-slot],[data-prop],[data-alias],[data-k=name]')){
   const index=Number(el.closest('[data-step]').dataset.step)
   const map=outputMap()
   box.querySelectorAll('[data-step]').forEach(row=>{
    const i=Number(row.dataset.step),s=steps[i]
    if(i>index&&!catalog.roots.includes(s.op))row.querySelector('[data-controls]').innerHTML=fieldPanel(s,i,map)
   })
  }
 }
 async function propose(change){
  const next=await call('suggest',{provider,goal:change?goal+'\n修改：'+change:goal,steps:change?steps:[]});
  if(next.training)return renderTraining(next.training);
  if(!next.steps.length)throw Error('请补充需求或手动添加操作。');
  if(change)goal+='\n'+change;
  steps=next.steps.map(s=>({...s,id:String(s.id),fields:s.fields||[]}));edit()
 }
 d.onclick=e=>{
  const el=e.target.closest('[data-do]');if(!el)return;
  const a=el.dataset.do,i=Number(el.dataset.i);
  if(a==='close'){d.close();return}
  if(a==='process'){
   let panel=box.querySelector('[data-processing]');
   if(!panel){panel=document.createElement('div');panel.dataset.processing='';box.append(panel)}
   return import('./materials.js?v=training-flow5').then(m=>m.renderProducts(panel,/训练/.test(goal)?'training':'table',goal,job.id))
  }
  if(a==='refresh')return recheck(true);
  if(a==='rights'){return busy(async()=>{const m=await import('./permissions.js?v=training-flow5');
   const index=el.dataset.i===''?undefined:i,ctx=permissionContext(job,catalog,index);
   if(job.status==='pending'&&ctx.notes.some(n=>n.includes('专项')))ctx.applySpecial=async purpose=>{
    const r=await call('request',{id:job.id,version:job.version,key:index===undefined?'*':steps[index].id,channel:'plan',purpose});
    show(await call('get',{id:job.id}));
    msg.textContent=r.status==='已批准'?'已批准，请刷新权限。':'专项申请待审批，批准后自动刷新。';
   };
   await m.permissions({...ctx,compact:true,onSubmitted:()=>{msg.textContent='已提交，等待审批。';refresh()}})})}
  busy(async()=>{
   if(a==='edit'){selected=0;edit();return}
   if(a==='adapt'){
    const feedback=steps.map(s=>{
     const r=job.records[s.id]||{},b=job.bindings[s.id]
     return {step:s.id,status:r.status,issue:job.issues?.[s.id]||(r.status==='failed'?r.error:undefined),
      ...(b.visible&&!b.protected?{empty:r.rows===0,columns:r.columns,imputation:r.imputation}:{})}
    })
    const next=await call('suggest',{provider,goal:goal+'\n参考执行反馈调整方案。保留原筛选条件和目标，不扩大范围。'+JSON.stringify(feedback),steps})
    if(next.training)return renderTraining(next.training);
    if(!next.steps?.length)throw Error('没有可用调整，请手动编辑')
    steps=next.steps.map(s=>({...s,id:String(s.id),fields:s.fields||[]}));edit();return
   }
   if(a==='reload')return show(await call('get',{id:job.id}));
   if(a.startsWith('apply-')){
    const purpose=prompt('请填写本次使用目的。仅申请当前步骤，查看与下载分别审批。');
    if(!purpose?.trim())return;
    await call('request',{id:job.id,key:steps[i].id,channel:a.slice(6),purpose});
    return show(await call('get',{id:job.id}));
   }
   if(['summary','distinct','continue'].includes(a)){
    const src=steps[i],rule=catalog.tables[src.table]?.summary;
    let n=1;while(steps.some(s=>s.id===String(n)))n++;
    if(a!=='continue')src.fields=[...new Set([...src.fields,rule.subject,...rule.dimensions])];
    selected=steps.length;steps.push({id:String(n),op:a==='summary'?'count':a==='distinct'?'distinct_count':'quality',input:src.id,fields:a==='summary'?rule.dimensions:a==='distinct'?[...rule.dimensions,rule.subject]:[],deliver:true});
    edit();box.querySelector('[data-step="'+(steps.length-1)+'"]').scrollIntoView({block:'center'});return
   }
   if(a==='suggest'||a==='change')return propose(a==='change'?box.querySelector('[data-change]').value:'');
   if(a==='copy'){
    selected=i+1
    let n=1;while(steps.some(s=>String(s.id)===String(n)))n++
    steps.splice(i+1,0,{...structuredClone(steps[i]),id:String(n)})
   }else if(a==='addMetric')steps[i].metrics.push({op:'mean',name:'',fields:[]})
   else if(a==='dropMetric')steps[i].metrics.splice(Number(el.closest('[data-metric]').dataset.metric),1)
   else if(a==='addPair'){if(!steps[i].fields.length)steps[i].fields=['',''];steps[i].fields.push('','')}
   else if(a==='dropPair')steps[i].fields.splice(Number(el.closest('[data-pair]').dataset.pair)*2,2)
   else if(a==='add'||a==='read'){
    selected=steps.length
    let n=1;while(steps.some(s=>String(s.id)===String(n)))n++;
    steps.push({id:String(n),op:a==='read'||!steps.length?'read':'quality',input:steps.at(-1)?.id,fields:[],deliver:true})
   }else if(a==='remove')steps.splice(i,1);
   else if(a==='up'||a==='down'){const next=i+(a==='up'?-1:1);if(steps[next]){selected=next;[steps[i],steps[next]]=[steps[next],steps[i]]}}
   else if(a==='save'){signature='';show(await call('save',{goal,steps:projectInputs(steps,catalog),resume,parent}));setTimeout(refresh,0);return}
   else if(a==='persist'){
    await call('persist',{id:job.id});show({...job,saved:true});
   }else if(a==='execute'){
    if(Object.values(job.bindings).some(b=>b.blocked?.includes('专项'))){
     msg.textContent='请先在对应节点完成专项审批。';return
    }
    const ref={id:job.id,version:job.version,confirmed:true};
    const timer=setInterval(async()=>{try{const j=await call('get',ref);if(j.status==='running'&&job?.id===j.id&&job.version<j.version)show(j)}catch{}},1600);
    d.addEventListener('close',()=>clearInterval(timer),{once:true})
    try{
     const completed=await call('execute',ref)
     if(completed.status==='partial'&&Object.values(completed.bindings).some(b=>b.blocked)){
      continuing=completed.id;signature='';setTimeout(refresh,0)
     }
     return show(completed)
    }finally{clearInterval(timer)}
   }else if(['preview','download'].includes(a)){
    const offset=Number(el.dataset.offset||0),key=steps[i].id;
    const data=await call(a,{id:job.id,key,offset});
    if(a==='download'){const link=document.createElement('a');link.href=URL.createObjectURL(data);link.download='编织成果-'+key+'.csv';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);return}
    const step=steps[i],x=data.columns.indexOf(step.fields[0]),y=data.columns.indexOf(step.fields[1]);
    const chart=step.op==='chart'?data.data.map(r=>'<div class="fr"><span>'+esc(r[x])+'</span><meter min="0" max="'+Math.max(1,...data.data.map(t=>Math.abs(Number(t[y]))))+'" value="'+Math.abs(Number(r[y]))+'"></meter>'+esc(r[y])+'</div>').join(''):'';
    box.querySelector('[data-preview="'+i+'"]').innerHTML=chart+`<div class="ft"><table><thead><tr>${data.columns.map(c=>'<th>'+esc(c)+'</th>').join('')}</tr></thead><tbody>${data.data.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>${data.data.length?'':job.bindings[key].protected?'当前没有能交付的分组，可能没有匹配记录或分组未达到要求。':'没有符合条件的记录'}${offset?btn('preview','上一页',i).replace('<button','<button data-offset="'+(offset-100)+'"'):''}${offset+100<job.records[key].rows&&(!job.bindings[key].protected||offset===0)||job.bindings[key].protected&&!job.bindings[key].visible&&offset===0&&data.data.length===100?btn('preview','下一页',i).replace('<button','<button data-offset="'+(offset+100)+'"'):''}`;searchable(box.querySelector('[data-preview="'+i+'"]'));return
   }
   edit()
  })
 };
 d.followup=async text=>{
  if(box.inert||job?.status==='running'){msg.textContent='当前任务正在执行，请完成后继续调整。';return}
  await busy(async()=>{await propose(text);if(input){input.value='';input.dispatchEvent(new Event('input',{bubbles:true}))}d.scrollIntoView({block:'start'})})
 }
 await busy(async()=>{
  catalog=await call('catalog');
  steps=steps.map(s=>({...s,id:String(s.id),fields:s.fields||[]}));
  if(id)show(await call('get',{id}));else{edit();if(goal&&!auto)await propose('')}
 });
 if(id)await recheck();
 if(failure){msg.textContent=failure;if(!box.children.length)box.textContent=goal;}
 return true
}

