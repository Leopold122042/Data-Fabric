const esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const option=(k,v)=>'<option value="'+esc(k)+'">'+esc(v)+'</option>';
const modes={open:'开放使用',controlled:'受控使用',database:'严格库内',compute:'仅计算',deny:'禁止使用',sandbox:'仅源端沙箱',protected:'沙箱数据 · 可计算，明细需审批'};
const labels={rows:'记录数',valid:'非空数',missing:'缺失数',coverage:'完整率 %',mean:'均值',mae:'星期模型 MAE',baseline_mae:'均值基线 MAE',days:'训练及验证天数',as_of:'最后观测日'};
function report(j){
 const p=j.plan,r=j.result;
 const forecast=p.op==='forecast';
 const title=k=>labels[k]||new Date(Date.parse(r.as_of)+86400000*Number(k.slice(3))).toISOString().slice(0,10);
 return `<article><strong>${esc(p.algorithm)} · v${j.version}</strong><p>${esc(p.source+' / '+p.table+' · '+p.location)} · ${esc(new Date(j.updated_at).toLocaleString())}</p>
 <p>${esc(p.recipe)}</p>${forecast?'<p>模拟数据 · 已采用'+(r.mae<r.baseline_mae?'星期模型':'均值基线')+'，预测单位为就诊记录数，仅供方法演示。</p>':''}
 <div class="sr-metrics">${Object.entries(r).map(([k,v])=>`<section>${esc(title(k))}<b>${esc(v??'无有效值')}</b></section>`).join('')}</div>
 <details><summary>数据血缘与任务编号</summary><p>${esc(p.fields.join('、'))} → ${esc(p.algorithm)} → 结果审核</p>${esc(j.id)}</details></article>`;
}
export async function launch(admin,goal=''){
 const d=document.createElement('dialog');
 d.id='resident-dialog';
 d.innerHTML=`<style>
 #resident-dialog{width:min(800px,94vw);max-height:88vh;box-sizing:border-box;padding:26px;border:0;border-radius:18px;background:white;color:#193447;line-height:1.65;font:15px/1.65 system-ui;margin:auto;overflow:auto}
 #resident-dialog::backdrop{background:#12273866}
 #resident-dialog h2{margin:0 0 16px;font-size:22px}
 #resident-dialog p{color:#506876;margin:8px 0}
 #resident-dialog select,#resident-dialog textarea{display:block;box-sizing:border-box;width:100%;font:inherit;padding:8px;border:1px solid #cedee3;border-radius:8px;margin:5px 0 12px}
 #resident-dialog button{border:1px solid #c9dcdd;border-radius:8px;background:white;color:#155958;padding:8px 15px;cursor:pointer;margin:6px 6px 6px 0}
 #resident-dialog button.primary{background:#096e64;color:white}
 #resident-dialog button:disabled{opacity:.55}
 #resident-dialog article{border:1px solid #d6e2e6;padding:16px;border-radius:12px;margin:15px 0;overflow-wrap:anywhere}
 #resident-dialog summary{cursor:pointer;color:#096e64}
 #resident-dialog .sr-metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:9px;margin:12px 0}
 #resident-dialog section{padding:12px;background:#edf7f5;border-radius:10px;color:#446963}
 #resident-dialog b{font-size:18px;display:block;color:#135c56}
 </style><button style="float:right" data-close>关闭</button><h2>${admin?'沙箱与出库策略':'源端计算与科研沙箱'}</h2>
 <div data-status role="status">正在核验权限…</div><div data-body></div><div data-output></div>`;
 document.body.append(d);d.showModal();
 const $=s=>d.querySelector(s),body=$('[data-body]'),out=$('[data-output]'),status=$('[data-status]');
 $('[data-close]').onclick=()=>d.close();d.onclose=()=>d.remove();
 async function call(action,b={}){
  const res=await fetch(admin?'/api/admin/residency':'/api/portal/resident/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});
  const data=await res.json();if(!res.ok)throw Error(data.error||'请求未完成');return data;
 }
 async function busy(fn){
  body.inert=out.inert=true;status.textContent='正在处理…';
  try{await fn();status.textContent=''}catch(e){status.textContent=e.message}
  finally{body.inert=out.inert=false}
 }
 async function load(pre=''){
  const a=await call('list'),rows=Object.entries(a.resources);
  const sources=rows.filter(([,r])=>r.kind==='source');
  if(!sources.length){body.textContent='没有可用的数据来源，请检查目录权限。';return}
  body.innerHTML='<label>数据来源<select id="sr-source">'+sources.map(([k,r])=>option(r.source,r.name)).join('')+'</select></label>'+
  (admin?'<label>资源<select id="sr-key"></select></label><label>使用模式<select id="sr-op">'+Object.entries(modes).map(([k,v])=>option(k,v)).join('')+'</select></label><section id="sr-protected" hidden></section><p>父级限制始终有效。开放保留原权限，受控额外限制下载、二维码和令牌交付。限制类模式阻止普通明细交付，包括管理员。已导出的历史文件无法收回。</p>':
  '<label>计算方法<select id="sr-op">'+option('auto','让本机大模型选择')+Object.entries(a.ops).map(([k,v])=>option(k,v)).join('')+'</select></label><textarea id="sr-goal" placeholder="例如，预测未来七天呼吸系统就诊量"></textarea><select aria-label="计算资源" id="sr-key"></select><label><input type="checkbox" id="sr-daily"> 每24小时更新产品</label>')+
  '<p id="sr-note"></p><button class="primary" id="sr-go">'+(admin?'保存策略':'生成方案')+'</button><div id="sr-list"></div>';
  const src=$('#sr-source'),key=$('#sr-key'),op=$('#sr-op');
  if(pre)src.value=pre;
  if(!admin)$('#sr-goal').value=goal;
  function note(){
   out.replaceChildren();
   const r=a.resources[key.value];
   if(admin&&r){
    op.value=r.mode;
    const panel=$('#sr-protected');
    const cols=rows.filter(([,x])=>x.parent===key.value&&x.kind==='field').map(([,x])=>x.column);
    panel.innerHTML='<label>最小独立主体数 <input type="number" min="5" id="sr-min" value="'+(r.minimum||5)+'"></label><p><label><input type="checkbox" id="sr-review" '+(r.review===false?'':'checked')+'> 允许逐项申请查看或下载</label></p>'+
     (r.kind==='table'?'<label>主体标识<select id="sr-person">'+option('','不自动交付')+cols.map(x=>option(x,x)).join('')+'</select></label>固定分组（仅勾选可公开的类别，最多四列）<div>'+cols.map(x=>'<label><input type="checkbox" data-dim value="'+esc(x)+'" '+(r.dimensions?.includes(x)?'checked':'')+'>'+esc(x)+'</label> ').join('')+'</div>':'在具体表上设置主体标识和固定分组后，可自动交付安全计数。');
    if($('#sr-person'))$('#sr-person').value=r.subject||'';
    op.onchange=()=>panel.hidden=op.value!=='protected';
    op.onchange();
   }
   $('#sr-note').textContent=!admin&&op.value==='auto'?'只发送可见目录和需求文字，确认方案后才执行。':r?'本级至来源的策略 · '+r.modes.map(x=>modes[x]).join(' / '):'无适用资源';
  }
  function populate(){
   key.innerHTML=rows.filter(([,r])=>r.source===src.value&&(admin||r.kind===(['forecast','count'].includes(op.value)?'table':'field'))).map(([k,r])=>option(k,r.name)).join('');
   if(!admin){key.style.display=op.value==='auto'?'none':'block';$('#sr-goal').style.display=op.value==='auto'?'block':'none'}
   note();
  }
  src.onchange=populate;key.onchange=note;
  if(!admin){op.onchange=populate;$('#sr-goal').oninput=()=>out.replaceChildren();$('#sr-daily').onchange=()=>out.replaceChildren()}
  populate();
  $('#sr-go').onclick=()=>busy(async()=>{
   if(admin){
    const r=a.resources[key.value];if(!r||!confirm(r.name+' → '+modes[op.value]+'？'))return;
    await call('',{key:key.value,mode:op.value,version:r.version,minimum:Number($('#sr-min').value),review:$('#sr-review').checked,subject:$('#sr-person')?.value||'',dimensions:[...body.querySelectorAll('[data-dim]:checked')].map(x=>x.value)});await load(src.value);out.textContent='已保存';return
   }
   const j=await call('plan',{key:key.value,op:op.value,source:src.value,goal:$('#sr-goal').value,daily:$('#sr-daily').checked});
   const p=j.plan;
   out.innerHTML=`<article><b>${esc(p.algorithm)} · ${esc(p.location)}</b><p>${esc(p.source+' / '+p.table)} · ${esc(p.fields.join('、'))}</p><p>${esc(p.recipe)}</p><p>核验权限 → 源端执行 → 审核汇总值 → 保存产品版本 · ${j.daily?'每日更新':'仅一次'}</p><button class="primary">确认并执行</button></article>`;
   out.querySelector('button').onclick=()=>execute(j);
   out.scrollIntoView({block:'nearest'});
  });
  function execute(j){busy(async()=>{const result=await call('execute',{id:j.id,version:j.version,confirmed:true});await load(src.value);out.innerHTML=report(result);out.scrollIntoView({block:'nearest'})})}
  const list=$('#sr-list');
  if(admin){
   list.onclick=e=>{
    const el=e.target.closest('[data-review]');if(!el)return;
    const item=a.requests[el.dataset.review];
    if(confirm(el.textContent+' · '+item.owner+' · '+item.fields.join('、')+'？'))busy(async()=>{
     await call('',{request:item.id,version:item.version,decision:el.dataset.decision});await load(src.value)
    })
   };
   list.innerHTML='<h3>沙箱专项审批</h3>'+a.requests.map((item,i)=>{
    const actions=item.status==='待审批'?['已批准','已拒绝']:item.status==='已批准'?['已撤销']:[];
    return '<article><b>'+esc(item.owner)+' · '+(item.channel==='preview'?'在线查看前 200 条':'下载完整文件')+' · '+esc(item.status)+'</b><p>'+esc(item.job+' / '+item.key+' · '+item.operation)+'<br>'+esc(item.sources.join('、')+' · 输入字段 '+item.fields.join('、'))+'</p><p>用途 · '+esc(item.purpose)+'</p><small>批准后最长 24 小时，且不超过结果有效期</small><div>'+actions.map(x=>'<button data-review="'+i+'" data-decision="'+x+'">'+x.slice(1)+'</button>').join('')+'</div></article>'
   }).join('')+'<h3>最近源端任务</h3>'+a.audit.map(j=>'<p>'+esc([j.at,j.owner,j.plan.table,j.plan.algorithm,j.status].join(' · '))+'</p>').join('');return}
  list.innerHTML='<details><summary>我的源端产品（'+a.products.length+'）</summary>'+a.products.map((j,i)=>report(j)+`<button data-run="${i}">按原方案刷新</button><button data-history="${i}">历史版本</button>${j.daily?`<button data-stop="${i}">停止更新</button>`:j.paused?'已暂停，请重新规划':''}`).join('')+'</details>';
  list.onclick=e=>{
   const x=e.target.dataset;
   if(x.run&&confirm('确认按原方案重新计算？'))execute(a.products[x.run]);
   if(x.history||x.stop)busy(async()=>{
    const j=a.products[x.history||x.stop],r=await call(x.history?'history':'pause',{id:j.id,version:j.version});
    if(x.stop)await load(src.value);else{out.innerHTML=r.items.map(report).join('');out.scrollIntoView({block:'start'})}
   })
  };
 }
 await busy(()=>load());
}
