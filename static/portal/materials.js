const esc=v=>String(v??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
function cell(value){
 if(value==null)return '<small>—</small>'
 if(typeof value!=='object')return esc(value)
 const entries=Object.entries(value)
 return '<details><summary>'+entries.length+' 项</summary>'+entries.map(([k,v])=>'<div>'+esc(k)+' · '+cell(v)+'</div>').join('')+'</details>'
}
async function call(op,b={}){
 const r=await fetch('/api/portal/resident/material-'+op,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})
 if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(e.error||e.detail||'操作失败，请检查平台版本')}
 return op==='download'?r.blob():r.json()
}
const opt=x=>`<option value="${esc(x)}">${esc(x)}</option>`
const button=(op,t,id='')=>`<button type="button" class="button small" data-job="${op}" data-id="${esc(id)}">${t}</button>`
export async function renderProducts(d,mode="",goal="",source=""){
 const tasks=mode==='tasks',products=!mode||tasks;d.hidden=false;d.classList.add('mat')
 d.innerHTML=`<style>
 .mat{font-size:14px;line-height:1.7;min-width:0}.mat section{background:white;border:1px solid #dce8e4;border-radius:14px;padding:16px;margin:12px 0}
 .mat h2,.mat h3{margin:0 0 8px}.mat .row{display:flex;gap:9px;align-items:center;flex-wrap:wrap}.mat input:not([type=checkbox]),.mat select,.mat textarea{padding:8px;border:1px solid #ccdcd7;border-radius:7px;background:white;max-width:100%;color:inherit}
 .mat textarea{width:100%;box-sizing:border-box}.mat article{padding:10px 0;border-top:1px solid #e1eae6;overflow-wrap:anywhere}.mat small{color:#53726c}.mat label{display:inline-flex;align-items:center;gap:5px}.mat [role=status]{position:sticky;top:0;background:#fff1db;color:#704612;z-index:2;padding:6px}.mat [role=status]:empty{display:none}
 </style><div role="status"></div>
 <section><h3>输入数据</h3>
 <div class="row" id=existing></div><div id=assets></div></section>
 <section><h3>确认加工方案</h3>
 <textarea rows=2 placeholder="例如，关联设备观测和维修记录，以故障为标签生成训练集，完整样本比例至少 95%"></textarea>
 <div class=row>${button('plan','大模型规划')}<select id=mode><option value=table>清洗合并</option><option value=training>训练数据集</option><option value=forecast>随机森林分类评估</option><option value=rag>文档切片与检索索引</option></select>
 <label>关联 / 分组键<select id=key></select></label><label>标签<select id=label></select></label><label>最低完整率 % <input id=coverage type=number min=0 max=100 value=95 style="width:68px"></label></div>
 <p id=reason></p><div class=row><label>数值字段（逗号分隔）<input id=numeric placeholder="例如 temp_c,humidity"></label><label>日期字段<input id=dates placeholder="例如 observed_at"></label><label><input type=checkbox id=mask>遮盖文本中的手机号、身份证号和邮箱</label></div><b>输出字段 / 模型特征</b><div class=row id=fields></div>
 <div class=row data-weights>实体划分权重 ${['训练','验证','测试'].map((label,i)=>`<label>${label}<input type=number data-weight min=1 style="width:65px" value="${[70,20,10][i]}"></label>`).join('')}</div>
 <details><summary>加工规则</summary><p>按勾选顺序取数 → 去重 → 有键左关联，无键纵向追加 → 隔离缺失样本 → 生成产品 → 质量验收。训练按所选权重分配独立实体，预测只接受数值特征。请确认特征在预测时点已知。</p></details>
 <button class="button primary" data-job=run>确认执行并保存</button></section>
 <section id=output><h3>加工成果</h3><div id=results></div></section>`
 if(products)d.querySelectorAll('section:not(#output)').forEach(x=>x.remove());else d.querySelector('#mode').value=mode
 const q=s=>d.querySelector(s),msg=q('[role=status]'),chosen=new Set()
 if(!products){
  q('textarea').value=goal
  if(mode==='training')q('textarea').placeholder='例如，构建肺结节良恶性多模态训练集，结合检验、病历与影像，按患者 7:1:2 划分。已登记目录可直接规划。'
  q('#mode').onchange=()=>q('[data-weights]').style.display=['training','forecast'].includes(q('#mode').value)?'flex':'none'
  q('#mode').onchange()
 }
 let catalog,assets
 function fields(plan={}){
  const names=[...new Set([...chosen].flatMap(id=>assets.find(a=>a.id===id)?.fields||[]))].filter(x=>!x.startsWith('_'))
  for(const k of ['key','label']){
   const el=q('#'+k),v=plan[k]??el.value
   el.innerHTML='<option value="">无</option>'+names.map(opt).join('');el.value=names.includes(v)?v:''
  }
  q('#fields').innerHTML=names.map(k=>`<label><input type=checkbox value="${esc(k)}" ${!plan.fields||plan.fields.includes(k)?'checked':''}>${esc(k)}</label>`).join('')
  if(plan.mode){q('#mode').value=plan.mode;q('#mode').onchange()}
  if(plan.coverage!=null)q('#coverage').value=plan.coverage
  q('#reason').textContent=plan.reason||''
 }
 async function load(){
  catalog=await call('list');assets=catalog.items.filter(i=>i.kind==='asset')
  if(tasks)q("#output h3").textContent="正在加工";
  if(!products){catalog.flows.sort((a,b)=>Number(b.id===source)-Number(a.id===source))
  q('#existing').innerHTML=catalog.flows.length?'<select>'+catalog.flows.map((f,i)=>`<option value="${i}">${esc(f.name)} · 步骤 ${esc(f.step)}</option>`).join('')+'</select>'+button('import','使用编织成果'):'请先在原查询中保存允许下载的结果，或选择下方已有数据。'
  q('#assets').innerHTML=assets.map(a=>`<article><div class=row><label><input type=checkbox value="${a.id}" ${chosen.has(a.id)?'checked':''}>${esc(a.name)} · ${a.rows} 行</label><small>${esc(a.at.slice(0,16))}</small>${button('preview','数据预览',a.id)}${button('annotate','人工标注',a.id)}${a.fields.includes('text')?button('extract','模型抽取',a.id):''}${button('remove','删除',a.id)}</div><small>${esc(a.fields.join(' · '))}</small><div class="sample-grid" hidden></div></article>`).join('')
  }
  q('#results').innerHTML=(catalog.running||[]).map(r=>'<article><b>'+esc(r.goal)+'</b> · 加工中 '+button('watch','查看进度',r.id)+'<div data-graph></div></article>').join('')+catalog.items.filter(i=>!tasks&&i.kind==='product').map(i=>`<article><b>${esc(i.name)}</b> · ${i.report.passed?'达到完整率要求':'未达标，待复核'} · ${i.report.accepted} / ${i.report.total} 行 · ${i.report.coverage}% <small>${esc(i.at.slice(0,16))}</small>
  <div>V${Number(i.edition||1)} · ${i.plan.sources.length} 个输入 · ${i.plan.operations.length} 项加工操作</div>
  ${button('graph','数据血缘',i.id)} ${i.lung?button('openProduct','查看产品',i.id):''}<div data-graph></div>
  ${button('preview','数据预览',i.id)} ${button('download','下载 ZIP',i.id)} ${button('remove','删除',i.id)}<div class="sample-grid" hidden></div></article>`).join('')||'暂无已保存产品'
 }
 if(!products) q('#assets').onchange=e=>{const t=e.target;t.checked?chosen.add(t.value):chosen.delete(t.value);fields()}
 d.onclick=async e=>{
  const el=e.target.closest('[data-job]');if(!el)return
  const {job,id}=el.dataset
  el.disabled=true;msg.textContent='正在处理…'
  try{
   const ids=[...chosen],goal=q('textarea')?.value.trim()||'加工成果'
   if(['watch','graph','openProduct'].includes(job)){
    const target=el.closest('article').querySelector('[data-graph]')
    target.replaceChildren()
    const item=catalog.items.find(x=>x.id===id)
    if(job==='graph')(await import('./flow-view.js?v=training-flow5')).productGraph(target,item)
    else{
     const m=await import('./training.js?v=training-flow5')
     if(job==='watch')m.recover(target,id)
     else m.result(target,item)
    }
    msg.textContent='';target.scrollIntoView({block:'nearest'});return
   }
   if((job==='plan'||job==='run')&&/肺结节|肺部结节|肺腺癌/.test(goal)&&q('#mode').value==='training'){
    const m=await import('./composer.js?v=training-flow5');
    msg.textContent='';await m.openFlow(goal+'\n构建多模态训练数据集','',true);return
   }
   if(job==='preview'){
    const grid=el.closest('article').querySelector(':scope > .sample-grid')
    if(grid.hidden){
     const rows=await call(job,{id})
     const keys=[...new Set(rows.flatMap(row=>Object.keys(row)))]
     grid.innerHTML=rows.length?`<table><caption>数据预览 · ${rows.length} 行</caption><thead><tr>${keys.map(k=>'<th scope="col">'+esc(k)+'</th>').join('')}</tr></thead><tbody>${rows.map(row=>'<tr>'+keys.map(k=>'<td>'+cell(Object.hasOwn(row,k)?row[k]:null)+'</td>').join('')+'</tr>').join('')}</tbody></table>`:'暂无可预览数据'
    }
    grid.hidden=!grid.hidden
    el.textContent=grid.hidden?'数据预览':'收起预览'
   }else if(job==='annotate'){
    const column=prompt('新标签字段名')
    if(column){
     const n=assets.find(a=>a.id===id).rows
     const labels=prompt('按原始行顺序输入 '+n+' 个标签，逗号分隔。确认后另存标注版本。')
     if(labels!==null){
      const item=await call(job,{id,column,labels:labels.split(/[,，]/).map(x=>x.trim()||null),confirmed:true})
      chosen.clear();chosen.add(item.id);await load();fields()
     }
    }
   }else if(job==='extract'){
    const value=prompt('输入字段名，逗号分隔。确认后逐条发送至平台配置的 Ollama 抽取，原文保留供复核。')
    if(value){
     const item=await call(job,{id,fields:value.split(/[,，]/).map(k=>k.trim()).filter(Boolean),confirmed:true})
     chosen.clear();chosen.add(item.id);await load();fields()
    }
   }else if(job==='download'){
    const a=document.createElement('a');a.href=URL.createObjectURL(await call(job,{id}));a.download=id+'.zip';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000)
   }else if(job==='remove'){
    if(confirm('删除此版本？已有独立产品仍会保留。')){await call(job,{id});chosen.delete(id);await load();if(!products)fields()}
   }else if(job==='plan')fields(await call(job,{ids,goal}))
   else if(job==='run'){
    await call(job,{goal,ids,ratio:[...d.querySelectorAll('[data-weight]')].map(x=>Number(x.value)),numeric:q('#numeric').value,dates:q('#dates').value,mask:q('#mask').checked,mode:q('#mode').value,key:q('#key').value,label:q('#label').value,coverage:Number(q('#coverage').value),fields:[...d.querySelectorAll('#fields input:checked')].map(t=>t.value),confirmed:true})
    await load();q('#output').scrollIntoView()
   }else{
    const rows=await call('import',catalog.flows[q('#existing select').value]);rows.forEach(a=>chosen.add(a.id));await load();fields()
   }
   msg.textContent=''
  }catch(e){msg.textContent=e.message}finally{el.disabled=false}
 }
 try{await load();if(products&&!q('#results article'))d.hidden=true}catch(e){msg.textContent=e.message}
}
