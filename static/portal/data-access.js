const labels={special:'专项令牌',read:'数据读取',compute:'统计计算',model:'回归模型',qr:'扫码访问'};
const date=v=>new Date(v).toLocaleString('zh-CN',{hour12:false});
export function accessDialog({api,esc,source,mode,project,countAvailable=false}){
 const dialog=document.createElement('dialog');
 dialog.className='research-dialog';
 dialog.innerHTML=`<header><strong>${mode==='request'?'申请专项使用':mode==='qr'?'扫码访问':mode?'签发数据令牌':'访问凭证与申请'}</strong><button class="button small">关闭</button></header><section></section><p role="alert"></p>`;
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
  const choices={...o.choices,...(countAvailable?{count:'单次源端计数'}:{}),note:'其他需求 · 仅咨询'};
  main.innerHTML='<label>申请方式<select id="kind">'+Object.entries(choices).map(([k,v])=>'<option value="'+k+'">'+esc(v)+'</option>').join('')+'</select></label><div id="scope"></div>'+
   '<div class="rs-fields" id="limits"><label>批准后有效分钟<input type="number" min="1" max="1440" value="15"></label><label>使用次数<input type="number" min="1" max="100" value="1"></label></div>'+
   '<p>仅限本次交付，最晚至 '+esc(date(o.expires))+'。需其他管理员批准。</p><label>研究用途<textarea maxlength="300" rows="3" placeholder="说明研究目标和需要这些字段的原因"></textarea></label><button class="button primary">提交申请</button>';
  const kind=get('#kind'),scope=get('#scope');
  let selection;
  function draw(){
   const k=kind.value;
   get('#limits').style.display=['count','note'].includes(k)?'none':'';
   scope.innerHTML='<p>'+({count:'按原筛选统计全部匹配行，忽略预览条数。',note:'管理员可回复说明，此选项不签发权限。',view:'仅展示选定字段。',dataset:'下载原交付中选定的列，格式为 JSON。',compute:'按指定方法和字段运行一次消耗一次授权。',sandbox:'在专项沙箱中使用所选字段，自主选择可用分析方法。',token:'仅允许指定的读取或计算操作，令牌只显示一次。'})[k]+'</p>';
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
   dialog.querySelector('strong').textContent='申请已提交 · 我的访问凭证';await list();
  });
 }
 async function exercise(q,args={}){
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
   output.innerHTML='<p>共 '+r.rows.length+' 行</p><table><thead>'+row(r.columns)+'</thead><tbody>'+r.rows.map(row).join('')+'</tbody></table>';
  }else{
   const pre=document.createElement('pre');pre.style.whiteSpace='pre-wrap';
   const {project,action,method,...data}=r;
   pre.textContent=JSON.stringify(data,null,2);output.append(pre);
  }
 }
 function requestCard(q){
  const expired=Date.parse(q.expires)<=Date.now(),active=!expired&&q.status==='已批准'&&!q.issued;
  const label={sandbox:'打开专项沙箱',compute:'运行计算',dataset:'下载数据集',view:'查看字段',token:'领取令牌'}[q.kind];
  return '<article><div><b>'+esc(q.service||(q.count_requested?'源端计数':'咨询'))+' · '+esc(expired&&['待复核','已批准','已批准单次计数'].includes(q.status)?'已过期':q.status)+'</b><p>'+esc(q.reason)+'</p><small>'+esc((q.selected||[]).join('、'))+' '+(q.remaining!=null?'剩余 '+q.remaining+' 次 · ':'')+esc(date(q.expires))+' 到期<br>'+esc(q.reply||q.id)+'</small>'+
   (active?'<button class="button small" data-use="'+esc(q.id)+'">'+label+'</button>':q.issued?' · 已领取':'')+
   (!expired&&q.status==='已批准单次计数'?'<button class="button small" data-count="'+esc(q.id)+'">运行一次源端计数</button>':'')+'</div></article>';
 }
 async function list(){
  const r=await call('list');
  main.innerHTML=`<h3>我的访问凭证</h3>${r.items.reverse().map((t,i)=>{
   const active=!t.revoked&&t.remaining>0&&Date.parse(t.expires)>Date.now();
   return `<article><div><b>L${t.level} · ${esc(labels[t.mode])} · ${esc(t.id.slice(0,8))}</b><small>${esc(t.project||'')} · ${t.revoked?'已撤销':active?'剩余 '+t.remaining+' 次':'已失效'}<br>到期 ${esc(date(t.expires))}</small></div>${active?`<button class="button small" data-revoke="${i}">撤销</button>`:''}</article>`;
  }).join('')||'<p>暂未签发凭证。</p>'}
  <h3>专项使用申请</h3>${r.requests.reverse().map(requestCard).join('')||'<p>暂无申请。</p>'}`;
  main.querySelectorAll('[data-use]').forEach(b=>b.onclick=()=>safe(()=>exercise(r.requests.find(q=>q.id===b.dataset.use))));
  main.querySelectorAll('[data-count]').forEach(b=>b.onclick=()=>safe(async()=>{
   const result=await call('source-count',{id:b.dataset.count});
   b.replaceWith(document.createTextNode(result.suppressed?'未达到最小分组要求，已隐藏。':'符合条件的记录数为 '+result.count+'，本次授权已使用。'));
  }));
  main.querySelectorAll('[data-revoke]').forEach(b=>b.onclick=()=>safe(async()=>{await call('revoke',{id:r.items[b.dataset.revoke].id});await list()}));
 }
 if(!mode)return safe(list);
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

export function overview({host,delivery,flow,api,esc,research,analyze}){
 const g=delivery.grading,o=delivery.overview,source={flow:flow.id,delivery:delivery.delivery_id};
 host.innerHTML=`<section class="panel result-panel analysis-overview"><div class="result-head"><h2>数据集总览</h2><strong class="dg-tag dg-${g.level}">L${g.level} · ${esc(g.label)}</strong></div>
 <p>${esc(g.reasons.join(' · ')||g.route)}。${delivery.can_research?'可分析数据并获取汇总产品，原始明细不可见。':'当前交付不显示原始明细。'} ${esc(o.notice||"少于 5 条的分组不展示。")}</p>
 <div class="dg-stats">${o.rows===null?'':`<div><b>${o.rows}</b>记录数</div>`}<div><b>${o.fields.length}</b>字段数</div>${o.completeness===null?'':`<div><b>${o.completeness}%</b>非空单元格</div>`}</div>
 <p>来源 ${esc(g.sources.join('、')||'已登记服务')} · 有效至 ${esc(date(delivery.expires_at))}</p>
 <details class="details"><summary>字段结构${o.preview?'与掩码预览':''}</summary><div style="overflow:auto"><table><thead><tr><th>字段</th><th>类型</th><th>缺失数</th>${(o.preview||[]).map((_,i)=>`<th>样例 ${i+1}</th>`).join('')}</tr></thead><tbody>${o.schema.map((v,i)=>`<tr><td>${esc(v.name)}</td><td>${esc(v.type)}</td><td>${v.missing??'—'}</td>${(o.preview||[]).map(row=>`<td>${esc(row[i])}</td>`).join('')}</tr>`).join('')}</tbody></table></div></details>
 <p data-stage hidden role="status"></p>
 <div class="actions">${delivery.can_research?'<button class="button primary" data-quality>构建高质量数据集</button><button class="button" data-process>进一步分析</button>':''}${g.channels.qr?'<button class="button" data-code>访问二维码</button>':''}<button class="button" data-files>下载 ▾</button><button class="button" data-request>权限说明与申请</button></div>
 ${o.access?.choices?.length?'<p>可申请 · '+esc(o.access.choices.map(v=>v.label).join('、'))+'</p>':''}</section>`;

 const open=async mode=>{
  const {sandbox}=await import('./sandbox.js?v=135');
  sandbox({api,esc,source,analyze,mode,onChange:label=>{
   const stage=host.querySelector('[data-stage]');
   if(stage){stage.hidden=!label;stage.textContent='当前处理版本 · '+label+'。上方为原查询总览。'}
  },save:()=>research({api,esc,source}),permissions:()=>permissionDialog({api,esc,source,delivery})});
 };
 host.querySelector('[data-process]')?.addEventListener('click',()=>open('analysis'));
 host.querySelector('[data-quality]')?.addEventListener('click',()=>open('quality'));
 host.querySelector('[data-files]').onclick=()=>delivery.can_research?open('files'):permissionDialog({api,esc,source,delivery});

 host.querySelector('[data-code]')?.addEventListener('click',()=>accessDialog({api,esc,source,mode:'qr'}));
 host.querySelector('[data-request]').onclick=()=>permissionDialog({api,esc,source,delivery});
}

function permissionDialog({api,esc,source,delivery}){
 const d=document.createElement('dialog');
 const {choices=[],notes=[]}=delivery.overview.access||{};
 d.className='research-dialog';
 d.innerHTML=`<header><strong>权限说明与申请</strong><button class="button small">关闭</button></header>
 <section><p>当前可查看数据总览${delivery.can_research?'、进一步分析':''}，无法直接查看本次明细。</p>
 ${notes.map(n=>'<p>'+esc(n)+'</p>').join('')}
 ${choices.length?`<form><label>待申请权限<select>${choices.map((v,i)=>'<option value="'+i+'">'+esc(v.label)+'</option>').join('')}</select></label>
 <div data-gap></div><label>使用期限（天）<input type="number" value="7" min="1" max="3650" required></label>
 <label>申请用途<textarea required maxlength="300" placeholder="说明要完成的工作"></textarea></label>
 <button class="button primary">提交权限申请</button></form>`:''}
 <p role="status"></p><button class="button small" data-special>${delivery.grading.source_count?'申请源端计数或其他专项用途':'其他用途 · 单次交付申请'}</button></section>`;
 document.body.append(d);
 d.onclose=()=>d.remove();
 const get=q=>d.querySelector(q);
 get('header button').onclick=()=>d.close();
 get('[data-special]').onclick=()=>{
  d.close();
  accessDialog({api,esc,source,mode:'request',countAvailable:delivery.grading.source_count});
 };
 d.showModal();
 if(!choices.length)return;
 const form=get('form'),select=get('select'),status=get('[role=status]');
 select.onchange=()=>{
  const v=choices[select.value];
  get('[data-gap]').innerHTML=`<p>缺少授权 · <strong>${esc(v.label)}</strong>。${esc(v.effect)}</p>
   <details open><summary>申请范围（${v.names.length} 项）</summary><ul style="max-height:10rem;overflow:auto;overflow-wrap:anywhere">${v.names.map(n=>'<li>'+esc(n)+'</li>').join('')}</ul></details>
   <p>同时包含资源发现和数据总览。审批后仍按数据分级和交付策略执行。</p>`;
 };
 select.onchange();
 form.onsubmit=async e=>{
  e.preventDefault();
  const v=choices[select.value];
  form.inert=true;
  try{
   await api('/api/portal/permissions/apply',{flow:source.flow,resources:v.resources,actions:['discover','overview',v.action],days:Number(get('input').value),reason:get('textarea').value.trim()});
   form.remove();
   status.textContent=v.label+'申请已提交。可在「我的权限」查看进度，批准后重新打开查询结果。';
  }catch(err){status.textContent=err.message;form.inert=false}
 };
}
