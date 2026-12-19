import {inline} from './inline.js';
const operators = {
 '=':'等于', '!=':'不等于', '>':'大于 / 晚于', '>=':'不少于 / 不早于',
 '<':'小于 / 早于', '<=':'不超过 / 不晚于', in:'属于集合', between:'介于（含边界）', prefix:'开头为',
};
const parameterLabels = {
 keyword:'关键词', publication_year:'发表年份', publication_year_start:'起始年份',
 publication_year_end:'结束年份', author:'作者', institution:'机构', topic:'主题',
 open_access:'开放获取', limit:'最多返回条数', identifier:'文献 ID 或 DOI',
};
const listValues = raw => raw.split(/\r?\n/).map(value=>value.trim()).filter(Boolean);
const pluralValue = op => op==='in'||op==='between';
const fieldName = field => field ? `${field.label} · ${field.table_label}` : '字段已不在当前目录';

function valueControl(field, value, attrs, esc) {
 if(field?.options){
  return `<select class="field-input" ${attrs}><option value="">请选择</option>
   ${Object.entries(field.options).map(([key,label])=>`<option value="${esc(key)}"${key===value?' selected':''}>${esc(label)}</option>`).join('')}</select>`;
 }
 const type=field?.type?.toLowerCase()==='date'?'date':field?.value_type==='number'||field?.value_type==='integer'?'number':'text';
 return `<input class="field-input" type="${type}" ${type==='number'?'step="any"':''} ${attrs} value="${esc(value)}">`;
}

function catalogEditor(host, model, esc) {
 const fields=new Map(model.fields.map(field=>[field.id,field]));
 const filters=model.filters.map(item=>({...item,value:Array.isArray(item.value)?[...item.value]:item.value}));
 const outputs=[...model.outputs], groups=[...model.groups], measures=model.measures.map(item=>({...item}));
 const collections={outputs,groups,measures,filters};
 const fixed=['diabetes_count','doris_people_count'].includes(model.kind);
 const detailed=model.kind==='records';
 const labels={filters:'筛选字段',outputs:'返回字段',groups:'分组字段',measures:'指标字段'};
 let picker=null;
 const isNumeric=field=>['integer','number'].includes(field.value_type);
 const selectedId=item=>typeof item==='object'?item.field:item;
 const fieldOptions=(mode, field)=>{
  if(mode==='outputs')return field.returnable;
  if(mode==='groups')return ['public','internal','health'].includes(field.classification);
  if(mode==='measures')return field.table===model.base && ['public','internal','health','identifier'].includes(field.classification);
  return true;
 };
 const measureKeys=field=>Object.keys(model.measure_options).filter(key=>
  key==='count_distinct'||(field&&isNumeric(field)&&field.classification!=='identifier'));

 function currentValues(item) {
  return Array.isArray(item.value)?item.value:[item.value];
 }
 function condition(item,index) {
  const field=fields.get(item.field);
  const permitted=Object.keys(operators).filter(op=>fixed?op==='=':op!=='prefix'||!field||field.value_type==='string'||item.op===op);
  const values=currentValues(item);
  const attrs=`data-filter-value="${index}"`;
  const input=item.op==='in'
   ?`<label>筛选值 <span class="query-revision-hint">每行一个</span><textarea class="field-input" rows="2" ${attrs}>${esc(values.join('\n'))}</textarea></label>`
   :item.op==='between'
   ?`<label>下界${valueControl(field,values[0],attrs+' data-bound="0"',esc)}</label><label>上界${valueControl(field,values[1],attrs+' data-bound="1"',esc)}</label>`
   :`<label>筛选值${valueControl(field,values[0],attrs,esc)}</label>`;
  return `<fieldset class="query-revision-row"><legend>条件 ${index+1}</legend>
   <div class="query-revision-fields"><label>字段<button type="button" class="button small query-field-button" data-pick="filters" data-index="${index}" ${fixed?'disabled':''}>${esc(fieldName(field))}</button></label>
    <label>比较方式<select class="field-input" data-filter-op="${index}">
     ${permitted.map(op=>`<option value="${op}"${op===item.op?' selected':''}>${operators[op]}</option>`).join('')}
    </select></label>${input}
    ${fixed?'':`<button type="button" class="button small" data-remove="filters" data-index="${index}">删除条件</button>`}</div>
   ${item.recommended&&fields.has(item.recommended)?`<div class="query-revision-hint">根据原问题，建议按姓名筛选。 <button type="button" class="button small" data-recommend="${index}">采用 ${esc(fields.get(item.recommended).label)}</button></div>`:''}</fieldset>`;
 }
 function selection(key,caption) {
  const items=collections[key];
  const ids=items.map(selectedId);
  const rows=items.map((item,index)=>{
   const field=fields.get(ids[index]);
   return `<li><button type="button" class="button small query-field-button" data-pick="${key}" data-index="${index}">${esc(fieldName(field))}</button>
    ${key==='outputs'&&item===model.identifier_field?'<small>用于区分同名记录</small>':''}
    ${key==='measures'?`<select class="field-input" aria-label="统计方式 ${index+1}" data-measure="${index}">${measureKeys(field).map(op=>
          `<option value="${op}"${item.op===op?' selected':''}>${esc(model.measure_options[op])}</option>`).join('')}</select>`:''}
    ${key==='outputs'?`<button type="button" class="button small" aria-label="上移 ${esc(field?.label)}" data-shift="-1" data-index="${index}"${index===0?' disabled':''}>↑</button>
     <button type="button" class="button small" aria-label="下移 ${esc(field?.label)}" data-shift="1" data-index="${index}"${index===ids.length-1?' disabled':''}>↓</button>`:''}
    <button type="button" class="button small" data-remove="${key}" data-index="${index}">移除</button></li>`;
  }).join('');
  return `<section><h3>${caption}</h3>${rows?`<ol class="query-revision-selection">${rows}</ol>`:''}
   <button type="button" class="button small" data-pick="${key}">添加${labels[key]}</button></section>`;
 }
 function populate() {
  const search=host.querySelector('#revision-field-search');
  const query=search.value.toLocaleLowerCase().trim();
  const normalized=query.split(/\s+/).filter(Boolean);
  const selected=picker.key==='outputs'||picker.key==='groups'
   ?new Set(collections[picker.key].filter((_,index)=>index!==picker.index)):new Set();
  const candidates=[...fields.values()].filter(field=>!selected.has(field.id)&&fieldOptions(picker.key,field)&&normalized.every(term=>
   [field.label,field.table_label,field.source_label,field.name,field.definition,...(field.aliases||[])]
    .some(value=>String(value??'').toLocaleLowerCase().includes(term))));
  const relevance=field=>[field.label,field.name,...(field.aliases||[])].some(value=>value.toLocaleLowerCase()===query)?2:
   query&&field.label.toLocaleLowerCase().includes(query)?1:0;
  candidates.sort((first,second)=>Number(second.connected)-Number(first.connected)||
   relevance(second)-relevance(first)||
   Number(second.table===model.base)-Number(first.table===model.base));
  host.querySelector('[data-revision-matches]').innerHTML=candidates.slice(0,30).map((field,index)=>`
   <button type="button" data-choose="${esc(field.id)}" ${field.connected?'':'disabled'}>
    <strong>${esc(field.label)}</strong><small>${esc(field.table_label)} · ${esc(field.source_label)}${field.connected?'':' · 来源未连接'}</small>
    ${index===0&&normalized.length&&field.connected?'<small>推荐</small>':''}
    ${field.definition?`<span>${esc(field.definition)}</span>`:''}</button>`).join('')||
   '<p>当前可用目录中没有匹配字段。</p>';
  host.querySelector('[data-revision-match-count]').textContent=candidates.length>30?'显示前 30 个匹配项，可继续缩小搜索。':'';
 }
 function render() {
  host.innerHTML=`<section><h3>查询条件</h3><p class="query-revision-hint">多项条件需要同时满足。</p>
   ${filters.map(condition).join('')}
   ${fixed?'':'<button type="button" class="button small" data-pick="filters">添加条件</button>'}</section>
   ${detailed?selection('outputs','返回字段'):fixed?`<section><h3>返回结果</h3><p>按已登记的统计范围返回汇总值。</p></section>`:
     model.kind==='tuple_count'?`<section><h3>联合去重数量</h3><p>按 ${esc(model.count_keys.map(k=>fields.get(k)?.label||fields.get(k)?.name||'已确认字段').join('、'))} 联合去重。可修改筛选条件，暂不支持追加分组或指标。</p></section>`:
     selection('groups','分组字段')+selection('measures','统计指标')+
     `<p class="query-revision-hint">${model.count_field&&!groups.length&&!measures.length?'按 '+esc(fields.get(model.count_field)?.name||'原统计字段')+' 去重计数。':'组合统计包含各组的基础记录数。'}</p>`}
   ${picker?`<section class="query-revision-picker" aria-label="选择${labels[picker.key]}">
     <div class="query-revision-picker-head"><h3>选择${labels[picker.key]}</h3><button type="button" class="button small" data-picker-close>关闭选择</button></div>
     <label>搜索字段<input class="field-input" id="revision-field-search" type="search" placeholder="输入字段名、逻辑表或业务含义"></label>
     <small data-revision-match-count></small><div class="query-revision-matches" data-revision-matches></div></section>`:''}`;
  if(picker){
   populate();
   host.querySelector('#revision-field-search').focus();
  }
 }
 function setField(key,index,id) {
  const items=collections[key];
  const previous=items[index];
  if(key==='filters'){
   items[index]={field:id,op:previous?.op||'=',value:previous?.value??''};
   if(items[index].op==='prefix'&&fields.get(id).value_type!=='string')items[index].op='=';
  } else if(key==='measures'){
   const allowed=measureKeys(fields.get(id));
   items[index]={field:id,op:allowed.includes(previous?.op)?previous.op:allowed[0]};
  } else {
   if(items.some((value,position)=>value===id&&position!==index))return false;
   items[index]=id;
   if(key==='groups'&&['person_count','distinct_count'].includes(model.kind)&&model.count_field&&!measures.length)
    measures.push({field:model.count_field,op:'count_distinct'});
  }
  return true;
 }
 host.addEventListener('input',event=>{
  const input=event.target;
  if(input.id==='revision-field-search'){populate();return;}
  if(!('filterValue' in input.dataset))return;
  const item=filters[Number(input.dataset.filterValue)];
  if(input.dataset.bound!==undefined){
   const values=currentValues(item);
   values[Number(input.dataset.bound)]=input.value;
   item.value=values;
  } else item.value=item.op==='in'?listValues(input.value):input.value;
 });
 host.addEventListener('change',event=>{
  const input=event.target;
  if(input.dataset.filterOp!==undefined){
   const item=filters[Number(input.dataset.filterOp)];
   const values=currentValues(item);
   item.op=input.value;
   item.value=pluralValue(item.op)?values:values[0]??'';
   render();
  }
  if(input.dataset.measure!==undefined)measures[Number(input.dataset.measure)].op=input.value;
 });
 host.addEventListener('click',event=>{
  const button=event.target.closest('button');
  if(!button)return;
  const data=button.dataset;
  const index=Number(data.index);
  if(data.pick){
   picker={key:data.pick,index:data.index===undefined?collections[data.pick].length:index};
  } else if(data.choose&&picker){
   if(!setField(picker.key,picker.index,data.choose))return;
   picker=null;
  } else if(data.pickerClose!==undefined){
   picker=null;
  } else if(data.recommend!==undefined){
   const position=Number(data.recommend);
   setField('filters',position,filters[position].recommended);
  } else if(data.remove){
   collections[data.remove].splice(index,1);
   picker=null;
  } else if(data.shift){
   const other=index+Number(data.shift);
   [outputs[index],outputs[other]]=[outputs[other],outputs[index]];
  } else return;
  render();
 });
 render();
 return ()=>({filters:filters.map(({field,op,value})=>({field,op,value})),outputs,groups,measures});
}

function serviceEditor(host, model, esc) {
 const selected=model.steps.map(step=>({id:step.id,params:{...step.params},outputs:[...step.outputs]}));
 const schemas=model.steps.map(step=>step.properties);
 function input(parameter, schema, value, index, required) {
  const attrs=`data-parameter="${esc(parameter)}" data-step="${index}"${required?' required':''}`;
  const choices=schema.enum||schema.items?.enum;
  if(choices||schema.type==='boolean'){
   const options=choices||[true,false];
   const chosen=Array.isArray(value)?value.map(String):[String(value)];
   return `<select class="field-input" ${attrs}${schema.type==='array'?' multiple':''}>
    ${schema.type==='array'?'':'<option value="">不限</option>'}
    ${options.map(option=>`<option value="${esc(option)}"${chosen.includes(String(option))?' selected':''}>${esc(option===true?'是':option===false?'否':option)}</option>`).join('')}</select>`;
  }
  if(schema.type==='array'||Array.isArray(value))return `<textarea class="field-input" rows="2" ${attrs}>${esc([value??[]].flat().join('\n'))}</textarea>`;
  const type=schema.type==='integer'||schema.type==='number'?'number':schema.format==='date'?'date':'text';
  return `<input class="field-input" type="${type}" ${attrs} value="${esc(value)}">`;
 }
 host.innerHTML=model.steps.map((step,index)=>`<section><h3>${esc(step.label)}</h3>
   <div class="query-revision-fields">${Object.entries(step.properties).filter(([name])=>!step.bindings.includes(name)).map(([name,schema])=>`
     <label>${esc(schema.title||parameterLabels[name]||name)}${input(name,schema,step.params[name],index,step.required.includes(name))}
     ${schema.description?`<small>${esc(schema.description)}</small>`:''}</label>`).join('')}</div>
   ${step.bindings.length?'<p class="query-revision-hint">来自上游步骤的输入沿用当前关联。</p>':''}
   <h4>返回字段</h4><div class="query-revision-service-columns">${step.columns.map(col=>`
    <label><input type="checkbox" data-output="${esc(col.name)}" data-step="${index}"${step.outputs.includes(col.name)?' checked':''}${step.fixed_outputs?' disabled':''}> ${esc(col.label)}</label>`).join('')}</div></section>`).join('');
 host.addEventListener('change',event=>{
  const input=event.target;
  const step=selected[Number(input.dataset.step)];
  if(!step)return;
  if(input.dataset.output){
   step.outputs=input.checked?[...step.outputs,input.dataset.output]:step.outputs.filter(name=>name!==input.dataset.output);
   return;
  }
  const key=input.dataset.parameter, schema=schemas[Number(input.dataset.step)][key];
  const raw=input.value.trim();
  const value=input.multiple?[...input.selectedOptions].map(option=>option.value):
   schema.type==='array'||input.tagName==='TEXTAREA'?listValues(raw):
   !raw?undefined:schema.type==='boolean'?raw==='true':
   schema.type==='integer'||schema.type==='number'?Number(raw):raw;
  if(value===undefined||(Array.isArray(value)&&!value.length))delete step.params[key];
  else step.params[key]=value;
 });
 return ()=>({steps:selected});
}

export function openQueryRevision({dialog,model,esc,submit}) {
 dialog.innerHTML=`<header><div><h2 id="query-revision-title">修改查询方案</h2>
  <p>更新预览后，确认当前方案才会执行查询。</p></div>
  <form method="dialog"><button type="submit" class="button small">关闭</button></form></header>
  <form class="query-revision-form"><div data-revision-editor></div>
   <p role="alert" data-revision-error></p><div class="query-revision-footer">
   <button type="submit" class="button primary">更新预览</button></div></form>`;
 const host=dialog.querySelector('[data-revision-editor]');
 const payload=model.kind==='service'?serviceEditor(host,model,esc):catalogEditor(host,model,esc);
 const form=dialog.querySelector('.query-revision-form');
 form.onsubmit=async event=>{
  event.preventDefault();
  const button=form.querySelector('button[type="submit"]');
  if(button.disabled)return;
  const message=form.querySelector('[data-revision-error]');
  message.textContent='';
  button.disabled=true;
  try{
   await submit({expected_version:model.version,...payload()});
   dialog.close();
  }catch(error){
   message.textContent=error.message;
   message.scrollIntoView({block:'nearest'});
  }finally{
   button.disabled=false;
  }
 };
 inline(dialog);
}
