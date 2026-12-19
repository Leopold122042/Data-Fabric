import {init,$,esc,message} from './ui.js?v=0.1.28';
import {removed,erase} from '/static/shared/history.js';
let data,tab=location.hash==='#requests'?'requests':'fields',level=0;
const tabs={fields:'字段分级',review:'待复核',tables:'逻辑表',policy:'交付策略',tokens:'令牌管理',requests:'专项申请',audit:'审计记录'};
const date=t=>new Date(t).toLocaleString('zh-CN',{hour12:false});
const btn=(a,text)=>`<button class="mf-button" data-a="${a}">${text}</button>`;
const grade=n=>`<b class="g g${n}">L${n} ${esc(data.labels[n])}</b>`;
async function call(action,body={}){
 const r=await fetch('/api/admin/data-access/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const v=await r.json();if(!r.ok)throw Error(v.error||'操作失败');return v;
}
async function load(){
 try{data=await call('center');const hidden=await removed();
 for(const k of ['requests','tokens'])data[k]=data[k].filter(r=>!hidden.has('admin_'+k+':'+r.id));
 paint()}catch(e){message(e.message,true)}
}
function paint(){
 const q=$('#search').value.trim().toLowerCase(),all=data.fields;
 const pending=all.filter(r=>r.review);
 $('#subtabs').innerHTML=Object.entries(tabs).map(([k,v])=>`<button class="mf-button ${tab===k?'mf-button-primary':''}" data-tab="${k}">${v}${k==='review'?' '+pending.length:k==='requests'?' '+data.requests.filter(r=>r.status==='待复核'&&Date.parse(r.expires)>Date.now()).length:''}</button>`).join('');
 const entries=tab==='review'?pending:tab==='policy'?[1,2,3,4,5].map(level=>({level})):data[tab];
 const rows=entries.filter(r=>(!level||r.level===level)&&(!q||JSON.stringify(r).toLowerCase().includes(q)));
 const heads={tables:['来源','逻辑表','最高等级','最低分级（不降低字段本身等级）'],policy:['等级','默认交付','权限边界','允许使用的方式'],requests:['申请人','交付','研究用途','处理状态','操作'],tokens:['编号','账号','类型','分级','剩余次数','有效至','操作'],audit:['时间','账号','对象','事件']};
 const titles=heads[tab]||['来源 / 表','字段','规则依据','模型建议','当前等级','操作'];
 const td=v=>`<td>${esc(v)}</td>`;
 function cells(r){
  const g=`<td>${grade(r.level)}</td>`;
  if(tab==='tables')return td(r.source)+td(r.table)+g+'<td>'+['sourceFloor','tableFloor'].map(k=>'<label>'+(k==='sourceFloor'?'来源':'本表')+'最低 <select data-floor="'+k+'">'+[1,2,3,4,5].map(n=>'<option value="'+n+'" '+(r[k].level===n?'selected':'')+'>L'+n+'</option>').join('')+'</select></label> '+btn(k,'保存')+' ').join('')+'</td>';
  if(tab==='policy')return g+td(data.routes[r.level])+td(['','按来源许可分享，匿名下载仅限已开放服务','登录核验，下载遵循交付授权','掩码预览、沙箱及计算令牌','明细需单独授权，汇总按产品权限交付','只展示资源说明，需专项复核'][r.level])+
   '<td>'+[['minimum','最小分组'],['total','总量等级'],['grouped','分组等级']].map(([k,title])=>'<label style="display:inline-block;margin:4px">'+title+' <input type="number" style="width:6em" data-product="'+k+'" min="'+(k==='minimum'?[0,0,0,5,10,20][r.level]:k==='total'?[0,1,2,2,2,3][r.level]:[0,1,2,3,3,4][r.level])+'" max="'+(k==='minimum'?100000:5)+'" value="'+data.policies[r.level].products[k]+'"></label>').join('')+'<br>'+Object.entries(data.policies[r.level].flags).map(([k,v])=>`<label><input type="checkbox" data-switch="${k}" ${v?'checked':''} ${r.level===5?'disabled':''}>${({qr:'扫码',download:'明细下载',product:'汇总产品下载',token:'令牌',sandbox:'沙箱'})[k]}</label> `).join('')+btn('policy','保存')+'</td>';
  if(tab==='audit')return [date(r.time),r.actor,r.id,r.reason].map(td).join('');
  if(tab==='requests')return [r.owner,r.delivery,(r.service|| (r.count_requested?'单次计数':'咨询'))+' · '+r.reason,(Date.parse(r.expires)<=Date.now()&&['待复核','已批准','已批准单次计数'].includes(r.status)?'已过期':r.status)+' '+(r.reply||'')+(r.kind==='plan'?' · '+date(r.expires)+' 到期':r.kind?' · '+r.selected.join('、')+' · 剩余 '+r.remaining+' 次 · '+date(r.expires)+' 到期':'')].map(td).join('')+'<td>'+(Date.parse(r.expires)<=Date.now()?'':r.status==='待复核'?btn('reply',r.kind||r.count_requested?'审批':'回复'):['已批准','已批准单次计数'].includes(r.status)?btn('withdraw','撤销'):'')+btn('log','记录')+(r.status!=='待复核'||Date.parse(r.expires)<=Date.now()?btn('erase','删除记录'):'')+'</td>';
  if(tab==='tokens')return td(r.id.slice(0,10))+td(r.owner)+td(({special:'专项',qr:'扫码',read:'读取',compute:'统计',model:'模型'})[r.mode])+g+td(r.remaining)+td(date(r.expires))+'<td>'+btn('history','记录')+(r.revoked||Date.parse(r.expires)<=Date.now()||r.remaining===0?btn('erase','删除记录'):btn('revoke','撤销'))+'</td>';
  return td(r.meta.source+' / '+r.meta.table)+td(r.meta.label+' · '+r.meta.field)+td(r.reason+' · L'+r.base)+td(r.model?'L'+r.model+(r.evidence?' · '+r.evidence:' · 缺少依据'):r.manual?'人工复核':'等待本机模型')+g+'<td>'+btn('grade','调整')+btn('history','记录')+'</td>';
 }
 $('#desk').innerHTML=`<div class="grade-summary">${[1,2,3,4,5].map(n=>`<button data-grade="${n}" aria-pressed="${n===level}">${grade(n)} <strong>${all.filter(r=>r.level===n).length}</strong> 字段</button>`).join('')}</div>
 <div class="grade-table"><table><thead><tr>${titles.map(t=>`<th>${t}</th>`).join('')}</tr></thead><tbody>${rows.map((r,i)=>`<tr data-i="${i}">${cells(r)}</tr>`).join('')}</tbody></table>${rows.length?'':'<p>没有符合条件的记录。</p>'}</div>`;
 message('共 '+rows.length+' 条 · '+all.filter(r=>r.model).length+' 个字段完成本机模型复核 · 点击等级可筛选或取消');
 $('#desk').onclick=async event=>{
  const b=event.target.closest('button');if(!b)return;
  if(b.dataset.grade){level=level===+b.dataset.grade?0:+b.dataset.grade;paint();return}
  const r=rows[+b.closest('tr').dataset.i],a=b.dataset.a,d=$('#grade-dialog');
  try{
   if(a==='erase'){if(await erase('admin_'+tab+':'+r.id))await load();return}
   if(a==='sourceFloor'||a==='tableFloor'){
    const level=Number(b.closest('tr').querySelector('[data-floor="'+a+'"]').value);
    if(a==='erase'){if(await erase('admin_'+tab+':'+r.id))await load();return}
   if(a==='sourceFloor'&&!confirm('此设置作用于 '+r.source+' 的所有逻辑表。确认调整为最低 L'+level+'？'))return;
    await call('floor',{source:r.source,table:a==='tableFloor'?r.table:'',version:r[a].version,level});await load();return;
   }
   if(a==='policy'){
    const flags=Object.fromEntries([...b.closest('tr').querySelectorAll('[data-switch]')].map(c=>[c.dataset.switch,c.checked]));
    const products=Object.fromEntries([...b.closest('tr').querySelectorAll('[data-product]')].map(c=>[c.dataset.product,c.valueAsNumber]));
    await call('policy',{level:r.level,version:data.policies[r.level].version,flags,products});await load();return;
   }
   if(a==='withdraw'){if(confirm('撤销专项权限及关联令牌？')){await call('withdraw',{id:r.id,version:r.version});await load()}return}
   if(a==='history'||a==='log'){
    const h=await call('history',{id:r.id,token:tab==='tokens',request:a==='log'});
    d.innerHTML='<h2>版本记录</h2>'+h.items.map(x=>`<p>${esc(date(x.updated_at))} · ${esc(x.updated_by)} · ${esc(x.change_reason)} ${r.kind==='plan'?'':'· L'+x.level}</p><small>${esc(x.manual||'')}${x.remaining!=null?'剩余 '+x.remaining+' 次':''}</small>`).join('')+btn('close','关闭');
    d.querySelector('button').onclick=()=>d.close();d.showModal();return;
   }
   if(a==='revoke'){if(confirm('立即撤销该访问凭证？')){await call('revoke',{id:r.id});await load()}return}
   d.innerHTML=`<form><h2>${a==='grade'?'调整字段等级':'处理专项申请'}</h2>${a==='grade'?`<p>${esc(r.meta.table+' / '+r.meta.field)} · ${esc(r.reason)}</p><select>${[1,2,3,4,5].map(n=>`<option value="${n}" ${n===r.level?'selected':''}>L${n} ${esc(data.labels[n])}</option>`).join('')}</select>`:`<p>${esc((r.sources||[]).join('、'))} · ${esc((r.fields||[]).join('、'))}</p>${r.kind?`<h3>${esc(r.service)}${r.kind==='plan'?'':' · L'+r.level}</h3><p>申请人 ${esc(r.owner)} · ${esc(r.reason)}</p><p>授权字段 ${esc(r.selected.join('、'))}</p><p>${r.kind==='plan'?'仅批准本方案使用，不含下载，最长 24 小时':('批准后 '+r.minutes+' 分钟内可用 '+r.remaining+' 次')}，最晚至 ${esc(date(r.expires))}</p><select required><option value="">请选择处理结果</option><option value="approve">按上述范围批准</option><option value="deny">拒绝申请</option></select>`:'<p>仅回复说明不会授予明细权限。</p>'}${r.count_requested&&r.status==='待复核'?'<label><input type="checkbox"> 仅批准按原筛选条件统计所有匹配行一次</label>':''}`}<textarea required maxlength="200" placeholder="填写依据或处理说明"></textarea><p role="alert"></p><footer><button type="button" class="mf-button">取消</button><button class="mf-button mf-button-primary">确认</button></footer></form>`;
   d.querySelector('button').onclick=()=>d.close();
   d.querySelector('form').onsubmit=async e=>{e.preventDefault();const note=d.querySelector('textarea').value;
    try{await call(a==='grade'?'change':'review',{id:r.id,version:r.version,approve:d.querySelector('select')?.value==='approve',approve_count:Boolean(d.querySelector('input')?.checked),level:Number(d.querySelector('select')?.value),note,message:note});d.close();await load()}catch(err){d.querySelector('[role=alert]').textContent=err.message}};
   d.showModal();
  }catch(err){message(err.message,true)}
 };
}
if(await init('数据分级中心','规则先行，本机模型按元数据复核。新增和变更字段自动重新判断，冲突保留较高等级。')){
 $('#refresh').onclick=load;$('#search').oninput=()=>data&&paint();
 $('#subtabs').onclick=e=>{if(e.target.dataset.tab){tab=e.target.dataset.tab;level=0;$('#search').value='';paint()}};
 await load();
}
