import {api,esc,message} from './ui.js?v=0.1.28';

const phases={queued:'等待检查',running:'正在检查',complete:'检查完成',failed:'检查失败'};
const timestamp=value=>value?new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}):'—';
const button=(label,action,primary=false)=>`<button type="button" class="mf-button${primary?' mf-button-primary':''}" data-join-action="${action}">${label}</button>`;
const fieldName=field=>field?`${field.source} / ${field.table} / ${field.name}`:'字段已移出目录';
const definitionInputs=fields=>fields.map(field=>
 `<label>确认「${esc(field.label||field.name)}」的业务定义
  <textarea rows="2" maxlength="400" data-join-definition="${esc(field.id)}">${esc(field.definition)}</textarea></label>`).join('');
const definitionsFor=host=>Object.fromEntries([...host.querySelectorAll('[data-join-definition]')]
 .map(input=>[input.dataset.joinDefinition,input.value]));

function evidence(stats) {
 if(!stats)return '<p>当前无法读取这一对字段的统计，可检查来源后重试。</p>';
 const rate=(matches,rows)=>rows?(100*matches/rows).toFixed(1)+'%':'—';
 return `<p>${stats.complete?'已核验本次可读范围':'证据来自限定读取范围'} · 键值重叠 ${stats.matched_keys} 个 · 观测基数 ${esc(stats.cardinality)}</p>
  <p>左侧 ${stats.left_rows} 条，匹配 ${stats.left_matched} 条（${rate(stats.left_matched,stats.left_rows)}），缺失 ${stats.left_missing} 条。
     右侧 ${stats.right_rows} 条，匹配 ${stats.right_matched} 条（${rate(stats.right_matched,stats.right_rows)}），缺失 ${stats.right_missing} 条。</p>
  <p>重叠键预计产生 ${stats.joined_rows} 条连接记录。空白字段按缺失统计。</p>`;
}

export function relationshipWorkspace({onSaved=message}={}) {
 const dialog=document.createElement('dialog');
 dialog.className='management-dialog join-review-dialog';
 dialog.setAttribute('aria-labelledby','join-review-title');
 dialog.innerHTML=`<header><h2 id="join-review-title">关联待办</h2>
  <button type="button" class="mf-button" data-join-action="close">关闭</button></header>
  <div role="status" class="join-review-feedback"></div><div class="join-review-content"></div>`;
 document.body.append(dialog);
 const content=dialog.querySelector('.join-review-content'),feedback=dialog.querySelector('.join-review-feedback');
 let data, mode, tableId, steps=[], revision=null, editorPreview=null, timer, busy=false, generation=0;
 const table=oid=>data.tables.find(row=>row.id===oid);
 const field=(oid,id)=>table(oid)?.fields.find(row=>row.id===id);
 const label=row=>row.source+' / '+row.label;
 const option=(id,text,selected)=>`<option value="${esc(id)}"${id===selected?' selected':''}>${esc(text)}</option>`;
 const tell=(text,error=false)=>{
  feedback.textContent=text;
  feedback.classList.toggle('error',error);
 };
 function watch() {
  clearTimeout(timer);
  if(mode==='review'&&data.busy&&dialog.open)timer=setTimeout(async()=>{
   if(busy||content.contains(document.activeElement)&&document.activeElement.tagName==='TEXTAREA'){watch();return;}
   try{await refresh();}catch(error){tell(error.message,true);}
  },2500);
 }
 async function refresh() {
  const requested=++generation;
  const next=await api('/join-review');
  if(requested!==generation)return;
  data=next;
  if(mode==='review'&&dialog.open){
   const selected=content.querySelector('[data-scan-table]')?.value;
   if(selected!==undefined)tableId=selected;
   renderReview();
   watch();
  }
 }
 async function open(requested,selected) {
  clearTimeout(timer);
  generation++;
  mode=requested;
  tableId=selected?.kind==='table'?selected.id:selected?.parent_id||'';
  tell('');
  data=await api('/join-review');
  dialog.querySelector('h2').textContent=mode==='review'?'关联待办':'设置关联';
  if(mode==='review')renderReview();
  else beginEditor(tableId);
  if(!dialog.open)dialog.showModal();
  watch();
 }
 function renderReview() {
  const pending=data.candidates.filter(row=>row.status==='pending');
  const outdated=data.relations.filter(row=>!row.current);
  content.innerHTML=`<div class="join-review-toolbar"><label>检查范围
   <select data-scan-table>${option('','所有已发布表',tableId)}
   ${data.tables.map(row=>option(row.id,label(row),tableId)).join('')}</select></label>
   ${button('立即检查','scan',true)}${button('刷新待办','refresh')}</div>
   <p>待确认 ${pending.length} 项 · 已登记 ${data.relations.length} 条 · 待复核 ${outdated.length} 条</p>
   ${data.scans.length?`<details class="join-review-item" open><summary>检查记录</summary>
    ${data.scans.map(row=>`<p>${esc(timestamp(row.updated_at))} · ${row.trigger==='publication'?'新表发布':'立即检查'}
     · ${esc(phases[row.state])} · ${row.table_ids.length} 张表
     ${row.state==='complete'?` · 检查 ${row.pairs_checked} 对，新增 ${row.candidate_count} 项${row.unavailable_pairs?'，'+row.unavailable_pairs+' 对暂不可核验':''}`:''}
     ${row.error?' · '+esc(row.error):''}</p>`).join('')}</details>`:''}
   ${pending.length?pending.map(candidateCard).join(''):'<p>暂无待确认的关联候选。</p>'}
   ${data.relations.length?`<details class="join-review-item"><summary>已登记的业务关联</summary>
    ${data.relations.map(row=>`<p>${esc(fieldName(row.left_field))} ↔ ${esc(fieldName(row.right_field))}
     · ${row.current?'可执行':'待复核'} · ${esc(row.basis)}</p>`).join('')}</details>`:''}`;
 }
 function candidateCard(row) {
  const pending=[row.left_field,row.right_field].filter(item=>item&&item.definition_status!=='confirmed');
  return `<details class="join-review-item" data-candidate="${esc(row.id)}">
   <summary>${esc(fieldName(row.left_field))} ↔ ${esc(fieldName(row.right_field))}</summary>
   ${[row.left_field,row.right_field].filter(Boolean).map(item=>
    `<p><strong>${esc(item.name)}</strong> ${esc(item.definition||'字段定义待补充')}${item.definition_status==='confirmed'?'':' · 定义待确认'}</p>`).join('')}
   <p>${esc(row.basis)}</p>${evidence(row.evidence)}
   ${row.current?`${definitionInputs(pending)}<label>确认依据<textarea rows="2" maxlength="400" data-confirm-note>${esc(row.basis)}</textarea></label>`
      :'<p>字段版本已变化，需要重新检查或在目录中按当前字段设置关联。</p>'}
   <div class="join-review-toolbar">${row.current?button(pending.length?'确认字段定义与关联':'确认关联','confirm',true):''}
    ${row.left_field&&row.right_field?button('修改方案','revise'):''}${button('驳回','reject')}</div></details>`;
 }
 function beginEditor(sourceId,candidate=null) {
  mode='edit';
  clearTimeout(timer);
  revision=candidate;
  steps=[{from:sourceId||'',left:candidate?.left||'',to:candidate?.right_field?.table_id||'',right:candidate?.right||''}];
  editorPreview=null;
  dialog.querySelector('h2').textContent='设置关联';
  renderEditor(candidate?.basis||'');
 }
 function renderEditor(note=content.querySelector('[data-notes]')?.value||'') {
  const tableOptions=(selected)=>option('','请选择表',selected)+data.tables.map(row=>option(row.id,label(row),selected)).join('');
  const fieldOptions=(tableId,selected)=>option('','请选择字段',selected)+(table(tableId)?.fields||[])
   .filter(row=>['string','integer'].includes(row.type))
   .map(row=>option(row.id,`${row.label} · ${row.type==='integer'?'整数':'文本'}${row.status==='confirmed'?'':' · 定义待确认'}`,selected)).join('');
  content.innerHTML=`<p>选择等值关联的字段。经过映射表时，从上一段的目标表继续添加下一段。</p>
   ${steps.map((step,index)=>`<fieldset class="join-review-item" data-step="${index}"><legend>第 ${index+1} 段</legend>
    <div class="join-review-grid"><label>来源表<select data-step-key="from"${index?' disabled':''}>${tableOptions(step.from)}</select></label>
    <label>来源字段<select data-step-key="left">${fieldOptions(step.from,step.left)}</select></label>
    <label>目标表<select data-step-key="to">${tableOptions(step.to)}</select></label>
    <label>目标字段<select data-step-key="right">${fieldOptions(step.to,step.right)}</select></label></div></fieldset>`).join('')}
   <div class="join-review-toolbar">${steps.length<3?button('添加下一段','add'):''}
    ${steps.length>1?button('移除最后一段','remove'):''}</div>
   <label>关联依据<textarea rows="3" maxlength="400" data-notes>${esc(note)}</textarea></label>
   ${editorPreview?`<section class="join-review-item" aria-label="核验结果">
     ${editorPreview.checks.map((check,index)=>`<strong>第 ${index+1} 段</strong>${evidence(check)}`).join('')}
     ${definitionInputs(editorPreview.pending_fields)}</section>`:''}
   <div class="join-review-toolbar">${button('核验关联','preview')}
   ${button(editorPreview?.pending_fields.length?'确认定义并保存关联':'保存关联','save',true)}
   ${revision?button('返回待办','back'):''}</div>`;
 }
 function payload() {
  for(const step of steps){
   if(!field(step.from,step.left)||!field(step.to,step.right))throw Error('请为每段关联选择两张表及对应字段。');
  }
  return {pairs:steps.map(step=>[step.left,step.right])};
 }
 content.addEventListener('change',event=>{
  const control=event.target, key=control.dataset.stepKey;
  if(!key)return;
  const index=Number(control.closest('[data-step]').dataset.step),step=steps[index];
  step[key]=control.value;
  if(key==='from')step.left='';
  if(key==='to'){
   step.right='';
   if(steps[index+1]){
    steps[index+1].from=step.to;
    steps[index+1].left='';
   }
  }
  editorPreview=null;
  renderEditor();
 });
 dialog.addEventListener('close',()=>{clearTimeout(timer);generation++;});
 dialog.addEventListener('click',async event=>{
  const control=event.target.closest('[data-join-action]');
  if(!control)return;
  const action=control.dataset.joinAction;
  if(action==='close'){dialog.close();return;}
  if(busy)return;
  busy=true;
  control.disabled=true;
  tell('');
  try{
   const candidateId=control.closest('[data-candidate]')?.dataset.candidate;
   const candidate=data.candidates.find(row=>row.id===candidateId);
   if(action==='scan'){
    tableId=content.querySelector('[data-scan-table]').value;
    await api('/join-review/scan',{table_ids:tableId?[tableId]:[]});
    await refresh();
    tell('检查已入队。结果会在这里更新。');
   }else if(action==='refresh'){
    await refresh();
   }else if(action==='confirm'||action==='reject'){
    const card=control.closest('[data-candidate]');
    await api('/join-review/'+encodeURIComponent(candidate.id)+'/review',{decision:action,
     expected_version:candidate.version,note:card.querySelector('[data-confirm-note]')?.value,
     definitions:definitionsFor(card)});
    await refresh();
    tell(action==='confirm'?'已确认，查询可使用此关联。':'已驳回该候选。');
   }else if(action==='revise'){
    beginEditor(candidate.left_field.table_id,candidate);
   }else if(action==='back'){
    mode='review';
    dialog.querySelector('h2').textContent='关联待办';
    await refresh();
   }else if(action==='add'||action==='remove'){
    if(action==='add'){
     if(!steps.at(-1).to)throw Error('请先选择当前一段的目标表。');
     steps.push({from:steps.at(-1).to,left:'',to:'',right:''});
    }else steps.pop();
    editorPreview=null;
    renderEditor();
   }else if(action==='preview'){
    editorPreview=await api('/join-review/preview',payload());
    renderEditor();
   }else if(action==='save'){
    const note=content.querySelector('[data-notes]').value.trim(),request=payload();
    if(!note)throw Error('请填写这条关联的确认依据。');
    if(!editorPreview){
     editorPreview=await api('/join-review/preview',request);
     if(editorPreview.pending_fields.length){
      renderEditor(note);
      tell('请核对下方的字段定义，再确认保存。');
      return;
     }
    }
    await api('/join-review/save',{...request,binding:editorPreview.binding,note,definitions:definitionsFor(content),
     ...(revision?{candidate_id:revision.id,candidate_version:revision.version}:{})});
    if(revision){
     mode='review';
     dialog.querySelector('h2').textContent='关联待办';
     await refresh();
     tell('已保存修订的关联，查询可使用新路径。');
    }else{
     dialog.close();
     onSaved('关联已保存，查询可使用此路径。');
    }
   }
  }catch(error){tell(error.message,true);}
  finally{busy=false;control.disabled=false;}
 });
 return {open};
}
