import {headers} from '/static/shared/access.js?v=0.1.45';

const labels={special:'专项令牌',read:'数据读取',compute:'统计计算',model:'回归模型',qr:'扫码访问'};
const date=v=>new Date(v).toLocaleString('zh-CN',{hour12:false});
export function accessDialog({api,esc,source,mode,project,countAvailable=false,onUsed}){
 const dialog=document.createElement('dialog');
 dialog.className='research-dialog';
 dialog.innerHTML=`<header><strong>${mode==='request'?'申请专项使用':mode==='approved'?source?.service||'使用专项授权':mode==='qr'?'扫码访问':mode==='credentials'?'访问凭证':mode==='specials'?'专项使用申请':mode?'签发数据令牌':'访问凭证与申请'}</strong><button class="button small">关闭</button></header><section></section><p role="alert"></p>`;
 document.body.append(dialog);dialog.addEventListener('close',()=>dialog.remove());
 dialog.querySelector('header button').onclick=()=>dialog.close();dialog.showModal();
 const main=dialog.querySelector('section'),get=s=>main.querySelector(s);
 const call=(action,b={})=>api('/api/portal/data-access/'+action,b);
 async function safe(fn){
  main.inert=true;dialog.querySelector('[role=alert]').textContent='';
  try{await fn()}catch(e){dialog.querySelector('[role=alert]').textContent=e.message}
  finally{main.inert=false}
 }
 function methodPicker(host,methods){
  host.innerHTML='<label>分析方法<select class="method">'+Object.entries(methods).map(([k,v])=>'<option value="'+esc(k)+'">'+esc(v.label)+'</option>').join('')+'</select></label><div class="rs-fields"></div>';
  const picker=host.querySelector('select'), box=host.querySelector('div');
  const opts=arr=>arr.map(v=>'<option>'+esc(v)+'</option>').join('');
  function draw(){
   const v=methods[picker.value];
   box.innerHTML='<label>分析字段<select>'+opts(v.x.filter(x=>!v.y.length||v.y.some(y=>x!==y)))+'</select></label>'+(v.y.length?'<label>第二字段<select></select></label>':'');
   const [x,y]=box.querySelectorAll('select');
   if(y){x.onchange=()=>y.innerHTML=opts(v.y.filter(t=>t!==x.value));x.onchange()}
  }
  picker.onchange=draw;draw();
  return ()=>({method:picker.value,selected:Array.from(box.querySelectorAll('select'),s=>s.value)});
 }
 async function requestForm(){
  const o=await call('options',source);
  if(!Object.keys(o.choices).length&&!countAvailable)dialog.querySelector('header strong').textContent='向管理员咨询 · 不签发权限';
  const choices={...o.choices,...(countAvailable?{count:'单次源端计数'}:{}),note:'其他需求 · 仅咨询'};
  main.innerHTML='<label>申请方式<select id="kind">'+Object.entries(choices).map(([k,v])=>'<option value="'+k+'">'+esc(v)+'</option>').join('')+'</select></label><div id="scope"></div>'+
   '<div class="rs-fields" id="limits"><label>批准后有效分钟<input type="number" min="1" max="1440" value="15"></label><label>使用次数<input type="number" min="1" max="100" value="1"></label></div>'+
   '<p>仅限本次交付，最晚至 '+esc(date(o.expires))+'。需其他管理员批准。</p><label>研究用途<textarea maxlength="300" rows="3" placeholder="说明研究目标和需要这些字段的原因"></textarea></label><button class="button primary">提交申请</button>';
  if(o.download_reason){
   const note=document.createElement('p');
   note.textContent='专项下载暂不可申请。'+o.download_reason;
   get('#scope').after(note);
  }
  const kind=get('#kind'),scope=get('#scope');
  let selection;
  function draw(){
   const k=kind.value;
   get('#limits').style.display=['count','note'].includes(k)?'none':'';
   scope.innerHTML='<p>'+({special_download:'生成包含获批列的 JSON 文件，行数按原查询的授权上限执行。仅有字段结构的结果会按原查询条件实时读取。',preview:'由另一名管理员审批。仅在线展示勾选的列，最多 200 行。仅有结构的查询将在查看时按原条件重新读取。',count:'按原筛选统计全部匹配行，忽略预览条数。',note:'管理员可回复说明，此选项不签发权限。',view:'仅展示选定字段。',dataset:'下载原交付中选定的列，格式为 JSON。',compute:'按指定方法和字段运行一次消耗一次授权。',sandbox:'在专项沙箱中使用所选字段，自主选择可用分析方法。',token:'仅允许指定的读取或计算操作，令牌只显示一次。'})[k]+'</p>';
   selection=()=>({});
   if(k==='note'||k==='count')return;
   if(k==='view')scope.insertAdjacentHTML('beforeend','<label>展示方式<select id="mask"><option value="hidden">掩码 · 仅区分空值</option>'+(o.level<3?'<option value="plain">按原交付展示</option>':'')+'</select></label>');
   if(k==='token')scope.insertAdjacentHTML('beforeend','<label>调用范围<select id="operation">'+(Object.keys(o.methods).length?'<option value="compute">指定计算</option>':'')+(o.choices.dataset?'<option value="read">读取选定字段</option>':'')+'</select></label>');
   const area=document.createElement('div');scope.append(area);
   function fields(){
    if(k==='compute'||get('#operation')?.value==='compute'){selection=methodPicker(area,o.methods);return}
    area.innerHTML='<strong>授权字段</strong><div style="max-height:175px;overflow:auto">'+o.columns.map((c,i)=>'<label style="display:block"><input type="checkbox" style="display:inline;width:auto" value="'+i+'"> '+esc(c)+'</label>').join('')+'</div>';
    selection=()=>({selected:Array.from(area.querySelectorAll(':checked'),el=>o.columns[el.value]),mask:get('#mask')?.value,method:k==='token'?'read':undefined});
   }
   if(get('#operation'))get('#operation').onchange=fields;
   fields();
  }
  kind.onchange=draw;draw();
  get('button').onclick=()=>safe(async()=>{
   const [m,n]=main.querySelectorAll('#limits input'),k=kind.value;
   await call('request',{...source,kind:o.choices[k]?k:undefined,count:k==='count',reason:get('textarea').value,minutes:Number(m.value),calls:Number(n.value),...selection()});
   dialog.querySelector('strong').textContent='已提交 · 可在我的权限中查看审批进度和获批结果';await list();
  });
 }
 async function exercise(q,args={}){
  if(q.kind==='special_download'){
   const response=await fetch('/api/portal/data-access/special-download',{
    method:'POST',headers:headers({'Content-Type':'application/json'}),cache:'no-store',
    body:JSON.stringify({id:q.id})
   });
   if(!response.ok){
    const error=await response.json().catch(()=>({}));
    throw Error(error.error||'下载失败，请核对当前专项授权。');
   }
   const url=URL.createObjectURL(await response.blob());
   const link=document.createElement('a');
   link.href=url;
   link.download=q.id+'.json';
   link.textContent='保存获批文件';
   main.innerHTML='<p>文件已生成，若浏览器未自动保存，可点击下方链接。</p><button class="button small" data-back>返回申请列表</button>';
   get('[data-back]').onclick=()=>safe(list);
   main.append(link);
   link.click();
   dialog.addEventListener('close',()=>URL.revokeObjectURL(url),{once:true});
   onUsed?.();
   return;
  }
  const r=await call('exercise',{id:q.id,...args});
  main.innerHTML='<button class="button small" data-back>返回申请列表</button><h3>'+esc(q.service)+'</h3><div id="output" style="overflow:auto"></div>';
  get('[data-back]').onclick=()=>safe(list);
  const output=get('#output');
  if(r.methods){
   const select=methodPicker(output,r.methods);
   output.insertAdjacentHTML('beforeend','<button class="button primary">运行分析</button>');
   get('#output button').onclick=()=>safe(()=>exercise(q,select()));
  }else if(r.token){
   output.innerHTML='<b>令牌只显示一次，请妥善保存</b><textarea readonly></textarea><button class="button small">复制令牌</button><p>POST /data-access/v1/use<br>Authorization: Bearer &lt;令牌&gt;<br>Content-Type: application/json<br>请求体为 {}</p>';
   get('textarea').value=r.token;
   get('#output button').onclick=()=>safe(async()=>{await navigator.clipboard.writeText(r.token);get('#output button').textContent='已复制'});
  }else if(q.kind==='dataset'){
   const url=URL.createObjectURL(new Blob([JSON.stringify(r)],{type:'application/json'}));
   const link=document.createElement('a');link.href=url;link.download=q.id+'.json';link.textContent='保存已授权数据集（'+r.rows.length+' 行）';output.append(link);link.click();
   dialog.addEventListener('close',()=>URL.revokeObjectURL(url),{once:true});
  }else if(r.rows&&r.columns){
   const row=values=>'<tr>'+values.map(v=>'<td>'+esc(String(v??'—'))+'</td>').join('')+'</tr>';
   output.innerHTML='<p>'+(q.kind==='preview'?'在线预览 ':'共 ')+r.rows.length+' 行</p><table><thead>'+row(r.columns)+'</thead><tbody>'+r.rows.map(row).join('')+'</tbody></table>';
  }else{
   const pre=document.createElement('pre');pre.style.whiteSpace='pre-wrap';
   const {project,action,method,...data}=r;
   pre.textContent=JSON.stringify(data,null,2);output.append(pre);
  }
 }
 function requestCard(q){
  const expired=Date.parse(q.expires)<=Date.now(),active=q.kind!=='plan'&&!expired&&q.status==='已批准'&&!q.issued;
  const label={special_download:'下载获批文件',preview:'查看获批结果',sandbox:'打开专项沙箱',compute:'运行计算',dataset:'下载数据集',view:'查看字段',token:'领取令牌'}[q.kind];
  return '<article><div><b>'+esc(q.service||(q.count_requested?'源端计数':'咨询'))+' · '+esc(expired&&['待复核','已批准','已批准单次计数'].includes(q.status)?'已过期':q.status)+'</b><p>'+esc(q.reason)+'</p><small>'+esc((q.selected||[]).join('、'))+' '+(q.remaining!=null?'剩余 '+q.remaining+' 次 · ':'')+esc(date(q.expires))+' 到期<br>'+esc(q.reply||q.id)+'</small>'+
   (!expired&&((!q.kind&&!q.count_requested)||(q.level===5&&q.kind==='preview'))?'<button class="button small" data-reapply="'+esc(q.id)+'">'+(q.kind==='preview'?'按原查询申请下载':'按原查询申请授权')+'</button>':'')+
   (active?'<button class="button small" data-use="'+esc(q.id)+'">'+label+'</button>':q.issued?' · 已领取':'')+
   (!expired&&q.status==='已批准单次计数'?'<button class="button small" data-count="'+esc(q.id)+'">运行一次源端计数</button>':'')+(q.status==='待复核'&&!expired?'':'<button class="button small" data-erase="special:'+esc(q.id)+'">删除记录</button>')+'</div></article>';
 }
 async function list(){
  const {removed,erase}=await import('/static/shared/history.js');
  const r=await call('list'),hidden=await removed();
  r.requests=r.requests.filter(q=>!hidden.has('special:'+q.id));
  r.items=r.items.filter(t=>!hidden.has('credential:'+t.id));
  main.innerHTML=`<h3>我的访问凭证</h3>${r.items.reverse().map((t,i)=>{
   const active=!t.revoked&&t.remaining>0&&Date.parse(t.expires)>Date.now();
   return `<article><div><b>L${t.level} · ${esc(labels[t.mode])} · ${esc(t.id.slice(0,8))}</b><small>${esc(t.project||'')} · ${t.revoked?'已撤销':active?'剩余 '+t.remaining+' 次':'已失效'}<br>到期 ${esc(date(t.expires))}</small></div>${active?`<button class="button small" data-revoke="${i}">撤销</button>`:`<button class="button small" data-erase="credential:${esc(t.id)}">删除记录</button>`}</article>`;
  }).join('')||'<p>暂未签发凭证。</p>'}
  <hr data-split><h3>专项使用申请</h3>${r.requests.reverse().map(requestCard).join('')||'<p>暂无申请。</p>'}`;
  main.querySelectorAll('[data-erase]').forEach(b=>b.onclick=async()=>{if(await erase(b.dataset.erase))await list()});
  const split=get('[data-split]');
  if(mode==='credentials')while(split.nextSibling)split.nextSibling.remove();
  if(mode==='specials')while(split.previousSibling)split.previousSibling.remove();
  split.remove();
  main.querySelectorAll('[data-reapply]').forEach(btn=>btn.onclick=()=>safe(async()=>{
   const q=r.requests.find(x=>x.id===btn.dataset.reapply);
   source={flow:q.flow,delivery:q.delivery};
   countAvailable=false;
   await requestForm();
   if(q.kind==='preview'&&[...get('#kind').options].some(option=>option.value==='special_download')){
    get('#kind').value='special_download';
    get('#kind').onchange();
   }
   get('textarea').value=q.reason;
  }));
  main.querySelectorAll('[data-use]').forEach(b=>b.onclick=()=>safe(()=>exercise(r.requests.find(q=>q.id===b.dataset.use))));
  main.querySelectorAll('[data-count]').forEach(b=>b.onclick=()=>safe(async()=>{
   const result=await call('source-count',{id:b.dataset.count});
   b.replaceWith(document.createTextNode(result.suppressed?'未达到最小分组要求，已隐藏。':'符合条件的记录数为 '+result.count+'，本次授权已使用。'));
  }));
  main.querySelectorAll('[data-revoke]').forEach(b=>b.onclick=()=>safe(async()=>{await call('revoke',{id:r.items[b.dataset.revoke].id});await list()}));
 }
 if(mode==='approved')return safe(()=>exercise(source));
 if(!mode||['credentials','specials'].includes(mode))return safe(list);
 if(mode==='request')return safe(requestForm);
 if(mode==='qr')return safe(async()=>{
  const {qrcode}=await import('/static/portal/vendor/qrcode-generator-2.0.4.js');
  const r=await call('issue',{mode,...source});
  const url=new URL('/user',r.origin||location.origin);
  url.searchParams.set('ticket',r.id);
  const code=qrcode(0,'M');code.addData(url.href);code.make();
  main.innerHTML=`<div style="max-width:245px;margin:auto">${code.createSvgTag({scalable:true})}</div><p>仅签发账号登录后可用一次，有效至 ${esc(date(r.expires))}。扫码打开受控总览。</p>
  ${['127.0.0.1','localhost','[::1]'].includes(url.hostname)?'<p>当前是本机地址，手机无法直接访问。跨设备使用需配置可访问的 HTTPS 工作台地址。</p>':''}<button class="button small">复制访问地址</button>`;
  get('button').onclick=()=>safe(async()=>{await navigator.clipboard.writeText(url.href);get('button').textContent='已复制'});
 });
 main.innerHTML=`<label>用途<select>${(project?(project.methods.regression?['compute','model']:['compute']):['read']).map(m=>`<option value="${m}">${labels[m]}</option>`).join('')}</select></label>
 <div class="rs-fields"><label>有效分钟<input type="number" min="1" max="1440" value="15"></label><label>调用次数<input type="number" min="1" max="100" value="1"></label></div>
 <p>仅限当前${project?'科研项目':'交付'}，不超过原授权期限。任何持有令牌的人均可按所选范围调用，请妥善保管。</p>
 <button class="button primary">确认签发</button>`;
 get('button').onclick=()=>safe(async()=>{
  const [mins,calls]=main.querySelectorAll('input');
  const r=await call('issue',{mode:get('select').value,project:project?.id,...source,minutes:Number(mins.value),calls:Number(calls.value)});
  const method=r.mode==='model'?'regression':Object.keys(project?.methods||{}).find(k=>k!=='regression');
  const opts=project?.options[method],x=opts?.x[0];
  const example=method?{method,x,y:opts.y.find(y=>y!==x)}:{};
  main.innerHTML=`<strong>令牌只显示一次 · ${esc(r.id.slice(0,8))}</strong><textarea rows="2" readonly></textarea><button class="button small">复制令牌</button><p>到期 ${esc(date(r.expires))} · 最多 ${r.remaining} 次</p><p>POST /data-access/v1/use<br>Authorization: Bearer &lt;令牌&gt;<br>Content-Type: application/json</p><pre style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(JSON.stringify(example,null,2))}</pre>`;
  get('textarea').value=r.token;
  get('button').onclick=()=>safe(async()=>{await navigator.clipboard.writeText(r.token);get('button').textContent='已复制'});
 });
}

import {requestUse} from './permission-needs.js?v=weave1';
import {mountWorkbench} from './sandbox-workbench.js?v=compact2';
export function overview({host,delivery,flow,api,esc,research,analyze,save,resume,revise}){
 const g=delivery.grading,o=delivery.overview,source={flow:flow.id,delivery:delivery.delivery_id};
 const names={view:'申请查看明细',mask:'申请脱敏预览',compute:'申请统计计算',sandbox:'申请受控分析',summary:'申请查看汇总',product:'申请下载汇总产品'};
 const product=o.access?.choices?.find(c=>c.action==='product');
 const options=[...(o.access?.choices||[])].filter(c=>c.action!=='product').sort((a,b)=>Number(b.action===g.decision?.action)-Number(a.action===g.decision?.action));
 const progress=async()=> (await import('./permissions.js?v=training-flow5')).permissions({requests:true});
 const display=name=>esc(o.schema.find(c=>c.name===name)?.label||name);
 const partial=o.partial;
 const visible=partial?`<section aria-label="已授权结果">
 <p>已展示 ${partial.columns.length} 列，未展示 ${partial.withheld.map(display).join('、')}。筛选与分组条件保持不变。</p>
 <div tabindex="0" style="overflow:auto;max-height:45vh"><table><thead><tr>${partial.columns.map(c=>'<th>'+display(c)+'</th>').join('')}</tr></thead>
 <tbody>${partial.rows.map(row=>'<tr>'+row.map(v=>'<td>'+esc(String(v??'—'))+'</td>').join('')+'</tr>').join('')}</tbody></table></div></section>`:'';
 const facts=[['字段数',o.fields.length],['数据来源',g.sources.join('、')||'已登记服务'],['有效至',date(delivery.expires_at)],['记录数',o.rows],['非空单元格',o.completeness==null?null:o.completeness+'%']];
 host.innerHTML=`<section class="panel result-panel analysis-overview sb-work">
 <div class="result-head"><h2>${o.aggregate?"统计结果":delivery.can_research?"进一步分析":"交付说明"}</h2><strong class="dg-tag dg-${g.level}">L${g.level} · ${esc(g.label)}</strong></div>
 ${visible}
 ${g.decision?`<p role="note">来源 L${g.level} · 产品 L${g.decision.product_level}　${esc(g.decision.message)}</p>`:''}
 <div class="actions" style="margin:12px 0 20px;flex-wrap:wrap;gap:10px">
 ${o.recovery?.count?'<button class="button primary" data-draft="count">改为计数 · 预览</button>':''}
 <button class="button" data-requery>${g.decision?.code==='unsupported'?'调整统计字段':g.decision?.code==='threshold'?'调整筛选范围':'修改查询条件'}</button>
 ${options.map((v,i)=>'<button class="button" data-apply="'+i+'">'+esc(v.pending?v.label+' · 查看审批进度':names[v.action]||'申请'+v.label)+'</button>').join('')}
 ${g.level<5&&!['threshold','unsupported','policy','special'].includes(g.decision?.code)?'<button class="button" data-files>下载选项</button>':''}
 ${g.channels.qr?'<button class="button" data-code>访问二维码</button>':''}
 <button class="button" data-special ${options.length&&g.level!==5?'hidden':''}>${g.source_count?'申请源端计数或专项使用':g.level===5?'申请专项查看或下载':'其他用途与咨询'}</button>
 </div>
 <div class="sb-tabs" ${delivery.can_research?'':'style="display:none"'} role="tablist" aria-label="沙箱步骤">${['数据集总览','数据分析','分析结果'].map((name,i)=>`<button role="tab" id="sb-tab-${i}" aria-controls="sb-pane-${i}" aria-selected="${!i}" tabindex="${i?-1:0}">${name}</button>`).join('')}</div>
 <section role="tabpanel" id="sb-pane-0" aria-labelledby="sb-tab-0">
 <dl class="sb-facts">${facts.filter(([,v])=>v!=null).map(([k,v])=>`<div><dt>${k}</dt><dd>${esc(String(v))}</dd></div>`).join('')}</dl>
 <details ${partial||o.aggregate?'':'open'} class="details"><summary>字段结构${o.preview?'与掩码预览':''}</summary><div style="overflow:auto"><table><thead><tr><th>字段</th><th>类型</th><th>缺失数</th>${(o.preview||[]).map((_,i)=>`<th>样例 ${i+1}</th>`).join('')}</tr></thead><tbody>${o.schema.map((v,i)=>`<tr><td>${esc(v.label||v.name)}</td><td>${esc(v.type)}</td><td>${v.missing??'—'}</td>${(o.preview||[]).map(row=>`<td>${esc(row[i])}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>
 <details class="details"><summary>数据权限与使用限制</summary><p>${esc(g.reasons.join(' · ')||g.route)}。</p>
 ${(o.access?.notes||[]).map(n=>'<p>'+esc(n)+'</p>').join('')}</details>
 </section>
 <section hidden role="tabpanel" id="sb-pane-1" aria-labelledby="sb-tab-1"></section>
 <section hidden role="tabpanel" id="sb-pane-2" aria-labelledby="sb-tab-2"></section>
 <div role="status" data-status></div>
 <div class="actions">
 <button class="button primary" data-start>进一步分析</button></div></section>`;
 host.querySelector('[data-files]')?.addEventListener('click',()=>requestUse({api,flow,delivery,goal:'files'}));
 host.querySelector('[data-code]')?.addEventListener('click',()=>accessDialog({api,esc,source,mode:'qr'}));
 host.querySelector('[data-requery]').onclick=()=>revise();
 host.querySelectorAll('[data-draft]').forEach(b=>b.onclick=()=>revise(o.recovery[b.dataset.draft]));
 host.querySelector('[data-special]').onclick=()=>accessDialog({api,esc,source,mode:'request',countAvailable:g.source_count});
 host.querySelectorAll('[data-apply]').forEach(b=>{
  const choice=options[b.dataset.apply];
  b.onclick=()=>choice.pending?progress():requestUse({api,flow,delivery,goal:choice.action,onSent:()=>{
   choice.pending=true;b.textContent=choice.label+' · 查看审批进度';
  }});
 });
 const requestProduct=product?b=>product.pending?progress():requestUse({api,flow,delivery,goal:'product',onSent:()=>{
  product.pending=true;b.textContent='查看下载审批进度';
 }}):null;
 mountWorkbench(host.querySelector('.sb-work'),{delivery,source,api,esc,analyze,requestProduct,save:save||(()=>research({api,esc,source})),resume});
}
