import {inline} from './inline.js';
/** Configure and confirm a purpose-scoped dataset version. */
const statuses={pass:'通过',attention:'需处理',unverified:'未验证',limited:'有限验证',checked:'已完成检查',notice:'观察项'};
const repairs={trim:'去除首尾空白',date_iso:'统一日期',fill_missing:'填补空值',
 drop_missing:'删除该字段为空的行',scale:'单位换算'};

export async function openDatasetQuality({dialog,deliveryId,request,esc,date,download,qr,mode,build,legacy,context={}}) {
 const query=new URLSearchParams({delivery_id:deliveryId});
 const model=await request('dataset-quality?'+query);
 if(!dialog.isConnected)return;
 const fields=new Map(model.fields.map(field=>[field.name,field]));
 const label=name=>fields.get(name)?.label||name;
 const keyOption=(name,value,checked)=>`<option value="${esc(name)}"${checked?' selected':''}>${esc(value)}</option>`;
 const options=(dict,selected)=>Object.entries(dict).map(([key,value])=>keyOption(key,value,key===selected)).join('');
 const fieldOptions=(selected=[],filter=()=>true)=>model.fields.filter(filter).map(field=>
  keyOption(field.name,field.label+(field.label!==field.name?' · '+field.name:''),selected.includes(field.name))).join('');
 const single=(name,selected=[],caption='请选择',filter)=>`<select class="field-input" name="${name}">
  <option value="">${caption}</option>${fieldOptions(selected,filter)}</select>`;
 const multi=(name,selected)=>`<select class="field-input" name="${name}" multiple size="4">${fieldOptions(selected)}</select>`;
 const escValue=value=>typeof value==='object'&&value!==null?esc(JSON.stringify(value)):esc(value??'—');
 const lines=values=>(values||[]).map(value=>typeof value==='string'?value:JSON.stringify(value)).join('\n');
 const readLines=element=>element.value.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
 function typed(raw, field, allowNull=false){
  if(allowNull&&!raw.trim())return null;
  if(field?.type==='integer'||field?.type==='number'){
   if(!raw.trim()||!Number.isFinite(Number(raw)))throw Error('请填写有效的数值。');
   if(field.type==='integer'&&!Number.isSafeInteger(Number(raw)))throw Error('请填写可精确表示的整数。');
   return Number(raw);
  }
  if(field?.type==='boolean'){
   if(!/^(true|false)$/i.test(raw))throw Error('布尔值请填写 true 或 false。');
   return raw.toLowerCase()==='true';
  }
  return raw;
 }
 const manual=mode==='manual';
 dialog.innerHTML=`<header><div><h2 id="dataset-quality-title">${manual?'数据清洗':'高质量数据集构建'}</h2>
  <p>${model.scope.complete?'处理本次授权范围内的完整明细。':'处理本次已交付明细，质量结论限于本次返回范围。'}</p></div>
  <form method="dialog"><button class="button small">关闭</button></form></header>
  <p role="status" class="cleaning-message" data-dq-message hidden></p>
  <section class="cleaning-impact" data-dq-output aria-live="polite"></section>
  <div class="cleaning-actions dataset-quality-actions" data-dq-actions></div>
  <details data-dq-editor ${manual?'open':''}><summary>${manual?'编辑清洗规则':'高级设置 · 手动调整规则与模板'}</summary>
   <div class="cleaning-history" data-dq-templates></div>
   <form class="cleaning-form" data-dq-form></form>
   ${model.has_legacy_cleaning&&legacy?'<button type="button" class="button small" data-dq-legacy>查看原有清洗记录和方案</button>':''}
  </details>
  <details><summary>历史版本</summary><div class="cleaning-history" data-dq-versions></div></details>`;
 const $=selector=>dialog.querySelector(selector);
 const form=$('[data-dq-form]');
 const output=$('[data-dq-output]');
 const actions=$('[data-dq-actions]');
 let current=null;
 let working=false;

 function notice(text,error=false) {
  const slot=$('[data-dq-message]');
  slot.textContent=text;
  slot.hidden=!text;
  slot.classList.toggle('error',error);
  if(error)slot.scrollIntoView({block:'nearest'});
 }
 async function run(action) {
  if(working)return;
  working=true;
  notice('处理中…');
  const controls=[...dialog.querySelectorAll('button,input,select,textarea')].filter(control=>!control.disabled);
  controls.forEach(control=>{control.disabled=true;});
  try {await action();notice('');}
  catch(error){notice(error.message,true);}
  finally {controls.forEach(control=>{control.disabled=false;});working=false;}
 }
 function renderVersions() {
  const choices=[...model.versions].reverse().map(item=>
   keyOption(item.id,`${item.name} · ${date(item.created_at)} · ${item.rows} 条 · ${statuses[item.status]||item.status}`,false));
  $('[data-dq-versions]').innerHTML=choices.length?`<label>已生成的数据集版本<select class="field-input" data-dq-version>
   <option value="">选择版本</option>${choices.join('')}</select></label>`:'';
  const select=$('[data-dq-version]');
  if(select)select.onchange=()=>{
   if(!select.value)return;
   run(async()=>{
    const version=await request('dataset-quality/version/'+encodeURIComponent(select.value)+'?'+query);
    current=null;
    renderForm(version.options);
    paint(version,true);
   });
  };
 }
 function renderTemplates(){
  if(!model.templates.length)return;
  $('[data-dq-templates]').innerHTML=`<label>复用质量要求和规则<select class="field-input" data-dq-template>
   <option value="">选择匹配本次字段版本的模板</option>
   ${model.templates.map(item=>keyOption(item.id,item.name,false)).join('')}</select></label>`;
  $('[data-dq-template]').onchange=event=>{
   const item=model.templates.find(entry=>entry.id===event.target.value);
   if(item){current=null;renderForm(item.options);paint({report:{after:model.initial}});}
  };
 }
 function renderRecommendations(){
  const mode=form.elements.modality.value;
  const purpose=form.elements.purpose.value;
  const advice=Object.values(model.recommendations[mode]||{}).flat();
  if(['training','evaluation'].includes(purpose))advice.push('按对象检查训练、验证、评测集合重叠，并核对标注。');
  $('[data-dq-recommendations]').innerHTML=`<ul>${advice.map(line=>`<li>${esc(line)}</li>`).join('')}</ul>`;
  $('[data-dq-add-suggestions]').hidden=!model.suggested_checks[mode].length;
  $('[data-dq-interpolation]').hidden=mode!=='series'||['training','evaluation'].includes(purpose);
 }
 function addRow(kind, value={}) {
  const row=document.createElement('fieldset');
  row.className='cleaning-rule';
  row.dataset.kind=kind;
  const field=value.field||model.fields[0]?.name;
  const repairable=field=>field.operations.length>0;
  const category=kind==='check'?'检查规则':kind==='map'?'映射规则':'清洗规则';
  row.innerHTML=`<legend>${category}</legend><label>字段${single('field',[field],'请选择',kind==='check'?undefined:repairable)}</label>
   <div class="query-revision-fields" data-dq-params></div>
   <button type="button" class="button small" data-dq-delete>删除${category}</button>`;
  const slot=row.querySelector('[data-dq-params]');
  const input=(name,caption,content='',type='text')=>`<label>${caption}<input type="${type}" step="any" class="field-input" name="${name}" value="${esc(content??'')}"></label>`;
  function params(initial={}){
   const item=fields.get(row.querySelector('[name="field"]').value);
   if(kind==='map'){
    slot.innerHTML=input('from','原值',initial.from)+input('to','映射为（空白转缺失）',initial.to)+
     input('basis','映射依据',initial.basis);
    return;
   }
   const selections=kind==='check'?model.checks:Object.fromEntries((item?.operations||[]).map(key=>[key,repairs[key]]));
   const op=Object.hasOwn(selections,initial.op)?initial.op:Object.keys(selections)[0];
   const controls=`<label>规则<select class="field-input" name="op">${options(selections,op)}</select></label>`;
   let extras='';
   if(op==='range'||op==='length')extras=input('min','最小值',initial.min,'number')+input('max','最大值',initial.max,'number');
   if(op==='allowed')extras=`<label>允许值，每行一项<textarea class="field-input" name="values" rows="2">${esc(lines(initial.values))}</textarea></label>`;
   if(op==='format')extras=`<label>格式<select class="field-input" name="format">${options(model.formats,initial.format)}</select></label>`;
   if(op==='compare'||op==='paired')extras=`<label>关联字段${single('other',initial.other?[initial.other]:[])}</label>`;
   if(op==='compare')extras+=`<label>关系<select class="field-input" name="relation">${options({eq:'等于',le:'小于或等于',ge:'大于或等于'},initial.relation)}</select></label>
    <label>比较口径<select class="field-input" name="as">${options({value:'原值',number:'数值',timestamp:'时间'},initial.as)}</select></label>`;
   if(op==='fill_missing')extras=input('value','填充值',initial.value);
   if(op==='scale'&&item?.unit)extras='<p>当前单位 · '+esc(item.unit)+'。平台自动核对并计算换算系数。</p>'+
    input('target_unit','目标单位',initial.target_unit)+input('decimals','保留小数位（可选）',initial.decimals,'number');
   else if(op==='scale')extras=input('factor','乘数',initial.factor,'number')+input('offset','加数',initial.offset??0,'number')+
    input('target_unit','换算后单位',initial.target_unit)+input('decimals','保留小数位（可选）',initial.decimals,'number')+
    input('basis','换算依据',initial.basis);
   slot.innerHTML=controls+extras+(kind==='check'?input('basis','检查依据（可选）',initial.basis):'');
   slot.querySelector('[name="op"]')?.addEventListener('change',event=>params({op:event.target.value}));
  }
  row.querySelector('[name="field"]').addEventListener('change',()=>{
   if(kind==='repair')params();
  });
  row.querySelector('[data-dq-delete]').onclick=()=>{row.remove();current=null;};
  params(value);
  form.querySelector(`[data-dq-rows="${kind}"]`).append(row);
 }
 function renderForm({spec,repair={}}){
  current=null;
  form.innerHTML=`<div class="query-revision-fields">
   <label>数据集名称<input class="field-input" name="name" maxlength="80" value="${esc(spec.name)}"></label>
   <label>使用目的<select class="field-input" name="purpose">${options(model.purposes,spec.purpose)}</select></label>
   <label>数据类型<select class="field-input" name="modality">${options(model.modalities,spec.modality)}</select></label>
   <label>每行代表什么<input class="field-input" name="grain" maxlength="200" value="${esc(spec.grain)}" placeholder="例如一次观测"></label></div>
   <details><summary>字段和记录口径</summary>
    <p class="query-revision-hint">按 Command 或 Ctrl 可在列表中多选。</p>
    <div class="query-revision-fields"><label>必需字段${multi('required',spec.required)}</label>
     <label>记录唯一键${multi('key',spec.key)}</label><label>对象或序列标识${multi('entity',spec.entity)}</label>
    </div></details>
   <details><summary>覆盖、时间和划分</summary><div class="query-revision-fields">
    <label>覆盖分组字段${single('group',spec.group,'无')}</label>
    <label>预期覆盖类别，每行一项<textarea class="field-input" name="expected" rows="2">${esc(lines(spec.expected))}</textarea></label>
    <label>时间列${single('time',spec.time,'无')}</label><label>最长采样间隔（秒）<input class="field-input" name="gap_seconds" type="number" min="1" step="any" value="${esc(spec.gap_seconds??'')}"></label>
    <label>标签字段${single('label',spec.label,'无')}</label><label>训练、验证、评测划分字段${single('split',spec.split,'无')}</label>
    </div></details>
   <details><summary>本场景建议</summary><div data-dq-recommendations></div>
    <button type="button" class="button small" data-dq-add-suggestions>采用建议的专项检查</button></details>
   <details><summary>专项检查</summary><div data-dq-rows="check"></div>
    <button type="button" class="button small" data-dq-add="check">添加检查</button></details>
   <details ${manual||repair.rules?.length||repair.maps?.length||repair.deduplicate||repair.interpolate?'open':''}><summary>修补规则</summary>
    <p class="query-revision-hint">从原始交付重放全部已选规则，先预览影响，再生成新版本。</p>
    <label class="mini-check"><input type="checkbox" name="deduplicate"${repair.deduplicate?' checked':''}> 按全部交付列整行去重</label>
    <div data-dq-rows="repair"></div><div data-dq-rows="map"></div>
    <div class="cleaning-actions"><button type="button" class="button small" data-dq-add="repair">添加清洗规则</button>
     <button type="button" class="button small" data-dq-add="map">添加值映射</button></div>
    <div class="query-revision-fields" data-dq-interpolation><label>插值字段${single('interpolation_field',repair.interpolate?[repair.interpolate.field]:[],'保留缺口',field=>field.type==='number'&&field.operations.length>0)}</label>
     <label>插值允许的最长观测间隔（秒）<input class="field-input" name="interpolation_max" type="number" min="1" value="${esc(repair.interpolate?.max_seconds??'')}"></label></div>
   </details><button type="submit" class="button primary small">${manual?'预览清洗':'预览调整'}</button>`;
  spec.checks.forEach(item=>addRow('check',item));
  (repair.rules||[]).forEach(item=>addRow('repair',item));
  (repair.maps||[]).forEach(item=>addRow('map',item));
  renderRecommendations();
 }
 function payload(){
  const selection=(name)=>[...form.elements[name].selectedOptions].map(option=>option.value).filter(Boolean);
  const spec={};
  for(const key of ['name','purpose','modality','grain'])spec[key]=form.elements[key].value;
  for(const key of ['required','key','entity','group','time','label','split'])spec[key]=selection(key);
  const group=fields.get(spec.group[0]);
  spec.expected=readLines(form.elements.expected).map(value=>typed(value,group));
  spec.gap_seconds=form.elements.gap_seconds.valueAsNumber||null;
  spec.checks=[];
  const repair={rules:[],maps:[],deduplicate:form.elements.deduplicate.checked,interpolate:null};
  for(const row of form.querySelectorAll('[data-kind]')){
   const val=name=>row.querySelector(`[name="${name}"]`)?.value;
   const field=val('field'), op=val('op'), item=fields.get(field);
   if(!field)throw Error('请为每条规则选择字段。');
   if(row.dataset.kind==='map'){
    repair.maps.push({field,from:typed(val('from'),item),to:typed(val('to'),item,true),basis:val('basis')});
   }else if(row.dataset.kind==='repair'){
    const rule={field,op};
    if(op==='fill_missing')rule.value=typed(val('value'),item);
    if(op==='scale')Object.assign(rule,{standard:!!item?.unit,factor:Number(val('factor')),offset:Number(val('offset')),
       target_unit:val('target_unit'),basis:val('basis')||'',...(val('decimals')!==''?{decimals:Number(val('decimals'))}:{})});
    repair.rules.push(rule);
   }else{
    const rule={op,field,basis:val('basis')};
    if(op==='range'||op==='length'){rule.min=typed(val('min'),{type:'number'});rule.max=typed(val('max'),{type:'number'});}
    if(op==='allowed')rule.values=readLines(row.querySelector('[name="values"]')).map(value=>typed(value,item));
    if(op==='format')rule.format=val('format');
    if(op==='paired'||op==='compare')rule.other=val('other');
    if(op==='compare'){rule.as=val('as');rule.relation=val('relation');}
    spec.checks.push(rule);
   }
  }
  if(!$('[data-dq-interpolation]').hidden&&form.elements.interpolation_field.value){
   repair.interpolate={field:form.elements.interpolation_field.value,max_seconds:form.elements.interpolation_max.valueAsNumber};
  }
  return {spec,repair};
 }

 function paint(item,saved=false){
  const {report}=item;
  const assessment=report.after;
  const before=report.before||assessment;
  const table=(head,body)=>`<div class="table-scroll" tabindex="0"><table class="result-table"><thead><tr>
   ${head.map(text=>`<th>${esc(text)}</th>`).join('')}</tr></thead><tbody>${body}</tbody></table></div>`;
  const row=(...values)=>`<tr>${values.map(value=>`<td>${escValue(value)}</td>`).join('')}</tr>`;
  const beforeChecks=new Map(before.checks.map(check=>[check.title,check]));
  const coverage=assessment.join_coverage;
  const repairsUsed=report.repair?.rules||[];
  const automatic=item.automatic_actions;
  const deferred=[];
  if(assessment.duplicates)deferred.push(`发现 ${assessment.duplicates} 条完全重复行。核对记录粒度后，可在清洗规则中去重。`);
  const missing=assessment.profile.filter(field=>field.missing).length;
  if(missing)deferred.push(`${missing} 个字段仍有缺失。确定填充值或删除口径后，可在清洗规则中处理。`);
  if(assessment.profile.some(field=>field.possible_outliers>0))deferred.push('检测到可能的极端值，建议先核对取值范围或计量单位。');
  const suggestions=saved?automatic:manual?model.automatic_actions:null;
  output.innerHTML=`<h3>${saved?(automatic?'自动构建已完成':'数据集版本已生成'):item.preview_token?'质检与修补预览':'数据体检'}</h3>
   <p>${esc(statuses[assessment.status]||assessment.status)} · ${assessment.columns} 列 · ${before.rows} → ${assessment.rows} 条${saved?' · '+esc(item.id):''}</p>
   ${suggestions?`<details open><summary>${saved?'自动处理规则和依据':'系统建议的清洗规则'}</summary>${
    suggestions.length?`<ul>${suggestions.map(rule=>`<li>${rule.field?esc(label(rule.field))+' · ':''}${esc(rule.label)}。 ${esc(rule.basis)}</li>`).join('')}</ul>`
     :'<p>本次明细没有适合自动应用的修补规则。</p>'}</details>`:''}
   ${deferred.length?`<details><summary>待核对的质量问题</summary><ul>${deferred.map(text=>`<li>${esc(text)}</li>`).join('')}</ul></details>`:''}
   ${!assessment.rows?'<p>本次范围内没有可检查的记录。</p>':''}
   ${coverage?.status==='complete'? `<p>关联输入 ${coverage.input_rows} 条，匹配 ${coverage.matched_rows} 条，未匹配 ${coverage.unmatched_rows} 条，一对多扩张 ${coverage.expanded_rows} 条。</p>`:''}
   <details ${item.preview_token?'open':''}><summary>检查结果与分母</summary>${table(['检查','状态','检查范围','处理前问题','处理后问题','依据或限制'],
    assessment.checks.map(check=>row(check.title,statuses[check.status],check.checked,beforeChecks.get(check.title)?.failed??'—',check.failed,check.detail)).join(''))}</details>
   <details><summary>字段缺失、类型与极端值筛查</summary>${table(['字段','处理前缺失','处理后缺失','类型异常','可能极端值','处理后记录'],
    assessment.profile.map((item,index)=>row(label(item.field),before.profile[index].missing,item.missing,item.invalid_type,item.possible_outliers,item.total)).join(''))}
    <p class="query-revision-hint">数值极端值按中位数绝对偏差筛查，属于观察项。</p></details>
   ${assessment.group_count?`<details><summary>分组覆盖 · ${assessment.group_count} 组</summary>${assessment.group_count>30?'<p>显示记录数最多的 30 组。</p>':''}
     ${table(['分组','记录数','必需字段缺失'],assessment.groups.map(group=>row(group.value,group.rows,
      Object.entries(group.missing_required).map(([name,count])=>label(name)+' '+count).join('、'))).join(''))}</details>`:''}
   ${report.repair?`<details open><summary>修补影响</summary><p>改值 ${report.repair.changed_rows} 条，去除重复 ${report.repair.deduplicated_rows} 条，删除缺失 ${report.repair.deleted_missing} 条。</p>
    <ul>${repairsUsed.map(rule=>`<li>${esc(label(rule.field))} · ${esc(rule.label)} · ${rule.affected} 条</li>`).join('')}</ul></details>`:''}
   ${report.repair?.samples?.length?`<details><summary>查看修补前后样例</summary>
    ${table(['原结果行','处置','阶段',...item.sample.columns.map(label)],report.repair.samples.map(change=>
      row(change.row,change.action,'修补前',...change.before)+(change.after?row(change.row,change.action,'修补后',...change.after):'')).join(''))}</details>`:''}
   ${item.sample?.rows.length?`<details><summary>查看前 ${item.sample.rows.length} 条交付样例</summary>
    ${table(item.sample.columns.map(label),item.sample.rows.map(record=>row(...record)).join(''))}</details>`:''}`;
  actions.innerHTML=saved?`${download?'<button type="button" class="button small" data-dq-download>下载数据集与报告</button>':''}
    ${qr?'<button type="button" class="button small" data-dq-qr>数据集下载二维码</button>':''}`:
    item.preview_token?`${model.can_save_template?'<label>另存为模板（可选）<input class="field-input" data-dq-template-name maxlength="80"></label>':''}
    <button type="button" class="button primary small" data-dq-apply>确认生成数据集版本</button>`:'';
  if(saved){
   const full=document.createElement('details');
   full.innerHTML='<summary>完整质量报告</summary>';
   full.append(...output.childNodes);
   const gaps=assessment.profile.reduce((n,x)=>n+x.missing,0);
   const total=assessment.columns*assessment.rows;
   const complete=total?((total-gaps)/total*100).toFixed(1)+'%':'—';
   const fixes=(automatic||repairsUsed).map(r=>[r.field?label(r.field):'',r.label||repairs[r.op]||r.op].filter(Boolean).join(' · '));
   const pending=deferred.length||assessment.status==='attention';
   output.innerHTML=`<h3>${pending?'检查完成，仍有待核对项':automatic&&!fixes.length?'未发现适合自动修复的问题':'数据集已生成'}</h3>
    <div class="dg-stats"><div><b>${before.rows} → ${assessment.rows}</b>记录数</div><div><b>${complete}</b>非缺失比例</div><div><b>${assessment.duplicates??'—'}</b>整行重复</div></div>
    ${report.repair?'<p>调整 '+report.repair.changed_rows+' 行 · 去重 '+report.repair.deduplicated_rows+' 行 · 移除缺失 '+report.repair.deleted_missing+' 行</p>':''}
    ${fixes.length?'<p>已应用 · '+esc(fixes.slice(0,3).join('、'))+(fixes.length>3?' 等 '+fixes.length+' 项':'')+'</p>':''}
    ${deferred.length?'<p>'+esc(deferred.join(' '))+'</p>':''}
    <label>补充清洗要求（可选）<textarea data-natural rows="2" maxlength="1200" placeholder="例如按全部字段整行去重"></textarea></label>
    <div class="actions"><button type="button" class="button small" data-adjust>预览清洗方案</button><button type="button" class="button small primary" data-next>进一步分析</button></div>`;
   output.append(full);
   if(!context.start){
    $('[data-adjust]').hidden=true;$('[data-next]').hidden=true;
   }
   const ready=context.select?.(item.id);
   ready?.catch(e=>notice(e.message,true));
   async function proceed(cleaning){
    const goal=$('[data-natural]').value.trim();
    try{
     await ready;
     dialog.close();
     await context.start({cleaning,goal:cleaning?goal:''});
    }catch(e){if(dialog.isConnected&&!dialog.open)inline(dialog);notice(e.message,true)}
   }
   $('[data-adjust]').onclick=()=>proceed(true);
   $('[data-next]').onclick=()=>proceed(false);
   if(download)$('[data-dq-download]').onclick=()=>run(()=>download(item.id));
   if(qr)$('[data-dq-qr]').onclick=()=>run(async()=>{
    await qr(item.id);
    dialog.close();
   });
  }else if(item.preview_token){
   $('[data-dq-apply]').onclick=()=>run(async()=>{
    if(current!==item)throw Error('配置有修改，请重新预览。');
    const result=await request('dataset-quality/apply',{delivery_id:deliveryId,...item.options,
     preview_token:item.preview_token,confirmed:true,template_name:$('[data-dq-template-name]')?.value||''});
    const updated=await request('dataset-quality?'+query);
    model.versions=updated.versions;
    model.templates=updated.templates;
    current=null;
    renderVersions();
    renderTemplates();
    paint(result,true);
   });
  }
 }
 form.addEventListener('click',event=>{
  if(event.target.closest('[data-dq-add-suggestions]')){
   const active=form.querySelector('[data-dq-rows="check"]');
   for(const rule of model.suggested_checks[form.elements.modality.value]){
    const exists=[...active.children].some(row=>row.querySelector('[name="field"]').value===rule.field
     &&row.querySelector('[name="op"]').value===rule.op);
    if(!exists)addRow('check',rule);
   }
   current=null;
   active.closest('details').open=true;
   return;
  }
  const button=event.target.closest('[data-dq-add]');
  if(!button)return;
  current=null;
  addRow(button.dataset.dqAdd);
 });
 form.addEventListener('input',()=>{
  current=null;
  const apply=$('[data-dq-apply]');
  if(apply)apply.disabled=true;
 });
 form.addEventListener('change',event=>{
  if(['purpose','modality'].includes(event.target.name))renderRecommendations();
 });
 form.onsubmit=event=>{
  event.preventDefault();
  run(async()=>{
   const result=await request('dataset-quality/preview',{delivery_id:deliveryId,...payload()});
   current=result;
   paint(result);
   output.scrollIntoView({block:'nearest'});
  });
 };
 renderForm({spec:model.spec,repair:model.repair});
 renderTemplates();
 renderVersions();
 paint({report:{after:model.initial}});
 const legacyButton=$('[data-dq-legacy]');
 if(legacyButton)legacyButton.onclick=()=>run(async()=>{
  await legacy();
  dialog.close();
 });
 inline(dialog);
 if(!manual)await run(async()=>{
  const result=context.product?await request('dataset-quality/version/'+encodeURIComponent(context.product)+'?'+query):await build();
  if(!model.versions.some(version=>version.id===result.id)){
   model.versions.push({id:result.id,created_at:result.created_at,name:result.options.spec.name,
    rows:result.report.after.rows,status:result.report.after.status});
  }
  renderVersions();
  renderForm(result.options);
  paint(result,true);
 });
}
