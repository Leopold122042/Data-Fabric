import {editQuery} from './saved-query.js';
import {mountSuggestions} from './recommendations.js?v=insert1';
import {insightHTML} from './insight.js?v=135';
import {arrangeTools} from './processing.js?v=weave1';
import {analysisSpace,bookmark,offerReplay} from './analysis-space.js?v=weave1';
import {research} from '/static/portal/research.js?v=weave1';
import {accessDialog,overview} from '/static/portal/data-access.js?v=6';
import {ready,currentAccess,allowed,readable,role,headers,bindRole} from '/static/shared/access.js?v=0.1.45';
import {mountTemplateOptions} from '/static/portal/template-options.js?v=0.1.97';
import {mountVoiceInput} from '/static/portal/voice-input.js?v=weave1';
import {watchFieldChanges} from '/static/shared/field-change-updates.js?v=1';
import '/static/portal/query-entry.js?v=0.1.93';

const $=s=>document.querySelector(s);
const setText=(selector,value)=>{const element=$(selector);if(element)element.textContent=value;};
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const paths={grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',spark:'m12 3 2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3z M20 2v4 M18 4h4',sliders:'M4 5h16 M4 12h16 M4 19h16 M8 3v4 M16 10v4 M10 17v4',settings:'M9 4h6l1 3 3 1 1 6-3 2-1 3-6 1-2-3-3-1-1-6 3-2 2-4z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',refresh:'M20 7v5h-5 M4 17v-5h5 M5 8a8 8 0 0 1 14-2l1 2 M4 16l1 2a8 8 0 0 0 14-2',database:'M20 6c0 2-4 3-8 3S4 8 4 6s4-3 8-3 8 1 8 3z M4 6v12c0 2 4 3 8 3s8-1 8-3V6 M4 12c0 2 4 3 8 3s8-1 8-3',table:'M3 4h18v16H3z M3 9h18 M9 9v11 M15 9v11 M3 14h18',network:'M9 3h6v6H9z M3 15h6v6H3z M15 15h6v6h-6z M12 9v3 M6 15v-3h12v3',chart:'M4 20V4 M4 20h17 M8 16v-5 M13 16V7 M18 16V4',check:'m5 12 4 4L19 6',clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M12 7v5l3 2',arrow:'M5 12h14 m-6-6 6 6-6 6',send:'m4 4 17 8-17 8 3-8-3-8z M7 12h14',copy:'M9 8h11v13H9z M15 8V3H4v13h5',download:'M12 3v12 m-5-5 5 5 5-5 M4 16v5h16v-5',code:'m8 6-6 6 6 6 m8-12 6 6-6 6 M14 3l-4 18',search:'M16 10a6 6 0 1 1-12 0 6 6 0 0 1 12 0 m-2 4 6 6',plus:'M12 5v14 M5 12h14',shield:'m12 3 8 3v6c0 4-4 7-8 9-4-2-8-5-8-9V6l8-3z m-4 9 3 3 5-5'};
const icon=name=>`<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[name]||paths.table}"/></svg>`;
paths.qr='M3 3h6v6H3z M15 3h6v6h-6z M3 15h6v6H3z M15 15h3v3h-3z M21 15v3 M15 21h3 M21 21h.01';
paths.mic='M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0z M5 11a7 7 0 0 0 14 0 M12 18v4 M9 22h6';
document.querySelectorAll('[data-icon]').forEach(el=>{if(!el.closest('.sidebar'))el.innerHTML=icon(el.dataset.icon);});
const names={home:'总览',ask:'智能编织',query:'自主编织'};
const states={metadata_completed:'目录核对已完成',awaiting_chain_confirmation:'需要补充编织需求',waiting_manual_spec_confirmation:'确认编织需求',waiting_field_classification:'待处理目录变化',awaiting_execution_plan:'准备编织方案',awaiting_plan_confirmation:'待确认方案',awaiting_authorization_request:'待处理授权',awaiting_platform_authorization:'等待审批',authorization_declined:'申请未通过',awaiting_query_submission:'可以运行',query_queued:'排队中',query_running:'编织中',query_completed:'已完成',query_failed:'编织未完成',attention:'需要处理',waiting_authorization:'等待连接',completed:'已完成'};
let catalog=[],catalogLoaded=false,flow=null,demand=null,delivery=null,canRecount=false,canEditQuery=false,poll=null,routeGeneration=0,busy=false,toastTimer=null;
let voiceInput=null;
let fieldChangeController=null;
let builder={table:'',join:'',fields:[],filters:[],order:'',direction:'desc',limit:0,dataset:false,sqlOverride:null};
const date=v=>{if(!v)return '—';const d=new Date(v);return Number.isNaN(d.valueOf())?'—':new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}).format(d);};
function toast(text,error=false){const el=$('#toast');el.textContent=text;el.hidden=false;el.classList.toggle('error',error);clearTimeout(toastTimer);toastTimer=setTimeout(()=>el.hidden=true,6000);}
async function api(path,body,signal){const response=await fetch(path,{method:body===undefined?'GET':'POST',headers:headers({'Content-Type':'application/json'}),cache:'no-store',signal,...(body===undefined?{}:{body:JSON.stringify(body)})});let result;try{result=await response.json();}catch{throw Error('连接异常，平台没有返回有效响应。请检查网络或重新登录后重试。');}if(!response.ok){
 const message=result.error||result.detail||'请求未完成';
 const e=Error(result.category_label?result.category_label+' · '+message:message);
 e.reason=result.category;e.operations=result.operations;e.resources=result.resources;throw e;
}return result;}
const queryAction=(id,action,body)=>api('/api/portal/queries/'+encodeURIComponent(id)+'/'+action,body);
const isAssistantService=f=>f.query_mode==='assistant_service';
const isAggregateService=f=>isAssistantService(f)&&f.draft?.execution_constraints?.output_mode==='aggregate';
const isNaturalQuery=f=>f.query_mode==='semantic'||isAssistantService(f);
function badge(state, showPendingIcon = false) {
 const style = ['query_completed','metadata_completed'].includes(state)?'ok':state==='query_failed'||state==='authorization_declined'?'error':['query_queued','query_running'].includes(state)?'running':'pending';
 const mark = style === 'ok' ? '<span aria-hidden="true">✓</span> ' : showPendingIcon && style === 'pending' ? icon('clock') : '';
 return `<span class="status ${style}">${mark}${esc(states[state] || (['待确认','部分完成','执行中'].includes(state)?state:'处理中'))}</span>`;
}
function heading(title, subtitle = '', action = '') {
 return `<header class="section-heading"><div class="section-heading-copy">
  <h1 class="section-title">${esc(title)}</h1>
  ${subtitle ? `<p class="section-intro">${esc(subtitle)}</p>` : ''}
 </div>${action}</header>`;
}
function loading(text='正在加载…'){return `<div class="loading"><span class="spinner"></span>${esc(text)}</div>`;}
function errorBox(error){return `<div class="notice error" role="alert">${esc(error.message||error)}</div>`;}
async function task(button,fn){if(busy)return;busy=true;button.disabled=true;const old=button.innerHTML;button.textContent='处理中…';try{await fn();}catch(error){toast(error.message,true);const host=$('#action-error');if(host)host.innerHTML=errorBox(error);}finally{busy=false;if(button.isConnected){button.disabled=false;button.innerHTML=old;}}}
function button(id,fn){const el=$('#'+id);if(el)el.onclick=()=>task(el,fn);}
function go(next,id,askDraft){const url=new URL(location.href);url.search='';url.searchParams.set('page',next);if(id){
 const replay=new URL(location.href).searchParams.get('replay');
 if(replay)url.searchParams.set('replay',replay);
 url.searchParams.set('flow',id);
}history.pushState(null,'',url);renderRoute(askDraft);}
document.addEventListener('click', event => {
 const anchor = event.target.closest('a');
 if (!anchor || anchor.hasAttribute('data-full-navigation') || anchor.target || anchor.hasAttribute('download')) return;
 if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
 const url = new URL(anchor.href, location.href);
 if (url.origin !== location.origin || url.pathname !== location.pathname) return;
 if (url.hash && url.search === location.search) {
  if (anchor.matches('.skip')) {
   event.preventDefault();
   $('#main').focus();
  }
  return;
 }
 event.preventDefault();
 history.pushState(null, '', url);
 renderRoute();
});
window.addEventListener('popstate',renderRoute);$('#refresh').onclick=()=>renderRoute();
window.addEventListener('pagehide',()=>voiceInput?.dispose());
async function loadCatalog(){if(catalogLoaded)return;catalog=(await api('/api/portal/catalog')).tables;catalogLoaded=true;}
const fieldLabel=name=>{const found=catalog.flatMap(t=>t.fields).find(f=>f.name===name);return found?.label||name;};
function recentTable(rows) {
 if (!rows.length) return '<div class="empty">还没有编织记录。从上方选择一种方式，开始第一次编织。</div>';
 const records = rows.map(row => {
  const professional = row.query_mode === 'professional';
  const href = row.query_mode==='training'?'?page=ask&amp;training='+encodeURIComponent(row.id):row.query_mode==='composer'?'?page=ask&amp;workflow='+encodeURIComponent(row.id):`?page=${professional ? 'query' : 'ask'}&amp;flow=${encodeURIComponent(row.id)}`;
  const title = esc((row.request_text || '未命名编织').split('\n')[0]);
  return `<tr>
   <td><a class="query-title" href="${href}"><span>${icon(professional ? 'sliders' : 'spark')}</span><span>${title}</span></a></td>
   <td>${professional ? '自主编织' : '智能编织'}</td><td>${badge(row.state, true)}</td><td>${esc(date(row.updated_at))}</td>
   <td><a aria-label="打开编织：${title}" href="${href}">↗</a> <button class="button small" data-remove-recent="${esc(row.id)}">删除</button></td>
  </tr>`;
 });
 return `<div class="table-scroll"><table aria-labelledby="recent-title"><thead><tr><th>编织需求</th><th>编织方式</th><th>状态</th><th>更新时间</th><th aria-label="打开编织"></th></tr></thead><tbody>${records.join('')}</tbody></table></div>`;
}
const fieldChangeDate = new Intl.DateTimeFormat('zh-CN', {
 timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
});
const fieldChangeKinds = {added: '新增', removed: '移除', renamed: '字段改名', type_changed: '类型变更', definition_changed: '字段口径变更'};
const fieldChangeHistoryMs = 7 * 24 * 60 * 60 * 1000;
function fieldChangeTime(value) {
 const timestamp = Date.parse(value);
 return Number.isFinite(timestamp) ? `<time datetime="${esc(value)}">${fieldChangeDate.format(timestamp)}</time>` : '';
}
function fieldChangeRow(event) {
 const counts = Object.fromEntries(Object.keys(fieldChangeKinds).map(kind => [kind, 0]));
 for (const field of event.fields || []) {
  if (Object.hasOwn(counts, field.kind)) counts[field.kind] += 1;
 }
 const details = Object.entries(counts).filter(([, count]) => count > 0)
  .map(([kind, count]) => `<span>${fieldChangeKinds[kind]} ${count}</span>`).join('');
 const tableRename = event.table_renamed;
 const renameLabel = tableRename ? `<span title="${esc(tableRename.before)} → ${esc(tableRename.after)}">表名变更</span>` : '';
 const query = new URLSearchParams({table: event.table_id});
 if (event.id) query.set('change', event.id);
 return `<li><a class="field-change-row" href="/static/portal/knowledge-graph.html?${esc(query)}">
  <span class="field-change-table"><strong>${esc(event.table_label || event.table_name)}</strong><small>${esc(event.source_label || event.source_id)}</small></span>
  <span class="field-change-counts">${event.pending_review ? '<span class="field-change-pending">待发布</span>' : ''}${renameLabel}${details}</span>
  <span class="field-change-when">${fieldChangeTime(event.detected_at)}${icon('arrow')}</span>
 </a></li>`;
}
function fieldChangePanel(data, expanded = false) {
 const cutoff = Date.now() - fieldChangeHistoryMs;
 const events = (data.field_changes || []).filter(event => Date.parse(event.detected_at) > cutoff)
  .sort((a, b) => Date.parse(b.detected_at) - Date.parse(a.detected_at));
 const {last_checked_at, next_check_at, failed_sources = []} = data.field_change_status || {};
 const lastCheck = fieldChangeTime(last_checked_at);
 const nextCheck = fieldChangeTime(next_check_at);
 const sourceNames = failed_sources.map(source => source.name || source.source_id).filter(Boolean);
 const failure = sourceNames.length ? `<p class="field-change-failure">最近检查未完成的来源有 ${esc(sourceNames.join('、'))}。</p>` : '';
 const previewCount = 5;
 const visible = events.slice(0, previewCount);
 const more = events.slice(previewCount);
 return `<section class="panel field-change-panel" id="field-changes" aria-labelledby="field-changes-title">
  <div class="panel-head field-change-head"><h2 id="field-changes-title">最近数据变化</h2><span class="text-link">每日扫描更新一次</span></div>
  ${failure}
  ${visible.length ? `<ul class="field-change-list">${visible.map(fieldChangeRow).join('')}</ul>` : '<p class="field-change-empty">最近 7 天暂无表或字段变更记录。</p>'}
  ${more.length ? `<details class="field-change-more"${expanded ? ' open' : ''}><summary data-press-feedback><span class="qj-hover-label">查看其余 ${more.length} 条记录</span></summary><ul class="field-change-list">${more.map(fieldChangeRow).join('')}</ul></details>` : ''}
  <div class="field-change-checks">${lastCheck ? `<span>上次检查 ${lastCheck}</span>` : '<span>等待首次自动检查</span>'}${nextCheck ? `<span>下次检查 ${nextCheck}</span>` : ''}</div>
 </section>`;
}
function refreshFieldChanges(data, rendered, signal) {
 watchFieldChanges(async () => {
  try {
   data = await api('/api/portal/field-changes', undefined, signal);
  } catch { /* Keep the existing history for the next refresh. */ }
  if (signal.aborted) return;
  const panel = $('#field-changes');
  if (!panel) return;
  const next = fieldChangePanel(data);
  if (next !== rendered) panel.outerHTML = panel.querySelector('details')?.open ? fieldChangePanel(data, true) : next;
  rendered = next;
 }, {signal, delay: () => {
  const now = Date.now();
  const cutoffs = (data.field_changes || []).map(event => Date.parse(event.detected_at) + fieldChangeHistoryMs)
   .filter(timestamp => timestamp > now);
  return Math.min(...cutoffs) - now;
 }});
}
async function home(gen){
 const data=await api('/api/portal/overview');if(gen!==routeGeneration)return;
 const fieldChanges = fieldChangePanel(data);
 $('#main').innerHTML=`
  <section class="hero" aria-labelledby="home-title">
   <div><div class="title-lockup"><h1 id="home-title">数据工作台</h1></div></div>
   <div class="home-tools"><span class="date-tag">${new Intl.DateTimeFormat('zh-CN',{month:'long',day:'numeric',weekday:'long'}).format(new Date())}</span></div>
  </section>
  <div class="home-overview">
   <section class="entry-grid" aria-label="开始编织">
    <a class="entry ai qj-motion-card" data-qj-motion href="?page=ask" aria-labelledby="home-ask-title">
     <div class="qj-card-copy"><h2 class="qj-card-title" id="home-ask-title">智能编织</h2><span class="entry-caption" lang="en">AI-Powered Data Fabric</span><span class="entry-note">描述需求，由 AI 匹配数据与服务。</span></div>
     <span class="arrow qj-card-arrow" aria-hidden="true">↗</span>
    </a>
    <a class="entry" href="?page=query" aria-labelledby="home-query-title">
     <div><h2 id="home-query-title">自主编织</h2><span class="entry-caption" lang="en">Visual Data Orchestration</span><span class="entry-note">自选数据，配置关联与加工步骤。</span></div>
     <span class="arrow" aria-hidden="true">↗</span>
    </a>
   </section>
   <section class="stats" aria-label="数据资源统计">${[[data.sources,'已连接数据源','database'],[data.tables,'可见数据表','table'],[data.fields,'目录字段','grid'],[data.query_count,'编织记录','chart']].map(([n,l,i])=>`<div class="stat"><div class="stat-label">${l}${icon(i)}</div><div class="stat-number">${n.toLocaleString('zh-CN')}</div></div>`).join('')}</section>
  </div>
  <div class="activity">
   <section class="panel recent" aria-labelledby="recent-title"><div class="panel-head"><div><h2 id="recent-title">最近编织</h2></div><a class="text-link" href="/static/portal/knowledge-graph.html?view=history">编织历史 →</a></div>${recentTable(data.recent)}</section>
   ${fieldChanges}
  </div>`;
 document.querySelectorAll('[data-remove-recent]').forEach(b=>b.onclick=async()=>{
  const {erase}=await import('/static/shared/history.js');
  if(await erase('recent:'+b.dataset.removeRecent))await home(gen);
 });
 window.LingzhiQueryEntry.mount($('#main'));
 fieldChangeController = new AbortController();
 refreshFieldChanges(data, fieldChanges, fieldChangeController.signal);
}
function modelName(id){return ({qwen:'通义千问',deepseek:'DeepSeek',ollama:'Ollama'})[id]||id||'AI';}
const defaultQuestionPlaceholder='例如，按区统计气象记录数，同时生成温度和湿度的质量报告…';
function serviceOptions(tools){
 const groups=new Map();
 for(const tool of tools){
  const category=tool.category||'数据服务';
  if(!groups.has(category))groups.set(category,[]);
  groups.get(category).push(tool);
 }
 return '<option value="">自动选择</option>'+[...groups].map(([category,items])=>
  `<optgroup label="${esc(category)}">${items.map(item=>`<option value="${esc(item.id)}">${esc(item.name)}</option>`).join('')}</optgroup>`).join('');
}
function metricNotice(columns=[]){
 const suspect=(columns||[]).filter(c=>['avg','sum','max','min'].includes(c.operation)&&/编号|标识符|唯一标识|_id\b/i.test(c.label));
 if(suspect.length)return '<p role="alert">请核对 '+esc(suspect.map(c=>c.label).join('、'))+'。编号用于区分记录，如需分析数值，请选择实际测量字段。</p>';
 return columns?.some(c=>['max','min'].includes(c.operation))?'<p>极值可能暴露单条记录，受控汇总可能无法展示。可改用计数。</p>':'';
}
function reviseAsk(f){
 if(f.custom_service){
  go('ask',null,{text:f.custom_service.description});
  return;
 }
 const text=(f.request_text||'').split(/\n(?:用户(?:补充：|针对)|本次输入框所选口径)/)[0];
 go('ask',null,{text,serviceId:f.dataset_service?.id||f.requested_service_id||'',
  dataset:Boolean(f.dataset_service&&!f.dataset_service.id),parameters:f.dataset_parameters||{},
  skill:f.skill,skillTrial:f.skill?.trial,candidate:f.candidate_query});
}
function skillReturnLink(trial,skillId,flowId){
 if(!trial)return '<a href="/user/services?view=skills">返回技能列表</a>';
 const params=new URLSearchParams({skill:skillId});
 if(flowId)params.set('tested',flowId);
 return `<a href="/static/management/maintenance.html?${esc(params.toString())}">返回技能维护</a>`;
}
function ask(initial='',initialService='',datasetDraft={}){
 const enabled=allowed('demand.create'),generation=routeGeneration;
 voiceInput?.dispose();
 const recommendation=datasetDraft.candidate?.mode==='recommendation'?datasetDraft.candidate:null;
 const candidate=recommendation?null:datasetDraft.candidate;
 const skill=datasetDraft.skill,skillTrial=datasetDraft.skillTrial===true;
 const voiceControls=enabled?`<button class="button small voice-button" id="voice-input" type="button" data-press-feedback aria-pressed="false" aria-describedby="voice-status" title="使用浏览器识别语音">${icon('mic')}<span class="qj-hover-label">语音输入</span></button>
  <details class="voice-more"><summary aria-label="更多语音选项" title="更多语音选项">•••</summary><button class="voice-dictation" id="voice-dictation" type="button" data-press-feedback><span class="qj-hover-label">系统听写</span></button></details>`:'';
 $('#main').innerHTML=heading('智能编织')+`<div class="ask-workspace${candidate||recommendation?' candidate-composer':''}">
  <form id="ask-form" class="composer">
   ${skill?`<div class="selected-skill"><strong>${skillTrial?'试运行草稿':'技能'} · ${esc(skill.name)}</strong>
    ${skillReturnLink(skillTrial,skill.id)}</div>`:''}
   ${candidate?`<div class="notice operation-summary"><strong>${esc(candidate.name)}</strong>
    ${candidate.gap?`<p>${esc(candidate.gap)}</p>`:''}
    ${candidate.matched_fields.length?`<p>已匹配字段 ${esc(candidate.matched_fields.map(ref=>candidate.fields[ref]).join('、'))}</p>`:''}
    <a href="/user/services">返回可用服务</a></div>`:''}
   <label class="ask-question-label" for="question">描述你的需求，我将为你编织数据与服务</label>
   <textarea id="question" maxlength="4000" placeholder="${defaultQuestionPlaceholder}" required ${enabled?'aria-describedby="query-service-hint query-service-status"':'disabled'}>${esc(initial)}</textarea>
   ${recommendation&&enabled?'<div id="question-suggestions"></div>':''}
   <div id="template-options" hidden></div>
   <div class="composer-options">
    <div class="ai-model-picker" id="ask-model-picker"><label for="ai-provider">AI 接口</label><select id="ai-provider" aria-describedby="ai-provider-status" disabled><option>正在读取可用接口…</option></select><small id="ai-provider-status" hidden></small></div>
    ${enabled?`${initialService?'<div hidden><select id="query-service"></select><button type="button" id="query-service-template"></button></div>':''}<div id="dataset-parameters" class="dataset-parameters" hidden></div>
    <small id="query-service-hint" class="query-service-hint" role="status" hidden></small>
    <small id="query-service-status" class="query-service-status" role="status" hidden></small>`:''}
   </div>
   <div class="composer-foot">${enabled?'':'<small>当前身份不能新建编织，可返回总览查看已有记录。</small>'}
    <div class="composer-actions">${voiceControls}${enabled?'<button type="button" class="button small" id="save-query">保存自定义服务</button>':''}<button type="button" class="button small" id="compose-flow">编辑操作</button><button class="button primary" id="ask-submit" disabled type="submit">生成编织方案 ${icon('send')}</button></div>
   </div>
   ${enabled?`<div id="ask-voice-feedback"><p id="voice-status" class="voice-status" role="status"></p>
   <button id="voice-local-hints" class="voice-dictation" type="button" hidden>启用本地词汇提示</button>
   <p id="voice-preview" class="voice-preview" hidden></p>
   <details id="voice-candidates" class="voice-candidates" hidden>
    <summary>识别候选</summary>
    <div id="voice-candidate-list" class="voice-candidate-list"></div>
   </details></div>`:''}
  </form>
  ${candidate||recommendation?'':`<aside class="examples" aria-labelledby="examples-title"><h2 id="examples-title">需求示例</h2>${['按区统计气象记录数，同时生成温度和湿度的质量报告','查询唐军的性别和就诊科室','统计普通感冒患者人数','在 OpenAlex 查 5 篇糖尿病论文，再看第一篇的作者和机构'].map(x=>`<button class="example" type="button" data-press-feedback ${enabled?'':'disabled'}><span class="qj-hover-label">${esc(x)}</span></button>`).join('')}</aside>`}<div id="ask-error" role="alert"></div></div>`;
 voiceInput=enabled?mountVoiceInput($('#ask-form')):null;
 const question=$('#question'),serviceSelect=$('#query-service'),serviceStatus=$('#query-service-status');
 const serviceHint=$('#query-service-hint'),serviceTemplate=$('#query-service-template');
 const parameterFields=$('#dataset-parameters'),providerSelect=$('#ai-provider'),submit=$('#ask-submit');
 if(recommendation&&enabled){
  mountSuggestions($('#question-suggestions'),question,recommendation,api,next=>{
    if(generation!==routeGeneration||busy)return;
    const url=new URL('/user?page=ask',location.origin);
    url.searchParams.set('candidate',next.id);
    url.searchParams.set('candidate_version',next.version);
    history.pushState(null,'',url);
    routeGeneration++;
    ask(question.value,'',{candidate:next});
   });
  const form=$('#ask-form');
  form.classList.add('rec-form');
  form.querySelector('.composer-foot').prepend($('#ask-model-picker'));
  $('#ask-model-picker label').textContent='模型';
 }
 const editor=mountTemplateOptions(question,$('#template-options'));
 let candidateDraft=datasetDraft.candidate?.editor_options||candidate?.composer?.initial_values;
 let candidateManual=Boolean(datasetDraft.candidate?.manual);
 if(candidate){
  if(!candidateManual)editor.show({...candidate.composer,initial_values:candidateDraft||{}});
  for(const id of ['#voice-input','#voice-dictation'])$(id)?.addEventListener('click',()=>{
   if(editor.isCurrent())candidateDraft=editor.parameters();
   candidateManual=true;
   editor.close();
   updateSubmission();
  },true);
 }
 let selectedService=initialService,toolsById=new Map();
 let insertedTemplate='',freeText=null,providerConfigured=false;
 let parameterService='';
 const parametersByService=new Map(initialService?[[initialService,datasetDraft.parameters||{}]]:[]);
 const currentTool=()=>toolsById.get(selectedService);
 const isDatasetTool=()=>currentTool()?.dataset_service===true;
 const useFullResult=()=>isDatasetTool()||(!selectedService&&datasetDraft.dataset===true);
 const examples=$('.examples');
 const syncExamples=()=>{if(examples)examples.hidden=!!question.value.trim()||isDatasetTool()||!!skill;};
 question.addEventListener('input',syncExamples);
 const more=$('.voice-more');
 if(more){
  more.addEventListener('click',e=>{if(e.target.closest('button'))more.open=false;});
  more.addEventListener('keydown',e=>{if(e.key==='Escape')more.open=false;});
  more.addEventListener('focusout',e=>{if(!more.contains(e.relatedTarget))more.open=false;});
 }
 syncExamples();
 const updateSubmission=()=>{
  syncExamples();
  providerSelect.disabled=!enabled||!providerConfigured;
  const fixedCandidate=candidate&&editor.isCurrent()&&!editor.manual()&&!candidateManual;
  submit.disabled=!enabled
    ||(!fixedCandidate&&!isDatasetTool()&&!providerConfigured);
 };
 if(candidate)$('#ask-form').addEventListener('input',updateSubmission);
 const missingFields=tool=>(tool?.required_placeholders||[]).filter(token=>question.value.includes(token));
 const showServiceStatus=message=>{
  serviceStatus.textContent=message;
  serviceStatus.hidden=!message;
 };
 const clearServiceValidation=()=>{
  if(!question.hasAttribute('aria-invalid'))return;
  question.removeAttribute('aria-invalid');
  showServiceStatus('');
 };
 const focusField=token=>{
  question.focus();
  if(token){
   const start=question.value.indexOf(token);
   question.setSelectionRange(start,start+token.length);
  }
 };
 if(serviceSelect){
  const updateServiceInput=()=>{
   const tool=currentTool(),fixed=isDatasetTool();
   if(editor.isCurrent())insertedTemplate=question.value;
   editor.close();
   if(parameterService){
    parametersByService.set(parameterService,Object.fromEntries(
     [...parameterFields.querySelectorAll('input')].map(input=>[input.name,input.value])));
   }
   parameterService=fixed?selectedService:'';
   const parameters=fixed&&Array.isArray(tool.parameters)?tool.parameters:[];
   const parameterDraft=parametersByService.get(selectedService)||{};
   parameterFields.innerHTML=parameters.map(param=>
    `<label>${esc(param.label)}<input class="field-input" type="${param.type==='date'?'date':'text'}" name="${esc(param.key)}" maxlength="300" value="${esc(parameterDraft[param.key]??param.default??'')}" ${param.required?'required':''}></label>`).join('');
   parameterFields.hidden=!parameters.length;
   question.placeholder=tool?.example||defaultQuestionPlaceholder;
   if(fixed&&freeText===null){
    freeText=question.value===insertedTemplate?'':question.value;
    voiceInput?.dispose();
   }
   if(!fixed&&freeText!==null){question.value=freeText;freeText=null;}
   question.readOnly=fixed;
   for(const selector of ['#ask-model-picker','#voice-input','.voice-more','#ask-voice-feedback','.examples']){
    const element=$(selector);if(element)element.hidden=fixed;
   }
   if(fixed||!question.value.trim()||question.value===insertedTemplate){
    insertedTemplate=tool?.template||(fixed?tool.name:'');
    question.value=insertedTemplate;
    if(!fixed)editor.show(tool);
   }
   serviceHint.textContent=tool?.input_hint||(fixed?'核对已保存方案的查询范围与参数。':'');
   serviceHint.hidden=!serviceHint.textContent;
   serviceTemplate.hidden=fixed||!tool?.template;
   question.removeAttribute('aria-invalid');
   submit.innerHTML=(useFullResult()?'核对完整结果范围':'生成编织方案')+' '+icon('send');
   updateSubmission();
  };
  const showServiceOptions=(tools,message='')=>{
   if(generation!==routeGeneration||!serviceSelect.isConnected)return;
   toolsById=new Map(tools.map(tool=>[tool.id,tool]));
   const unavailable=selectedService&&!toolsById.has(selectedService);
   serviceSelect.innerHTML=serviceOptions(tools)+(unavailable
    ?`<option value="${esc(selectedService)}" disabled>原选服务不可用</option>`:'');
   serviceSelect.value=selectedService;
   serviceSelect.disabled=!tools.length&&!unavailable;
   updateServiceInput();
   showServiceStatus(unavailable?'原选服务当前不可调用，请重新选择。':message);
  };
  serviceSelect.onchange=()=>{
   selectedService=serviceSelect.value;
   updateServiceInput();
   showServiceStatus('');
  };
  serviceTemplate.onclick=()=>{
   const tool=toolsById.get(selectedService);
   if(!tool?.template)return;
   insertedTemplate=tool.template;
   question.value=insertedTemplate;
   question.removeAttribute('aria-invalid');
   showServiceStatus('');
   editor.show(tool);
   if(!editor.isCurrent())focusField(missingFields(tool)[0]);
  };
  question.addEventListener('input',clearServiceValidation);
  for(const id of ['#voice-input','#voice-dictation'])$(id)?.addEventListener('click',()=>editor.close(),true);
  api('/api/portal/services').then(data=>showServiceOptions(
    (data.query_tools||[]).filter(tool=>!tool.dataset_service||tool.id===initialService)))
   .catch(()=>showServiceOptions([],'暂时无法读取服务，可用自动选择提交。'));
 }
 document.querySelectorAll('.example').forEach(el=>el.onclick=()=>{editor.close();question.value=el.textContent;syncExamples();clearServiceValidation();question.focus();});
 $('#question').onkeydown=e=>{if(!e.isComposing&&e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();$('#ask-form').requestSubmit();}};
 const savedFlow=new URLSearchParams(location.search).get('workflow');
 const taskId=new URLSearchParams(location.search).get('training')
 if(taskId)import('./composer.js?v=training-flow5').then(m=>m.openFlow('','',false,'ollama',taskId)).catch(e=>toast(e.message,true))
 if(savedFlow&&!taskId)import('./composer.js?v=training-flow5').then(m=>m.openFlow('',savedFlow)).catch(e=>toast(e.message,true));
 button('save-query',()=>{
  if(recommendation&&!$('#ask-form').reportValidity())return;
  editQuery({description:question.value.trim()},()=>toast('已保存到我的服务'));
 });
 $('#compose-flow').onclick=async()=>{if(recommendation&&!$('#ask-form').reportValidity())return;const m=await import('./composer.js?v=training-flow5');await m.openFlow(question.value.trim(),'',false,providerSelect.value||'ollama')};
 $('#ask-form').onsubmit=event=>{
  event.preventDefault();
  if(voiceInput&&!voiceInput.readyToSubmit())return;
  const text=question.value.trim(),provider=providerSelect.value,fixed=isDatasetTool();
  const editedCandidate=candidate?(candidateManual||!editor.isCurrent()||editor.manual()):false;
  if(!enabled||!text||(!fixed&&(!candidate||editedCandidate)&&!providerConfigured))return;
  if(selectedService&&!toolsById.has(selectedService)){
   showServiceStatus(serviceSelect.disabled?'正在核对所选服务，请稍候。':'原选服务当前不可调用，请重新选择。');
   return;
  }
  const capabilityTokens=['【数据范围】','【所需字段】','【字段和规则】','【维度】','【指标及计算方式】'];
  const missing=fixed?[]:[...missingFields(currentTool()),...capabilityTokens.filter(token=>text.includes(token))];
  if(missing.length){
   showServiceStatus(`请补充 ${missing.join('、')} 后再提交。`);
   question.setAttribute('aria-invalid','true');
   editor.close();
   focusField(missing[0]);
   return;
  }
  const started=performance.now();
  task($('#ask-submit'),async()=>{
   $('#ask-error').innerHTML=loading('正在解析需求与编排数据服务…');
   try{
    const m=await import('./composer.js?v=training-flow5');
    if(generation!==routeGeneration)return;
    const extra=[candidate?.name,currentTool()?.name,skill?.name,
      useFullResult()?'交付完整数据集':'',
      fixed?JSON.stringify(Object.fromEntries([...parameterFields.querySelectorAll('input')].map(input=>[input.name,input.value.trim()]))):'',
      editor.isCurrent()?JSON.stringify(editor.parameters()):''].filter(x=>x&&x!=='{}');
    await m.openFlow([text,...extra].join('\n'),'',true,provider||'ollama','',async plan=>{
     if(plan.name!=='肺结节良恶性分类 · 多模态训练集'||generation!==routeGeneration)return;
     const remaining=5000-(performance.now()-started);
     if(remaining<=0)return;
     await new Promise(resolve=>setTimeout(resolve,remaining));
    });
    if(generation===routeGeneration)$('#ask-error').replaceChildren();
   }catch(error){
    if(generation===routeGeneration)$('#ask-error').innerHTML=errorBox(error);
    throw error;
   }
  });
 };
 api('/api/portal/ai/providers').then(config=>{
  if(generation!==routeGeneration)return;
  const providers=config.providers||[],available=providers.filter(item=>item.configured);
  providerSelect.innerHTML=providers.map(item=>`<option value="${esc(item.id)}" ${item.configured?'':'disabled'}>${esc(item.name)}${item.model?' · '+esc(item.model):''}${item.configured?'':'（未配置）'}</option>`).join('');
  let stored='';
  try{stored=localStorage.getItem('mf.ai.provider')||'';}catch{}
  const selected=available.find(item=>item.id===stored)||available.find(item=>item.id===config.default)||available[0];
  const status=$('#ai-provider-status');
  providerConfigured=Boolean(selected);
  if(selected)providerSelect.value=selected.id;
  else{status.hidden=false;status.textContent='当前没有已配置的 AI 接口，请联系平台管理员。';}
  updateSubmission();
  providerSelect.onchange=()=>{
   try{localStorage.setItem('mf.ai.provider',providerSelect.value);}catch{}
  };
 }).catch(error=>{if(generation!==routeGeneration)return;const status=$('#ai-provider-status');status.hidden=false;status.textContent=error.message||'读取 AI 接口失败';});
}
const calculationLabels={analysis:'组合统计',row_count:'记录数',distinct_count:'去重数量',tuple_count:'联合去重数量',person_count:'去重人数',diabetes_count:'去重人数',doris_people_count:'去重人数'};

function cleaningPreview(f){
 const shape=f.professional_preview;
 const rules=shape?.cleaning||[];
 if(!rules.length)return '';
 const names=new Map((shape.output_fields||[]).map(field=>[field.id,field.name]));
 const labels={trim:'去首尾空白',date_iso:'统一为 YYYY-MM-DD',drop_missing:'删除空值所在行',
  fill_missing:'填补为',scale:'乘以',missing_report:'检查缺失值',flag_outliers:'标记范围外数值'};
 const instructions=rules.map(rule=>{
  const field=names.get(rule.field)||catalog.flatMap(table=>table.fields).find(item=>item.id===rule.field)?.name||rule.field;
  const args=rule.op==='fill_missing'?'「'+String(rule.value)+'」':rule.op==='scale'?String(rule.factor)
   :rule.op==='flag_outliers'?`（${rule.min} 至 ${rule.max}）`:'';
  return `<li>${esc(fieldLabel(field))} · ${esc(labels[rule.op]||rule.op)}${esc(args)}</li>`;
 }).join('');
 return `<div class="notice operation-summary"><strong>清洗规则</strong><ul>${instructions}</ul>
  <p>${shape.calculation?'规则应用于统计前的明细。':'规则应用于本次编织成果，去重比较处理后的输出列。'}源数据保持原样。</p></div>`;
}

function resultCleaning(f,columns,rows){
 const fields=f.professional_preview?.output_fields||[];
 const rules=f.professional_preview?.cleaning||[];
 const reports=[];
 const outliers=new Map();
 if(fields.length!==columns.length)return {reports,outliers};
 for(const rule of rules){
  if(!['missing_report','flag_outliers'].includes(rule.op))continue;
  const index=fields.findIndex(field=>field.id===rule.field);
  if(index<0||!columns[index]||!(columns[index]===fields[index].name||columns[index]===fields[index].name+'_'+index))continue;
  const label=fieldLabel(fields[index].name);
  if(rule.op==='missing_report'){
   const count=rows.filter(row=>row[index]==null||typeof row[index]==='string'&&!row[index].trim()).length;
   reports.push(`${label} · ${count} 个缺失值`);
  }else{
   const outside=value=>typeof value==='number'&&(value<rule.min||value>rule.max);
   outliers.set(index,outside);
   reports.push(`${label} · ${rows.filter(row=>outside(row[index])).length} 个数值超出 ${rule.min} 至 ${rule.max}`);
  }
 }
 return {reports,outliers};
}
const calculationLabel=f=>calculationLabels[f.professional_preview?.calculation?.kind];
const cohortLabels={diabetes_all:'糖尿病（ICD‑10 E10–E14）',diabetes_type2:'2 型糖尿病（ICD‑10 E11）',diabetes_type1:'1 型糖尿病（ICD‑10 E10）',
 diagnosis:'Doris 诊断数据集',lab:'Doris 检验数据集'};
function outputFields(f){
 const shape=f.professional_preview;
 const candidateLabels=f.candidate_query?.column_labels;
 if(shape?.analysis_columns)return shape.analysis_columns.map(item=>({field_name:item.name,label:candidateLabels?.[item.name]||item.label}));
 if(candidateLabels&&f.candidate_query.fixed)return Object.entries(candidateLabels).map(([field_name,label])=>({field_name,label}));
 if(calculationLabel(f))return [{field_name:'count',label:calculationLabel(f)}];
 return shape?.output_fields?.map(x=>({field_name:x.name,classification:x.classification,
  label:catalog.find(t=>t.id===x.parent_id)?.fields.find(field=>field.id===x.id)?.label}))||f.field_lookup?.output_fields||[];
}
const filterOperators={'=':'等于','!=':'不等于','<':'早于 / 小于','<=':'不晚于 / 不大于','>':'晚于 / 大于','>=':'不早于 / 不小于',in:'属于集合',prefix:'开头为'};
function planConditions(shape){
 const fields=new Map(catalog.flatMap(table=>table.fields.map(field=>[field.id,field.label])));
 return shape.filters.map(({field,op,value})=>{
  const format=value=>Object.hasOwn(cohortLabels,value)?cohortLabels[value]:String(value??'');
  const term=Array.isArray(value)?value.map(format).join('、'):format(value);
  return `${fields.get(field)||field} ${filterOperators[op]||op} ${term}`;
 });
}
function queryIntentSummary(f,outputs){
 const condition=planConditions(f.professional_preview).join('，');
 const columns=outputs.map(item=>item.label||fieldLabel(item.field_name)).join('、');
 const scope=condition?`按「${condition}」筛选`:'按当前账户可用范围查询';
 return columns?`${scope}，返回${columns}。`:`${scope}。`;
}
function operationSummary(f){
 const shape=f.professional_preview;if(!shape)return '';
 const label=id=>catalog.flatMap(t=>t.fields).find(x=>x.id===id)?.label||id;
 const conditions=planConditions(shape).join('；');
 const links=shape.join_path||[];
 const path=links.length?`<div class="notice operation-summary"><strong>关联路径</strong><ol>${links.map(edge=>
  `<li>${esc(edge.from_table+'.'+edge.from_field)} → ${esc(edge.to_table+'.'+edge.to_field)} <small>${esc(edge.basis)}</small></li>`).join('')}</ol></div>`:'';
 const calculation=calculationLabel(f);
 if(shape.analysis_columns){
  const candidateLabels=f.candidate_query?.column_labels;
  const groups=shape.analysis_columns.filter(item=>item.field).map(item=>candidateLabels?.[item.name]||label(item.field));
  const metrics=shape.analysis_columns.filter(item=>item.name.startsWith('metric_')).map(item=>item.label);
  const base=shape.tables.find(table=>table.id===shape.calculation.table);
  return path+`<div class="notice operation-summary"><strong>组合统计计划</strong>${metricNotice(shape.analysis_columns)}
   <ol><li>从 ${esc(base?.name||'基础表')} 取数，${esc(conditions||'使用可访问的整表范围')}。</li>
    <li>${links.length?'按以上路径匹配记录。':''}${groups.length?'按 '+esc(groups.join('、'))+' 分组。':'汇总为一组。'}每组内同一条基础记录只计一次。有效样本或去重计数未达到当前分级门槛的分组不交付。</li>
    <li>交付${esc(candidateLabels?.count||'基础记录数')}${metrics.length?'、'+esc(metrics.join('、')):''}。${groups.length?'最多返回 '+shape.max_rows+' 组。':''}</li></ol></div>`;
 }
 if(calculation){
  const scope=['diabetes_count','doris_people_count'].includes(shape.calculation.kind)?cohortLabels[shape.filters[0]?.value]:conditions;
  const minimum=f.draft?.execution_constraints?.min_group_size ?? 0;
  const key=shape.calculation.field;
  const owner=catalog.find(t=>t.fields.some(x=>x.id===key));
  const column=owner?.fields.find(x=>x.id===key);
  const grain=shape.calculation.kind==='tuple_count'
   ?'按 '+shape.calculation.keys.map(label).join('、')+' 联合去重，任一字段为空的组合不计。'
   :['distinct_count','person_count'].includes(shape.calculation.kind)
   ?'按 '+(column?owner.name+'.'+column.name+'（'+column.label+'）':label(key))+' 去重，空值不计。'
   :links.length&&shape.calculation.kind==='row_count'?'每一条匹配行都计入，同一对象可能计入多次。':'';
  return path+`<div class="notice operation-summary"><strong>统计方式 · ${esc(calculation)}</strong>${grain?'<p>'+esc(grain)+'</p>':''}<p>${esc(scope||'整张表')}</p><p>${minimum===0?'本次交付实际'+esc(calculation)+'。':`按有效样本统计，每组少于 ${minimum} 时隐藏具体数量。`}</p></div>`;
 }
 const order=shape.order_by?.map(x=>`${label(x.field)}${x.direction==='desc'?'降序':'升序'}`).join('、');
 const distinct=shape.distinct?'<p>按结果表的全部列比较，完全相同的行只保留一条。</p>':'';
 const range=f.dataset_service
  ?`交付符合条件的记录。超过 ${shape.max_rows} 条时需要缩小查询范围。`
  :`最多返回 ${shape.max_rows} 条，不足时返回实际记录。`;
 return path+`<div class="notice operation-summary"><strong>实际查询条件（同时满足）</strong><p>${esc(conditions)}</p>${distinct}<p>${order?'排序：'+esc(order)+'；':''}${range}</p></div>`;
}
const serviceColumnLabels={
 result_section:'结果分组',work_id:'OpenAlex 文献 ID',title:'文献标题',doi:'DOI',
 publication_date:'发表日期',publication_year:'发表年份',work_type:'文献类型',
 cited_by_count:'被引次数',source_title:'出版来源',landing_page_url:'论文链接',
 oa_status:'开放获取状态',is_oa:'开放获取',author_id:'作者 ID',author_name:'作者',
 orcid:'ORCID',author_order:'署名顺序',institution_id:'机构 ID',institution_name:'机构',
 work_count:'文献数量',citation_count:'引用次数合计',
 statistic:'统计指标',value:'统计值',unit:'单位',
 campus:'院区',category:'类别',status:'状态',count:'记录数'
};
const serviceParameterLabels={
 keyword:'关键词',publication_year:'发表年份',publication_year_start:'开始年份',publication_year_end:'结束年份',author:'作者',institution:'机构',
 topic:'主题',open_access:'开放获取',limit:'返回条数上限',identifier:'文献标识',
 diagnosis_prefix:'诊断编码前缀',lab_code:'检验项目编码',start_date:'开始日期',
 end_date:'结束日期',department:'就诊科室',campus:'院区',age_band:'年龄段',age_min:'年龄左边界',age_max:'年龄右边界',program:'随访项目',project_code:'研究课题代码',
 modality:'影像检查类型',lab_category:'检验类别'
};
const stepStatusLabels={
 pending:'待执行',queued:'排队中',running:'执行中',success:'已完成',completed:'已完成',
 empty:'没有符合条件的记录',empty_aggregate:'没有可交付分组',
 skipped:'已跳过',blocked:'未执行',failed:'步骤未完成'
};
const assistantSteps=f=>f.assistant_plan?.steps||[];
const assistantEvidence=f=>Array.isArray(f.execution_evidence)?f.execution_evidence:[];
function serviceColumnLabel(name,f){
 const column=assistantSteps(f).flatMap(step=>step.outputs||[]).find(field=>field?.name===name);
 return column?.label||serviceColumnLabels[name]||fieldLabel(name);
}
function assistantStepLabel(f,id){
 return assistantSteps(f).find(step=>step.id===id)?.label||id;
}
function snapshots(f){
 const entries=new Map();
 for(const {scope,synced_at} of assistantEvidence(f)){
  if(scope||synced_at)entries.set(JSON.stringify([scope,synced_at]),{scope,syncedAt:synced_at});
 }
 return [...entries.values()];
}
function serviceParameterValue(value,f){
 if(value&&typeof value==='object'&&!Array.isArray(value)&&value.node&&value.column){
  const row=Number.isInteger(value.row)?'第 '+(value.row+1)+' 条的 ':'';
  return '取自「'+assistantStepLabel(f,value.node)+'」'+row+serviceColumnLabel(value.column,f);
 }
 if(typeof value==='boolean')return value?'是':'否';
 return Array.isArray(value)?value.join('、'):String(value??'');
}
function serviceMethodSteps(step){
 const stages=Array.isArray(step.method_steps)?step.method_steps:[];
 return stages.length?`<ol>${stages.map(stage=>`<li>${esc(stage)}</li>`).join('')}</ol>`:'';
}
function serviceQueryConditions(f){
 if(isAggregateService(f)&&f.state==='waiting_manual_spec_confirmation')return '';
 const steps=assistantSteps(f).map(step=>{
  const params=Object.entries({...step.parameters,...step.bindings});
  const details=params.map(([key,value])=>`<dt>${esc(serviceParameterLabels[key]||key)}</dt><dd>${esc(serviceParameterValue(value,f))}</dd>`).join('');
  return `<section class="notice operation-summary assistant-review"><h3>${esc(step.label)}</h3>
   ${details?`<dl>${details}</dl>`:'<p>使用服务登记的默认范围。</p>'}</section>`;
 }).join('');
 return steps;
}
function aggregateServiceReview(f){
 return assistantSteps(f).map(step=>{
  const parameters={...step.parameters,...step.bindings};
  const coverage=Object.hasOwn(parameters,'diagnosis_prefix')&&Object.hasOwn(parameters,'lab_code');
  const scope=Object.entries(parameters).map(([key,value])=>[serviceParameterLabels[key]||key,serviceParameterValue(value,f)]);
  if(step.source_label)scope.unshift(['数据来源',step.source_label]);
  if(!parameters.start_date&&!parameters.end_date)scope.push([coverage?'就诊日期':'统计日期','现有数据覆盖时段']);
  if(coverage&&!parameters.department)scope.push(['就诊科室','所有科室']);
  return `<section class="notice operation-summary assistant-review" aria-label="统计口径和执行流程">
   <h3>统计口径</h3><p>${esc(step.label)}</p>
   ${scope.length?`<dl>${scope.map(([label,value])=>`<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')}</dl>`:''}
   <h3>执行流程</h3>${serviceMethodSteps(step)||(step.description?`<p>${esc(step.description)}</p>`:'')}
   <p>确认后，平台按以上口径执行并交付汇总结果。</p></section>`;
 }).join('');
}
function assistantTechnical(f){
 const steps=assistantSteps(f);
 const execution=new Map((f.steps||[]).map(step=>[step.id,step]));
 const evidence=new Map(assistantEvidence(f).map(step=>[step.step_id||step.id,step]));
 const details=steps.map(step=>{
  const progress=execution.get(step.id)||{};
  const report=evidence.get(step.id)||{};
  const state=report.rows===0&&report.status==='success'
   ?(isAggregateService(f)?'empty_aggregate':'empty')
   :report.status||progress.status;
  const status=stepStatusLabels[state]||states[state]||'已安排';
  const parameters=Object.entries({...step.parameters,...step.bindings}).map(([key,value])=>
   `<li>${esc(serviceParameterLabels[key]||key)} <strong>${esc(serviceParameterValue(value,f))}</strong></li>`).join('');
  const parents=(step.depends_on||[]).map(id=>assistantStepLabel(f,id)).join('、');
  const columns=(step.outputs||[]).map(column=>column.label||serviceColumnLabel(column.name||column,f)).join('、');
  return `<li><strong>${esc(step.label)}</strong> <span class="assistant-step-status">${esc(status)}</span>
   ${step.description?`<p>${esc(step.description)}</p>`:''}
   ${f.custom_service&&step.source_label?`<p>数据来源 ${esc(step.source_label)}</p>`:''}
   ${parents?`<p>接在「${esc(parents)}」之后执行</p>`:''}
   ${parameters?`<ul>${parameters}</ul>`:''}
   ${f.state!=='waiting_manual_spec_confirmation'?serviceMethodSteps(step):''}
   ${columns?`<p>返回字段 ${esc(columns)}</p>`:''}
   ${report.scope?`<p>${esc(report.scope)}${report.synced_at?' · 同步于 '+esc(date(report.synced_at)):''}</p>`:''}
   ${progress.detail?`<p>${esc(progress.detail)}</p>`:''}</li>`;
 }).join('');
 return `<details class="details assistant-details"${f.custom_service&&f.state==='waiting_manual_spec_confirmation'?' open':''}><summary>查看执行步骤</summary>
  ${details?`<ol>${details}</ol>`:'<p>明确查询口径后会安排执行步骤。</p>'}
  <p>编织编号 ${esc(f.id)}</p></details>`;
}
function technical(f){
 if(isAssistantService(f))return assistantTechnical(f);
 const sql=f.query_validation?.normalized_sql||f.query_draft||f.draft?.query_draft;
 const analytic=f.professional_preview?.analysis_columns;
 const detail=f.query_mode==='metadata_skill'?'<p>已核对当前可见目录和登记信息。</p>':analytic?'<p>确认执行时按实际目录和关联绑定。每组先去除关联重复，再计算统计量。</p>'
  :sql?`<pre>${esc(sql)}</pre>`:'<p>查询草案尚未生成。</p>';
 return `<details class="details"><summary>查看编织详情</summary>${detail}<ul>${(f.steps||[]).map(s=>`<li>${esc(s.label||s.capability)}：${esc(s.detail||states[s.status]||s.status)}</li>`).join('')}</ul><p>编织编号：${esc(f.id)}</p></details>`;
}
async function loadFlow(id,gen){
 await loadCatalog();
 const result=await api('/api/portal/queries/'+encodeURIComponent(id));
 if(gen!==routeGeneration)return;
 const expectedDelivery=new URLSearchParams(location.search).get('delivery');
 applyFlowResponse(result);
 if(expectedDelivery&&(flow.state!=='query_completed'||flow.delivery_id!==expectedDelivery)){
  throw Error('所选交付已不可用，请从原查询获取当前结果。');
 }
 renderFlow();
 if(flow.state==='query_completed'&&allowed('delivery.read'))await readResult(gen,expectedDelivery);
 schedulePoll();
}
function applyFlowResponse(response){
 flow=response.flow;
 demand=response.demand;
 canRecount=response.can_recount===true;
 canEditQuery=response.can_edit_query===true;
}
function schedulePoll(){clearTimeout(poll);if(flow&&['query_queued','query_running','awaiting_platform_authorization','waiting_manual_spec_confirmation'].includes(flow.state)){const id=flow.id,gen=routeGeneration;poll=setTimeout(async()=>{try{const result=await api('/api/portal/queries/'+id);if(gen!==routeGeneration)return;if(!$('#query-revision-dialog')?.open&&(result.flow.state!==flow.state||result.flow.version!==flow.version)){applyFlowResponse(result);renderFlow();if(flow.state==='query_completed')await readResult(gen);}schedulePoll();}catch(error){if(gen===routeGeneration)toast(error.message,true);}},4000);}}
function skillMetadata(f){
 const result=f.skill_result||{};
 if(f.skill.id==='impact'){
  const status=result.status||{},changes=result.changes||[],failed=status.failed_sources||[];
  return `<p>最近一次检查 ${esc(date(status.last_checked_at))}${failed.length?' · '+failed.length+' 个可见来源未完成检查':''}</p>
   ${!result.matched?'<p>当前可见目录中没有明确匹配的对象。</p>'
   :!changes.length?'<p>近期监测记录中没有找到该范围的字段变更。</p>':''}
   <ul>${changes.map(change=>`<li><strong>${esc(change.table_label+' · '+change.name)}</strong>
    <p>${esc(({added:'新增字段',removed:'移除字段',type_changed:'字段类型变化'})[change.kind]||change.kind)} · ${esc(date(change.detected_at))}</p>
    <p>${change.downstream.length?'可见下游 '+esc(change.downstream.join('、')):'未登记可见的下游影响对象。'}</p></li>`).join('')}</ul>
   ${result.more?'<p>显示最新 100 项变更。</p>':''}`;
 }
 const tables=result.tables||[];
 const paths=result.paths||[];
 return `${tables.length?'':'<p>当前可见目录中没有明确匹配的逻辑表或字段。</p>'}
  ${tables.map(table=>`<details class="details" open><summary>${esc(table.label)} · ${esc(table.connected?'来源可用':'来源未连接')}</summary>
   <p>${esc(table.source_label||table.source)} · ${esc(table.name)}</p>
   <ul>${table.fields.map(field=>`<li><strong>${esc(field.label+' · '+field.name)}</strong> ${esc(field.definition)}</li>`).join('')}</ul></details>`).join('')}
  ${paths.map(item=>`<div class="notice"><strong>到 ${esc(item.target)} 的关联</strong>
   ${item.routes.length?`<ol>${item.routes.map(route=>`<li>${route.map(step=>
    esc(step.from_table+'.'+step.from_field+' → '+step.to_table+'.'+step.to_field+'（'+step.basis+'）')).join(' · ')}</li>`).join('')}</ol>`
    :'<p>在当前可见目录内未找到可执行的已登记路径。</p>'}</div>`).join('')}`;
}

const researchSkillIds = new Set(['smart-analysis','data-quality', 'scientific-visualization', 'xlsx', 'dataset-quality']);

function skillPlan(f){
 if(!f.skill)return '';
 const shape=f.professional_preview;
 const groups=f.skill_summary?.groups||[];
 const status=f.query_mode==='metadata_skill'?'已核对':['dataset-quality','analysis-flow'].includes(f.skill.id)&&f.state==='query_completed'?'明细已获取':
  ['query_completed','query_failed','query_queued','query_running'].includes(f.state)?states[f.state]:'待执行';
 const elapsed=f.skill_execution?.elapsed_ms;
 const steps=f.query_mode==='metadata_skill'?f.skill.steps:shape?[
  '匹配目录和筛选条件',...(shape.join_path?.length?['验证已登记关联']:[]),
  shape.calculation?'执行统计':'读取明细',
  ...(shape.cleaning?.length?['处理已确认的清洗规则']:[]),
  ...(shape.distinct?['按全部输出字段去重']:[]),
  ...(groups.length?['按 '+groups.map(fieldLabel).join('、')+' 从完整交付明细汇总']:[]),
  ...(researchSkillIds.has(f.skill.id) ? f.skill.steps.slice(2) : []),
  '按权限交付',
 ]:isAssistantService(f)&&researchSkillIds.has(f.skill.id)
  ?['核对数据服务与查询条件','执行已选数据服务',...f.skill.steps.slice(2)]
  :[];
 return `<div class="notice operation-summary"><strong>${esc(f.skill.name)} · v${esc(f.skill.version)}${f.skill.trial?' · 试运行':''}</strong>
  ${steps.length?`<details class="details"><summary>${steps.length} 个步骤${status?' · '+status:''}</summary>
   <ol>${steps.map(step=>`<li>${esc(step)}</li>`).join('')}</ol>
   ${typeof elapsed==='number'?`<p>执行耗时 ${elapsed>=1000?(elapsed/1000).toFixed(2)+' 秒':elapsed+' 毫秒'}</p>`:''}
   </details>`:''}
  ${f.skill.trial&&f.state==='query_completed'
    ?`<p>${skillReturnLink(true,f.skill.id,f.id)} · 草稿试运行编号 ${esc(f.id)}</p>`:''}</div>`;
}

function renderFlow(){
 const f=flow,outputs=outputFields(f),assistantService=isAssistantService(f);
 const dataset=f.dataset_service;
 const custom=f.custom_service;
 const customRunLabel=custom?(custom.trial?'试运行':'确认并运行'):null;
 const customEditLabel=custom?(custom.trial?'修改说明':'修改条件'):null;
 const pending=(f.field_bindings||[]).filter(b=>b.status!=='suggested');
 const title=states[f.state]||'编织准备中';
 const briefText=assistantService
  ?f.assistant_plan?.steps?.length?'按已列出的服务参数与返回字段执行。':f.draft?.object_scope||'正在核对请求和可用服务。'
  :f.query_mode==='semantic'&&f.professional_preview?queryIntentSummary(f,outputs)
    :(f.query_mode==='semantic'||calculationLabel(f))?f.draft.object_scope
   :f.professional_preview?(dataset?'按以下筛选条件和关联返回完整记录。':`按 ${f.professional_preview.filters.length} 个条件筛选，最多返回 ${f.professional_preview.max_rows} 条记录。`)
    :f.query_mode==='metadata_skill'?'以下来自当前可见的目录和监测记录。':f.field_lookup?.name?`按姓名“${f.field_lookup.name}”精确筛选，返回下列字段。`
     :f.draft?.object_scope||'正在核对编织需求与可用数据。';
 const guidanceStates=['awaiting_chain_confirmation','waiting_manual_spec_confirmation','awaiting_plan_confirmation','attention','waiting_field_classification'];
 const guidanceHtml=isNaturalQuery(f)&&guidanceStates.includes(f.state)&&(f.user_guidance||f.verified_guidance)
  ?`<div class="notice query-guidance" role="status"><strong>本次编织提示</strong>
     ${f.user_guidance?`<p>${esc(f.user_guidance)}</p>`:''}
     ${f.verified_guidance?`<p>${esc(f.verified_guidance)}</p>`:''}</div>`:'';
 const confirmed=f.clarification_answers||[];
 const confirmedHtml=confirmed.length&&['awaiting_chain_confirmation','attention'].includes(f.state)
  ?`<div class="chips" aria-label="已确认口径">${confirmed.map(item=>`<span class="chip" title="${esc(item.question)}">${icon('check')}${esc(item.answer)}</span>`).join('')}</div>`:'';
 const queryPage=f.query_mode==='professional'&&!dataset?.id?'query':'ask';
 const datasetSummary=dataset?`<div class="chips"><span class="chip">${icon('database')}${esc(dataset.id?dataset.name||'已保存的交付方案':'完整编织成果')}</span>${dataset.grain?`<span class="chip">数据粒度 ${esc(dataset.grain)}</span>`:''}</div>`:'';
 const headingAction=f.candidate_query?'<a class="button small" href="/user/services">返回可用服务</a>':custom?'<a class="button small" href="/user/services?view=mine">返回我的服务</a>'
  :`<a class="button small" href="?page=${queryPage}">${icon('plus')} 新建编织</a>`;
 const customConditions=custom?.conditions?`<div class="notice"><strong>本次补充条件</strong><p>${esc(custom.conditions)}</p></div>`:'';
 $('#main').innerHTML=heading(f.candidate_query?.name||custom?.name||(f.query_mode==='professional'?'自主编织':'智能编织'), '', headingAction)+`<section class="conversation"><div class="user-bubble">${esc(custom?.description||(f.request_text||'').split(/\n用户(?:补充：|针对)/)[0])}</div>${customConditions}<div class="assistant-head"><img class="assistant-brand-mark" src="/static/shared/lingzhi-mark.svg?v=2" alt="" width="34" height="34">智能编织助手 ${badge(f.state)}${f.ai_provider?`<span class="ai-model-badge">${esc(modelName(f.ai_provider))}${f.ai_model?' · '+esc(f.ai_model):''}</span>`:''}</div><div class="answer-card"><h2>${pending.length?'还有 '+pending.length+' 项需要你确认':esc(title)}</h2><p>${esc(briefText)}</p>${datasetSummary}${skillPlan(f)}${guidanceHtml}${confirmedHtml}${operationSummary(f)}${outputs.length?`<div class="chips">${outputs.map(o=>`<span class="chip">${icon('check')}${esc(o.label||fieldLabel(o.field_name))}</span>`).join('')}</div>`:''}<div id="flow-content"></div><div id="action-error" role="alert"></div>${technical(f)}</div><div id="results"></div></section>`;
 const host=$('#flow-content');
 if(assistantService)host.insertAdjacentHTML('beforebegin',serviceQueryConditions(f));
 if(canEditQuery){
  host.insertAdjacentHTML('beforebegin',`<div class="actions"><button type="button" id="edit-query-plan" class="button small">${f.state==='query_completed'?'调整后重新执行':'调整编织方案'}</button></div>
   <dialog id="query-revision-dialog" class="query-revision-dialog" aria-labelledby="query-revision-title"></dialog>`);
  button('edit-query-plan',async()=>{
   const dialog=$('#query-revision-dialog'),gen=routeGeneration;
   const [model,{openQueryRevision}]=await Promise.all([
    queryAction(f.id,'revision'),import('/static/portal/query-revision.js?v=weave1'),
   ]);
   if(!dialog.isConnected||gen!==routeGeneration)return;
   openQueryRevision({dialog,model,esc,submit:async payload=>{
    const response=await queryAction(f.id,'revision',payload);
    if(gen!==routeGeneration)return;
    if(response.flow.id!==f.id)history.pushState(null,'',location.href);
    catalogLoaded=false;
    await loadCatalog();
    if(gen!==routeGeneration)return;
    await useFlow(response.flow);
   }});
  });
 }
 if(f.query_mode==='metadata_skill'){
  host.innerHTML=skillMetadata(f);
  return;
 }
 if(dataset&&f.state==='query_failed'&&/上限|超过|缩小/.test(f.query_error||'')){
  host.innerHTML=`${errorBox(f.query_error)}<p>可用更短的日期范围或按科室分批执行。</p><div class="actions">
   <button class="button primary" id="dataset-revise">调整取数范围</button></div>`;
  $('#dataset-revise').onclick=()=>{
   if(f.query_mode==='professional'&&f.query_draft&&!dataset.id){builder.dataset=true;builder.sqlOverride=f.query_draft;go('query');}
   else reviseAsk(f);
  };
  return;
 }
 if((isNaturalQuery(f)&&f.state==='attention')||(assistantService&&f.state==='query_failed')){
  const saved=f.clarification_answers?.length;
  const belongsToCurrentUser=f.created_by===currentAccess().principal?.id;
  const canRetry=allowed('demand.understand')&&belongsToCurrentUser;
  host.innerHTML=`${f.query_error?errorBox(f.query_error):''}<div class="actions">
   ${canRetry?`<button class="button primary" id="retry-understanding">${saved?'保留答案并重试':'重新规划并重试'}</button>`:''}
   <button class="button" id="revise">修改需求</button></div>`;
  button('retry-understanding',async()=>{
   const response=await queryAction(f.id,'retry-understanding',{expected_version:f.version});
   await useFlow(response.flow);
  });
  $('#revise').onclick=()=>reviseAsk(f);
  return;
 }

 if(f.state==='awaiting_chain_confirmation'&&pending.length){renderClarifications(host,pending);return;}
 if(f.state==='query_completed'){host.innerHTML='<p>编织已完成。正在读取当前权限允许查看的结果。</p>';return;}
 if(['query_queued','query_running'].includes(f.state)){
  host.innerHTML=loading(f.state==='query_queued'?'编织方案已提交，正在排队…':assistantService?'正在按已安排的步骤执行…':'正在查询数据，请稍候…');
  return;
 }
 if(f.state==='waiting_field_classification'){
  host.innerHTML='<div class="notice">部分字段的交付分类需要管理员确认。你的编织需求已保留，无需重新输入。</div>';
  return;
 }
 if(f.state==='waiting_manual_spec_confirmation'){
  if(assistantService){
   const steps=assistantSteps(f);
   const aggregate=isAggregateService(f);
   const review=dataset?`<div class="notice operation-summary"><strong>取数方案</strong>
    <p>数据来源 ${esc((dataset.sources||[]).join('、'))}</p>
    <p>筛选条件 ${esc((dataset.filters||[]).map(item=>[item.field,item.op,item.value].join(' ')).join('，'))}</p>
    ${steps.map(serviceMethodSteps).join('')}
    <p>本次交付上限 ${esc(dataset.max_rows)} 条，超出时请调整范围。</p></div>`
    :aggregate?aggregateServiceReview(f)
     :steps.length?`<div class="notice operation-summary"><strong>安排的步骤</strong><ol>${steps.map(step=>`<li>${esc(step.label)}</li>`).join('')}</ol></div>`:'';
   host.innerHTML=`${review}<div class="actions"><button class="button primary" id="confirm-intent">${customRunLabel||(dataset?'确认并执行':aggregate?'确认并执行统计':'确认意图并执行')} ${icon('arrow')}</button><button class="button" id="revise">${customEditLabel||(dataset?'修改服务参数':'修改需求')}</button></div>`;
   button('confirm-intent',async()=>{
    const response=await queryAction(f.id,'execute',{expected_version:f.version,confirmed:true});
    await useFlow(response.flow);
   });
   $('#revise').onclick=()=>reviseAsk(f);
   return;
  }
  const tableNames=(f.professional_preview?.tables||[]).map(table=>catalog.find(t=>t.id===table.id)?.label||table.name||table);
  const level=currentAccess().principal?.level||1;
  const quality=f.draft?.execution_constraints?.quality_min_complete===0&&!f.professional_preview?.cleaning?.length
   ?'<p>空值按数据源的实际结果保留，以「—」显示。</p>':'';
  host.innerHTML=`<div class="notice operation-summary"><strong>当前权限：${level}级</strong><p>${esc(currentAccess().principal?.visibility||'按账户等级控制结果查看范围')}</p><p>可用表：${esc(tableNames.join('、')||'已按账户范围匹配')}</p>${quality}${metricNotice(f.professional_preview?.analysis_columns)}<p>${dataset?'请核对查询范围与输出字段，平台按本次授权交付完整结果。':'请核对查询口径。确认后平台按你的权限执行。'}</p></div>${cleaningPreview(f)}<div class="actions"><button class="button primary" id="confirm-intent">${customRunLabel||(dataset?'确认并执行':'确认意图并执行')} ${icon('arrow')}</button><button class="button" id="revise">${customEditLabel||(dataset?.id?'修改服务参数':'修改需求')}</button></div>`;
  button('confirm-intent',async()=>{const result=await api('/api/portal/queries/'+encodeURIComponent(f.id)+'/execute',{expected_version:f.version,confirmed:true});await useFlow(result.flow);});
  $('#revise').onclick=()=>{if(queryPage==='query'){builder.dataset=Boolean(dataset);builder.sqlOverride=f.query_draft;go('query');}else reviseAsk(f);};return;
 }
 if(['awaiting_chain_confirmation','awaiting_plan_confirmation'].includes(f.state)){
  const summary=f.state==='awaiting_plan_confirmation'?'方案已生成，点击后会按当前账户权限直接登记授权并执行。':'请补充系统提出的意图问题；字段定义已统一确认。';
  host.innerHTML=`<p>${esc(summary)}</p><div class="actions"><button class="button primary" id="prepare">${f.state==='awaiting_plan_confirmation'?'确认意图并执行':'继续澄清' } ${icon('arrow')}</button><button class="button" id="revise">修改需求</button></div>`;
  button('prepare',async()=>{if(f.state==='awaiting_plan_confirmation'){const result=await api('/api/portal/queries/'+encodeURIComponent(f.id)+'/execute',{expected_version:f.version,confirmed:true});await useFlow(result.flow);}else await advance();});
  $('#revise').onclick=()=>{if(queryPage==='query'){builder.dataset=Boolean(dataset);builder.sqlOverride=f.query_draft;go('query');}else reviseAsk(f);};return;
 }
 if(['awaiting_authorization_request','authorization_declined','awaiting_platform_authorization'].includes(f.state)){
  host.innerHTML=`<div class="notice">${f.state==='authorization_declined'?'本次访问申请未通过，请联系管理员核对用途和字段。':f.state==='awaiting_platform_authorization'?'申请已提交，等待管理员审批。审批结果会自动更新。':'编织方案已准备好，需要确认本次数据访问权限。'}</div>`;
  if(role()==='requester'&&f.state!=='awaiting_platform_authorization'){
   host.insertAdjacentHTML('beforeend','<div class="actions"><button id="request-access" class="button primary">提交访问申请</button></div>');
   button('request-access',async()=>{const result=await queryAction(f.id,'request-authorization',{expected_version:f.version,request:true});await useFlow(result.flow);});
  }
  return;
 }
 if(f.state==='awaiting_query_submission'||f.state==='query_failed'){
  const retrying=f.state==='query_failed',principal=currentAccess().principal;
  const authorization=f.authorization_request;
  if(retrying&&f.request_text){
   host.innerHTML=errorBox(f.query_error||'上次编织未完成')+'<button class="button primary" id="compose-again">用原需求重新规划</button>';
   button('compose-again',async()=>{const m=await import('./composer.js?v=training-flow5');await m.openFlow(f.request_text,'',true,f.provider||'ollama')});
   return;
  }
  if(retrying&&f.candidate_query){
   host.innerHTML=errorBox(f.query_error||'编织执行失败。')+'<div class="actions">'+
    (f.candidate_query.fixed?'<a class="button primary" href="/user/services">返回可用服务</a>'
     :'<button id="candidate-revise" class="button primary">编辑问题</button>')+'</div>';
   if($('#candidate-revise'))$('#candidate-revise').onclick=()=>reviseAsk(f);
   return;
  }
  const qualityFailed=retrying&&f.query_error_kind==='delivery_quality';
  const error=f.query_error==='交付复核未通过：quality'
   ?'数据已经读取，部分输出字段为空，完整率未达到本次交付要求。':f.query_error;
  const failure=error?errorBox(error):'';
  if(retrying&&f.execution_submitted_by&&f.execution_submitted_by!==principal?.id){
   host.innerHTML=failure+'<p>请使用原提交账号重试本次编织。</p>';return;
  }
  if(retrying&&authorization?.authorization_basis==='account_level'&&authorization.account_level!==principal?.level){
   host.innerHTML=failure+'<p>账户权限等级已变化，请按当前权限重新发起编织并确认需求。</p>';return;
  }
  if(qualityFailed&&f.professional_preview&&f.query_draft&&allowed('demand.create')){
   host.innerHTML=failure+'<p>可以用相同的筛选条件和输出字段，新建一条保留空值的查询草案。</p><div class="actions"><button id="keep-missing" class="button primary">保留空值，重新确认</button></div>';
   button('keep-missing',async()=>{
    const result=await api('/api/portal/professional',{sql:f.query_draft,confirmed:true,allow_missing:true,...(dataset?{dataset:true}:{})});
    go('query',result.flow.id);
   });
   return;
  }
  host.innerHTML=`${failure||'<p>本次访问权限已就绪。点击运行后读取数据。</p>'}<div class="actions"><button id="run-query" class="button primary">${icon('arrow')}${retrying?'重试本次编织':'执行编织'}</button></div>`;
  button('run-query',async()=>{const r=await queryAction(f.id,'submit',{expected_version:f.version,confirmed:true});await useFlow(r.flow);});return;
 }
 const blockers=(f.steps||[]).filter(s=>['gap','blocked','waiting_authorization'].includes(s.status));host.innerHTML=`<div class="notice">${esc(f.query_error||f.execution_output_blocker||blockers.map(s=>s.detail).join('；')||'当前编织方案还需要处理目录或执行条件。你的输入已保存。')}</div><div class="actions"><button class="button" id="retry-understanding">重新描述问题</button></div>`;$('#retry-understanding').onclick=()=>reviseAsk(f);
}
function renderClarifications(host,bindings){
 host.innerHTML=bindings.map((binding,index)=>{
  const choices=binding.options||[];
  const fields=binding.candidates||[];
  const content=choices.length?choices.map(choice=>`<label class="choice"><input type="radio" name="option-${index}" value="${esc(choice.id)}" ${choice.recommended?'checked':''}><span>${esc(choice.label)}${choice.detail?`<small>${esc(choice.detail)}</small>`:''}${choice.recommended?'<small>推荐口径</small>':''}</span></label>`).join(''):
   fields.map(field=>`<label class="choice"><input type="checkbox" value="${esc(field.field_id)}" ${((binding.selected_field_ids||[]).includes(field.field_id)||binding.suggested_field_id===field.field_id)?'checked':''}><span>${esc(field.field_label||field.field_name)}<small>${esc(field.table_name||field.table)} · ${esc(field.definition||'')}</small></span></label>`).join('');
  const needsText=!choices.length&&(!fields.length||['sql_missing','model_missing','missing','combination_unresolved'].includes(binding.status));
  return `<fieldset class="clarify" data-binding="${index}"><legend>${esc(binding.phrase||'查询口径')}</legend><p>${esc(binding.question||'请选择本次需要的字段。')}</p>${content}${needsText?`<textarea class="field-input" rows="2" aria-label="${esc(binding.phrase)}的补充说明" placeholder="请补充这项口径…"></textarea>`:''}</fieldset>`;

 }).join('')+'<div class="actions"><button class="button primary" id="resolve">确认选择并继续</button><button class="button" id="edit-clarification">修改需求</button></div>';
 $('#edit-clarification').onclick=()=>reviseAsk(flow);
 button('resolve',async()=>{
  const answers=bindings.map((binding,index)=>{
   const box=host.querySelector(`[data-binding="${index}"]`);
   if(binding.options?.length){
    const chosen=box.querySelector('input[type=radio]:checked');
    if(!chosen)throw Error('请选择查询口径');
    return {intent_id:binding.intent_id,option_id:chosen.value};
   }
   const selected_field_ids=[...box.querySelectorAll('input:checked')].map(input=>input.value);
   const answer=box.querySelector('textarea')?.value.trim()||'';
   if(binding.candidates?.length&&!selected_field_ids.length)throw Error('请为“'+binding.phrase+'”选择字段');
   if(!binding.candidates?.length&&!answer)throw Error('请补充“'+binding.phrase+'”');
   return {intent_id:binding.intent_id,selected_field_ids,answer};
  });
  const payload={expected_version:flow.version,answers};
  const response=isNaturalQuery(flow)?await queryAction(flow.id,'clarify',payload):
   await queryAction(flow.id,'clarify-legacy',payload);
  await useFlow(response.flow,true);
 });
}
async function useFlow(next,replace=false){flow=next;delivery=null;const url=new URL(location.href);url.searchParams.set('flow',flow.id);url.searchParams.delete('delivery');history.replaceState(null,'',url);const response=await api('/api/portal/queries/'+flow.id);applyFlowResponse(response);renderFlow();if(flow.state==='query_completed')await readResult(routeGeneration);schedulePoll();}
async function advance(){let f=flow;
 if(f.state==='awaiting_chain_confirmation'){
  const ids=[...new Set((f.steps||[]).flatMap(s=>s.candidates||[]).map(x=>x.id).filter(Boolean))];
  f=await queryAction(f.id,'confirm-chain',{expected_version:f.version,confirmed:true,note:'用户在工作台核对筛选范围、输出字段和编织方案',reviewed_resource_ids:ids,accepted_resource_ids:ids});
 }
 if(f.state==='waiting_manual_spec_confirmation'&&allowed('demand.confirm')){
  if(['professional','semantic'].includes(f.query_mode))f=(await api('/api/portal/'+(f.query_mode==='semantic'?'queries':'professional')+'/'+f.id+'/confirm',{expected_version:f.version,confirmed:true})).flow;
  else{const current=await api('/api/portal/queries/'+f.id);const r=await api('/api/portal/query-demands/'+encodeURIComponent(f.demand_id)+'/confirm',{expected_version:current.demand.version,confirmations:{content:true,attachments:true,gaps:true,execution_constraints:true,quality_requirement_reviewed:Boolean($('#quality-review')?.checked)},note:'用户已核对工作台展示的筛选范围、字段、用途和编织方案',query_sql_confirmed:true,query_draft:f.query_validation.normalized_sql});f=r.intake_flow;}
 }
 if(f.state==='awaiting_plan_confirmation'&&allowed('plan.confirm'))f=(await queryAction(f.id,'confirm-plan',{expected_version:f.version,confirmed:true,note:'用户已确认本次查询范围和固定方案'})).flow;
 await useFlow(f);
}
function reviseResult(sql){
 if(sql||flow.query_mode==='professional'){
  builder={table:'',join:'',fields:[],filters:[],order:'',direction:'desc',limit:0,dataset:!sql&&!!flow.dataset,sqlOverride:sql||flow.query_draft||null};
  builder.previewRecovery=!!sql;
  go('query');
 }else reviseAsk(flow);
}
let grantWatch;
function followGrants(gen,id,deliveryId){
 clearInterval(grantWatch);
 let previous=null,running=false;
 const tick=async()=>{
  if(gen!==routeGeneration||flow?.id!==id||delivery?.delivery_id!==deliveryId){clearInterval(timer);return}
  if(running||document.hidden||document.querySelector('dialog[open]')||busy)return;
  running=true;
  try{
   const {requests}=await api('/api/portal/permissions/notice',{flow:id});
   if(gen!==routeGeneration||delivery?.delivery_id!==deliveryId)return;
   const now=Object.fromEntries(requests.map(r=>[r.id,r.status==='已批准'&&r.expires&&Date.parse(r.expires)<=Date.now()?'已到期':r.status+'-'+r.version]));
   const updated=requests.find(r=>r.status!=='待审批'&&((previous&&previous[r.id]!==now[r.id])||sessionStorage.getItem('permission-request:'+id)===r.id));
   if(updated){
    if(document.querySelector('dialog[open]'))return;
    clearInterval(timer);
    sessionStorage.removeItem('permission-request:'+id);
    await readResult(gen,deliveryId);
    if(gen===routeGeneration)toast('权限申请'+(now[updated.id]==='已到期'?'已到期':updated.status)+'，已重新核对原结果。');
   }
   previous=now;
  }catch{}finally{running=false}
 };
 const timer=grantWatch=setInterval(tick,12000);
 tick();
}
async function readResult(gen,expectedDelivery=null){
 try{
  const request=expectedDelivery?'result?delivery_id='+encodeURIComponent(expectedDelivery):'result';
  const result=await queryAction(flow.id,request,{});
  if(gen!==routeGeneration)return;
  delivery=result;flow=result.flow;
  followGrants(gen,flow.id,result.delivery_id);
  $('#flow-content').innerHTML=result.sandbox_result?'<p>已在沙箱完成统计，只显示达到交付要求的分组。</p>':result.overview?(result.overview.aggregate?'<p>统计已完成，以下按当前授权范围展示。</p>':result.can_research?'<p>可对本次结果进行受控分析。</p>':'<p>请查看下方的交付说明和可选操作。</p>'):result.data_read?.mode==='fallback'
   ?'<p>实时来源暂不可用，已按本次条件交付上一版结果。</p>'
   :result.result?.notice==='完整数据集'
   ?'<p>已完成编织。以下是本次授权范围内的完整匹配结果。</p>'
   :'<p>编织已完成。以下为本次授权范围内的实际返回结果。</p>';
  renderResult();
 }catch(error){
  if(gen!==routeGeneration)return;
  const canApply=error.reason==='permission'&&error.resources?.length&&error.operations?.length;
  const labels={discover:'资源发现',overview:'数据总览',view:'查看明细',mask:'脱敏预览',compute:'统计计算',sandbox:'受控分析',summary:'查看汇总',product:'下载汇总产品',download:'下载数据',qr:'二维码',join:'组合查询',model:'模型计算',token:'接口令牌'};
  const needed=(error.operations||[]).map(op=>labels[op]||op).join('、');
  $('#flow-content').textContent='本次结果暂不可用';
  $('#results').innerHTML=errorBox(error)+(canApply?'<button class="button primary" id="scope-apply">申请'+esc(needed)+'</button>':'')+
   '<button class="button" id="revise-result">调整原方案</button>'+
   '<button class="button" id="read-again">重新读取结果</button>';
  if(canApply)button('scope-apply',async()=> (await import('./permissions.js?v=training-flow5')).permissions({apply:true,flow:flow.id,resources:error.resources,actions:[...new Set(['discover','overview',...error.operations])]}));
  button('revise-result',()=>reviseResult());
  button('read-again',()=>readResult(gen,expectedDelivery));
 }
 if(expectedDelivery&&gen===routeGeneration)$('#results').scrollIntoView({block:'start'});
}

async function downloadResultFile(flowId,deliveryId,cleaningId=null,fileFormat='xlsx',qualityId=null){
 const params=new URLSearchParams({delivery_id:deliveryId});
 if(cleaningId)params.set('cleaning_id',cleaningId);
 if(qualityId)params.set('quality_id',qualityId);
 if(fileFormat==='html')params.set('file_format',fileFormat);
 const response=await fetch('/api/portal/queries/'+encodeURIComponent(flowId)+'/download?'+params,
  {headers:headers(),cache:'no-store'});
 if(!response.ok){
  const body=await response.json().catch(()=>null);
  throw Error(body?.error||body?.detail||'当前结果无法下载');
 }
 const type=qualityId?'application/zip':fileFormat==='html'?'text/html':'spreadsheetml.sheet';
 if(!response.headers.get('Content-Type')?.includes(type))throw Error('平台返回的文件类型不符，请刷新后重试。');
 const fileUrl=URL.createObjectURL(await response.blob());
 const file=document.createElement('a');
 file.href=fileUrl;
 file.download=qualityId?'数据集与质量报告.zip':fileFormat==='html'?'图表报告.html':cleaningId?'清洗结果.xlsx':'编织成果.xlsx';
 file.click();
 setTimeout(()=>URL.revokeObjectURL(fileUrl),1000);
}

async function showResultCode(dialog, url, expiresAt, requiresLogin, hasSkillOutput, cleaned=false, fileFormat='xlsx'){
 const {qrcode}=await import('/static/portal/vendor/qrcode-generator-2.0.4.js');
 if(!dialog.isConnected)return;
 const code=qrcode(0,'M');
 code.addData(url.href);
 code.make();
 const size=code.getModuleCount(), scale=6, margin=4;
 const canvas=document.createElement('canvas');
 canvas.width=canvas.height=(size+margin*2)*scale;
 canvas.setAttribute('role','img');
 canvas.setAttribute('aria-label','本次编织成果的下载二维码');
 const context=canvas.getContext('2d');
 context.fillStyle='#fff';
 context.fillRect(0,0,canvas.width,canvas.height);
 context.fillStyle='#000';
 for(let row=0;row<size;row++){
  for(let col=0;col<size;col++){
   if(code.isDark(row,col))context.fillRect((col+margin)*scale,(row+margin)*scale,scale,scale);
  }
 }
 const loopback=['localhost','127.0.0.1','[::1]','0.0.0.0'].includes(url.hostname);
 const htmlReport=fileFormat==='html';
 const qualityPack=fileFormat==='quality';
 dialog.innerHTML=`<header><h2 id="result-code-title">${qualityPack?'数据集下载二维码':htmlReport?'图表报告下载二维码':cleaned?'清洗结果下载二维码':'结果下载二维码'}</h2><form method="dialog"><button class="button small" aria-label="关闭二维码" autofocus>关闭</button></form></header>
  <div class="result-code-image"></div>
  <p>${qualityPack?'扫码后用发起本次编织的账号登录，下载该版本的数据集、字段字典和质量报告。':htmlReport?'扫码后用发起本次编织的账号登录，即可下载离线 HTML 报告。':requiresLogin?'扫码后用发起本次编织的账号登录，即可下载本次 Excel 结果。':'扫码可直接下载 Excel 文件，无需登录。'}</p>
  ${qualityPack||htmlReport?'':cleaned?'<p>Excel 包含清洗后的数据及清洗报告。</p>':hasSkillOutput?'<p>Excel 包含本次编织成果和已生成的技能工作表。</p>':''}
  <p>请将手机连接到能访问平台的网络。</p>
  ${loopback?'<p>当前链接使用本机地址，请从手机可访问的平台地址重新打开页面。</p>':''}
  <p class="result-code-expiry">有效至 ${esc(date(expiresAt))}。${requiresLogin?'':'有效期内，持有二维码或链接的人都可下载。'}</p>
  <label class="result-code-link">${requiresLogin?'登录后下载链接':'免登录下载链接'}<input class="field-input" id="result-file-link" type="url" readonly></label>
  <p id="copy-link-status" role="status" hidden></p>
  <div class="result-code-actions">
   <button class="button small" type="button" id="copy-result-link">${icon('copy')}复制链接</button>
   <a class="button small" id="save-result-code" download="编织成果二维码.png">${icon('download')}保存二维码</a>
  </div>`;
 dialog.querySelector('.result-code-image').append(canvas);
 dialog.querySelector('#save-result-code').href=canvas.toDataURL('image/png');
 const linkInput=dialog.querySelector('#result-file-link');
 linkInput.value=url.href;
 dialog.querySelector('#copy-result-link').onclick=async()=>{
  const status=dialog.querySelector('#copy-link-status');
  try{
   await navigator.clipboard.writeText(linkInput.value);
   status.textContent='已复制下载链接。';
  }catch{
   linkInput.focus();
   linkInput.select();
   status.textContent='链接已选中，可手动复制。';
  }
  status.hidden=false;
 };
 dialog.showModal();
}
function imageAccess(action,params){
 return '/api/portal/queries/'+encodeURIComponent(flow.id)+'/'+action+'?'+new URLSearchParams({
  delivery_id:delivery.delivery_id,...params
 });
}
function startImageBundle(keys){
 const url=new URL(imageAccess('image-bundle',{column:'series_key'}),location.origin);
 keys.forEach(key=>url.searchParams.append('key',key));
 const link=document.createElement('a');
 link.href=url;
 link.download='medfabric-imaging-dataset.zip';
 document.body.append(link);
 link.click();
 link.remove();
}
async function viewImage(column,key){
 const url=imageAccess('image',{column,key});
 const info=await api(url);
 const dialog=$('#imaging-result-dialog');
 if(!dialog)return;
 dialog.innerHTML=`<header><div><h2 id="imaging-preview-title">${esc(info.case_label||'影像切片')}</h2>
  <p>${esc(info.format)} · ${esc(info.dataset)}${info.slice_label?' · 索引切片 '+esc(info.slice_label):''}</p></div>
  <form method="dialog"><button class="button" autofocus>关闭</button></form></header>
  <div class="imaging-viewport"><img alt="影像切片预览" hidden><p role="status" data-imaging-state>正在读取切片…</p></div>
  <div class="imaging-toolbar">
   <button type="button" class="button small" data-imaging-prev>上一张</button>
   <label>切片 <input data-imaging-number type="number" min="1" max="${info.slice_count}" value="${info.initial}"> / ${info.slice_count}</label>
   <button type="button" class="button small" data-imaging-next>下一张</button>
   ${info.overlays.length?`<label>标注叠加 <select data-imaging-overlay><option value="">关闭</option>${info.overlays.map(label=>
    `<option value="${esc(label)}">${esc(label)}</option>`).join('')}</select></label>`:''}
   ${info.can_bundle?`<button type="button" class="button small" data-imaging-download>${icon('download')}下载本序列和标注</button>`:''}
  </div>`;
 const find=selector=>dialog.querySelector(selector);
 const number=find('[data-imaging-number]'),previous=find('[data-imaging-prev]'),next=find('[data-imaging-next]');
 const overlay=find('[data-imaging-overlay]'),state=find('[data-imaging-state]'),image=find('img');
 let request=null,currentImage='';
 dialog.addEventListener('close',()=>{
  request?.abort();
  if(currentImage)URL.revokeObjectURL(currentImage);
 },{once:true});
 async function read(index){
  request?.abort();
  const controller=new AbortController();
  request=controller;
  number.value=Math.max(1,Math.min(info.slice_count,index||1));
  previous.disabled=Number(number.value)<=1;
  next.disabled=Number(number.value)>=info.slice_count;
  state.hidden=false;
  state.textContent='正在读取切片…';
  try{
   const params=new URLSearchParams({frame:number.value});
   if(overlay?.value)params.set('overlay',overlay.value);
   const response=await fetch(url+'&'+params,{headers:headers(),cache:'no-store',signal:controller.signal});
   if(!response.ok){
    const result=await response.json().catch(()=>({}));
    throw Error(result.error||result.detail||'源端切片暂不可读。');
   }
   const blob=await response.blob();
   if(controller.signal.aborted||!dialog.open)return;
   if(currentImage)URL.revokeObjectURL(currentImage);
   currentImage=URL.createObjectURL(blob);
   image.src=currentImage;
   image.hidden=false;
   const unmatched=overlay?.value&&response.headers.get('X-MedFabric-Overlay')==='0';
   state.hidden=!unmatched;
   if(unmatched)state.textContent='本张切片没有这一类已配对标注。';
  }catch(error){
   if(controller.signal.aborted)return;
   image.hidden=true;
   state.textContent=error.message;
  }
 }
 previous.onclick=()=>read(Number(number.value)-1);
 next.onclick=()=>read(Number(number.value)+1);
 number.onchange=()=>read(Number(number.value));
 if(overlay)overlay.onchange=()=>read(Number(number.value));
 const download=find('[data-imaging-download]');
 if(download)download.onclick=()=>startImageBundle([key]);
 dialog.showModal();
 await read(info.initial);
}

function downloadCodeButton(id) {
 return `<button id="${id}" class="button small">${icon('qr')}生成下载二维码</button>`;
}

function renderSkillReport(report, label, canDownloadCode) {
 if (!report) return '';
 const {row_count: rowCount, profile, charts} = report;
 const scope = '根据本次交付的 ' + rowCount + ' 条记录计算。';
 const profileRows = profile?.map(field => {
  const rate = rowCount ? (100 * field.missing / rowCount).toFixed(1) + '%' : '—';
  return `<tr><th scope="row">${esc(label(field.column))}</th><td>${esc(field.missing)}</td>
   <td>${esc(rate)}</td><td>${esc(field.distinct ?? '—')}</td>
   <td>${esc(field.min ?? '—')}</td><td>${esc(field.max ?? '—')}</td></tr>`;
 }).join('');
 const grouped=charts?.some(chart=>chart.kind==='grouped');
 const figures = charts?.map(chart => {
  const isGrouped=chart.kind==='grouped',values=chart.bins.map(item=>item.count);
  const low=isGrouped?Math.min(0,...values):0,high=isGrouped?Math.max(0,...values):chart.numeric_count;
  return `<figure class="skill-distribution">
   <figcaption>${esc(label(chart.column))} · ${esc(chart.numeric_count)} ${isGrouped?'组':'个有效数值'}</figcaption>
   <ul>${chart.bins.map(bin => `<li><span>${esc(bin.label)}</span>
    <meter min="${esc(low)}" max="${esc(high===low?high+1:high)}" value="${esc(bin.count)}" aria-label="${esc(bin.label)}"></meter>
    <span>${esc(bin.count)}</span></li>`).join('')}</ul>
  </figure>`;
 }).join('');
 return `
  ${insightHTML(report.insight,esc,label)}
  ${profile ? `<section class="panel result-panel" aria-labelledby="skill-profile-title">
   <div class="result-head"><div><h2 id="skill-profile-title">数据体检</h2><small>${esc(scope)}</small></div>
   ${canDownloadCode?downloadCodeButton('skill-profile-code'):''}</div>
   <div class="table-scroll"><table class="result-table"><thead><tr>
    <th>字段</th><th>缺失数</th><th>缺失率</th><th>不同值数量</th><th>最小值</th><th>最大值</th>
   </tr></thead><tbody>${profileRows}</tbody></table></div>
  </section>` : ''}
  ${charts ? `<section class="panel result-panel" aria-labelledby="skill-chart-title">
   <div class="result-head"><div><h2 id="skill-chart-title">${grouped?'分组图表':'数值分布'}</h2><small>${esc(scope)} ${grouped?'横条显示各组的指标值。':'横条表示区间内的记录数。'}</small></div>
   ${canDownloadCode?downloadCodeButton('skill-chart-code'):''}</div>
   ${figures || '<p class="empty">暂无可展示的数值分布。请检查数值字段和分组门槛。</p>'}
  </section>` : ''}`;
}

function renderJoinCoverage(coverage){
 if(!coverage)return '';
 const subject=esc([coverage.source_label,coverage.table].filter(Boolean).join(' / '));
 const details=coverage.status!=='complete'?'<p>关联验收超过计算预算。可以缩小范围后重新查询。</p>'
  :`<p>关联起点 ${subject} · 匹配率 ${coverage.match_rate==null?'—':(coverage.match_rate*100).toFixed(1)+'%'}</p>
   <dl class="join-coverage-stats">${[['起点记录',coverage.input_rows],['成功匹配',coverage.matched_rows],
    ['未匹配',coverage.unmatched_rows],['关联后行数',coverage.joined_rows],['匹配多行的起点记录',coverage.expanded_rows]]
    .map(([label,value])=>`<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>
   <p>按本次取数范围计算，统计发生在结果去重、清洗和返回条数限制之前。</p>`;
 return `<details class="details join-coverage"><summary>查看关联验收</summary>${details}</details>`;
}

function providerNotice(){
 const t=delivery?.grading?.terms;
 return t?'<p class="hint">许可用途 · '+esc(t.purpose)+'　最小分组 '+esc(String(t.minimum))+'　有效至 '+esc(new Date(t.expires).toLocaleString('zh-CN'))+'</p>':'';
}
function renderResult(){
 const view=delivery,activeFlow=flow;
 const saveAnalysis=async()=>{
  if(await bookmark(api,{flow:activeFlow.id,delivery:view.delivery_id},activeFlow.request_text||''))toast('已保存交付版本，可在「产品血缘」和「我的产品」查看');
 };
 const analyze=async(options={})=>{
  if(view.overview||(!view.is_aggregate&&view.grading?.level>=3)){
   const source={flow:currentFlowId,delivery:currentDeliveryId};
   if(view.overview)return research({api,esc,analysis:true,source});
   const {sandbox}=await import('./sandbox.js?v=weave1');
   return sandbox({api,esc,source:{...source,product:options.product||''},delivery:view,goal:options.goal,cleaning:options.cleaning,
    analyze:()=>research({api,esc,analysis:true,source}),save:saveAnalysis});
  }
  const {workspace}=await import('./processing.js?v=weave1');
  let provider=activeFlow.ai_provider;
  try{provider=provider||localStorage.getItem('mf.ai.provider')||undefined;}catch{}
  await workspace((action,body)=>queryAction(currentFlowId,'analysis/'+action,{...body,delivery_id:currentDeliveryId}),esc,provider,view.can_download===true,activeFlow,options);
 };
 const currentFlowId=flow.id,currentDeliveryId=delivery.delivery_id;
 const address=new URL(location.href),resume=address.searchParams.has('continue');
 const replay=address.searchParams.get('replay');
 if(resume||replay){
  address.searchParams.delete('continue');address.searchParams.delete('replay');
  history.replaceState(null,'',address);
 }
 if(view.overview){
  overview({host:$('#results'),delivery,flow,api,esc,research,analyze,save:saveAnalysis,resume,revise:reviseResult});
  $("#results").insertAdjacentHTML("afterbegin",providerNotice());
  const line=document.createElement('button');line.className='button small';line.textContent='产品血缘';
  line.onclick=()=>import('./processing.js?v=weave1').then(m=>m.showLineage(view));
  $("#results").prepend(line);
  if(replay)offerReplay({api,host:$('#results'),source:{flow:currentFlowId,delivery:currentDeliveryId},key:replay,view});
  return;
 }
 const result=delivery.result||{},columns=result.columns||[],original=result.rows||[];
 const imageColumn=['slice_key','series_key'].find(name=>(delivery.image_columns||[]).includes(name)&&columns.includes(name));
 const imageIndex=columns.indexOf(imageColumn);
 const seriesIndex=columns.indexOf('series_key'),datasetIndex=columns.indexOf('dataset_key');
 const canSelectImages=delivery.can_download===true&&imageColumn==='series_key'&&datasetIndex>=0;
 const selectedImages=new Set();
 const isImageKey=value=>typeof value==='string'&&/^[a-z2-7]{52}$/.test(value);
 const {reports,outliers}=resultCleaning(flow,columns,original);
 const dataset=flow.dataset_service;
 const completeDataset=Boolean(dataset)&&result.notice==='完整数据集'&&!result.suppressed;
 const service=isAssistantService(flow),calculation=calculationLabels[result.calculation];
 const aggregateService=isAggregateService(flow);
 const hasQuality=delivery.can_build_dataset===true;
 const hasCleaning=hasQuality||delivery.can_clean===true;
 const qualityReason=delivery.dataset_quality_reason||'构建和清洗需要当前账户可处理的单份明细。';
 const aggregateUnit=columns.includes('campus')&&columns.includes('count')?'组':'项统计';
 const sectionIndex=service?columns.indexOf('result_section'):-1;
 const analysisColumnLabels=new Map((flow.professional_preview?.analysis_columns||[]).map(item=>[item.name,item.label]));
 const datasetColumns=Array.isArray(dataset?.columns)?dataset.columns.filter(item=>columns.includes(item.name)):[];
 const datasetColumnLabels=new Map(datasetColumns.map(item=>[item.name,item.label]));
 const baseLabel=name=>flow.candidate_query?.column_labels?.[name]??datasetColumnLabels.get(name)??analysisColumnLabels.get(name)??(name==='count'&&calculation?calculation
  :service?serviceColumnLabel(name,flow):fieldLabel(name));
 const resultLabel=(name,metadata)=>{
  const label=baseLabel(name),unit=(metadata&&typeof metadata==='object'?metadata:result.units)?.[name]?.unit;
  return unit&&!label.endsWith('（'+unit+'）')?label+'（'+unit+'）':label;
 };
 const unitInfo=Object.entries(result.units||{}).map(([name,u])=>esc(baseLabel(name))+' · '+
  esc(u.source||({column:'按行读取单位',embedded:'拆分数值和单位',original:'原始单位'}[u.mode]||''))+' → '+esc(u.unit));
 const indices=columns.map((_,index)=>index);
 const sectionKeys=sectionIndex<0?[]:[...new Set(original.map(row=>row[sectionIndex]))];
 const grouped=sectionKeys.length>0;
 const groups=grouped?sectionKeys.map(key=>{
  const match=typeof key==='string'?key.match(/^(\d+)\. (.+)$/):null;
  const steps=assistantSteps(flow);
  const step=steps.find(item=>item.id===key||item.label===key)||(match?steps[Number(match[1])-1]:null);
  const plannedColumns=new Set((step?.outputs||[]).map(field=>field.name||field));
  const rows=original.filter(row=>row[sectionIndex]===key);
  const visible=indices.filter(index=>index!==sectionIndex
   &&(plannedColumns.has(columns[index])||rows.some(row=>row[index]!=null)));
  const name=step?.label||match?.[2]||key||'编织成果';
  const repeated=steps.filter(item=>item.label===name).length>1;
  return {key,title:repeated?key:name,indices:visible.length?visible:indices.filter(index=>index!==sectionIndex)};
 }):[{key:null,title:'',indices}];
 const snapshotLines=service?snapshots(flow).map(({scope,syncedAt})=>
  [scope,syncedAt?'同步于 '+date(syncedAt):''].filter(Boolean).join(' · ')):[];
 const checkedTables=(flow.professional_preview?.tables||[]).map(table=>{
  const entry=catalog.find(item=>item.id===table.id);
  return entry?.source_label?[entry.source_label,entry.label||entry.name].join(' / '):entry?.label||table.name;
 }).filter(Boolean);
 const checkedScope=checkedTables.length?[...new Set(checkedTables)].join('、')
  :[...new Set(snapshots(flow).map(item=>item.scope).filter(Boolean))].join('、');
 const datasetSource=checkedScope||(Array.isArray(dataset?.sources)?dataset.sources.join('、'):'');
 const datasetDetails=dataset?[dataset.grain&&'数据粒度 '+dataset.grain,datasetSource&&'数据来源 '+datasetSource].filter(Boolean):[];
 const emptyScope=checkedScope?`已查询「${checkedScope}」。`:'已完成编织。';
 const restrictedGroups=!!result.minimum_group||(aggregateService||result.calculation==='analysis')&&
  Number(flow.draft?.execution_constraints?.min_group_size||0)>0;
 const skipped=service&&original.length&&!result.suppressed
  ?assistantEvidence(flow).filter(step=>step.status==='skipped')
   .map(step=>assistantStepLabel(flow,step.step_id||step.id)).filter(Boolean):[];
 let filtered=original.slice(),sortIndex=-1,ascending=true,previewPage=0;
 const previewSize=25,paginate=Boolean(dataset)&&!grouped;
 const displayValue=value=>service&&typeof value==='boolean'?(value?'是':'否'):value;
 function resultStatus(query){
  if(delivery.total_rows>200)return '共 '+delivery.total_rows+' 条 · 预览前 200 条'+(query?' · 预览内匹配 '+filtered.length+' 条':'')+' · 处理基于完整结果';
  if(!original.length&&!result.suppressed&&!result.message)return restrictedGroups?'返回 0 个可交付分组':'返回 0 条';
  if(result.calculation==='analysis'){
   if(result.suppressed)return '结果受当前权限保护';
   return query?`显示 ${filtered.length} / ${original.length} 组`:`汇总交付 · ${original.length} 组`;
  }
  if(result.suppressed)return calculation||aggregateService?'低于最小交付门槛':'结果受当前权限保护';
  if(calculation)return '汇总交付';
  if(aggregateService){
   if(!original.length)return '没有可交付分组';
   return query?`显示 ${filtered.length} / ${original.length} ${aggregateUnit}`:`汇总交付 · ${original.length} ${aggregateUnit}`;
  }
  const returned=query?`显示 ${filtered.length} / ${original.length} 条`:`返回 ${original.length} 条`;
  return grouped?returned:returned+` · ${columns.length} 个字段`;
 }
 const tables=groups.map((group,index)=>`<section data-result-group="${index}"${grouped?' class="assistant-result-group"':''}>
  ${group.title?`<h3>${esc(group.title)}</h3>`:''}
  <div class="table-scroll"><table class="result-table"><thead><tr>${group.indices.map(i=>
   `<th aria-sort="none"><button data-sort="${i}" title="按${esc(resultLabel(columns[i]))}排序">${esc(resultLabel(columns[i]))}<span aria-hidden="true">↕</span></button></th>`
  ).join('')}${imageColumn?'<th scope="col">影像操作</th>':''}</tr></thead><tbody></tbody></table></div></section>`).join('');
 const summary=delivery.skill_summary;
 const canDownloadCode=delivery.can_qr_download===true;
 const hasSkillOutput=Boolean(delivery.skill_report||summary);
 const htmlReport=Boolean(delivery.skill_report?.skill_id);
 const reportActions=htmlReport&&(delivery.can_download||canDownloadCode)?`<section class="panel result-panel">
  <div class="result-head"><div><h2>${esc(delivery.skill_report.skill_name)}</h2><small>HTML 文件可离线打开</small></div>
  <div class="actions">
   ${delivery.can_download?'<button id="export-skill-html" class="button small">下载 HTML 报告</button>':''}
   ${canDownloadCode?'<button id="skill-html-code" class="button small">图表报告下载二维码</button>':''}
  </div></div></section>`:'';
 const summaryHtml=summary?`<section class="panel result-panel"><div class="result-head"><div>
   <h2>完整明细分组汇总</h2><p>${esc(summary.note)} · ${summary.rows.length} 组</p></div>
   ${canDownloadCode?downloadCodeButton('skill-summary-code'):''}</div>
   ${summary.rows.length?`<details class="details" open><summary>查看分组</summary><div class="table-scroll"><table class="result-table">
    <thead><tr>${summary.columns.map(c=>`<th>${esc(resultLabel(c))}</th>`).join('')}</tr></thead>
    <tbody>${summary.rows.map(row=>`<tr>${row.map(value=>`<td>${esc(value??'—')}</td>`).join('')}</tr>`).join('')}</tbody>
   </table></div></details>`:'<p class="empty">没有可交付的分组。</p>'}</section>`:'';
 $('#results').innerHTML=`<section class="panel result-panel">${providerNotice()}
  <div class="result-head"><div><h2>${completeDataset?'完整编织成果':'编织成果'} <span class="status ok">${completeDataset?'范围内完整':'已完成'}</span></h2><small id="result-count">${resultStatus('')}</small>${result.minimum_group?'<small>'+(delivery.sandbox_result?'沙箱统计 · ':'')+'每组至少 '+esc(result.minimum_group)+' 个有效样本，未达门槛的分组不显示。</small>':''}</div>
   <div class="result-tools">${delivery.grading?`<span class="dg-tag dg-${delivery.grading.level}">来源 L${delivery.grading.level} · 产品 L${delivery.grading.decision?.product_level||delivery.grading.level}</span>`:''}${delivery.can_download&&delivery.grading?.channels.token?'<button id="read-token" class="button small">读取令牌</button>':''}${delivery.grading&&!delivery.is_aggregate?'<button id="apply-special" class="button small">申请专项使用</button>':''}<input type="search" id="result-search" placeholder="筛选当前预览…" aria-label="筛选当前结果">
    ${!dataset||delivery.can_download===true?`<button id="copy-result" class="button small">${icon('copy')}复制</button>`:''}
    ${canSelectImages?`<button id="imaging-export-selected" class="button small" disabled>${icon('download')}下载所选影像</button>`:''}
    ${delivery.can_download===true?`<button id="export-result" class="button small" title="下载本次授权交付的结果">${icon('download')}下载 XLSX</button>`:''}
    ${delivery.can_process||delivery.can_research?'<button id="research-create" class="button small">保存为数据产品</button>':''}
    <button id="open-analysis" class="button small">复杂分析</button>
    <button id="open-result-cleaning"   type="button" class="button small"${hasCleaning?'':' disabled aria-describedby="dataset-quality-note"'}>数据清洗</button>
    <button id="open-dataset-quality" type="button" class="button small${hasQuality&&flow.skill?.id==='dataset-quality'?' primary':''}"${hasQuality?'':' disabled aria-describedby="dataset-quality-note"'}>构建高质量数据集</button>
    ${canDownloadCode?downloadCodeButton('result-code'):''}
   </div></div>
  ${delivery.data_read?.mode==='fallback'
   ?`<div class="result-sources notice" role="status"><strong>已使用上一版数据</strong>
    <p>数据时间 ${esc(date(delivery.data_read.read_at))} · ${delivery.data_read.basis==='complete_query'?'同一笔完整历史查询':'单来源快照'}</p>
    <p>${esc(delivery.data_read.reason)}</p></div>`
   :delivery.data_read?.mode==='live'?`<p class="result-sources">实时读取 · ${esc(date(delivery.data_read.read_at))}</p>`:''}
  ${delivery.can_compare_previous?'<div class="result-sources"><button id="compare-previous-result" type="button" class="button small">对比上一版</button><div id="previous-result" aria-live="polite"></div></div>':''}
  <p id="dataset-quality-note" class="result-sources" role="status" ${hasQuality||view.is_aggregate?'hidden':''}>${hasQuality?'':esc(qualityReason)}</p>
  ${flow.skill?.id==='xlsx'&&!canDownloadCode?'<p class="result-sources">下载工作簿需要本次结果的导出权限。</p>':''}
  ${datasetDetails.length?`<div class="result-sources">${datasetDetails.map(line=>`<p>${esc(line)}</p>`).join('')}</div>`:''}
  ${reports.length?`<div class="result-sources"><strong>本次交付结果的质量检查</strong>${reports.map(line=>`<p>${esc(line)}</p>`).join('')}</div>`:''}
  ${snapshotLines.length?`<div class="result-sources">${snapshotLines.map(line=>`<p>${esc(line)}</p>`).join('')}</div>`:''}
  ${skipped.length?`<p class="result-sources">${esc(skipped.join('、'))}已跳过，因为上一步没有返回所需记录。</p>`:''}
  ${tables}<div id="empty-result" class="empty" hidden></div>
  ${paginate?`<div id="dataset-preview-pager" class="dataset-preview-pager" hidden>
    <span id="dataset-preview-range" aria-live="polite"></span>
    <button type="button" class="button small" id="dataset-preview-previous">上一页</button>
    <button type="button" class="button small" id="dataset-preview-next">下一页</button>
  </div>`:''}
  ${renderJoinCoverage(delivery.join_coverage)}
  ${datasetColumns.length?`<details class="details dataset-dictionary"><summary>查看字段说明</summary><ul>${datasetColumns.map(item=>
   `<li><strong>${esc(item.label||item.name)}</strong>${item.definition?' · '+esc(item.definition):''}<small>${esc([item.type,item.source].filter(Boolean).join(' · '))}</small></li>`).join('')}</ul></details>`:''}
  <div class="result-foot"><span>${completeDataset?'交付本次授权范围内的全部匹配记录':calculation||aggregateService?'本次仅交付汇总结果':'仅展示本次已授权的返回记录'}</span><span>有效至 ${esc(date(delivery.expires_at))}</span></div></section>
  ${unitInfo.length?'<details class="details"><summary>计量单位与换算依据</summary><p>'+unitInfo.join('<br>')+'</p></details>':''}
  ${summaryHtml}${reportActions}${renderSkillReport(delivery.skill_report, resultLabel, canDownloadCode)}<dialog id="result-code-dialog" class="result-code-dialog" aria-labelledby="result-code-title"></dialog>
  ${delivery.can_clean===true?'<dialog id="result-cleaning-dialog" class="result-cleaning-dialog" aria-labelledby="result-cleaning-title"></dialog>':''}
  ${delivery.can_build_dataset===true?'<dialog id="dataset-quality-dialog" class="result-cleaning-dialog dataset-quality-dialog" aria-labelledby="dataset-quality-title"></dialog>':''}
  ${imageColumn?'<dialog id="imaging-result-dialog" class="imaging-result-dialog" aria-labelledby="imaging-preview-title"></dialog>':''}
`;
 function paint(){
  const query=$('#result-search').value.toLocaleLowerCase();
  filtered=original.filter(row=>row.some(value=>String(displayValue(value)??'').toLocaleLowerCase().includes(query)));
  if(sortIndex>=0)filtered.sort((first,second)=>{
   const a=first[sortIndex],b=second[sortIndex];
   if(a==null||b==null)return Number(a==null)-Number(b==null);
   const order=typeof a==='number'&&typeof b==='number'?a-b:String(a).localeCompare(String(b),'zh-CN',{numeric:true});
   return ascending?order:-order;
  });
  if(paginate){
   const pages=Math.max(1,Math.ceil(filtered.length/previewSize));
   previewPage=Math.min(previewPage,pages-1);
   const start=previewPage*previewSize,end=Math.min(filtered.length,start+previewSize);
   $('#dataset-preview-pager').hidden=pages<=1;
   $('#dataset-preview-range').textContent=`预览第 ${start+1}–${end} 条，共 ${filtered.length} 条`;
   $('#dataset-preview-previous').disabled=previewPage===0;
   $('#dataset-preview-next').disabled=previewPage>=pages-1;
  }
  groups.forEach((group,index)=>{
   const section=$(`[data-result-group="${index}"]`);
   const rows=grouped?filtered.filter(row=>row[sectionIndex]===group.key)
    :paginate?filtered.slice(previewPage*previewSize,(previewPage+1)*previewSize):filtered;
   section.hidden=grouped&&!rows.length;
   section.querySelector('tbody').innerHTML=rows.map(row=>`<tr>${group.indices.map(i=>
    `<td>${row[i]==null?'<span title="缺失值">—</span>':outliers.get(i)?.(row[i])
      ?`<mark title="超出已确认范围">${esc(displayValue(row[i]))}</mark>`:esc(displayValue(row[i]))}</td>`
   ).join('')}${imageColumn?`<td class="imaging-result-actions">
     ${canSelectImages&&['Task06_Lung','someopendatas'].includes(row[datasetIndex])&&isImageKey(row[seriesIndex])
      ?`<input type="checkbox" aria-label="选中此影像" data-image-select="${esc(row[seriesIndex])}" ${selectedImages.has(row[seriesIndex])?'checked':''}>`:''}
     ${isImageKey(row[imageIndex])?`<button type="button" class="button small" data-image-preview="${esc(row[imageIndex])}">查看影像</button>`:'—'}
    </td>`:''}</tr>`).join('');
  });
  const download=$('#imaging-export-selected');
  if(download)download.disabled=!selectedImages.size;
  $('#result-count').textContent=resultStatus(query);
  const empty=$('#empty-result');
  empty.hidden=filtered.length>0;
  const noRecords=result.suppressed?'本次结果按交付规则保护。'
   :emptyScope+(restrictedGroups?'本次没有达到交付条件的分组。':'按本次查询条件，返回 0 条匹配记录。');
  empty.textContent=result.message||(original.length?'当前筛选没有匹配记录，试试其他关键词。':noRecords);
 }
 $('#results').onclick=event=>{
  const target=event.target.closest('[data-image-preview]');
  if(target)task(target,()=>viewImage(imageColumn,target.dataset.imagePreview));
 };
 $('#results').onchange=event=>{
  const key=event.target.dataset.imageSelect;
  if(!key)return;
  if(event.target.checked&&!selectedImages.has(key)&&selectedImages.size>=5){
   event.target.checked=false;
   toast('一次可下载至多 5 套公开影像。',true);
   return;
  }
  if(event.target.checked)selectedImages.add(key);
  else selectedImages.delete(key);
  paint();
 };
 $('#imaging-export-selected')?.addEventListener('click',()=>startImageBundle([...selectedImages]));
 $('#result-search').oninput=()=>{previewPage=0;paint();};
 if(paginate){
  $('#dataset-preview-previous').onclick=()=>{previewPage-=1;paint();};
  $('#dataset-preview-next').onclick=()=>{previewPage+=1;paint();};
 }
 const sortButtons=[...$('#results').querySelectorAll('[data-sort]')];
 sortButtons.forEach(button=>button.onclick=()=>{
  const index=Number(button.dataset.sort);
  ascending=sortIndex===index?!ascending:true;
  sortIndex=index;
  previewPage=0;
  for(const header of sortButtons){
   const active=Number(header.dataset.sort)===sortIndex;
   header.closest('th').setAttribute('aria-sort',active?(ascending?'ascending':'descending'):'none');
   header.querySelector('span').textContent=active?(ascending?'↑':'↓'):'↕';
  }
  paint();
 });
 paint();
 if(result.suppressed&&canRecount&&Number(flow.draft?.execution_constraints?.min_group_size)<5){
  $('#empty-result').insertAdjacentHTML('afterend','<div class="actions"><button class="button small" id="recount">按最新规则重新统计</button></div>');
  button('recount',async()=>{
   const response=await queryAction(flow.id,'recount',{expected_version:flow.version});
   await useFlow(response.flow);
  });
 }
 button('copy-result',async()=>{await navigator.clipboard.writeText([columns.map(resultLabel),...filtered].map(row=>row.map(v=>String(v??'').replace(/[\t\r\n]/g,' ')).join('\t')).join('\n'));toast('已复制当前筛选后的结果');});
 button('apply-special',()=>accessDialog({api,esc,mode:'request',source:{flow:currentFlowId,delivery:currentDeliveryId}}));
 button('read-token',()=>accessDialog({api,esc,mode:'read',source:{flow:currentFlowId,delivery:currentDeliveryId}}));
 button('research-create',saveAnalysis);
 button('compare-previous-result',async()=>{
  const host=$('#previous-result');
  try{
   const prior=await queryAction(currentFlowId,'previous-result?delivery_id='+encodeURIComponent(currentDeliveryId));
   if(!host.isConnected)return;
   host.innerHTML=`<p>上一版 · ${esc(date(prior.read_at))} · ${esc(prior.row_count)} 条${prior.row_count>20?' · 预览前 20 条':''}</p>
    ${prior.rows.length?`<div class="table-scroll"><table class="result-table"><thead><tr>
    ${prior.columns.map(name=>'<th>'+esc(resultLabel(name))+'</th>').join('')}</tr></thead>
    <tbody>${prior.rows.map(row=>'<tr>'+row.map(cell=>'<td>'+esc(displayValue(cell)??'—')+'</td>').join('')+'</tr>').join('')}</tbody></table></div>`:''}`;
  }catch(error){
   if(host.isConnected)host.textContent=error.message;
  }
 });
 const openResultCode=async(cleaningId=null,fileFormat='xlsx',qualityId=null,analysisId=null)=>{
  const dialog=$('#result-code-dialog');
  const link=await queryAction(currentFlowId,'download-link',{delivery_id:currentDeliveryId,
   requires_login:delivery.can_share!==true||Boolean(cleaningId||qualityId),...(cleaningId?{cleaning_id:cleaningId}:{}),
   ...(qualityId?{quality_id:qualityId}:{}),...(analysisId?{analysis_id:analysisId}:{}),
   ...(fileFormat==='html'?{file_format:fileFormat}:{})});
  if(!dialog.isConnected)return;
  if(typeof link.url!=='string'||!link.url)throw Error('平台未返回有效的下载链接');
  const url=new URL(link.url,location.origin);
  if(!['http:','https:'].includes(url.protocol))throw Error('平台未返回有效的下载链接');
  await showResultCode(dialog,url,link.expires_at,link.requires_login===true,!analysisId&&hasSkillOutput,Boolean(cleaningId),fileFormat);
 };
 for(const id of ['result-code','skill-profile-code','skill-chart-code','skill-summary-code'])button(id,()=>openResultCode());
 button('skill-html-code',()=>openResultCode(null,'html'));
 button('export-skill-html',()=>downloadResultFile(currentFlowId,currentDeliveryId,null,'html'));
 const legacyCleaning=async()=>{
  const dialog=$('#result-cleaning-dialog');
  const {openResultCleaning}=await import('/static/portal/result-cleaning.js?v=inline-0.1.108');
  if(!dialog?.isConnected||dialog.open)return;
  await openResultCleaning({dialog,deliveryId:currentDeliveryId,request:(path,body)=>queryAction(currentFlowId,path,body),
   esc,label:resultLabel,date,
   download:delivery.can_download===true?id=>downloadResultFile(currentFlowId,currentDeliveryId,id):null,
   qr:canDownloadCode?openResultCode:null});
 };
 const note=$('#dataset-quality-note');
 let qualityBuild;
 const buildQuality=()=>{
  if(qualityBuild)return qualityBuild;
  note.hidden=false;
  note.textContent='正在检查并构建高质量数据集…';
  qualityBuild=queryAction(currentFlowId,'dataset-quality/auto',{delivery_id:currentDeliveryId}).then(result=>{
   note.hidden=true;
   return result;
  }).catch(error=>{
   qualityBuild=null;
   note.textContent=error.message+' 可以点击「构建高质量数据集」重试。';
   throw error;
  });
  return qualityBuild;
 };
 const openQuality=async(mode,context={})=>{
  const dialog=$('#dataset-quality-dialog');
  const {openDatasetQuality}=await import('/static/portal/dataset-quality.js?v=inline1');
  if(!dialog?.isConnected||dialog.open)return;
  await openDatasetQuality({dialog,deliveryId:currentDeliveryId,request:(path,body)=>queryAction(currentFlowId,path,body),
   esc,date,mode,context,build:buildQuality,legacy:delivery.can_clean===true?legacyCleaning:null,
   download:delivery.can_download===true?id=>downloadResultFile(currentFlowId,currentDeliveryId,null,'xlsx',id):null,
   qr:canDownloadCode?id=>openResultCode(null,'quality',id):null});
 };
 if(hasQuality&&flow.skill?.id==='dataset-quality')void buildQuality().then(v=>tools.select(v.id)).catch(()=>{});
 button('open-analysis',analyze);
 const tools=arrangeTools($('#results'),view,activeFlow,{
  call:(path,b)=>queryAction(currentFlowId,path,b),analyze,label:resultLabel,resume,
  full:!completeDataset&&!flow.custom_service&&!flow.requested_service_id&&!flow.candidate_query&&!view.is_aggregate?()=>{
   if(flow.query_mode==='professional'){
    const sql=flow.query_draft||flow.query_validation?.normalized_sql;
    if(!sql)throw Error('请在自主编织中勾选返回完整结果并重新核对');
    builder.dataset=true;builder.sqlOverride=sql.replace(/\s+LIMIT\s+\d+\s*;?\s*$/i,'');go('query');
   }else go('ask',null,{text:flow.request_text||'',dataset:true});
  }:null,
  quality:c=>openQuality('auto',view.can_process?c:{select:c.select}),
  download:id=>downloadResultFile(currentFlowId,currentDeliveryId,null,'xlsx',id),
  qr:id=>openResultCode(null,'quality',id),analysisQR:id=>openResultCode(null,'xlsx',null,id),
  apply:async goal=>(await import('./permission-needs.js?v=weave1')).requestUse({api,delivery:view,flow:activeFlow,goal})
 });

 if(replay)offerReplay({api,host:$('#results'),source:{flow:currentFlowId,delivery:currentDeliveryId},key:replay,view,tools});
 if(delivery.can_process!==false&&flow.skill?.id==='analysis-flow'&&$('#open-analysis')&&!sessionStorage.getItem('analysis-open-'+currentDeliveryId)){
  sessionStorage.setItem('analysis-open-'+currentDeliveryId,'1');
  setTimeout(()=>{if(delivery?.delivery_id===currentDeliveryId)$('#open-analysis')?.click();},0);
 }
 button('open-result-cleaning',()=>hasQuality?openQuality('manual'):legacyCleaning());
 button('open-dataset-quality',()=>openQuality('auto'));
 button('export-result',()=>downloadResultFile(flow.id,delivery.delivery_id));

}
const quote=value=>'"'+String(value).replaceAll('"','""')+'"';
function builderTables(){return [catalog.find(t=>t.id===builder.table),catalog.find(t=>t.id===builder.join)].filter(Boolean);}
function builderFields(){return builderTables().flatMap((t,i)=>t.fields.map(f=>({...f,table:t,alias:i?'j':'t'})));}
function buildSQL(){if(builder.sqlOverride!==null)return builder.sqlOverride;const tables=builderTables(),fields=builderFields(),ref=id=>{const f=fields.find(f=>f.id===id);return f?`${f.alias}.${quote(f.name)}`:null;};if(!tables.length||!builder.fields.length)return '';const outputs=builder.fields.map(ref).filter(Boolean);let sql='SELECT '+(builder.distinct?'DISTINCT ':'')+outputs.join(', ')+'\nFROM '+quote(tables[0].name)+' t';if(tables[1])sql+='\nJOIN '+quote(tables[1].name)+' j ON t."patient_id" = j."patient_id"';const filters=builder.filters.filter(f=>ref(f.field)&&String(f.value).trim());if(filters.length)sql+='\nWHERE '+filters.map(f=>ref(f.field)+" = '"+String(f.value).replaceAll("'","''")+"'").join('\n  AND ');if(builder.order&&ref(builder.order))sql+='\nORDER BY '+ref(builder.order)+' '+builder.direction.toUpperCase();return builder.dataset||!builder.limit?sql:sql+'\nLIMIT '+builder.limit;}
async function professional(gen) {
 catalogLoaded=false;await loadCatalog();
 if (gen !== routeGeneration) return;
 const requestedTable = new URLSearchParams(location.search).get('table');
 const selectedTable = catalog.find(table => table.id === requestedTable);
 if (selectedTable) {
  builder = {table:selectedTable.id, join:'', fields:[], filters:[], order:'', direction:'desc', limit:0, dataset:false, sqlOverride:null};
 }
 const compact = matchMedia('(max-width: 760px)').matches;
 $('#main').innerHTML = heading('自主编织') + `
  <div class="builder">
   <aside class="data-picker" aria-labelledby="catalog-heading">
    <details id="builder-catalog" ${compact && builder.table ? '' : 'open'}>
     <summary data-press-feedback><h2 id="catalog-heading" class="qj-hover-label">数据目录</h2><span id="catalog-context"></span></summary>
     <div class="catalog-body">
      <label class="catalog-search">${icon('search')}<input type="search" id="table-search" placeholder="搜索表或字段" aria-label="搜索表或字段"></label>
      <div id="table-list"></div>
      <button type="button" class="button small" id="apply-table">申请数据权限</button>
     </div>
    </details>
   </aside>
   <div class="builder-main" id="builder-main"></div>
  </div>`;
 renderTableList();
 $('#table-search').oninput = renderTableList;
 button('apply-table',async()=> (await import('./permissions.js?v=training-flow5')).permissions({apply:true,
   resources:builder.fields.length?builder.fields:builderTables().map(t=>t.id),sql:true,draft:$('#sql-editor')?.value||''}));
 renderBuilder();
 if(builder.previewRecovery){
  builder.previewRecovery=false;
  $('#preview-query')?.click();
  $('#sql-details')?.scrollIntoView({block:'center'});
 }
}
function renderTableList() {
 const query = $('#table-search').value.trim().toLowerCase();
 const groups = new Map();
 for (const table of catalog) {
  const names = [table.name, table.label, table.source, table.source_label, ...table.fields.flatMap(f => [f.name, f.label])];
  if (!names.join(' ').toLowerCase().includes(query)) continue;
  if (!groups.has(table.source)) groups.set(table.source, []);
  groups.get(table.source).push(table);
 }
 const selectedTable = builderTables()[0];
 $('#catalog-context').textContent = selectedTable?.label || selectedTable?.name || `${catalog.length} 张表`;
 const list = $('#table-list');
 list.innerHTML = [...groups.values()].map(tables => `
  <section class="catalog-group">
   <h3 class="source-name">${esc(tables[0].source_label || tables[0].source)}</h3>
   ${tables.map(t => `<button type="button" class="table-option" data-table="${esc(t.id)}" aria-pressed="${builder.table === t.id}">
    ${icon('table')}<span class="table-names">${t.permissions&&!t.permissions.includes("overview")?"🔒 ":""}${esc(t.label || t.name)}${t.label && t.label !== t.name ? `<code>${esc(t.name)}</code>` : ''}</span>
    <small title="${t.fields.length} 个字段" aria-label="${t.fields.length} 个字段">${t.fields.length}</small>
   </button>`).join('')}
  </section>`).join('') || `<p class="empty">${catalog.length ? '没有匹配的数据表' : '当前账号暂无可见数据表'}</p>`;
 list.querySelectorAll('[data-table]').forEach(button => {
  button.onclick = () => {
   if (builder.sqlOverride !== null && !confirm('切换数据表将重新生成 SQL，继续吗？')) return;
   builder = {table:button.dataset.table, join:'', fields:[], filters:[], order:'', direction:'desc', limit:0, dataset:builder.dataset, sqlOverride:null};
   const table = builderTables()[0];
   const field = table.fields.find(f => f.name === 'name') || table.fields.find(f => f.name === 'patient_id') || table.fields[0];
   if (field) builder.filters = [{field:field.id, value:''}];
   renderTableList();
   renderBuilder();
   if (matchMedia('(max-width: 760px)').matches) {
    $('#builder-catalog').open = false;
    $('#builder-catalog summary').focus({preventScroll:true});
   } else {
    list.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
   }
  };
 });
}
function renderBuilder() {
 const host = $('#builder-main'), tables = builderTables(), fields = builderFields();
 if (!tables.length && builder.sqlOverride === null) {
  host.innerHTML = `<section class="builder-card builder-empty">
   <span class="builder-empty-mark" aria-hidden="true">${icon('database')}</span>
   <h2>${catalog.length ? '在数据目录中选择表，再添加字段和筛选条件' : '暂无可查询的数据表'}</h2>
   ${catalog.length ? '' : '<p>数据表发布并对当前账号可见后，会出现在目录中。</p>'}
  </section>`;
  return;
 }
 const options=(selected,empty=false)=>`${empty?'<option value="">不排序</option>':''}${fields.map(f=>`<option value="${esc(f.id)}" ${f.id===selected?'selected':''}>${esc(f.label)}${f.unit?'（'+esc(f.unit)+'）':''}${tables.length>1?' · '+esc(f.table.name):''}</option>`).join('')}`;
 const fieldGroups = tables.map(table => {
  const code = table.label && table.label !== table.name ? ` <code>${esc(table.name)}</code>` : '';
  const groupTitle = tables.length > 1 ? `<h3 class="fields-from">${esc(table.label || table.name)}${code}</h3>` : '';
  const choices = table.fields.map(f => `<label class="field-check">
   <input type="checkbox" data-field="${esc(f.id)}" ${builder.fields.includes(f.id) ? 'checked' : ''}>
   <span>${esc(f.label)}${f.unit?'（'+esc(f.unit)+'）':''}<small>${esc(f.name)} · L${f.grade||3} ${f.grade===5?'专项审批':f.permissions?.includes('view')?'按授权查看':f.permissions?.includes('sandbox')?'沙箱使用':'需授权'}</small></span></label>`).join('');
  return `${groupTitle}<div class="field-grid">${choices}</div>`;
 }).join('');
 host.innerHTML = `
  ${builder.sqlOverride !== null ? '<div class="notice">当前使用编辑后的 SQL。修改可视化选项将重新生成 SQL。</div>' : ''}
  <section class="builder-card">
   <div class="builder-step-heading"><h2><span class="step-number">1</span>选择输出字段</h2>
    <span class="field-total">已选 <output id="output-count">${builder.fields.length}</output> / 10</span></div>
   ${fieldGroups}
   ${tables[0]?.fields.some(f => f.name === 'patient_id') ? `<label class="join-table">关联表（可选）
    <select id="join-table" aria-label="关联表"><option value="">不关联</option>
    ${catalog.filter(t => t.id !== builder.table && t.fields.some(f => f.name === 'patient_id')).map(t =>
     `<option value="${esc(t.id)}" ${builder.join === t.id ? 'selected' : ''}>${esc(t.label || t.name)} · ${esc(t.source_label || t.source)}</option>`).join('')}</select></label>` : ''}
  </section>
  <section class="builder-card">
   <h2><span class="step-number">2</span>设置精确筛选</h2>
   <div id="filters">${builder.filters.map((f, i) => `<div class="filter-row">
    <select data-filter-field="${i}" aria-label="第${i+1}个筛选字段">${options(f.field)}</select><span class="equal">等于</span>
    <input class="field-input" data-filter-value="${i}" aria-label="第${i+1}个筛选值" placeholder="输入筛选值" value="${esc(f.value)}">
    <button class="remove" data-remove="${i}" aria-label="删除第${i+1}个筛选条件">×</button></div>`).join('')}</div>
   <button class="button small" id="add-filter">${icon('plus')}添加条件</button>
  </section>
  <section class="builder-card">
   <h2><span class="step-number">3</span>结果设置</h2>
   <div class="settings-row">
    <label>排序字段<select id="sort-field">${options(builder.order, true)}</select></label>
    <label>排序方向<select id="sort-direction"><option value="desc" ${builder.direction === 'desc' ? 'selected' : ''}>从大到小 / 从新到旧</option><option value="asc" ${builder.direction === 'asc' ? 'selected' : ''}>从小到大 / 从旧到新</option></select></label>
    <label id="row-limit-setting" ${builder.dataset ? 'hidden' : ''}>返回范围<select id="row-limit"><option value="0">全部匹配 · 预览前 200 条</option>${[1,2,5,10,50,100,200].map(n => `<option ${n === builder.limit ? 'selected' : ''}>${n}</option>`).join('')}</select></label>
   </div>
   <label class="mini-check"><input type="checkbox" id="professional-distinct" ${builder.distinct ? 'checked' : ''} ${builder.sqlOverride !== null ? 'disabled title="请在已编辑的 SQL 中使用 SELECT DISTINCT"' : ''}>按全部输出列去重</label>
   <label class="mini-check"><input type="checkbox" id="professional-dataset" ${builder.dataset ? 'checked' : ''}>返回完整结果</label>
   <p class="sub dataset-builder-note" id="professional-dataset-note" ${builder.dataset ? '' : 'hidden'}>交付查询范围内的匹配记录。编辑 SQL 时请省略 LIMIT。</p>
   <details class="details" id="sql-details" ${builder.sqlOverride !== null ? 'open' : ''}>
    <summary data-press-feedback><span class="qj-hover-label">查看或编辑 SQL</span></summary>
    <textarea id="sql-editor" class="sql-editor" spellcheck="false" aria-label="查询 SQL">${esc(buildSQL())}</textarea>
    <div class="sql-note"><button id="regenerate-sql" class="button small" data-press-feedback><span class="qj-hover-label">按可视化重新生成</span></button></div>
   </details>
  </section>
  <div id="pro-error" role="alert"></div>
  <div class="builder-footer"><button id="preview-query" class="button primary" ${allowed('demand.create') ? '' : 'disabled'}>${icon('arrow')}生成编织方案</button></div>
  <div id="pro-preview"></div>`;
 const changed=()=>{builder.sqlOverride=null;$('#sql-editor').value=buildSQL();$('#pro-preview').replaceChildren();};
 $('#professional-distinct').onchange=event=>{builder.distinct=event.target.checked;changed();};
 $('#professional-dataset').onchange=event=>{
  builder.dataset=event.target.checked;
  $('#row-limit-setting').hidden=builder.dataset;
  $('#professional-dataset-note').hidden=!builder.dataset;
  if(builder.sqlOverride===null)$('#sql-editor').value=buildSQL();
  $('#pro-preview').replaceChildren();
 };
 document.querySelectorAll('[data-field]').forEach(el => el.onchange = () => {
  if (el.checked && builder.fields.length >= 10) {el.checked = false; toast('最多选择10个字段', true); return;}
  builder.fields = el.checked ? [...builder.fields, el.dataset.field] : builder.fields.filter(id => id !== el.dataset.field);
  $('#output-count').textContent = builder.fields.length;
  changed();
 });
 if($('#join-table'))$('#join-table').onchange=()=>{builder.join=$('#join-table').value;const ids=new Set(builderFields().map(f=>f.id));builder.fields=builder.fields.filter(id=>ids.has(id));builder.filters=builder.filters.filter(f=>ids.has(f.field));builder.sqlOverride=null;renderBuilder();};
 document.querySelectorAll('[data-filter-field]').forEach(el=>el.onchange=()=>{builder.filters[Number(el.dataset.filterField)].field=el.value;changed();});document.querySelectorAll('[data-filter-value]').forEach(el=>el.oninput=()=>{builder.filters[Number(el.dataset.filterValue)].value=el.value;changed();});document.querySelectorAll('[data-remove]').forEach(el=>el.onclick=()=>{builder.filters.splice(Number(el.dataset.remove),1);builder.sqlOverride=null;renderBuilder();});$('#add-filter').onclick=()=>{if(builder.filters.length>=20||!fields.length)return;builder.filters.push({field:fields[0].id,value:''});builder.sqlOverride=null;renderBuilder();};$('#sort-field').onchange=()=>{builder.order=$('#sort-field').value;changed();};$('#sort-direction').onchange=()=>{builder.direction=$('#sort-direction').value;changed();};$('#row-limit').onchange=()=>{builder.limit=Number($('#row-limit').value);changed();};$('#sql-editor').oninput=()=>{builder.sqlOverride=$('#sql-editor').value;$('#pro-preview').replaceChildren();};$('#regenerate-sql').onclick=()=>{builder.sqlOverride=null;$('#sql-editor').value=buildSQL();$('#pro-preview').replaceChildren();};
 button('preview-query',async()=>{
  if(builder.sqlOverride===null&&builder.filters.some(f=>!String(f.value).trim()))throw Error('请填写筛选值，或删除空白条件');
  const sql=buildSQL(),dataset=builder.dataset,preview=$('#pro-preview'),errorHost=$('#pro-error');
  if(!sql.trim())throw Error('请选择输出字段和筛选条件');
  errorHost.replaceChildren();
  try{
   const datasetOption=dataset?{dataset:true}:{};
   const response=await api('/api/portal/professional/preview',{sql,...datasetOption});
   if(!preview.isConnected||dataset!==builder.dataset||sql!==buildSQL())return;
   const scope=dataset
    ?`返回本次全部匹配记录。超过 ${response.max_rows} 条时需要缩小查询范围`
    :response.calculation?'计算汇总值':`筛选，最多返回 ${response.max_rows} 条`;
   preview.innerHTML=`<div class="answer-card"><h2>${dataset?'完整结果范围已准备好':'编织方案已准备好'}</h2>
    <p>从 ${esc(response.tables.join(' + '))} 按 ${response.filters.length} 个条件${scope}。</p>
    ${metricNotice(response.analysis_columns)}${response.grading?`<p><span class="dg-tag dg-${response.grading.level}">预计 L${response.grading.level} · ${esc(response.grading.route)}</span> 交付时将按最新权限复核</p>`:''}
    <div class="chips">${response.outputs.map(field=>`<span class="chip">${esc(field.label)}</span>`).join('')}</div>
    <details class="details"><summary data-press-feedback><span class="qj-hover-label">核对查询 SQL</span></summary><pre>${esc(response.sql)}</pre></details>
    <div class="actions"><button id="save-pro" class="button primary">${dataset?'确认并执行':'确认意图并执行'}</button></div></div>`;
   button('save-pro',async()=>{
    const saved=await api('/api/portal/professional',{sql:dataset?sql:response.sql,confirmed:true,...datasetOption});
    const executed=await queryAction(saved.flow.id,'execute',{expected_version:saved.flow.version,confirmed:true});
    await useFlow(executed.flow);
   });
   preview.scrollIntoView({behavior:'smooth',block:'nearest'});
  }catch(error){
   if(errorHost.isConnected)errorHost.innerHTML=errorBox(error);
   throw error;
  }
 });
}
async function renderRoute(askDraft){
 fieldChangeController?.abort();
 clearTimeout(poll);
 voiceInput?.dispose();
 voiceInput = null;
 busy = false;
 flow = null;
 delivery = null;
 const gen = ++routeGeneration;
 const route = window.syncPortalRouteTheme();
 setText('#page-label', names[route]);
 document.title = names[route] + ' · 灵织 · 数据编织平台';
 for (const anchor of document.querySelectorAll('#nav a')) {
  const active = anchor.dataset.page === route;
  anchor.classList.toggle('active', active);
  if (active) anchor.setAttribute('aria-current', 'page');
  else anchor.removeAttribute('aria-current');
 }
 $('#main').innerHTML = loading();
 const params = new URLSearchParams(location.search), id = params.get('flow');
 try {
  const resume=sessionStorage.getItem('permissionResume');
  if(resume){
   sessionStorage.removeItem('permissionResume');
   const draft=JSON.parse(resume);
   if(draft.sql){builder.sqlOverride=draft.text;builder.dataset=!!draft.dataset}else askDraft={text:draft.text,dataset:!!draft.dataset};
  }
  if(params.get('analysis')==='1'){
   const url=new URL(location.href);url.searchParams.delete('analysis');
   history.replaceState(null,'',url);
  }
  if(params.has('ticket')){
   const t=await api('/api/portal/data-access/scan',{id:params.get('ticket')});
   if(gen!==routeGeneration)return;
   location.replace('/user?page=ask&flow='+encodeURIComponent(t.flow)+'&delivery='+encodeURIComponent(t.delivery));return;
  }
  if (id) await loadFlow(id, gen);
  else if (route === 'home') await home(gen);
  else if (route === 'ask') {
   if(params.has('saved_query')){
    const {text}=await api('/api/portal/custom-services/'+encodeURIComponent(params.get('saved_query')));
    if(gen!==routeGeneration)return;
    ask(text);
    $('#question').focus();
    return;
   }
   const id=askDraft?.candidate?.id??params.get('candidate');
   let candidate;
   if(id){
    const version=askDraft?.candidate?.version??params.get('candidate_version');
    candidate=await api('/api/portal/service-discovery/'+encodeURIComponent(id)+'/draft?expected_version='+encodeURIComponent(version));
    if(gen!==routeGeneration)return;
   }
   // Ordinary queries start without a skill. Only an explicit selection travels with the request.
   const skillTrial=askDraft?.skillTrial??(params.get('skill_trial')==='1');
   const skillId=params.get('skill')||askDraft?.skill?.id;
   let skill=askDraft?.skill;
   if(skillTrial||(skillId&&!skill&&!['none','auto'].includes(skillId))){
    const {skills}=await api(skillTrial?'/api/portal/maintenance/skills':'/api/portal/skills');
    if(gen!==routeGeneration)return;
    const item=skills.find(item=>item.id===skillId);
    skill=skillTrial?item?.draft:item;
    if(skillTrial&&!skill)throw Error('当前没有可试运行的草稿，请从技能维护页重新选择。');
    if(!skill)throw Error('所选技能已不可用，请返回技能列表重新选择。');
   }
   if(candidate?.mode==='recommendation'){
    ask(askDraft?.text??'','',{candidate});
    return;
   }
   ask(askDraft?.text??candidate?.text??params.get('question')??'',askDraft?.serviceId??params.get('service')??'',
    {...askDraft,candidate:candidate?{...candidate,...(askDraft?.candidate||{})}:undefined,
     skill,skillTrial});
  }
  else if (route === 'query') await professional(gen);
  if(params.get('analysis')==='1'&&gen===routeGeneration)analysisSpace({api,esc,research});
 } catch (error) {
  if (gen !== routeGeneration) return;
  const candidateContext=params.has('candidate')||askDraft?.candidate;
  const skillContext=params.has('skill')||askDraft?.skill;
  $('#main').innerHTML = heading('暂时无法加载', '你的编织记录仍保留在平台中。') + errorBox(error)
   + (candidateContext?'<a class="button" href="/user/services">返回可用服务</a>'
    :skillContext?'<a class="button" href="/user/services?view=skills">返回技能列表</a>':'<button class="button" id="retry-page">重试</button>');
  button('retry-page', renderRoute);
 }
}
bindRole();
try{await ready();const principal=currentAccess().principal||{},name=principal.display_name||principal.username||'当前账户';setText('#identity',name);setText('#avatar',name.slice(0,1));if($('#connection'))$('#connection').innerHTML='<span class="status-dot"></span>工作空间已连接';await renderRoute();}catch(error){setText('#connection','连接暂不可用');$('#main').innerHTML=errorBox(error);}
