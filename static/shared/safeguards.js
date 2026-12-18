import {headers,ready} from './access.js?v=0.1.104';

const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const date=v=>new Date(v).toLocaleString('zh-CN');
const states={pending:'待审批',active:'有效',expired:'已到期',revoked:'已撤销',rejected:'已拒绝'};
const events={submission:'提交核验',delivery_commit:'交付核验',delivery:'生成交付',retrieve:'访问核验',approve:'同意',propose:'登记约定',revoke:'撤权',reject:'拒绝',expired:'许可到期',pending:'等待停止回执',contained:'已阻断'};
const button=(key,label,id='')=>`<button type="button" data-act="${key}" data-id="${esc(id)}">${esc(label)}</button>`;
const table=(head,rows)=>rows.length?`<div class="sg-scroll"><table><thead><tr>${head.map(h=>'<th>'+esc(h)+'</th>').join('')}</tr></thead><tbody>${rows.map(r=>'<tr>'+r.map(c=>'<td>'+esc(c)+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`:'<p>暂无记录</p>';
const detail=(label,value)=>`<details><summary>${esc(label)}</summary><pre>${esc(JSON.stringify(value,null,2))}</pre></details>`;
async function request(body,path=''){
 await ready();
 const r=await fetch('/api/portal/safeguards'+path,{method:body?'POST':'GET',headers:headers({'Content-Type':'application/json'}),body:body?JSON.stringify(body):undefined,cache:'no-store'});
 const data=await r.json();
 if(!r.ok||data.error)throw Error(data.error||data.detail||'未能完成请求');
 return data;
}
export async function openSafety(provider=false){
 const root=document.createElement('dialog');
 root.className='sg-center';
 root.innerHTML=`<style>
.sg-center{width:min(1080px,94vw);max-height:90dvh;padding:0;border:1px solid #d7e1ec;border-radius:16px;color:#193349;font:15px/1.65 system-ui;background:#fff;box-sizing:border-box}
.sg-center::backdrop{background:#10283e66}
.sg-center header,.sg-center nav,.sg-center .sg-buttons{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.sg-center header{justify-content:space-between;font-size:20px;padding:16px 24px;border-bottom:1px solid #e2e8ec;position:sticky;top:0;background:white;z-index:2}
.sg-center section{padding:18px 24px 28px}
.sg-center article,.sg-center form{margin:13px 0;border:1px solid #dbe5ec;padding:16px;border-radius:12px;overflow-wrap:anywhere}
.sg-center button,.sg-center input,.sg-center select{font:inherit;color:inherit;border:1px solid #cbd9e2;border-radius:7px;padding:7px 12px;background:#fff;max-width:100%;box-sizing:border-box}
.sg-center button,.sg-center summary{cursor:pointer;color:#075d87}
.sg-center button[aria-pressed=true],.sg-center button[type=submit]{background:#075d87;color:white}
.sg-center button:hover{border-color:#075d87}
.sg-center .sg-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:12px}
.sg-center label{display:grid;gap:4px;min-width:0}
.sg-center .sg-buttons label{display:inline-flex;align-items:center;margin:10px 4px}
.sg-center p{margin:8px 0 12px}.sg-center h3{margin:12px 0 6px;font-size:17px}
.sg-center .sg-scroll{overflow:auto;max-height:45vh}.sg-center table{border-collapse:collapse;width:100%;text-align:left}
.sg-center td,.sg-center th{padding:10px;border-bottom:1px solid #e6ecef;white-space:nowrap}
.sg-center th{background:#f2f7fa;position:sticky;top:0}
.sg-center pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f6f9fb;padding:12px}
.sg-center [role=alert]{color:#ad3d25}
</style><header><b>${provider?'提供方许可':'安全保障中心'}</b><div class="sg-buttons">${button('refresh','刷新')}${button('close','关闭')}</div></header><section><nav></nav><p role="alert"></p><div id="sg-body">正在核对来源与授权…</div></section>`;
 document.body.append(root);root.showModal();
 root.onclose=()=>root.remove();
 const q=s=>root.querySelector(s),host=q('#sg-body');
 let data,tab=provider?'terms':'home',demo=null,busy=false;
 const tabs={home:'安全总览',terms:'来源约定',links:'安全血缘',risk:'风险处置',audit:'全链路审计',demo:'三机构演示'};
 const names=items=>items.map(k=>data.actions[k]||k).join('、');
 const err=message=>{q('[role=alert]').textContent=message;if(message)root.scrollTop=0};
 function render(){
  const admin=data.admin&&!provider;
  if(!admin)tab='terms';
  q('nav').innerHTML=admin?Object.entries(tabs).map(([k,v])=>button(k,v).replace('data-act=',`aria-pressed="${k===tab}" data-act=`)).join(''):'';
  const t=data.terms;
  if(tab==='home'){
   host.innerHTML=`<div class="sg-grid">${[['有效约定',t.filter(r=>r.state==='active').length],['待审批',t.filter(r=>r.state==='pending').length],['受约束授权',data.flows.length],['待核实停止',data.incidents.filter(r=>r.state==='pending').length]].map(([k,v])=>`<article>${k}<h2>${v}</h2></article>`).join('')}</div>
   <h3>分级与交付</h3><p>当前平台继续执行字段分级和账号权限。多来源按共同允许的用途、操作和最早到期时间执行。汇总降级不会扩大授权。</p>
   <p>未登记来源继续执行原有平台规则。来源版本由提供方登记，更新许可需重新发起查询。</p>
   ${table(['来源','版本','提供方','状态','最小分组','到期'],t.map(r=>[r.id,r.edition,r.provider,states[r.state],r.minimum,date(r.expires)]))}`;
  }else if(tab==='terms'){
   host.innerHTML=(admin?`<details><summary>登记新约定</summary><form>
    <div class="sg-grid"><label>来源<select required name="source">${data.sources.map(s=>`<option value="${esc(s.id)}">${esc(s.name)} · ${esc(s.id)}</option>`).join('')}</select></label>
    <label>来源版本<input required name="edition" placeholder="提供方发布版本"></label>
    <label>提供方审批账号<input required name="provider"></label>
    <label>使用账号（逗号分隔）<input required name="subjects"></label>
    <label>用途（与任务用途完全匹配）<input required name="purposes" list="sg-purposes" placeholder="多项用逗号分隔"></label>
    <datalist id="sg-purposes">${data.purposes.map(v=>`<option value="${esc(v)}"></option>`).join('')}</datalist>
    <label>有效至<input required type="datetime-local" name="expires"></label>
    <label>最小分组数<input required type="number" name="minimum" value="5" min="1" max="100000"></label></div>
    <div class="sg-buttons">${Object.entries(data.actions).map(([k,v])=>`<label><input type="checkbox" name="actions" value="${esc(k)}" ${k==='compute'?'checked':''}>${esc(v)}</label>`).join('')}</div>
    <p>登记后该来源立即受限，审批通过前暂停使用。已有结果须重新查询。审批人在用户总览的「提供方许可」中操作。</p><button type="submit">提交提供方审批</button></form></details>`:'')+
   (t.map(r=>`<article><b>${esc(r.id)} · ${esc(r.edition)} · ${states[r.state]}</b><p>审批人 ${esc(r.provider)}　使用人 ${esc(r.subjects.join('、'))}<br>用途 ${esc(r.purposes.join('、'))}　截至 ${date(r.expires)}<br>${esc(names(r.actions))}　最小分组 ${r.minimum}</p><div class="sg-buttons">${r.state==='pending'&&r.provider===data.viewer?button('approve','同意',r.id)+button('reject','拒绝',r.id):''}${r.state==='active'?button('revoke','撤销许可',r.id):''}</div></article>`).join('')||'<p>暂无来源约定。</p>');
  }else if(tab==='links'){
   host.innerHTML='<h3>从来源追至交付</h3><input id="sg-search" placeholder="来源、账号、任务或交付编号"><div id="sg-lines"></div>';
   const filter=()=>{q('#sg-lines').innerHTML=[...data.flows,...data.products].filter(r=>JSON.stringify(r).toLowerCase().includes(q('#sg-search').value.toLowerCase())).map(r=>`<article><b>${esc((r.protection.sources||[r.source]).join(' + '))} → ${esc(r.plan||r.id)} → ${esc(r.actor||r.owner)}</b><p>${esc(r.protection.purpose)} · ${esc(r.state)} · ${date(r.protection.expires)}</p>${table(['任务','执行状态','交付编号','派生记录数'],(r.jobs||[]).map(j=>[j.id,j.state,j.delivery||'未交付',j.derived.length]))}${detail('字段版本、任务及交付路径',r)}</article>`).join('')||'<p>暂无符合条件的受控任务。</p>'};
   q('#sg-search').oninput=filter;filter();
  }else if(tab==='risk'){
   host.innerHTML='<p>刷新会重新核对状态。已下载文件需接收方另行处置，本地回执仅证明本地工作线程已退出。</p>'+ (data.incidents.map(r=>`<article><b>${esc(r.sources.join('、'))} · ${r.state==='pending'?'已阻断，等待停止回执':'已阻断'}</b><p>${esc(r.reason)} · ${esc(r.owner)}</p>${detail('受影响交付与节点回执',r)}</article>`).join('')||'<p>暂无风险事件。</p>');
  }else if(tab==='audit'){
   host.innerHTML=`<h3>审计链${data.valid?'校验通过':'校验异常，请核查'}</h3>`+data.events.map(e=>detail(date(e.at)+' · '+e.actor+' · '+(events[e.action]||e.action),e.details)).join('');
  }else{
   host.innerHTML=`<h3>空气质量与就诊情况 · 隔离演示</h3>
   <p>A 提供人口分区，B 提供环境监测，C 提供就诊记录。用合成编号关联 A 和 C，再按地区匹配 B。仅限科研，最小分组 10 人，禁止下载。</p>
   <div class="sg-buttons">${button('start','生成合成数据与产品')}${demo&&!demo.revoked?button('use','调用 P1 凭证')+button('stop','撤销 C 并核对停止回执'):''}</div>
   ${demo?`<article><b>P1 · 三区联合统计 · ${demo.revoked?'已冻结':'仅科研'}</b><p>关联后按敏感明细保护。人数、就诊人数和未就诊人数均须达到 10 人，北区已隐藏。汇总结果仍限科研使用。</p>${demo.revoked?'原凭证复测结果　'+(demo.blocked?'已拒绝':'异常，请检查'):table(['地区','PM2.5 均值','人数','有就诊记录人数'],demo.rows)}${demo.used&&!demo.revoked?'<p>凭证调用成功</p>':''}</article>
   <article><b>P2 · 仅使用 B</b><p>各站点 PM2.5 均值 ${esc(demo.control)} µg/m³，仍可使用。</p></article>
   ${demo.receipts?table(['本地刷新节点','停止回执'],Object.entries(demo.receipts).map(([k,v])=>[k,v?date(v):'尚未收到'])):''}`:''}`;
  }
 }
 async function refresh(){data=await request();render()}
 async function run(fn){
  if(busy)return;
  busy=true;err('');
  try{await fn()}catch(e){err(e.message)}finally{busy=false}
 }
 root.onsubmit=e=>{
  e.preventDefault();
  const f=new FormData(e.target),b=Object.fromEntries(f);
  if(!confirm('登记后该来源会立即受限，并影响已有任务和交付。确认登记？'))return;
  run(async()=>{
   for(const key of ['subjects','purposes'])b[key]=b[key].split(/[,，]/).map(s=>s.trim()).filter(Boolean);
   await request({...b,op:'propose',version:data.terms.find(t=>t.id===b.source)?.version||0,expires:new Date(b.expires).toISOString(),minimum:Number(b.minimum),actions:f.getAll('actions')});
   await refresh();
  });
 };
 root.onclick=e=>{
  const b=e.target.closest('[data-act]');if(!b)return;
  const op=b.dataset.act,id=b.dataset.id;
  if(op==='close'){root.close();return}
  run(async()=>{
   if(Object.hasOwn(tabs,op)){tab=op;await refresh();return}
   if(op==='refresh'){await refresh();return}
   if(['start','use','stop'].includes(op)){
    const result=await request({op:op==='stop'?'revoke':op,id:demo?.id,token:demo?.token},'/exercise');
    if(op==='start')demo=result;
    else Object.assign(demo,result,op==='stop'?{revoked:true,token:null,rows:[]}:{used:true});
    render();return;
   }
   if(!confirm('确认对 '+id+' 执行「'+b.textContent+'」？'))return;
   await request({source:id,op,version:data.terms.find(r=>r.id===id).version});
   await refresh();
  });
 };
 await run(refresh);
}
