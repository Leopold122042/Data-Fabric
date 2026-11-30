import {api,action,list,need,show,form,edit,init,$,tabs,message,selected} from './ui.js?v=0.1.28';

const datasetFields = [
 ['name','服务名称'],
 ['grain','数据粒度（每行代表什么）'],
 ['description','数据集用途和范围','textarea'],
 ['sql','目录查询 SQL','textarea'],
 ['adjustable','允许调用时调整已登记的等值或范围条件','checkbox'],
];
const datasetExample = 'SELECT w.title, w.doi, w.publication_date\nFROM openalex_works AS w\nWHERE w.publication_year >= 2024\nORDER BY w.publication_date DESC';

async function datasetForm(draft, error) {
 const result = form('数据集服务草稿',datasetFields,draft);
 const sql = $('#fields [name="sql"]');
 const note = document.createElement('small');
 note.id = 'dataset-sql-help';
 note.textContent = '填写一条带 WHERE 的 SELECT。多表使用已登记的关联。请省略 LIMIT，由平台核验是否能完整交付。';
 sql.before(note);
 sql.setAttribute('aria-describedby',note.id);
 sql.placeholder = datasetExample;
 for (const [name,placeholder] of [
  ['name','例如，医学文献研究数据集'],
  ['grain','例如，每行一篇文献'],
  ['description','说明纳入范围、排除条件或适用的科研用途'],
 ]) $('#fields [name="'+name+'"]').placeholder = placeholder;
 $('#form-error').textContent = error;
 const submit = $('#edit-form [type="submit"]');
 const originalLabel = submit.textContent;
 submit.textContent = '保存草稿';
 try { return await result; }
 finally { submit.textContent = originalLabel; }
}

function showDataset(service, title = '数据集定义') {
 const definition = service.dataset_definition;
 show({
  '名称':service.name,
  '用途和范围':service.description,
  '数据粒度':definition.grain,
  '输出字段':definition.columns.map(column=>({
   '字段':column.name,'业务名称':column.label||column.name,'类型':column.type,'来源':column.source,
  })),
  '调用条件':definition.parameters?.length
   ? definition.parameters.map(parameter=>parameter.label||parameter.name).join('、')
   : '使用已登记的筛选条件',
  '目录查询 SQL':definition.sql,
 },title);
}

function focusService(serviceId) {
 const url = new URL(location.href);
 url.searchParams.set('selected',serviceId);
 window.history.replaceState(null,'',url);
 $('#search').value = '';
}

async function saveDataset(load, service = null) {
 if (service && !['draft','adjusting'].includes(service.lifecycle)) {
  throw Error('请先将服务流转到可编辑状态。');
 }
 let draft = service ? {
  name:service.name,description:service.description,grain:service.dataset_definition.grain,
  sql:service.dataset_definition.sql,adjustable:service.dataset_definition.adjustable,
 } : {};
 let error = '';
 let saved;
 while (!saved) {
  draft = await datasetForm(draft,error);
  if (!draft) return;
  try {
   saved = await api('/dataset-services',{...draft,
    ...(service?{id:service.id,expected_version:service.version}:{})});
  } catch (failure) {
   error = failure.message;
  }
 }
 focusService(saved.id);
 await load();
 showDataset(saved,'数据集服务草稿');
 message('草稿已保存。请提交审核并执行发布验证，验证通过后可进入试用和正式发布。');
}

async function main(){
if(!await init('服务发布中心','服务登记、样例验证和生命周期分别留痕。原预置服务标为历史演示，不能据此宣称新发布验收已通过。'))return;let kind='service';const load=()=>list(kind);$('#refresh').onclick=load;tabs([['service','服务'],['validation','验证记录'],['notice','变更影响']],async v=>{kind=v;await load();});
const fields=[['name','服务名称'],['service_type','服务类型','select',[['query','数据查询'],['metric','指标计算'],['processing','数据处理'],['model','模型分析'],['verification','结果核验']]],['mode','发布模式','select',[['regular','常态上架'],['demand','需求牵引'],['joint','联合发布']]],['visibility','可见范围','select',[['internal','院内'],['specified','指定主体'],['approval','审核准入']]],['purpose','用途'],['output','输出结果'],['audience','适用对象'],['conditions','使用条件'],['provider','供给主体','text',[],'demo-provider'],['source_scope','数据来源范围'],['update_period','更新周期'],['quality_commitment','质量承诺'],['restrictions','使用限制'],['metering','计量方式'],['handler_id','已有执行端点ID'],['source_objects','来源对象ID（逗号分隔）','list'],['concept_ids','概念ID（逗号分隔）','list'],['allowed_subjects','指定主体（逗号分隔）','list'],['demand_id','来源需求ID（定制必填）'],['lead_provider','牵头方（联合必填）'],['responsibilities','参与方及分工（联合必填）','textarea'],['input_schema','输入模式','json',[],{type:'object'}],['output_schema','输出模式','json',[],{type:'object'}],['sample_input','样例输入','json',[],{}]];
action('查看服务使用',()=>{location.href='/static/management/work-orders.html?service='+encodeURIComponent(need().id);});
action('新建数据集服务',()=>saveDataset(load),'#actions',{key:'service.create',tabs:['service']});
action('新建服务',async()=>{const q=new URLSearchParams(location.search);const b=await form('服务草稿',fields,{source_objects:[q.get('source_object')].filter(Boolean),source_scope:q.get('source_name')||''});if(b){show(await api('/services',b));await load();}});
action('查看数据集定义',()=>showDataset(need()),'#actions',()=>selected?.dataset_definition
 ? {key:'service.read',tabs:['service'],selected:true} : null);
action('编辑服务',()=>{
 if(kind!=='service') throw Error('请切换到服务列表');
 const service=need();
 if(service.dataset_definition) return saveDataset(load,service);
 if(service.dataset_builtin) throw Error('此示例的数据集定义由平台维护，可以在此调整发布状态。');
 return edit('service','/services','编辑草稿（已发布服务先调整）',fields,service);
});
const passedValidations=new Map();
action('执行发布验证',async()=>{
 if(kind!=='service') throw Error('请选择服务');
 const service=need();
 const validation=await api('/services/'+service.id+'/validate',{});
 if(validation.passed) passedValidations.set(service.id,validation);
 else passedValidations.delete(service.id);
 show(validation,'六项验证记录');
 if(service.dataset_definition) message(validation.passed?'发布验证已通过。可继续变更发布状态。':'数据集发布验证未通过。请查看验证记录并修正后重试。',!validation.passed);
});
action('变更状态',async()=>{
 if(kind!=='service') throw Error('请选择服务');
 const service=need();
 const options={
  draft:[['review','提交审核']],
  review:[['trial','进入试用'],['draft','退回草稿']],
  trial:[['published','正式发布'],['draft','退回草稿']],
  published:[['adjusting','调整'],['retired','退出']],
  adjusting:[['review','提交审核'],['retired','退出']],
 }[service.lifecycle];
 if(!options) throw Error('当前服务状态没有可用的流转方式。');
 const validated=passedValidations.get(service.id);
 const validationId=validated?.service_version===service.version?validated.id:service.validation_id;
 const body=await form('生命周期变更',[
  ['target','目标状态','select',options],
  ['validation_id','通过的验证记录 ID（进入试用和正式发布时必填）'],
  ['reason','流转原因','textarea'],
 ],{validation_id:validationId});
 if(body){
  show(await api('/services/'+service.id+'/transition',{...body,expected_version:service.version}));
  if(service.dataset_definition) focusService(service.id);
  await load();
 }
});
action('定制转常态',async()=>{show(await api('/services/'+need().id+'/regularize',{expected_version:need().version}));await load();});action('历史版本',async()=>show(await api('/items/'+kind+'/'+need().id+'/history')));await load();

action('登记稳定组合',()=>edit('service','/services/compose','需版本化方案与三次成功运行证据',[...fields,['plan_id','供给方案ID'],['plan_version','供给方案版本','number']]));

}
main().catch(error=>{const host=document.querySelector('#status');if(host)host.textContent=error.message;});
