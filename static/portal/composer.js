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
  if(!uses.length||!uses.every(t=>['count','report','quality','select'].includes(t.op)&&t.fields?.length))return s;
  const wanted=new Set(uses.flatMap(t=>t.fields));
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
.fc .fp{position:sticky;bottom:0;padding:12px 0;background:#f6f9f8}
</style>`;
export async function savedResults(root){
 root.classList.add('fc');
 try{
  const {items}=await call('saved');
  root.innerHTML=style+'<h3>已保存的查询结果</h3>'+(items.map((j,i)=>`<article class="fr"><strong>${esc(j.goal)}</strong><small>${j.outputs} 张结果表 · ${esc(new Date(j.saved_at).toLocaleString())}</small>${btn('view','查看结果与血缘',i)}${btn('delete','删除结果',i)}</article>`).join('')||'<p>查询完成后可在方案中保存整套结果。</p>');
  root.onclick=async e=>{
   const b=e.target.closest('[data-do]');if(!b)return;
   const id=items[b.dataset.i].id;
   if(b.dataset.do==='view')return openFlow('',id);
   if(!confirm('删除这套已保存的全部结果表？此操作无法撤销，原查询方案和血缘记录仍保留。'))return;
   try{await call('delete-saved',{id,confirmed:true});await savedResults(root)}catch(err){alert(err.message)}
  };
 }catch(e){root.textContent=e.message}
}
export async function history(root){
 const {removed,erase}=await import('/static/shared/history.js');
 const hidden=await removed();
 const items=(await call('list')).items.filter(j=>!hidden.has('recent:'+j.id));
 root.classList.add('fc');
 root.innerHTML=style+`<details ${items.length?'open':''}><summary>自主方案与血缘 · ${items.length}</summary>${items.map((j,i)=>`<article class="fr"><strong>${esc(j.goal)}</strong><small>${esc(j.at.slice(0,10))} · ${({pending:'待确认',running:'执行中',done:'已完成',partial:'部分未完成'})[j.status]}</small>${btn('view','查看方案',i)}${btn('delete','删除',i)}</article>`).join('')}</details>`;
 root.onclick=async e=>{const el=e.target.closest('[data-do]');if(!el)return;
  const id=items[el.dataset.i].id;
  if(el.dataset.do==='view')return openFlow('',id);
  if(await erase('recent:'+id))await history(root);
 }
}
export async function openFlow(goal='',id='',auto=false,provider='ollama'){
 let predicted=null;
 let failure='';
 if(auto){try{predicted=(await call('suggest',{goal,provider})).steps;if(!predicted?.length)throw Error('请补充需求或手动选择数据表。')}
 catch(e){failure=e.message}}
 const d=document.createElement('dialog');d.className='fc';
 d.innerHTML=style+`<div class="fr"><strong style="font-size:20px">查询与加工方案</strong>${btn('close','关闭')}</div><div role="status"></div><div class="content"></div>`;
 document.body.append(d);d.showModal();d.onclose=()=>d.remove();
 const box=d.querySelector('.content'),msg=d.querySelector('[role=status]');
 let catalog,steps=predicted||[],job,resume;
 async function busy(fn){
  msg.textContent='正在处理…';box.inert=true;
  try{await fn();msg.textContent=''}catch(e){msg.textContent=e.message;msg.scrollIntoView({block:'nearest'})}finally{box.inert=false}
 }
 function edit(){
  job=null;
  box.innerHTML=`<label>研究目标<textarea data-goal rows="2">${esc(goal)}</textarea></label>
  <div class="fr">${btn('suggest','按目标规划')}<small>所选模型根据可见目录和操作安排步骤。可在下方直接修改。</small></div>
  ${steps.map((s,i)=>{
   const root=catalog.roots.includes(s.op),t=catalog.tables[s.table],prior=steps.slice(0,i);
   const inputs=(key,title)=>`<label>${title}<select data-k="${key}">${opt('','请选择',s[key])}${prior.map(p=>opt(p.id,p.id+' · '+catalog.methods[p.op],s[key])).join('')}</select></label>`;
   const params={filter:['=','!=','>','>=','<','<=','contains'],sort:['asc','desc'],join:['inner','left'],math:['+','-','*','/'],future:['linear','mean']}[s.op];
   const input=(k,n)=>`<label>${n}<input data-k="${k}" value="${esc(s[k])}"></label>`;
   return `<article data-step="${i}"><div class="fr"><strong>操作 ${esc(s.id)}</strong>${btn('up','↑',i)}${btn('down','↓',i)}${btn('remove','删除',i)}</div><div class="fr">
    <label>操作<select data-k="op">${Object.entries(catalog.methods).map(([k,v])=>opt(k,v,s.op)).join('')}</select></label>
    ${root?`<label>数据表<select data-k="table">${opt('','请选择',s.table)}${Object.entries(catalog.tables).map(([k,v])=>opt(k,v.source+' / '+v.name,s.table)).join('')}</select></label>`:inputs('input','输入步骤')+(s.op==='join'?inputs('right','右表步骤'):'')}
    ${params?`<label>方式<select data-k="method">${params.map(x=>opt(x,({asc:'升序',desc:'降序',left:'左关联',inner:'内关联',mean:'均值',linear:'线性趋势',contains:'包含'})[x]||x,s.method)).join('')}</select></label>`:''}
    ${['filter','math','first','future','optimize'].includes(s.op)?input('value',({first:'条数',future:'预测天数',optimize:'预算',math:'常数（单列时）'})[s.op]||'值'):''}
    ${s.op==='math'?input('name','新列名'):''}</div>
    ${t&&root&&!s.op.startsWith('product_')&&!['local_count','local_forecast'].includes(s.op)?`<div class="fr">${Object.entries(t.fields).map(([name,f])=>`<label><input type="checkbox" data-field="${esc(name)}" ${s.fields.includes(name)?'checked':''}> ${esc(f.label)} ${f.access==='明细'?'':' · '+esc(f.access)} ${f.label!==name?'('+esc(name)+')':''}</label>`).join('')}</div>`:''}
    ${t?.summary&&s.op==='read'?'<p>可交付计数 · 按 '+esc(t.summary.dimensions.join('、'))+' 分组，按 '+esc(t.summary.subject)+' 核对最小主体数。</p>'+btn('summary','统计记录数',i)+btn('distinct','统计去重主体数',i):''}
    ${!root?`<label>输入字段（按顺序用逗号分隔）<input data-k="fields" value="${esc(s.fields.join(', '))}"></label>`:''}
    <p>${esc(catalog.hints[s.op]||({distinct_count:'先填分组字段，最后一列填去重标识，空标识不计入。',join:'左表键、右表键。同名非关联列加 _右 后缀。',future:'日期列、数值列。按日均值预测。',sort:'填写排序列',math:'填写一列和常数，或两列',filter:'填写筛选列',read:'仅提取勾选字段'})[s.op])}</p>
    <label><input data-k="deliver" type="checkbox" ${s.deliver?'checked':''}> 交付这一步的结果</label></article>`
  }).join('')}
  <div class="fr">${btn('add','＋ 添加操作')}${btn('read','＋ 添加数据表')}</div>
  <label>用自然语言调整现有方案<input data-change placeholder="例如，保留原始数据集，再增加一份缺失率报告"></label>
  <div class="fr fp">${btn('change','应用修改')}${btn('save','保存并核对方案','',true)}</div>`
 }
 let signature='',checking=false;
 function needsCheck(j){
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
   const next=JSON.stringify([resources.filter(r=>required.has(r.id)).map(r=>[r.id,r.rights]).sort(),grants.map(r=>r.id).sort()]);
   const signatureBefore=signature,changed=signature&&next!==signature;
   signature=next;
   const projected=projectInputs(current.steps,catalog);
   const reduced=projected.some((s,i)=>s!==current.steps[i]);
   const approved=!signatureBefore&&grants.some(r=>r.updated_at>current.updated_at);
   if(!force&&!changed&&!reduced&&!approved)return;
   box.inert=true;
   try{
    catalog=await call('catalog');
    const updated=await call('save',{goal:current.goal,steps:projected,resume:current.resume,refresh_of:current.id,version:current.version});
    if(current!==job||!d.open)return;
    show(updated);
    msg.textContent=needsCheck(updated)?'已按最新授权核对，仍有步骤需要处理。':'权限已更新，请核对方案后确认执行。';
   }finally{box.inert=false}
  }catch(e){if(current===job)msg.textContent=e.message;signature=''}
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
   (s.op==='read'?'<details><summary>查看模拟样例 · 非真实记录</summary><div class="ft"><table><tr>'+s.fields.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr><tr>'+s.fields.map((x,n)=>'<td>示例值 '+(n+1)+'</td>').join('')+'</tr></table></div></details>':'')+
   (ready?'<div class="fr">'+btn('continue','进一步分析',i)+'<small>修改方案并确认后将重新取数</small>'+(b.review?choice('preview')+(b.raw_export?choice('download'):'')+btn('reload','刷新审批状态',i):'<small>提供方未开放专项申请</small>')+'</div><div data-preview="'+i+'"></div>':'');
 }
 function show(j){
  job=j;goal=j.goal;steps=j.steps;resume=j.status==='partial'?j.id:j.resume;
  box.innerHTML=`<div class="fr"><h3>${esc(goal)}</h3>${steps.some(s=>j.bindings[s.id].blocked||s.deliver&&!j.bindings[s.id].visible&&(!j.bindings[s.id].protected||j.bindings[s.id].released))?btn('rights','申请本方案全部所需权限','',true)+(needsCheck(j)?btn('refresh','刷新权限'):''):''}</div><div class="fr">${steps.map(s=>'<span class="tag">'+esc((s.deps.length?s.deps.join(' + ')+' → ':'')+s.id+' '+catalog.methods[s.op])+'</span>').join('')}</div>${steps.map((s,i)=>{
   const b=j.bindings[s.id],r=j.records[s.id],t=catalog.tables[s.table];
   const fields=catalog.roots.includes(s.op)&&s.op!=='read'?b.fields:s.fields.length?s.fields:b.fields;
   return `<article><div class="fr"><strong>${esc(s.id)} · ${esc(catalog.methods[s.op])}</strong><span class="tag">${esc(b.location)}</span>${s.deliver?esc(b.protected&&!b.visible&&!b.released?'仅可计算':!b.visible?'需申请查看':b.download?'可查看和下载':'仅查看'):''}</div>
    <p>${esc(t?t.source+' / '+t.name:'来自步骤 '+s.deps.join('、'))} → ${esc(fields.join('、'))} ${esc([s.method,s.value,s.name].filter(Boolean).join(' '))}</p>
    ${b.blocked?'<p>'+esc(s.op==='read'&&b.blocked.includes('缺少脱敏查看')?'当前读取字段缺少明细查看权限，请申请后刷新。':b.blocked)+'</p>'+btn('rights','查看与申请权限',i):s.deliver&&b.protected&&!b.visible&&!b.released?protectedPanel(j,s,b,i,r):s.deliver&&!b.visible?btn('rights','查看与申请权限',i):s.op.startsWith('product_')?'<p>'+esc(b.plans[0].table+' · '+b.plans[0].recipe)+'</p>':''}
    ${b.protected&&b.released&&b.visible?'<small>使用已通过分组检查的数据 · 每组至少 '+b.minimum+' 个独立主体</small>':''}
    ${r?.error?'<p>'+esc(r.error)+'</p>':r?`<small>${r.reused?'复用已完成步骤':'完成'} · ${r.rows==null?'':r.rows+' 行 · '}${r.ms==null?'受控计算':r.ms+' ms'}</small><details><summary>字段血缘</summary>${Object.entries(r.lineage).map(([k,v])=>'<p>'+esc(v.join(' + '))+' → '+esc(catalog.methods[s.op])+' → '+esc(k)+'</p>').join('')}</details>`:''}
    ${r?.status==='done'&&s.deliver&&b.visible?`<div class="fr">${btn('preview','查看结果',i)}${b.download?btn('download','下载 CSV',i):''}</div><div data-preview="${i}"></div>`:''}</article>`
  }).join('')}<div class="fr fp">${btn('edit',j.status==='partial'?'修改后继续':'修改方案')}${j.status==='pending'?btn('execute','确认并执行','',true):j.status==='running'?'正在执行…':j.status==='partial'?'部分步骤未完成，可修改后继续':j.saved?(Object.values(j.bindings).some(x=>x.protected)?'结果保留 7 天 · 可在产品血缘中查看':'已保存全部结果 · 可在产品血缘中查看'):j.status==='done'?btn('persist','保存整个查询结果','',true)+'<small>未保存结果临时保留 1 小时</small>':'部分步骤未完成，请修改后继续。'}</div>`
 }
 box.oninput=e=>{
  const el=e.target;if(el.hasAttribute('data-goal'))goal=el.value;
  const row=el.closest('[data-step]');if(!row)return;
  const s=steps[row.dataset.step],k=el.dataset.k;
  if(el.hasAttribute('data-field'))s.fields=Array.from(row.querySelectorAll('[data-field]:checked'),f=>f.dataset.field);
  if(!k)return;
  s[k]=k==='deliver'?el.checked:k==='fields'?el.value.split(/[,，]/).map(x=>x.trim()).filter(Boolean):el.value;
  if(k==='op'||k==='table'){
   s.fields=[];
   if(k==='op'){s.method=({filter:'=',math:'+',join:'inner',sort:'asc',future:'linear'})[s.op]||'';s.name='';s.value='';s.table='';s.input=steps[row.dataset.step-1]?.id}
   edit()
  }
 };
 async function propose(change){
  const next=await call('suggest',{provider,goal:change?goal+'\n修改：'+change:goal,steps:change?steps:[]});
  if(!next.steps.length)throw Error('请补充需求或手动添加操作。');
  if(change)goal+='\n'+change;
  steps=next.steps.map(s=>({...s,id:String(s.id),fields:s.fields||[]}));edit()
 }
 d.onclick=e=>{
  const el=e.target.closest('[data-do]');if(!el)return;
  const a=el.dataset.do,i=Number(el.dataset.i);
  if(a==='close'){d.close();return}
  if(a==='refresh')return recheck(true);
  if(a==='rights'){return busy(async()=>{const m=await import('./permissions.js?v=6');await m.permissions(permissionContext(job,catalog,el.dataset.i===''?undefined:i))})}
  busy(async()=>{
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
    steps.push({id:String(n),op:a==='summary'?'count':a==='distinct'?'distinct_count':'quality',input:src.id,fields:a==='summary'?rule.dimensions:a==='distinct'?[...rule.dimensions,rule.subject]:[],deliver:true});
    edit();box.querySelector('[data-step="'+(steps.length-1)+'"]').scrollIntoView({block:'center'});return
   }
   if(a==='suggest'||a==='change')return propose(a==='change'?box.querySelector('[data-change]').value:'');
   if(a==='add'||a==='read'){
    let n=1;while(steps.some(s=>String(s.id)===String(n)))n++;
    steps.push({id:String(n),op:a==='read'||!steps.length?'read':'quality',input:steps.at(-1)?.id,fields:[],deliver:true})
   }else if(a==='remove')steps.splice(i,1);
   else if(a==='up'||a==='down'){const next=i+(a==='up'?-1:1);if(steps[next])[steps[i],steps[next]]=[steps[next],steps[i]]}
   else if(a==='save'){signature='';show(await call('save',{goal,steps:projectInputs(steps,catalog),resume}));setTimeout(refresh,0);return}
   else if(a==='persist'){
    await call('persist',{id:job.id});show({...job,saved:true});
   }else if(a==='execute'){
    const ref={id:job.id,version:job.version,confirmed:true};
    const timer=setInterval(async()=>{try{const j=await call('get',ref);if(j.status==='running'&&job?.status!=='done')show(j)}catch{}},1600);
    try{return show(await call('execute',ref))}finally{clearInterval(timer)}
   }else if(['preview','download'].includes(a)){
    const offset=Number(el.dataset.offset||0),key=steps[i].id;
    const data=await call(a,{id:job.id,key,offset});
    if(a==='download'){const link=document.createElement('a');link.href=URL.createObjectURL(data);link.download='查询结果-'+key+'.csv';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);return}
    const step=steps[i],x=data.columns.indexOf(step.fields[0]),y=data.columns.indexOf(step.fields[1]);
    const chart=step.op==='chart'?data.data.map(r=>'<div class="fr"><span>'+esc(r[x])+'</span><meter min="0" max="'+Math.max(1,...data.data.map(t=>Math.abs(Number(t[y]))))+'" value="'+Math.abs(Number(r[y]))+'"></meter>'+esc(r[y])+'</div>').join(''):'';
    box.querySelector('[data-preview="'+i+'"]').innerHTML=chart+`<div class="ft"><table><thead><tr>${data.columns.map(c=>'<th>'+esc(c)+'</th>').join('')}</tr></thead><tbody>${data.data.map(r=>'<tr>'+r.map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>${data.data.length?'':job.bindings[key].protected?'当前没有能交付的分组，可能没有匹配记录或分组未达到要求。':'没有符合条件的记录'}${offset?btn('preview','上一页',i).replace('<button','<button data-offset="'+(offset-100)+'"'):''}${offset+100<job.records[key].rows&&(!job.bindings[key].protected||offset===0)||job.bindings[key].protected&&!job.bindings[key].visible&&offset===0&&data.data.length===100?btn('preview','下一页',i).replace('<button','<button data-offset="'+(offset+100)+'"'):''}`;return
   }
   edit()
  })
 };
 await busy(async()=>{
  catalog=await call('catalog');
  steps=steps.map(s=>({...s,id:String(s.id),fields:s.fields||[]}));
  if(id)show(await call('get',{id}));else{edit();if(goal&&!auto)await propose('')}
 });
 if(id)await recheck();
 if(failure){msg.textContent=failure;if(!box.children.length)box.textContent=goal;}
 return true
}

