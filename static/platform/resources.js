import {$,api,element,link,button,table,status} from './common.js?v=0.1.28';
import {allowed,ready} from '/static/shared/access.js?v=0.1.104';
import {relationshipWorkspace} from '/static/management/join-review.js?v=0.1.116';
import {logicalTableWorkspace} from '/static/management/logical-tables.js?v=0.1.140';
const access=await ready();
const relationships=Number(access.principal.level)===5&&allowed('relation.create')
 ?relationshipWorkspace({onSaved:status}):null;
const workbench=relationships&&allowed('object.annotate')?logicalTableWorkspace(async()=>{
 const id=selected?.id;
 await load();
 selected=rows.find(row=>row.id===id);
 if(selected){render();detail(selected);}
 else $('#resource-detail').replaceChildren(element('h2','资源详情'),element('p','选择数据表，查看结构及后续操作。'));
}):null;
if(relationships){
 const review=button('关联待办',()=>relationships.open('review'));
 $('.demo-toolbar-actions').prepend(review);
}
if(workbench){
 const manage=button('逻辑表工作台',()=>workbench.open(selected?.object?.id));
 manage.classList.add('mf-button-primary');
 $('.demo-toolbar-actions').prepend(manage);
}
let objects=[],services=[],mappings=[],rows=[],selected=null,page=0;const size=10;
$('#origin').value=new URLSearchParams(location.search).get('origin')||'all';
function formatSize(bytes){
 if(!Number.isFinite(bytes))return '—';
 const units=['B','KB','MB','GB','TB'];
 let i=0;
 while(bytes>=1024&&i<units.length-1){bytes/=1024;i++;}
 return bytes.toLocaleString('zh-CN',{maximumFractionDigits:2})+' '+units[i];
}
let direction=0;
$('#size-sort').onclick=()=>{
 direction=direction===-1?1:-1;
 $('#size-sort').textContent='表大小 '+(direction===1?'↑':'↓');
 page=0;render();
};
async function load(){status('正在读取本地与云盘目录…');const results=await Promise.allSettled([api('/api/management/items/object?include_sizes=true'),api('/api/external/discovery/catalog'),api('/api/external/platform/status'),api('/api/management/items/service'),api('/api/management/items/mapping')]);objects=results[0].value?.items||[];services=results[3].value?.items||[];mappings=results[4].value?.items||[];const cloud=results[1].value||{tables:[],collections:[]},connected=results[2].value?.connected||false;const registered=new Map(objects.filter(o=>o.kind==='table'&&o.status!=='deleted'&&o.source_id.startsWith('cloud-')).map(o=>[o.table,o]));rows=objects.filter(o=>o.kind==='table'&&o.status!=='deleted'&&!o.source_id.startsWith('cloud-')).map(o=>({id:o.id,name:o.meaning||o.name,source:o.source_id,origin:'local',object:o,fields:objects.filter(f=>f.kind==='field'&&f.source_id===o.source_id&&f.table===o.table&&f.status!=='deleted')}));for(const t of cloud.tables){const obj=registered.get(t.id);rows.push({id:t.id,name:t.name,source:'云盘工作表',origin:'cloud',external:t,connected,object:obj,fields:obj?objects.filter(f=>f.kind==='field'&&f.table===t.id&&f.source_id===obj.source_id&&f.status!=='deleted'):[]});}for(const c of cloud.collections)rows.push({id:c.id,name:c.name,source:'统一虚拟表',origin:'cloud',collection:c,connected,fields:[]});const currentCloud=new Set(cloud.tables.map(t=>t.id));for(const [id,obj] of registered){if(!currentCloud.has(id))rows.push({id,name:obj.meaning||obj.name,source:'已纳管云盘结构',origin:'cloud',object:obj,fields:objects.filter(f=>f.kind==='field'&&f.table===id&&f.source_id===obj.source_id&&f.status!=='deleted'),connected:false});}
const sizes=results[0].value?.table_sizes;
for(const row of rows){
 const local=row.object?sizes?.[row.object.id]:0;
 const cloudBytes=(row.external||row.collection)?.metadata_bytes;
 row.bytes=Number.isFinite(local)&&(!(row.external||row.collection)||Number.isFinite(cloudBytes))
   ?local+(cloudBytes??0):null;
}
const stats=$('#resource-stats');
stats.replaceChildren();
const partial=results.slice(0,2).some(x=>x.status==='rejected');
const total=rows.reduce((sum,r)=>sum+r.bytes,0);
for(const [name,value] of [['逻辑表总数',partial?'暂不可用':rows.length+' 张'],
 ['逻辑表总大小',partial||rows.some(r=>r.bytes===null)?'暂不可用':formatSize(total)]]){
 const d=element('div');d.append(element('b',value),element('span',name));stats.append(d);
}
page=0;render();const failures=results.map((r,i)=>r.status==='rejected'?['平台目录','云盘目录','云盘状态','服务关系','概念映射'][i]+'：'+r.reason.message:null).filter(Boolean);status(failures.length?'部分信息不可用：'+failures.join('；'):'目录已更新；实际数据在查询时按权限读取。',!!failures.length);}
function render(){const q=$('#resource-search').value.toLowerCase(),origin=$('#origin').value;const found=rows.filter(r=>(origin==='all'||r.origin===origin)&&(r.name+' '+r.source+' '+(r.external?.columns||r.fields.map(f=>f.name)).join(' ')).toLowerCase().includes(q));if(direction)found.sort((a,b)=>a.bytes===null?Number(b.bytes!==null):b.bytes===null?-1:direction*(a.bytes-b.bytes));
const host=$('#resource-list');host.replaceChildren();for(const r of found.slice(page*size,(page+1)*size)){const card=element('div','','resource-row'+(selected?.id===r.id?' is-selected':'')),info=element('div');info.append(button(r.name,()=>{selected=r;render();detail(r);}));info.append(element('p',r.source+' · '+(r.collection?'组合目录':r.object?'已纳入平台目录':'待纳管')+' · '+(r.external?.columns?.length??r.fields.length)+' 个字段'));const amount=element('span',formatSize(r.bytes),'table-bytes');
amount.title=r.bytes===null?'大小暂不可用':r.bytes.toLocaleString('zh-CN')+' 字节';
card.append(info,amount);host.append(card);}if(!found.length)host.append(element('p','暂无匹配资源，请接入数据或调整筛选。','mf-panel-body'));const pager=$('#resource-pager');pager.replaceChildren();const prev=button('上一页',()=>{page--;render();}),next=button('下一页',()=>{page++;render();});prev.disabled=page===0;next.disabled=(page+1)*size>=found.length;pager.append(prev,element('span',`${page+1}/${Math.max(1,Math.ceil(found.length/size))} 页 · ${found.length} 项`),next);}
function detail(r){const host=$('#resource-detail');host.replaceChildren(element('h2',r.name),element('p',r.source+' · '+(r.origin==='cloud'?(r.connected?'当前云盘已连接':'查询时需要连接所属云盘'):'本地数据源')));const actions=element('div','','management-toolbar');host.append(actions);if(r.origin==='cloud')actions.append(link('检测与访问授权','/static/platform/connections.html#external-governance'));
if(r.origin==='cloud')actions.append(link('查询此资源','/static/platform/connections.html?external_table='+encodeURIComponent(r.id)+'#cloud-query'));
if(workbench&&r.object?.status==='active'){
 actions.append(button('打开逻辑表工作台',()=>workbench.open(r.object.id)));
}
if(r.external&&!r.object)actions.append(button('纳入平台目录',async()=>{if(!confirm('将此表的名称和字段结构共享到平台目录？不会复制源数据或共享云盘凭证。'))return;const result=await api('/api/external/platform/publish',{table_ids:[r.id],share_metadata:true});await load();const updated=rows.find(x=>x.id===r.id);if(updated){selected=updated;detail(updated);}status(result.message);}));
if(r.object){const ids=r.fields.map(f=>f.id),query=new URLSearchParams({source_object:r.object.id,fields:ids.join(','),source_name:r.name});actions.append(link('建立概念映射','/static/management/semantic.html?'+query),link('登记数据服务','/static/management/services.html?'+query),link('提交数据需求','/static/management/intake.html?'+query));if(r.origin==='local')actions.append(link('建立查询视图','/static/execution/index.html?tab=view&'+query));else host.append(element('p','云盘查询使用当前连接；平台方案的后台执行暂不持有云盘会话。可先查询并查看运行证据，或登记服务来源。'));}
if(r.collection){host.append(element('h3','来源构成'));const ids=r.collection.sources||r.collection.source_ids||[];for(const item of ids){const id=typeof item==='string'?item:item.id;const source=rows.find(x=>x.id===id);host.append(button(source?.name||id||'来源表',()=>{if(source){selected=source;detail(source);}}));}}
const columns=r.external?.columns||r.fields.map(f=>f.name);host.append(element('h3','字段结构'),table(['字段','类型','平台字段编号'],columns.map((c,i)=>[c,r.external?.types?.[i]||r.fields[i]?.data_type||r.fields[i]?.type||'待确认',r.fields.find(f=>f.name===c)?.id||'纳管后生成'])));
if(r.object){const ids=new Set([r.object.id,...r.fields.map(f=>f.id)]);const relatedServices=services.filter(s=>(s.source_objects||[]).some(id=>ids.has(id)));const relatedMappings=mappings.filter(m=>(m.fields||[]).some(id=>ids.has(id)));host.append(element('h3','下游使用'),element('p',relatedServices.length+' 项服务 · '+relatedMappings.length+' 条概念映射'));host.append(table(['服务','状态'],relatedServices.map(s=>[link(s.name,'/static/management/services.html?selected='+encodeURIComponent(s.id)),s.lifecycle])));}}
$('#resource-refresh').onclick=()=>load().catch(e=>status(e.message,true));$('#resource-search').oninput=()=>{page=0;render();};$('#origin').onchange=()=>{page=0;render();};await load();
const editor=new URLSearchParams(location.search).get('logical_table');
if(workbench&&editor!==null)await workbench.open(editor).catch(e=>status(e.message,true));
