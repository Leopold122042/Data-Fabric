import {init,$,esc,message} from './ui.js?v=0.1.28';
$('#safety-center').onclick=async()=>{const {openSafety}=await import('/static/shared/safeguards.js?v=0.2.2');await openSafety()};
$('#source-policy').onclick=async()=>{const {launch}=await import('/static/shared/resident.js?v=2');launch(true)};
const desk=$('#desk'), dialog=$('#grade-dialog');
const tabs={home:'总览',resources:'资源授权',accounts:'账号授权',requests:'权限审批',templates:'权限模板',rules:'授权记录',audit:'操作审计'};
import {removed,erase} from '/static/shared/history.js';
let hidden=new Set();
let data,tab='home',account='',index={},query='',page=0;
const date=x=>x?new Date(x).toLocaleString('zh-CN'):'长期';
const names=ids=>ids.map(id=>index[id]?.name||id).join('、');
const labels=ids=>ids.map(id=>data.actions[id]).join('、');
const option=(id,name,sel=false)=>`<option value="${esc(id)}" ${sel?'selected':''}>${esc(name)}</option>`;
const button=(action,label,id='')=>`<button type="button" class="mf-button" data-op="${action}" data-id="${esc(id)}">${label}</button>`;
const accounts=()=>data.accounts.filter(a=>a.level<5).map(a=>option(a.id,a.display_name+' · '+a.id+' · A'+a.level,account===a.id)).join('');
const box=(name,id,label,on)=>`<label><input type="checkbox" name="${name}" value="${esc(id)}" ${on?'checked':''}> ${esc(label)}</label>`;
const checks=(keys,active=[])=>'<div class="rights">'+keys.map(k=>box('actions',k,data.actions[k],active.includes(k))).join('')+'</div>';
const template=()=>'<select id="preset">'+option('','按数据使用范围授权')+Object.keys(data.templates).map(n=>option(n,n)).join('')+'</select>';
const duration=d=>`<label>有效天数（0 为长期） <input type="number" name="days" value="${d}" min="0" max="3650" required></label>`;
async function call(action,body={}){
 const res=await fetch('/api/portal/permissions/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const r=await res.json();if(!res.ok)throw Error(r.error||'操作失败');return r;
}
async function load(){
 try{[data,hidden]=await Promise.all([call('center',{account}),removed()]);index=Object.fromEntries(data.resources.map(r=>[r.id,r]));paint()}
 catch(e){message(e.message,true)}
}
function paint(){
 const pending=data.requests.filter(x=>x.status==='待审批').length;
 $('#subtabs').innerHTML=Object.entries(tabs).map(([k,v])=>button('tab',v+(k==='requests'?' '+pending:''),k)).join('')+
 '<a class="mf-button" href="accounts.html">账户管理</a><a class="mf-button" href="grading.html#requests">专项申请审批</a>';
 $('#subtabs [data-id="'+tab+'"]').classList.add('mf-button-primary');
 let rows=[],headers=[],before='';
 if(tab==='home'){
  const counts=[['accounts','平台账户',data.accounts.length],['resources','登记资源',data.resources.length],['requests','待处理',pending],['rules','即将到期',[...data.rules,...data.requests.filter(x=>x.status==='已批准')].filter(x=>!x.expired&&Date.parse(x.expires)<Date.now()+7*86400000).length]];
  desk.innerHTML='<div class="grade-summary">'+counts.map(([id,k,v])=>button('tab',k+' · '+v,id)).join('')+'</div><h2>授权规则</h2><p>五级管理员可管理全平台，L5 数据仍需专项审批。其他账户继承来源、逻辑表和字段策略，个人授权可补充权限，明确禁止优先。</p><p>字段变化后重新检查分级。签名变化或风险升级时，历史授权暂停适用于相关字段，请核验后重新保存。原交付合同仍有效。</p>';
  message('当前有 '+pending+' 条权限申请待处理');return;
 }
 if(tab==='resources'||tab==='accounts'){
  if(tab==='accounts')before='<label>查看账户实际权限 <select id="target">'+option('','选择账号')+accounts()+'</select></label>';
  headers=['资源','敏感度',tab==='accounts'?'当前有效权限':'建议开放等级','操作'];
  rows=data.resources.map(r=>[r.name,'L'+r.grade+(r.review?' · 待复核':''),tab==='accounts'?(account?labels(r.rights)||'无':'请先选择账号'):Object.keys(r.suggested).filter(k=>r.suggested[k].length).map(k=>'A'+k).join('、'),button('edit','权限设置',r.id)]);
 }else if(tab==='templates'){
  before=button('new','新增模板');headers=['模板','允许操作',''];
  rows=Object.entries(data.templates).map(([k,v])=>[k,labels(v),'']);
 }else if(tab==='requests'){
  headers=['申请人','资源与用途','操作范围','状态','操作'];
  rows=data.requests.filter(r=>!hidden.has('admin_permission:'+r.id)).reverse().map(r=>[r.owner,r.datasets?r.datasets.filter(g=>!r.approved||g.fields.some(k=>r.approved.includes(k))).map(g=>g.name).join('、'):(names(r.approved||r.resources)||'按用途指定资源')+' · '+r.reason,(r.status==='已批准'?scopeNames[r.scope||'resource']+' · ':'')+labels(r.actions||r.requested),r.status+(r.expired?' · 已过期':r.expires?' · '+date(r.expires):'')+' '+(r.reply||''),r.status==='待审批'?button('review','审批',r.id):(r.status==='已批准'&&!r.expired?button('revoke','撤销',r.id):'')+button('erase','删除记录','admin_permission:'+r.id)]);
 }else if(tab==='rules'){
  headers=['对象','资源','权限','有效至','操作'];
  rows=data.rules.filter(r=>!hidden.has('admin_rule:'+r.id)).map(r=>[r.subject,names([r.resource]),(r.mode==='deny'?'禁止 ':'允许 ')+labels(r.actions),date(r.expires),button('rule','调整或撤销',r.id)+(r.expired?button('erase','删除记录','admin_rule:'+r.id):'')]);
  rows.push(...data.requests.filter(r=>r.status==='已批准'&&!hidden.has('admin_grant:'+r.id)).map(r=>[r.owner,names(r.approved),scopeNames[r.scope||'resource']+' · '+labels(r.actions),date(r.expires),r.expired?button('erase','删除记录','admin_grant:'+r.id):button('revoke','撤销',r.id)]));
 }else{
  headers=['时间','操作人','事件','操作'];rows=data.audit.map((r,i)=>[date(r.time),r.actor,r.event,button('history','历史',String(i))]);
 }
 rows=rows.filter(row=>row.slice(0,-1).join(' ').toLowerCase().includes(query));
 page=Math.min(page,Math.max(0,Math.ceil(rows.length/30)-1));
 desk.innerHTML=before+'<div class="grade-table"><table><thead><tr>'+headers.map(h=>'<th>'+h+'</th>').join('')+'</tr></thead><tbody>'+rows.slice(page*30,page*30+30).map(row=>'<tr>'+row.map((s,i)=>'<td>'+(i===row.length-1?s:esc(s))+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>'+(page?button('prev','上一页'):'')+(rows.length>(page+1)*30?button('next','下一页'):'');
 if($('#target'))$('#target').onchange=e=>{account=e.target.value;page=0;load()};
 message('共 '+rows.length+' 项 · 第 '+(page+1)+' 页');
}
function form(title,html,submit){
 dialog.innerHTML='<form><h2>'+esc(title)+'</h2>'+html+(submit?'<textarea name="reason" required maxlength="300" placeholder="填写用途或处理说明"></textarea>':'')+'<p role="alert"></p><footer>'+button('close','关闭')+(submit?'<button class="mf-button mf-button-primary">确认保存</button>':'')+'</footer></form>';
 dialog.querySelector('[data-op=close]').onclick=()=>dialog.close();
 const preset=$('#preset');
 if(preset)preset.onchange=()=>{if(preset.value)dialog.querySelectorAll('[name=actions]').forEach(c=>c.checked=data.templates[preset.value].includes(c.value))};
 dialog.querySelector('form').onsubmit=async e=>{
  e.preventDefault();if(!submit)return;
  const f=new FormData(e.target),b=Object.fromEntries(f);
  try{await submit({...b,actions:f.getAll('actions'),resources:f.getAll('resources'),days:Number(b.days)});dialog.close();await load()}
  catch(err){dialog.querySelector('[role=alert]').textContent=err.message}
 };
 dialog.showModal();
}
function edit(id,subject){
 const r=index[id];if(!r)throw Error('资源已停用');
 const options=[1,2,3,4,5].map(n=>option('level:'+n,'A'+n+' 等级')).join('')+data.accounts.filter(a=>a.level<5).map(a=>option('user:'+a.id,a.id+' · A'+a.level)).join('');
 form('资源授权',`<p>${esc(r.name)} · L${r.grade}</p><p>${esc(r.reason||'按下级字段综合判断')}。数据沙箱可统计、清洗、建模和关联，不提供原始明细。明细查看与导出单独控制。等级配置替换继承权限，账号授权补充权限。数据交付仍受来源合同和分级开关限制。</p><select name="subject" id="subject">${options}</select><select name="mode" id="mode">${option('allow','允许')+option('deny','明确禁止')+option('inherit','撤销本条配置，恢复继承')}</select><p id="suggest"></p>${template()+'<p><label>使用范围 <select id="dataUse"><option value="custom">沿用下方设置</option><option value="discover">仅发现</option><option value="overview">可看总览</option><option value="sandbox">数据沙箱</option></select></label> <label>明细 <select id="visibility"><option value="">不查看</option><option value="mask">脱敏预览</option><option value="view">授权查看</option></select></label> <label>交付 <select id="output"><option value="">按产品等级查看</option><option value="summary">授权查看汇总产品</option><option value="product">汇总产品下载</option><option value="download">明细与产品下载</option></select></label></p><details><summary>高级权限与明确禁止项</summary>'+checks(Object.keys(data.actions))+'</details>'+duration(0)}`,b=>call('rule',{...b,resource:id,version:existing()?.version||0}));
 const use=$('#dataUse'),visibility=$('#visibility'),output=$('#output');
 const sync=()=>{
  if(use.value==='custom')return;
  const rights=new Set(['discover']);
  if(use.value!=='discover')rights.add('overview');
  if(use.value==='sandbox'){
   for(const k of ['compute','sandbox','model','join',visibility.value,output.value])rights.add(k);
   if(['product','download'].includes(output.value))rights.add('summary');
   if(output.value==='download'){rights.add('view');visibility.value='view';rights.delete('mask');rights.add('product')}
  }else{visibility.value='';output.value=''}
  dialog.querySelectorAll('[name=actions]').forEach(c=>c.checked=rights.has(c.value));
  $('#preset').value='';
 };
 use.onchange=sync;
 visibility.onchange=output.onchange=()=>{use.value='sandbox';sync()};
 const reset=()=>{use.value='custom';visibility.value='';output.value='';};
 dialog.querySelector('details').onchange=reset;
 $('#preset').addEventListener('change',reset);
 function modeChange(){
  const allow=$('#mode').value==='allow';
  use.parentElement.parentElement.hidden=!allow;$('#preset').hidden=!allow;
  dialog.querySelector('details').open=!allow;
 }
 $('#mode').onchange=()=>{modeChange();reset();dialog.querySelectorAll('[name=actions]').forEach(c=>c.checked=false)};
 const select=$('#subject'),existing=()=>data.rules.find(v=>v.resource===id&&v.subject===select.value);
 function redraw(){
  const old=existing(),level=select.value.startsWith('level:')?select.value.slice(6):data.accounts.find(a=>'user:'+a.id===select.value)?.level;
  const admin=level==='5';
  $('#mode').querySelector('option[value="allow"]').disabled=admin;
  $('#mode').value=old?.mode||(admin?'deny':'allow');reset();modeChange();$('#preset').value='';
  $('#suggest').textContent=(admin?'只勾选需要禁止的操作，未勾选项沿用原策略。':'建议 · '+(labels(r.suggested[level])||'不开放'))+(old?' ｜ 原授权至 '+date(old.expires):'');
  dialog.querySelector('[name=days]').value=old?.expires?Math.max(1,Math.ceil((Date.parse(old.expires)-Date.now())/86400000)):0;
  dialog.querySelectorAll('[name=actions]').forEach(c=>c.checked=(old?.actions||(admin?[]:r.suggested[level])).includes(c.value));
 }
 if(subject)select.value=subject;
 select.onchange=redraw;redraw();
}
const scopeNames={training:'指定训练服务与目录版本',query:'仅本次查询',service:'指定服务版本',resource:'指定数据资源'};
function datasetReview(r,base,init){
 const groups=r.datasets
 const choices=groups.map((g,i)=>box('dataset',String(i),g.name,true)).join('')
 const details=groups.map(g=>'<p><b>'+esc(g.name)+'</b></p>'+g.fields.map(k=>'<div>'+esc(index[k]?.name||k)+' · '+esc(labels(r.requested_fields[k]))+'</div>').join('')).join('')
 form('肺结节分类训练 · '+r.owner,`<div style="display:grid;gap:12px;margin:16px 0">${choices}</div>
 <details><summary>授权详情</summary><p>${esc(r.reason)}</p><p>目录版本 ${esc(r.training.revision)}</p>${duration(r.days)}${details}</details>`,async v=>{
  const selected=[...f.querySelectorAll('[name=dataset]:checked')].flatMap(b=>groups[Number(b.value)].fields)
  if(!reject&&!selected.length)throw Error('请勾选要批准的数据')
  const grants=Object.fromEntries(selected.map(k=>[k,r.requested_fields[k]]))
  await call('review',{...base,approve:!reject,scope:'training',binding:init.binding,
   reason:v.reason.trim()||(reject?'未通过训练专项审批':'同意所选数据用于本次训练'),days:v.days,
   resources:selected,grants,actions:[...new Set(Object.values(grants).flat())]})
 })
 const f=dialog.querySelector('form'),note=f.querySelector('textarea'),approve=f.querySelector('footer .mf-button-primary')
 note.required=false;note.placeholder='审批意见（选填）';f.querySelector('details').append(note)
 let reject=false
 approve.textContent='批准'
 const no=document.createElement('button');no.type='button';no.className='mf-button';no.textContent='拒绝'
 approve.before(no)
 no.onclick=()=>{reject=true;f.requestSubmit();reject=false}
}
async function reviewGrant(r){
 const base={id:r.id,version:r.version};
 const init=await call('preview',base);
 if(r.training&&r.datasets?.length)return datasetReview(r,base,init);
 const resources=r.resources.length?r.resources:Object.keys(index);
 const all=Object.keys(data.actions),basic=['discover','overview'];
 const analysis=[...basic,'sandbox','compute','summary'];
 const presets={requested:['按申请批准',r.requested],online:['在线分析',analysis],export:['分析与交付',[...analysis,'product','qr']],masked:['脱敏使用',[...analysis,'mask']],details:['明细使用',[...analysis,'view']],all:['完整使用 · 全选',all],custom:['自定义',null]};
 const requested=k=>r.requested_fields?.[k]||r.requested;
 const grantGrid=r.resources.length>0;
 const grid=grantGrid?`<details><summary>逐项调整字段授权</summary><div style="overflow:auto;max-height:300px"><table><thead><tr><th>资源</th>${all.map(a=>'<th>'+esc(data.actions[a])+'</th>').join('')}</tr></thead><tbody>
 ${resources.map((k,i)=>'<tr><td>'+esc(index[k]?.name||k)+'</td>'+all.map(a=>'<td><input type="checkbox" data-key="'+i+'" data-action="'+a+'" aria-label="'+esc((index[k]?.name||k)+' '+data.actions[a])+'" '+(requested(k).includes(a)?'checked':'')+'></td>').join('')+'</tr>').join('')}</tbody></table></div></details>`:'';
 let snapshot=null,seq=0;
 const label=k=>scopeNames[k]+(k==='service'?' · '+init.service+' v'+init.service_version:'');
 form('审核申请 · '+r.owner,`<p>${esc(r.reason)}</p>
 <label>处理方式<select name="decision" required>${option('','选择处理方式')+option('yes','批准勾选范围')+option('no','拒绝')}</select></label>
 <label>生效范围<select name="scope">${init.options.map(k=>option(k,label(k),k===init.scope)).join('')}</select></label>
 <p data-description></p>
 <details open><summary>申请资源</summary><div class="rights">${resources.map(k=>box('resources',k,index[k]?.name||'已失效',!!r.resources.length)).join('')}</div></details>
 <h3>本次批准的权限</h3>
 <details><summary>核对用户申请的字段和操作</summary>${resources.filter(k=>r.resources.includes(k)).map(k=>'<p>'+esc(index[k]?.name||k)+' · '+esc(labels(requested(k)))+'</p>').join('')||'按用途指定范围'}</details>
 <label>快捷方案<select data-preset>${Object.entries(presets).map(([k,v])=>option(k,v[0])).join('')}</select></label>
 <p>默认按申请批准。完整使用包括明细、下载、二维码和 API。受控分析包含统计、模型和组合查询。额外授予请在处理说明中写明理由。</p>
 ${checks(all,r.requested)}${grid}
 ${duration(r.days)}
 <section data-preview aria-live="polite"></section>
 <section data-previous></section>`,async v=>{
  if(v.decision==='yes'&&(!snapshot||snapshot.scope!==v.scope))throw Error('请等待权限核对完成');
  const picked=selection();
  if(v.decision==='yes'&&picked.grants&&JSON.stringify(picked.grants)!==JSON.stringify(snapshot.grants))throw Error('授权内容已变化，请重新核对');
  if(v.decision==='yes'){
   const extra=Object.entries(snapshot.grants).filter(([k,ops])=>ops.some(a=>!requested(k).includes(a)));
   if(extra.length&&!confirm('将为 '+extra.length+' 项资源额外授予未申请权限。确认已核对范围和授权理由？'))return Promise.reject(Error('未保存，请重新核对授权范围'));
  }
  await call('review',{...v,...base,...picked,approve:v.decision==='yes',binding:snapshot?.binding});
 });
 const el=dialog.querySelector('form'),preview=el.querySelector('[data-preview]'),old=el.querySelector('[data-previous]');
 const preset=el.querySelector('[data-preset]');
 const boxes=[...el.querySelectorAll('[name=actions]')],cells=[...el.querySelectorAll('[data-key]')];
 function selection(){
  const f=new FormData(el),selected=f.getAll('resources');
  const grants=Object.fromEntries(selected.map(k=>[k,[]]));
  for(const c of cells){
   const k=resources[Number(c.dataset.key)];
   if(c.checked&&grants[k])grants[k].push(c.dataset.action);
   c.disabled=!grants[k];
  }
  if(grantGrid)for(const b of boxes){
   const count=Object.values(grants).filter(ops=>ops.includes(b.value)).length;
   b.checked=count>0;b.indeterminate=count>0&&count<selected.length;
  }
  return {resources:selected,actions:boxes.filter(b=>b.checked).map(b=>b.value),grants:grantGrid?grants:undefined,uniform:preset.value!=='requested'};
 }
 preset.onchange=()=>{
  const ops=presets[preset.value][1];if(!ops)return;
  for(const b of boxes)b.checked=ops.includes(b.value);
  for(const c of cells)c.checked=(preset.value==='requested'?requested(resources[Number(c.dataset.key)]):ops).includes(c.dataset.action);
  refresh();
 };
 const save=el.querySelector('footer .mf-button-primary');
 async function refresh(){
  const n=++seq,f=new FormData(el),kind=f.get('scope'),reject=f.get('decision')==='no';
  const picked=selection(),ops=reject?[]:picked.actions;
  snapshot=null;save.disabled=!reject;preview.textContent='正在核对权限…';old.replaceChildren();
  el.querySelector('[data-description]').textContent=reject?'拒绝本次申请不会撤销已有授权。':{
   training:'仅供当前目录版本的肺结节训练服务使用，不开放病理原文。请按申请批准或缩小范围。',
   query:'仅对当前查询结果生效。重新查询后不继承。',
   service:'仅同一版本、未修改方案的服务查询可复用。版本更新后需重新申请。',
   resource:'勾选资源可在其他查询和服务中复用，直至到期或撤销。'
  }[kind];
  try{
   const v=await call('preview',{...base,...picked,scope:kind,actions:ops,grants:reject?undefined:picked.grants});
   if(n!==seq)return;
   const rows=v.matrix;
   const show=(a,key)=>{
    const yes=rows.filter(t=>t[key].includes(a));
    if(!yes.length)return '无';
    if(yes.length===rows.length)return '全部';
    return '<details><summary>'+yes.length+'/'+rows.length+' 项</summary>'+esc(names(yes.map(t=>t.id)))+'</details>';
   };
   const keys=Object.keys(data.actions);
   const downloadable=rows.length&&['download','product'].some(a=>!ops.includes(a)&&rows.every(t=>t.after.includes(a)));
   preview.innerHTML=`<h3>权限对照 · ${rows.length} 项资源</h3>
    <p>按本次申请场景计算。未勾选的已有权限仍有效，实际交付还需通过数据分级及合同校验。</p>
    ${downloadable?'<p class="rights-warning">已有下载权限仍会生效。若需收回，请核对下方授权记录及账号、等级配置。</p>':''}
    <div style="overflow:auto"><table><thead><tr><th>权限</th><th>当前拥有</th><th>本次申请</th><th>本次授予</th><th>审批后</th></tr></thead><tbody>
    ${keys.map(a=>'<tr><td>'+esc(data.actions[a])+'</td><td>'+show(a,'before')+'</td><td>'+(r.requested.includes(a)?'已申请':'—')+'</td><td>'+Object.values(v.grants).filter(ops=>ops.includes(a)).length+' 项</td><td>'+show(a,'after')+'</td></tr>').join('')}</tbody></table></div>`;
   old.innerHTML='<h3>相关历史授权</h3>'+(v.existing.map((g,i)=>`<article>
    <b>${esc(labels(g.actions))}</b> · ${scopeNames[g.scope]} · ${esc(date(g.expires))}
    <p>${esc(names(g.resources))}</p><button type="button" class="mf-button" data-remove="${i}">撤销这笔授权</button></article>`).join('')||'<p>无生效中的相关申请授权。默认权限和账号规则可在资源授权、账号授权中调整。</p>');
   old.querySelectorAll('[data-remove]').forEach(b=>b.onclick=async()=>{
    const g=v.existing[b.dataset.remove];
    const reason=prompt('将立即撤销整笔历史授权，包括 '+labels(g.actions)+'。此操作独立于本次审批。请填写撤销原因');
    if(!reason?.trim())return;
    b.disabled=true;save.disabled=true;snapshot=null;
    try{await call('revoke',{id:g.id,version:g.version,reason:reason.trim()});await load()}
    catch(e){el.querySelector('[role=alert]').textContent=e.message}
    await refresh();
   });
   snapshot=v;save.disabled=false;
  }catch(e){if(n===seq)preview.textContent=e.message}
 }
 el.onchange=e=>{
  const b=e.target;
  if(b.name==='actions'||b.dataset.action){
   preset.value='custom';
   if(b.name==='actions')for(const c of cells)if(c.dataset.action===b.value)c.checked=b.checked;
   if(b.checked&&!basic.includes(b.value)){
    boxes.filter(x=>basic.includes(x.value)).forEach(x=>x.checked=true);
    cells.filter(c=>basic.includes(c.dataset.action)&&(!b.dataset.action||c.dataset.key===b.dataset.key)).forEach(c=>c.checked=true);
   }
   refresh();
  }else if(['scope','resources','decision'].includes(b.name))refresh()
 };
 await refresh();
}

async function click(e){
 const b=e.target.closest('[data-op]');if(!b)return;
 const {op,id}=b.dataset;
 try{
  if(op==='erase'){if(await erase(id))await load();return}
  if(op==='tab'){tab=id;page=0;query=$('#search').value='';paint()}
  if(op==='prev'||op==='next'){page+=op==='prev'?-1:1;paint()}
  if(op==='edit')edit(id,tab==='accounts'&&account?'user:'+account:null);
  if(op==='rule'){const r=data.rules.find(x=>x.id===id);edit(r.resource,r.subject)}
  if(op==='new')form('新增模板','<input required name="name" placeholder="模板名称">'+checks(Object.keys(data.actions)),v=>call('template',v));
  if(op==='history'){
   const r=await call('history',data.audit[+id]);
   form('变更历史',r.items.map(x=>'<p>'+esc([date(x.updated_at),x.updated_by,x.change_reason,x.reply||x.reason,labels(x.actions||[])].join(' · '))+'</p>').join(''));
  }
  const r=data.requests.find(x=>x.id===id);
  if(op==='revoke')form('撤销 '+r.owner+' 的权限','<p>'+esc(names(r.approved))+'</p><p>勾选需要撤销的权限。未勾选时将撤销整笔授权，其他生效规则仍保留。</p>'+checks(r.actions.filter(k=>!['discover','overview'].includes(k))),v=>{
   if(!v.actions.length&&!confirm('确认撤销这一整笔授权？'))throw Error('未撤销');
   return call('revoke',{...v,id,version:r.version,remove:v.actions});
  });
  if(op==='review')await reviewGrant(r);
 }catch(err){message(err.message,true)}
}
if(await init('数据权限中心','管理资源、账号和申请。对权限的修改在下一次访问时生效。')){
 $('#subtabs').onclick=desk.onclick=click;$('#refresh').onclick=load;
 $('#search').oninput=e=>{query=e.target.value.toLowerCase();page=0;paint()};
 await load();
}
