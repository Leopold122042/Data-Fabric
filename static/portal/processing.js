import {openAnalysis} from './analysis.js?v=129';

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
export function arrangeTools(host,delivery,flow){
 const bar=host.querySelector('.result-tools');
 if(!bar)return;
 const buttons=[...bar.querySelectorAll('button')], originals=document.createElement('div');
 originals.hidden=true;bar.after(originals);
 for(const button of buttons)originals.append(button);
 const menu=(title,items,extra)=>{
  const dialog=sheet(title),body=dialog.querySelector('section');
  body.className='process-menu';
  for(const item of items){
   const proxy=add(body,item.textContent.trim(),()=>{dialog.close();item.click()});
   proxy.disabled=item.disabled;
  }
  extra?.(body,dialog);
 };
 const byId=id=>buttons.find(x=>x.id===id);
 const process=buttons.filter(x=>['open-analysis','open-result-cleaning','open-dataset-quality','research-create'].includes(x.id));
 const files=buttons.filter(x=>['result-code','export-result','imaging-export-selected'].includes(x.id));
 const more=buttons.filter(x=>!files.includes(x)&&!process.includes(x));
 const controlled=!delivery.is_aggregate&&delivery.grading?.level>=3;
 if(delivery.can_process!==false)add(bar,'＋ 继续处理',()=>{
  if(!controlled)return byId('open-analysis').click();
  menu('处理原始结果 · V0',process);
 },true);
 if(files.length)add(bar,'下载 ▾',()=>menu('下载原始结果',files));
 if(!controlled&&delivery.can_process!==false)add(bar,'历史版本',()=>{byId('open-analysis').dataset.history='1';byId('open-analysis').click()});
 add(bar,'更多',()=>menu('更多操作',more,(body,dialog)=>{
  const revise=host.ownerDocument.querySelector('#edit-query-plan');
  if(revise)add(body,'调整条件或补充字段后重新取数',()=>{dialog.close();revise.click()});
  add(body,'独立数据产品 · 另选来源',async()=>{dialog.close();const {openProducts}=await import('./weave.js?v=2');await openProducts(flow.request_text||'','products','')});
  add(body,'源端计算 · 新任务',async()=>{dialog.close();const {launch}=await import('/static/shared/resident.js?v=1');launch(false,flow.request_text||'')});
 }));
}
export async function workspace(call,esc,provider,download,flow){
 let product='',state,current=null,number=0;
 const req=(action,body={})=>call(action,{...body,product});
 async function load(){
  state=await req('options');
  state.history.sort((a,b)=>a.updated_at.localeCompare(b.updated_at));
 }
 await load();
 const dialog=sheet('数据处理工作区'),main=dialog.querySelector('section');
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
  const request=async(action,body)=>{
   if(action==='options')return {...state,columns:input.columns,rows:input.rows};
   if(action==='run'){
    const steps=[...(current?.steps||[]),...body.steps.map(s=>shift(s,offset))];
    return req(action,{...body,parent,steps});
   }
   const data=await req(action,{...body,parent});
   return {...data,schemas:data.schemas.slice(offset),steps:data.steps.slice(offset).map(s=>shift(s,-offset))};
  };
  dialog.hidden=true;
  try{
   await openAnalysis(request,esc,provider,false,options.goal||'',{...options,title:'V'+number,done:async id=>{
    dialog.hidden=false;
    try{await load();await show(state.history.find(x=>x.id===id))}catch(e){dialog.querySelector('[role=alert]').textContent=e.message}
   }});
   document.querySelector('dialog.analysis-workspace:not(.process-sheet)[open]')?.addEventListener('close',()=>dialog.hidden=false,{once:true});
  }catch(e){dialog.hidden=false;throw e}
 }
 async function show(item,page=0){
  const table=item?await req('page',{run_id:item.id,page}):state;
  current=item?{...item,table}:null;number=index(item?.id);
  const step=item?.steps.at(-1);
  main.innerHTML='<h3></h3><div class="analysis-actions"></div>';
  main.querySelector('h3').textContent=(product?'质量版本 · ':'')+'V'+number+' · '+(step?label(step):'输入数据')+' · '+table.rows+' 行';
  const actions=main.querySelector('div');
  add(actions,item?'基于此版本继续处理':'描述目标或组合步骤',()=>edit(),true);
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
    const advanced=document.createElement('details');
    advanced.innerHTML='<summary>清洗、质量版本与数据沙箱</summary>';
    main.append(advanced);
    for(const id of ['open-result-cleaning','open-dataset-quality','research-create']){
     const item=document.getElementById(id);
     if(item&&!item.disabled)add(advanced,item.textContent.trim(),()=>{dialog.close();item.click()});
    }
    if(!advanced.querySelector('button'))advanced.remove();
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
  main.insertAdjacentHTML('beforeend','<h4>常用方法</h4>');
  for(const op of ['dedup','drop_missing','group','chart','report'])add(main,state.operations[op][0],()=>edit(state.operations[op][2]?{op}:{steps:[{op,input:0,fields:[]}]}));
 }
 const trigger=document.querySelector('#open-analysis');
 if(trigger?.dataset.history){delete trigger.dataset.history;history()}else await show(null);
}
