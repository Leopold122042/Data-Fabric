import {insightHTML} from './insight.js?v=135';
import {openAnalysis} from './analysis.js?v=134';

function sheet(title){
 const el=document.createElement('dialog');
 el.className='analysis-workspace process-sheet';
 el.innerHTML='<header><strong></strong><button class="button small">关闭</button></header><section></section><p role="alert"></p>';
 el.querySelector('strong').textContent=title;
 el.querySelector('button').onclick=()=>el.close();
 document.body.append(el);
 el.onclose=()=>el.remove();
 el.showModal();
 return el;
}
function add(host,label,fn,primary=false){
 const b=document.createElement('button');
 b.className='button small'+(primary?' primary':'');b.type='button';b.textContent=label;
 b.onclick=async()=>{
  if(b.disabled)return;
  const dialog=b.closest('dialog'),err=dialog?.querySelector('[role=alert]');
  if(err)err.textContent='';
  b.disabled=true;
  try{await fn()}catch(e){if(err?.isConnected)err.textContent=e.message;else window.alert(e.message)}
  finally{b.disabled=false}
 };
 host.append(b);return b;
}
export function arrangeTools(host,delivery,flow,ctx){
 const bar=host.querySelector('.result-tools');
 if(!bar)return;
 const panel=bar.closest('.result-panel'),buttons=[...bar.querySelectorAll('button')];
 const originals=document.createElement('div');
 originals.hidden=true;bar.after(originals);
 for(const b of buttons)originals.append(b);
 const byId=id=>buttons.find(b=>b.id===id);
 const key='mf-version:'+delivery.delivery_id;
 const derived=document.createElement('section');
 derived.className='current-version';
 panel.querySelector('.result-head').after(derived);
 const status=document.createElement('p');
 status.className='version-note';status.setAttribute('role','status');
 derived.before(status);
 const search=bar.querySelector('input');
 let seq=0;
 const activity={product:'',item:null};
 const current=()=>activity.item||activity.product;
 const call=(path,b)=>ctx.call(path,{...b,delivery_id:delivery.delivery_id});
 async function select(product='',item=null,page=0,loaded=null){
  const id=++seq;
  const table=loaded?loaded:item?await call('analysis/page',{product,run_id:item.id,page}):product?await call('version-table',{product,page}):null;
  if(id!==seq||!panel.isConnected)return;
  Object.assign(activity,{product,item});
  try{sessionStorage.setItem(key,JSON.stringify({product,run:item?.id||''}))}catch{}
  panel.classList.toggle('has-version',!!table);
  if(search)search.hidden=!!table;
  panel.querySelector('#result-count').hidden=!!table;
  panel.querySelector('h2').hidden=!!table;
  derived.replaceChildren();
  status.textContent='';
  if(!table)return;
  const h=document.createElement('h3');
  h.textContent=(item?'分析版本':'清洗版本')+' · '+table.rows+' 条 · '+table.columns.length+' 列';
  derived.append(h);
  const back=async()=>{
   if(!item)return select();
   const opts=await call('analysis/options',{product});
   const parent=opts.history.find(v=>v.id===item.parent);
   if(item.parent&&!parent)throw Error('上游版本已不可用');
   return select(product,parent||null);
  };
  add(derived,'撤销上一步',back);
  if(item&&item.parent||product&&item)add(derived,'返回原查询',()=>select());
  const wrap=document.createElement('div');wrap.className='version-scroll';
  const grid=document.createElement('table');grid.className='result-table';
  const head=grid.createTHead().insertRow(),body=grid.createTBody();
  for(const c of table.columns){const th=document.createElement('th');th.textContent=ctx.label(c,table.units);head.append(th)}
  for(const row of table.preview){
   const tr=body.insertRow();
   for(const value of row)tr.insertCell().textContent=typeof value==='object'&&value!==null?JSON.stringify(value):String(value??'—');
  }
  wrap.append(grid);derived.append(wrap);
  if(page)add(derived,'上一页',()=>select(product,item,page-1));
  if((page+1)*50<table.rows)add(derived,'下一页',()=>select(product,item,page+1));
 }
 const menu=title=>{
  const dialog=sheet(title),body=dialog.querySelector('section');body.className='process-menu';
  function proxy(id,label){
   const b=byId(id)||host.querySelector('#'+id);
   if(!b)return;
   const btn=add(body,label||b.textContent.trim(),()=>{dialog.close();b.click()});
   btn.disabled=b.disabled;
  }
  return {dialog,body,proxy};
 };
 const detail=!delivery.is_aggregate&&delivery.grading?.level>=3;
 const available=delivery.can_process!==false&&delivery.result.rows.length>0;
 const start=(options={})=>ctx.analyze({...activity,select,...options});
 const pendingKey=key+':pending';
 async function follow(job,product){
  const stop=Date.now()+10*60*1000;
  try{sessionStorage.setItem(pendingKey,JSON.stringify({job,product}))}catch{}
  status.textContent='任务已提交，可关闭分析面板，完成后可在历史版本中查看。';
  while(Date.now()<stop){
   await new Promise(resolve=>setTimeout(resolve,1100));
   const result=await call('analysis/status',{job});
   if(['queued','running'].includes(result.status))continue;
   try{sessionStorage.removeItem(pendingKey)}catch{}
   status.textContent=result.message||'分析已完成。';
   if(result.status==='failed')throw Error(result.message);
   return result.run_id;
  }
  throw Error('等待超时，可从历史版本查看结果。');
 }
 activity.follow=follow;
 try{
  const pending=JSON.parse(sessionStorage.getItem(pendingKey));
  if(pending)follow(pending.job,pending.product).catch(e=>status.textContent=e.message);
 }catch{}
 if(delivery.result.rows.length&&(delivery.can_build_dataset||delivery.can_clean))add(bar,'构建高质量数据集',()=>{
  if(activity.item)return start({cleaning:true});
  if(!delivery.can_build_dataset)return byId('open-result-cleaning').click();
  return ctx.quality({product:activity.product,select,start});
 },true);
 if(available)add(bar,'进一步分析',()=>start());
 add(bar,'下载 ▾',()=>{
  const {dialog,body,proxy}=menu('下载结果');
  const {product,item}=activity;
  const note=document.createElement('p');
  if(delivery.can_download){
   note.textContent=(delivery.is_aggregate?'汇总产品':'查询结果')+' · L'+delivery.release_level+
    (delivery.is_aggregate?' · 仅包含允许展示的统计结果。':'')+(delivery.qr_reason||'');
   body.append(note);
   if(delivery.download_sources?.length){
    const sources=document.createElement('p');
    sources.textContent='下载授权来源 · '+delivery.download_sources.join('、');
    body.append(sources);
   }
  }
  function save(value,ext){
   const a=document.createElement('a');
   a.href=URL.createObjectURL(new Blob([value]));a.download=(current()?'当前版本':'查询结果')+'.'+ext;
   a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
  }
  const fetchTable=format=>item?call('analysis/export',{product,run_id:item.id,revision:item.revision,confirmed:true,format}):call('version-table',{product,export:true});
  if(delivery.can_download){
   if(item)add(body,'当前版本 · Excel',async()=>save(Uint8Array.from(atob((await fetchTable('last')).xlsx),c=>c.charCodeAt(0)),'xlsx'));
   else if(product)add(body,'当前数据集与质量报告 · ZIP',()=>ctx.download(product));
   else proxy('export-result','当前结果 · Excel');
   if(product)add(body,'清洗版本 · 质量报告 JSON',async()=>{
    const result=await call('version-table',{product,export:true,report:true});
    save(JSON.stringify(result.report,null,2),'quality.json');
   });
   for(const ext of ['CSV','JSON'])add(body,'当前版本 · '+ext,async()=>{
    const {columns,rows,units}=await fetchTable('table');
    const cell=x=>{
     let s=x===null?'':typeof x==='object'?JSON.stringify(x):String(x);
     if(typeof x==='string'&&/^[\s\uFEFF]*[=+@-]/.test(s))s="'"+s;
     return '"'+s.replaceAll('"','""')+'"';
    };
    save(ext==='CSV'?'\uFEFF'+[columns.map(c=>units?.[c]?ctx.label(c,units):c),...rows].map(r=>r.map(cell).join(',')).join('\r\n'):JSON.stringify({columns,rows,units}),ext.toLowerCase());
   });
   if(current())proxy('export-result','原始查询 · Excel');
   if(item&&product)add(body,'上游清洗版本与质量报告',()=>ctx.download(product));
   proxy('export-skill-html','原查询 · 图表报告');
   proxy('imaging-export-selected');
  }else{
   const msg=document.createElement('p');
   msg.textContent=delivery.download_reason||'当前交付未开放明细下载。';body.append(msg);
   if(delivery.can_apply_download)add(body,delivery.download_action==='product'?'申请汇总产品下载':'申请明细下载',()=>{dialog.close();return ctx.apply(delivery.download_action)});
  }
  if(!item&&!product&&!delivery.is_aggregate&&(delivery.can_download||delivery.can_apply_download))add(body,'选择下载字段',()=>{dialog.close();return ctx.apply('files')});
  if(!byId('result-code')&&(delivery.can_download||delivery.can_apply_download))add(body,'核对二维码下载权限',()=>{dialog.close();return ctx.apply('qr')});
  if(product&&byId('result-code'))add(body,'清洗版本 · 下载二维码',()=>{dialog.close();ctx.qr(product)});
  proxy('result-code','原始查询 · 下载二维码');
  if(item&&delivery.can_download&&byId('result-code'))add(body,'当前分析版本 · 下载二维码',()=>{dialog.close();return ctx.analysisQR(item.id)});
 });
 add(bar,'更多',()=>{
  const {dialog,body,proxy}=menu('更多操作');
  if(available&&!detail)add(body,'历史版本',()=>{dialog.close();return start({history:true})});
  if(current())add(body,'回到原查询',()=>{dialog.close();return select()});
  for(const b of buttons){
   if(['open-analysis','open-result-cleaning','open-dataset-quality','result-code','export-result','imaging-export-selected'].includes(b.id))continue;
   if(current()&&b.id==='copy-result')continue;
   proxy(b.id);
  }
  if(ctx.full)add(body,'重新核对并查询完整结果',()=>{dialog.close();ctx.full()});
  const revise=document.getElementById('edit-query-plan');
  if(revise)add(body,'调整条件或补充字段后重新取数',()=>{dialog.close();revise.click()});
  add(body,'独立数据产品 · 另选来源',async()=>{dialog.close();const {openProducts}=await import('./weave.js?v=4');await openProducts(flow.request_text||'','products','')});
  add(body,'源端计算 · 新任务',async()=>{dialog.close();const {launch}=await import('/static/shared/resident.js?v=1');launch(false,flow.request_text||'')});
 });
 async function restore(){
  let saved;
  try{saved=JSON.parse(sessionStorage.getItem(key))}catch{}
  if(!saved||!saved.product&&!saved.run)return;
  const id=seq;
  const run=saved.run&&(await call('analysis/options',{product:saved.product})).history.find(v=>v.id===saved.run);
  if(saved.run&&!run)throw Error('处理版本已过期');
  if(seq===id)await select(saved.product,run||null);
 }
 restore().then(async()=>{
  if(!ctx.resume)return;
  if(!available)throw Error('当前结果为空或未开放处理，请核对结果和使用范围。');
  return start();
 }).catch(e=>status.textContent='已保留原查询。'+e.message);
 return {select,start,activity};
}
export async function workspace(call,esc,provider,download,flow,context={}){
 let product=context.product||'',state,current=null,number=0;
 const req=(action,body={})=>call(action,{...body,product});
 async function load(){
  state=await req('options');
  state.history.sort((a,b)=>a.updated_at.localeCompare(b.updated_at));
 }
 await load();
 const dialog=sheet('进一步分析'),main=dialog.querySelector('section');
 const index=id=>id?state.history.findIndex(x=>x.id===id)+1:0;
 const label=step=>state.operations[step.op]?.[0]||'不可用步骤';
 const history=()=>{
  main.innerHTML='<h3>历史版本</h3><p>从任一版本继续加工会生成新分支。回看使用同一次交付，不重新读取源端。</p>';
  add(main,'V0 · 原始查询',async()=>{product='';await load();await show(null)});
  for(const item of state.products)add(main,'质量版本 · '+item.rows+' 行 · '+new Date(item.updated_at).toLocaleString(),async()=>{product=item.id;await load();await show(null)});
  if(product)add(main,'处理当前质量版本',()=>show(null),true);
  for(const item of [...state.history].reverse()){
   add(main,'V'+index(item.id)+' · '+label(item.steps.at(-1))+' · '+item.metrics.at(-1).rows+' 行 ← V'+index(item.parent),()=>show(item));
  }
 };
 function shift(s,n){
  return {...s,input:s.input+n,...(s.op==='compare'?{right:(s.right||0)+n}:{})};
 }
 async function edit(options={}){
  const parent=current?.id||'',offset=current?.steps.length||0;
  const input=current?current.table:state;
  const cleanOps=['remove_columns','dedup','trim','drop_missing','median','group_median','date_iso','latest','outlier','fusion'];
  const request=async(action,body)=>{
   if(action==='options')return {...state,operations:options.cleaning?Object.fromEntries(Object.entries(state.operations).filter(([k])=>cleanOps.includes(k))):state.operations,columns:input.columns,rows:input.rows};
   if(action==='run'||action==='impact'){
    const steps=[...(current?.steps||[]),...body.steps.map(s=>shift(s,offset))];
    if(action==='run'&&context.follow){
     const response=await req('submit',{...body,parent,steps});
     return response.job?{id:await context.follow(response.job,product)}:response;
    }
    return req(action,{...body,parent,steps});
   }
   const data=await req(action,{...body,parent,cleaning:!!options.cleaning});
   if(options.cleaning&&data.steps.slice(offset).every(s=>cleanOps.includes(s.op))){
    data.impact=await req('impact',{parent,steps:data.steps,revision:data.revision});
   }
   return {...data,schemas:data.schemas.slice(offset),steps:data.steps.slice(offset).map(s=>shift(s,-offset))};
  };
  dialog.hidden=true;
  try{
   await openAnalysis(request,esc,provider,false,options.goal||'',{...options,title:'V'+number,done:async id=>{
    if(!dialog.isConnected)return;
    dialog.hidden=false;
    try{await load();const latest=state.history.find(x=>x.id===id);if(!latest)throw Error('当前版本已不可用');await show(latest)}catch(e){dialog.querySelector('[role=alert]').textContent=e.message}
   }});
   document.querySelector('dialog.analysis-workspace:not(.process-sheet)[open]')?.addEventListener('close',()=>dialog.hidden=false,{once:true});
  }catch(e){dialog.hidden=false;throw e}
 }
 async function show(item,page=0){
  const table=item?await req('page',{run_id:item.id,page}):state;
  await context.select?.(product,item,page,item?table:null);
  current=item?{...item,table}:null;number=index(item?.id);
  const step=item?.steps.at(-1);
  main.innerHTML='<h3></h3><div class="analysis-actions"></div>';
  main.querySelector('h3').textContent=(product?'质量版本 · ':'')+'V'+number+' · '+(step?label(step):'输入数据')+' · '+table.rows+' 行';
  const actions=main.querySelector('div');
  const goal=document.createElement('textarea');
  goal.rows=2;goal.maxLength=1200;goal.placeholder='描述分析目标，例如按月份统计各组均值并生成图表';
  main.insertBefore(goal,actions);
  const smart=state.skills?.find(s=>s.id==='smart-analysis');
  const report=document.createElement('div');
  actions.after(report);
  if(smart){
   const run=add(actions,'智能综合分析',async()=>{
    const spec={skill:smart.id,skill_version:smart.version,run_id:item?.id};
    report.textContent='正在分析当前版本的全部记录…';
    let result;
    try{result=await req('skill',spec)}catch(e){report.textContent='';throw e}
    report.innerHTML=insightHTML(result.insight,esc,c=>state.fields?.[c]?.label||c);
    for(const s of result.insight?.suggestions||[]){
     if(state.operations[s.op])add(report,'继续 · '+state.operations[s.op][0],()=>edit({steps:[{...s,input:0}]}));
    }
    const extra=document.createElement('details');
    extra.innerHTML='<summary>字段质量和分布图</summary>';
    for(const c of result.profile||[])extra.insertAdjacentHTML('beforeend','<p>'+esc(c.column)+' · 缺失 '+c.missing+' · 不同值 '+(c.distinct??'—')+'</p>');
    for(const c of result.charts||[]){
     extra.insertAdjacentHTML('beforeend','<h4>'+esc(c.column)+'</h4>');
     const max=Math.max(1,...c.bins.map(b=>b.count));
     for(const b of c.bins)extra.insertAdjacentHTML('beforeend','<div class="process-bar"><span>'+esc(b.label)+'</span><meter max="'+max+'" value="'+b.count+'"></meter>'+b.count+'</div>');
    }
    report.append(extra);
    if(download)add(report,'下载综合报告 JSON',async()=>{
     const fresh=await req('skill',{...spec,export_report:true});
     const link=document.createElement('a');
     link.href=URL.createObjectURL(new Blob([JSON.stringify(fresh,null,2)],{type:'application/json'}));
     link.download='智能综合分析.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),10000);
    });
   },true);
   run.title='分析当前版本全部记录，无需填写分析目标';
  }
  add(actions,'按需求分析',()=>edit({goal:goal.value.trim()}),!smart);
  add(actions,'手动选择方法',()=>edit({op:'count'}));
  add(actions,'历史版本',history);
  if(item){
   const tips=[];
   if(table.duplicates)tips.push(['dedup',table.duplicates+' 条整行重复',[]]);
   if(table.missing)tips.push(['quality',table.missing+' 个空值',[]]);
   if(table.numeric?.length)tips.push(['describe','查看数值分布',table.numeric]);
   if(tips.length){
    const box=document.createElement('details');box.innerHTML='<summary>当前版本建议 · '+tips.length+'</summary>';
    for(const [op,title,fields] of tips)add(box,title,()=>edit({steps:[{op,input:0,fields}]}));
    main.append(box);
   }
   const others=state.history.filter(x=>x.id!==item.id);
   if(others.length){
    const compare=document.createElement('details');
    compare.innerHTML='<summary>与其他版本生成对照报告</summary><select aria-label="对照版本"></select>';
    const select=compare.querySelector('select');
    others.forEach(x=>select.add(new Option('V'+index(x.id)+' · '+label(x.steps.at(-1)),x.id)));
    add(compare,'预览对照步骤',async()=>{
     const right=others.find(x=>x.id===select.value);
     const steps=[...item.steps,...right.steps.map(s=>shift(s,item.steps.length))];
     steps.push({op:'compare',input:item.steps.length,right:steps.length,fields:[]});
     await show(null);
     await edit({steps});
    });
    main.append(compare);
   }

   add(actions,'保存为个人服务',async()=>{
    const name=window.prompt('处理流程名称（仅保存步骤，不保存数据）');
    if(name){await req('save',{run_id:item.id,name});await load();dialog.querySelector('[role=alert]').textContent='已保存，可在列结构相同的输入上复用。'}
   });
   if(download)add(actions,'下载全部步骤',async()=>{
    const {xlsx}=await req('export',{run_id:item.id,revision:item.revision,confirmed:true});
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob([Uint8Array.from(atob(xlsx),c=>c.charCodeAt(0))]));
    link.download='加工版本-V'+number+'.xlsx';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
   });
   const lineage=document.createElement('details');
   lineage.innerHTML='<summary>处理路径 · '+item.steps.length+' 步</summary>'+item.steps.map((s,i)=>'<p>'+ (i+1)+'. '+esc(label(s))+' · '+esc(s.fields.join('、'))+' ← '+(s.input?'步骤 '+s.input:'输入数据')+' · '+item.metrics[i].rows+' 行 · '+item.metrics[i].ms+' ms</p>').join('');
   if(item.steps.length>1){
    const select=document.createElement('select');select.setAttribute('aria-label','从步骤重新加工');
    item.steps.slice(0,-1).forEach((s,i)=>select.add(new Option((i+1)+'. '+label(s),String(i+1))));
    lineage.append(select);
    add(lineage,'从该步骤建立新分支',async()=>{
     const steps=item.steps.slice(0,Number(select.value));
     await show(null);await edit({steps});
    });
   }
   main.append(lineage);
   if(step.op==='chart'&&!page){
    const [x,y]=step.fields.map(f=>table.columns.indexOf(f)), rows=table.preview.slice(0,30);
    const scale=Math.max(...rows.map(r=>Math.abs(r[y])),1);
    main.insertAdjacentHTML('beforeend','<h4>'+esc(step.fields.join(' · '))+'（前 30 行）</h4>'+rows.map(r=>'<div class="process-bar"><span>'+esc(String(r[x]))+'</span><meter max="'+scale+'" value="'+Math.abs(r[y])+'"></meter>'+esc(String(r[y]))+'</div>').join(''));
   }
   main.insertAdjacentHTML('beforeend','<div class="analysis-table"><table><thead><tr>'+table.columns.map(c=>'<th>'+esc(c)+'</th>').join('')+'</tr></thead><tbody>'+table.preview.map(row=>'<tr>'+row.map(v=>'<td>'+esc(String(v??'—'))+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>');
   if(page)add(main,'上一页',()=>show(item,page-1));
   if((page+1)*50<table.rows)add(main,'下一页',()=>show(item,page+1));
  }else{
   if(!product){
    if(flow.request_text&&flow.query_mode!=='professional')add(actions,'按原始需求规划后续步骤',()=>edit({goal:flow.request_text}));
    if(state.products.length)add(actions,'使用最新质量版本',async()=>{
     product=[...state.products].sort((a,b)=>b.updated_at.localeCompare(a.updated_at))[0].id;await load();await show(null);
    });
   }
   if(state.tips.length)main.insertAdjacentHTML('beforeend','<h4>依据当前数据推荐</h4>');
   for(const [op,text,fields=[]] of state.tips)add(main,text.startsWith(state.operations[op][0])?text:text+' · '+state.operations[op][0],()=>edit({steps:[{op,fields,input:0}]}));
   if(state.services.length){
    main.insertAdjacentHTML('beforeend','<h4>我的处理服务</h4>');
    for(const svc of state.services)add(main,svc.name,()=>edit({steps:svc.steps}));
   }
  }
  if(state.skills?.length){
   const tools=document.createElement('details');
   tools.innerHTML='<summary>报告与可视化 Skill</summary><section></section>';
   main.append(tools);
   for(const s of state.skills.filter(s=>s.id!=='smart-analysis'))add(tools,s.name,async()=>{
    const result=await req('skill',{skill:s.id,skill_version:s.version,run_id:item?.id});
    const box=tools.querySelector('section');
    box.innerHTML='<h4>'+esc(result.skill_name)+' · '+result.row_count+' 行</h4>';
    for(const col of result.profile||[])box.insertAdjacentHTML('beforeend','<p>'+esc(col.column)+' · 缺失 '+col.missing+' · 唯一值 '+(col.distinct??'—')+'</p>');
    for(const c of result.charts||[]){
     box.insertAdjacentHTML('beforeend','<h4>'+esc(c.column)+'</h4>');
     const max=Math.max(1,...c.bins.map(b=>b.count));
     for(const b of c.bins)box.insertAdjacentHTML('beforeend','<div class="process-bar"><span>'+esc(b.label)+'</span><meter min="0" max="'+max+'" value="'+b.count+'"></meter>'+b.count+'</div>');
    }
    if(!result.profile?.length&&!result.charts?.length)box.append('没有满足展示要求的分组。');
   });
  }
  main.insertAdjacentHTML('beforeend','<h4>常用方法</h4>');
  for(const op of ['dedup','drop_missing','group','chart','report'])add(main,state.operations[op][0],()=>edit(state.operations[op][2]?{op}:{steps:[{op,input:0,fields:[]}]}));
 }
 const trigger=document.querySelector('#open-analysis');
 if(context.history||trigger?.dataset.history){if(trigger)delete trigger.dataset.history;history();return}
 const active=context.item?state.history.find(x=>x.id===context.item.id):null;
 if(context.item&&!active){dialog.close();throw Error('当前版本不可用，请重新选择')}
 try{
  await show(active);
  if(context.steps)await edit({steps:context.steps});
  else if(context.cleaning)await edit({cleaning:true,goal:context.goal||''});
 }catch(e){dialog.close();throw e}
}
