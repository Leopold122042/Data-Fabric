const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const titles={summary:'查看汇总结果',compute:'统计计算',sandbox:'受控分析',model:'模型计算',mask:'脱敏预览',view:'查看明细',product:'下载汇总产品',download:'下载明细',qr:'二维码下载'};
const hasValues=obj=>Object.keys(obj||{}).length>0;
export async function requestUse({api,flow,delivery,goal,onSent}){
 const d=document.createElement('dialog');
 d.className='research-dialog';
 d.innerHTML='<header><strong></strong><button class="button">关闭</button></header><section>正在逐项核对权限…</section>';
 const get=s=>d.querySelector(s),body=get('section'),progress=async()=>{
  d.close();return (await import('./permissions.js?v=training-flow5')).permissions({requests:true});
 };
 get('strong').textContent=titles[goal]||'下载编织成果';
 get('button').onclick=()=>d.close();d.onclose=()=>d.remove();
 document.body.append(d);d.showModal();
 const call=extra=>api('/api/portal/queries/'+encodeURIComponent(flow.id)+'/permission-needs',{delivery_id:delivery.delivery_id,...extra});
 try{
  const {goals,names,labels,exportable}=await call({});
  if(!d.open)return;
  body.replaceChildren();
  if(exportable.length&&['files','download'].includes(goal)){
   const form=document.createElement('form');
   form.innerHTML='<details open><summary>可下载字段 · 原始编织成果</summary><div style="max-height:12rem;overflow:auto">'+exportable.map(n=>'<label style="display:inline-flex;margin:8px"><input type="checkbox" name="col" checked value="'+esc(n)+'">'+esc(n)+'</label>').join('')+'</div></details><button class="button primary">下载选中字段 · JSON</button><p role="alert"></p>';
   body.append(form);
   form.onsubmit=async e=>{
    e.preventDefault();const columns=new FormData(form).getAll('col');
    if(!columns.length){form.querySelector('p').textContent='请至少选择一列';return}
    form.inert=true;
    try{
     const result=await call({columns});
     const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(result)],{type:'application/json'}));
     a.download='编织成果-选中字段.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),30000);
    }catch(err){form.querySelector('p').textContent=err.message}
    finally{form.inert=false}
   };
  }
  const main=goal==='files'?(delivery.is_aggregate||delivery.overview?.aggregate?'product':'download'):goal;
  const requested=goals[main];
  const available=Object.keys(goals).filter(a=>hasValues(goals[a].missing));
  const relevant=goal==='files'?available.filter(a=>[main,'qr'].includes(a)):available;
  if(requested?.reason||!hasValues(requested?.missing)&&!hasValues(requested?.waiting)&&!exportable.length){
   const p=document.createElement('p');p.textContent=requested?.reason||'当前权限已满足要求，请重新打开结果。';body.append(p);
  }
  if(Object.values(goals).some(g=>hasValues(g.waiting))){
   const b=document.createElement('button');b.className='button';b.textContent='已有待审批权限 · 查看进度';b.onclick=progress;body.append(b);
  }
  if(!relevant.length)return;
  const form=document.createElement('form');body.append(form);
  const primary=relevant.includes(main)?main:null;
  if(!primary&&goal!=='files')return;
  const choice=a=>'<label style="display:block;margin:10px 0"><input name="use" type="checkbox" value="'+a+'" '+(a===primary?'checked':'')+'> '+esc(titles[a])+'</label>';
  form.innerHTML='<h3>申请所需权限</h3>'+(primary?choice(primary):'')+(relevant.length>(primary?1:0)?'<details><summary>同时申请其他用途</summary>'+relevant.filter(a=>a!==primary).map(choice).join('')+'</details>':'')+
    '<div data-missing style="overflow:auto;max-height:14rem"></div><label>使用期限（天）<input type="number" name="days" min="1" max="3650" value="7" required></label><label>申请用途<textarea name="reason" maxlength="300" required></textarea></label><p role="alert"></p><button class="button primary">提交申请</button>';
  const collect=()=>{
   const map={};
   for(const a of new FormData(form).getAll('use'))for(const [key,ops] of Object.entries(goals[a].missing)){
    map[key]=[...new Set([...(map[key]||['discover','overview']),...ops])];
   }
   return map;
  };
  function render(){
   const fields=collect();
   form.querySelector('button').disabled=!hasValues(fields);
   form.querySelector('[data-missing]').innerHTML=Object.entries(fields).map(([k,ops])=>'<p>'+esc(names[k])+'<br><strong>'+esc(ops.slice(2).map(a=>labels[a]).join('、'))+'</strong></p>').join('')+
    '<small>已排除已拥有及待审批的权限。申请包含必要的资源发现和总览。受控分析包含统计、模型与组合查询。</small>';
  }
  form.onchange=render;render();
  form.onsubmit=async e=>{
   e.preventDefault();form.inert=true;
   try{
    const fields=collect(),values=new FormData(form);
    const result=await api('/api/portal/permissions/apply',{flow:flow.id,sql:flow.query_mode==='professional',resources:Object.keys(fields),
     requested_fields:fields,actions:[...new Set(Object.values(fields).flat())],days:Number(values.get('days')),reason:values.get('reason').trim()});
    onSent?.();
    try{sessionStorage.setItem('permission-request:'+flow.id,result.id)}catch{}
    form.innerHTML='<p role="status">已提交，审批后当前结果页会重新核对权限。</p><button type="button" class="button">查看审批进度</button>';
    form.querySelector('button').onclick=progress;
   }catch(err){form.querySelector('[role=alert]').textContent=err.message}
   finally{form.inert=false}
  };
 }catch(err){body.textContent=err.message}
}
