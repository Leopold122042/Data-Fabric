const main=document.querySelector('#main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const tabs={available:'可用服务',mine:'我的服务',candidates:'候选服务'};
const kinds={all:'全部',query:'查询',analysis:'统计分析',dataset:'科研数据集'};
const candidateStates={ready:'可试运行',pending:'待补充'};
let directory;
let view='available';
let kind='all';
let candidateState='ready';
let discoveryData;
let discoveryPoll;

async function portalRequest(path,body) {
  const response=await fetch('/api/portal/'+path,{credentials:'same-origin',cache:'no-store',
    ...(body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})});
  const data=await response.json().catch(()=>({}));
  if(!response.ok)throw Error(data.error||data.detail||'服务暂时不可用，请稍后重试。');
  return data;
}

function showCustomService(service={},trial=true) {
  const dialog=main.querySelector('#custom-service-dialog');
  const title=!trial?'运行自定义服务':service.version?'修改自定义服务':'新建自定义服务';
  dialog.innerHTML=`<form>
    <h2 id="custom-service-title">${title}</h2>
    ${trial?`<label>服务名称<input class="field-input" name="name" maxlength="100" value="${esc(service.name)}" required></label>
      <label>业务说明<textarea class="field-input" name="description" rows="6" maxlength="3000" required placeholder="例如：找出做过血肌酐检验的患者，返回患者 ID、性别和科室，按整行去重。">${esc(service.description)}</textarea></label>
      <label class="mini-check"><input type="checkbox" name="shared" ${service.shared?'checked':''}>向具备来源数据权限的工作台用户共享此服务</label>`
    :`<p><strong>${esc(service.name)}</strong></p><p class="custom-service-description">${esc(service.description)}</p>
      <label>本次补充条件（选填）<textarea class="field-input" name="conditions" rows="3" maxlength="800" placeholder="例如：仅查 2025 年 1 月至 6 月的内分泌科记录。">${esc(service.conditions)}</textarea></label>`}
    <label>AI 接口<select class="field-input" name="provider"><option value="">系统默认</option></select></label>
    <p role="alert"></p>
    <div class="result-code-actions"><button type="button" class="button" data-close>取消</button>
      <button type="submit" class="button primary">生成方案</button></div>
  </form>`;
  const form=dialog.querySelector('form'),status=form.querySelector('[role="alert"]');
  const submit=form.querySelector('[type="submit"]');
  form.querySelector('[data-close]').onclick=()=>dialog.close();
  form.onsubmit=async event=>{
    event.preventDefault();
    submit.disabled=true;
    status.textContent='正在根据业务说明生成方案…';
    const fields=new FormData(form),provider=fields.get('provider');
    const body=trial?{name:fields.get('name'),description:fields.get('description'),shared:fields.has('shared'),
      ...(service.version?{id:service.id,expected_version:service.version}:{})}
      :{conditions:fields.get('conditions'),expected_version:service.version};
    try{
      const path=trial?'custom-services/preview':'custom-services/'+encodeURIComponent(service.id)+'/prepare';
      const result=await portalRequest(path,{...body,...(provider?{provider}:{})});
      if(dialog.open&&form.isConnected)location.assign('/user?page=ask&flow='+encodeURIComponent(result.flow.id));
    }catch(error){
      status.textContent=error.message;
    }finally{
      submit.disabled=false;
    }
  };
  dialog.showModal();
  portalRequest('ai/providers').then(data=>{
    if(!form.isConnected)return;
    const picker=form.elements.provider;
    for(const option of data.providers||[]){
      if(option.configured)picker.add(new Option([option.name,option.model].filter(Boolean).join(' · '),option.id));
    }
  }).catch(()=>{});
}

function showDatasetDescription(service){
  const dialog=main.querySelector('#custom-service-dialog');
  dialog.innerHTML=`<form>
    <h2 id="custom-service-title">修改数据集说明</h2>
    <p>${esc(service.name)}</p>
    <label>卡片说明<textarea class="field-input" name="description" rows="4" maxlength="800" required>${esc(service.description)}</textarea></label>
    <p role="alert"></p>
    <div class="result-code-actions"><button type="button" class="button" data-close>取消</button>
      <button type="submit" class="button primary">保存说明</button></div>
  </form>`;
  const form=dialog.querySelector('form');
  const submit=form.querySelector('[type="submit"]');
  form.querySelector('[data-close]').onclick=()=>dialog.close();
  form.onsubmit=async event=>{
    event.preventDefault();
    submit.disabled=true;
    try{
      const note=await portalRequest('services/'+encodeURIComponent(service.id)+'/description',{
        expected_version:service.version,description_version:service.description_version,
        description:new FormData(form).get('description')
      });
      Object.assign(service,note);
      if(form.isConnected&&dialog.open)dialog.close();
      if(view==='mine')renderCards();
    }catch(error){
      form.querySelector('[role="alert"]').textContent=error.message;
    }finally{
      submit.disabled=false;
    }
  };
  dialog.showModal();
}

function definitionList(lines){
  return '<dl>'+lines.filter(([,value])=>value).map(([label,value])=>
    `<dt>${label}</dt><dd>${esc(value)}</dd>`).join('')+'</dl>';
}

function serviceCard(service) {
  const option=directory.query_tools.find(tool=>tool.id===service.id);
  const parameters=service.parameter_labels?.join('、')||option?.parameters?.map(parameter=>parameter.label||parameter.key).join('、');
  const status=service.status!==service.shared_label&&service.owned?service.status:'';
  let action='';
  if(service.runnable){
    if(service.custom_service){
      action=`<button type="button" class="button small primary" data-custom-service="${esc(service.id)}">运行服务</button>`;
    }else if(service.live_call){
      action=`<button type="button" class="button small primary" data-live-service="${esc(service.id)}">实时查询</button>`;
    }else{
      const params=new URLSearchParams({page:'ask'});
      if(option)params.set('service',service.id);
      if(service.query_text&&!service.dataset_service)params.set('question',service.query_text);
      const label=service.dataset_service?'生成数据集':service.kind==='analysis'?'打开统计':'开始查询';
      action=`<a class="button small primary" href="/user?${esc(params.toString())}">${label}</a>`;
    }
  }
  const edit=service.edit_description?`<button type="button" class="button small" data-dataset-note="${esc(service.id)}">修改说明</button>`
    :service.editable&&directory.can_prepare_custom_service?`<button type="button" class="button small"
        data-custom-service="${esc(service.id)}" data-mode="edit">修改说明</button>`:'';
  return `<article class="service-card">
    <div class="service-card-heading">
      <span class="service-kind" data-kind="${esc(service.kind)}">${esc(kinds[service.kind]||'查询')}</span>
      ${service.shared_label?`<span class="service-sharing">${esc(service.shared_label)}</span>`:''}
    </div>
    <h2>${esc(service.name)}</h2>
    <p class="service-summary">${esc(service.description)}</p>
    ${status?`<p class="service-state">${esc(status)}</p>`:''}
    <div class="service-card-actions">${action}${edit}</div>
    ${service.live_call?'<p class="service-live-result" data-live-result aria-live="polite"></p>':''}
    <details><summary>服务详情</summary>${definitionList([
      ['说明',service.description],['输入',option?.input_hint||service.input],
      ['参数',parameters],['输出字段',service.output_fields?.join('、')],['数据粒度',service.dataset_grain],['数据来源',service.source_label]
    ])}</details>
  </article>`;
}

function discoveryCard(item,canPreview) {
  const status={ready:'可以试运行',needs_context:'待补充口径',needs_review:'依赖已变化',offline:'来源暂不可用'};
  const plan=item.plan||{};
  const lines=[
    ['数据来源',item.sources],
    ['字段',item.fields],
    ['关联路径',(plan.join_path||[]).map(link=>link.from_table+'.'+link.from_field+' → '+link.to_table+'.'+link.to_field)],
    ['筛选条件',(plan.filters||[]).map(filter=>filter.field+' '+filter.op+' '+filter.value)],
    ['调用模块',plan.modules],
    ['计算方式',plan.method],
    ['输出字段',plan.outputs],
    ['可核对的关联字段',(item.hints||[]).map(hint=>hint.join(' ↔ '))],
  ].map(([label,values])=>[label,values?.join('、')]);
  return `<article class="service-card">
    <div class="service-card-heading"><span class="service-kind" data-kind="${item.status==='ready'?'ready':'pending'}">${esc(status[item.status]||item.status)}</span></div>
    <h2>${esc(item.name)}</h2><p class="service-summary">${esc(item.description)}</p>
    ${item.status==='ready'&&canPreview?`<div class="service-card-actions">
      <button type="button" class="button small primary" data-candidate="${esc(item.id)}" data-version="${esc(item.version)}">准备试运行</button></div>`:''}
    <details><summary>候选详情</summary>
      ${definitionList([['说明',item.description],['推荐依据',item.reason],['待核对',item.gap],...lines])}
    </details>
  </article>`;
}

async function loadDiscovery() {
  const host=main.querySelector('#discovery-status');
  if(!host)return;
  clearTimeout(discoveryPoll);
  try{
    const data=await portalRequest('service-discovery');
    if(!host.isConnected)return;
    const candidatesChanged=JSON.stringify(data.candidates)!==JSON.stringify(discoveryData?.candidates)
      ||data.can_preview!==discoveryData?.can_preview;
    discoveryData=data;
    const checking=['queued','running'].includes(data.phase);
    const stamp=iso=>iso?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',
      hour:'2-digit',minute:'2-digit'}).format(new Date(iso)):'—';
    const statusKey=JSON.stringify([data.message,data.last_success_at,data.next_check_at,
      data.can_manage,data.daily_time,checking]);
    if(host.dataset.snapshot!==statusKey){
      const open=host.querySelector('details')?.open;
      const timeInput=host.querySelector('[name=daily_time]');
      const editTime=timeInput&&timeInput.value!==timeInput.defaultValue?timeInput.value:null;
      host.innerHTML=`
      <p class="discovery-summary" role="status">${esc(data.message)}</p>
      ${data.can_manage?`<details class="discovery-settings" ${open?'open':''}>
        <summary>检查设置</summary>
        <p>上次成功检查 ${esc(stamp(data.last_success_at))} · 下次计划检查 ${esc(stamp(data.next_check_at))}（上海时间）</p>
        <form id="discovery-schedule">
          <label>每日检查时间 <input class="field-input" type="time" name="daily_time" value="${esc(data.daily_time)}" required></label>
          <button class="button small" type="submit">保存时间</button>
        </form>
        <button id="run-service-discovery" class="button small" type="button" ${checking?'disabled':''}>${checking?'检查中…':'立即检查'}</button>
      </details>`:''}`;
      const newTime=host.querySelector('[name=daily_time]');
      if(editTime!==null&&newTime)newTime.value=editTime;
      host.dataset.snapshot=statusKey;
    }
    if(candidatesChanged){
      renderFilters();
      renderCards();
    }
    if(checking)discoveryPoll=setTimeout(loadDiscovery,4000);
  }catch(error){
    if(!host.isConnected)return;
    delete host.dataset.snapshot;
    host.innerHTML=`<p role="alert">${esc(error.message)}</p>
      <button class="button small" type="button" id="reload-service-discovery">重新加载</button>`;
  }
}

async function discoveryAction(button,path,body,openTrial=false) {
  const status=main.querySelector('#discovery-error');
  button.disabled=true;
  status.hidden=true;
  try{
    const response=await portalRequest(path,body);
    if(openTrial)location.assign('/user?page=ask&flow='+encodeURIComponent(response.flow.id));
    else if(view==='candidates')await loadDiscovery();
  }catch(error){
    status.textContent=error.message;
    status.hidden=false;
  }finally{
    button.disabled=false;
  }
}
async function runLive(button) {
  const output = button.closest('article').querySelector('[data-live-result]');
  button.disabled = true;
  output.textContent = '正在查询…';
  try {
    const response = await fetch('/api/portal/services/' + encodeURIComponent(button.dataset.liveService) + '/run-live', {
      method: 'POST', credentials: 'same-origin'
    });
    if (!response.ok) {
      const messages = {
        401: '登录已失效，请重新登录。',
        403: '当前账户权限无法调用此服务。',
        404: '这项服务已下架或暂不可用。',
        409: '服务已更新，请刷新页面后重试。'
      };
      output.textContent = messages[response.status] || '实时服务暂不可用，请稍后重试。';
      return;
    }
    const data = await response.json();
    output.textContent = data.suppressed||data.count==null?'本次未返回记录数。'
      :'当前记录数 '+Number(data.count).toLocaleString('zh-CN');
  } catch {
    output.textContent = '实时服务暂不可用，请稍后重试。';
  } finally {
    button.disabled = false;
  }
}

main.addEventListener('click', event => {
  const tab=event.target.closest('[data-view]');
  if(tab){switchView(tab.dataset.view);return;}
  const filter=event.target.closest('[data-filter]');
  if(filter){
    if(view==='candidates')candidateState=filter.dataset.filter;
    else kind=filter.dataset.filter;
    updateFilterState();
    renderCards();
    return;
  }
  const live=event.target.closest('[data-live-service]');
  if(live)runLive(live);
  if(event.target.closest('#new-custom-service'))showCustomService();
  const action=event.target.closest('[data-custom-service]');
  if(action){
    const service=directory.services.find(item=>item.id===action.dataset.customService);
    if(service)showCustomService(service,action.dataset.mode==='edit');
  }
  const note=event.target.closest('[data-dataset-note]');
  if(note){
    const service=directory.services.find(item=>item.id===note.dataset.datasetNote);
    if(service)showDatasetDescription(service);
  }
  if(event.target.closest('#reload-service-discovery'))loadDiscovery();
  const scan=event.target.closest('#run-service-discovery');
  if(scan)discoveryAction(scan,'service-discovery/run',{});
  const candidate=event.target.closest('[data-candidate]');
  if(candidate)discoveryAction(candidate,'service-discovery/'+encodeURIComponent(candidate.dataset.candidate)+'/preview',
    {expected_version:Number(candidate.dataset.version)},true);
});
main.addEventListener('input',event=>{
  if(event.target.id==='service-search')renderCards();
});
main.addEventListener('keydown',event=>{
  const tab=event.target.closest('[data-view]');
  if(!tab)return;
  const keys=Object.keys(tabs);
  const index=keys.indexOf(tab.dataset.view);
  const offsets={ArrowLeft:-1,ArrowRight:1};
  const next=event.key==='Home'?0:event.key==='End'?keys.length-1
    :Object.hasOwn(offsets,event.key)?(index+offsets[event.key]+keys.length)%keys.length:null;
  if(next===null)return;
  event.preventDefault();
  switchView(keys[next]);
  main.querySelector('#service-tab-'+keys[next]).focus();
});
main.addEventListener('submit',event=>{
  const form=event.target;
  if(form.id!=='discovery-schedule')return;
  event.preventDefault();
  discoveryAction(form.querySelector('button'),'service-discovery/schedule',
    {daily_time:new FormData(form).get('daily_time')});
});

const normalize=value=>String(value??'').normalize('NFKC').trim().toLowerCase();

function updateFilterState(){
  for(const button of main.querySelectorAll('[data-filter]')){
    button.setAttribute('aria-pressed',String(button.dataset.filter===(view==='candidates'?candidateState:kind)));
  }
}

function renderFilters(){
  const host=main.querySelector('#service-filters');
  const choices=view==='candidates'?candidateStates:view==='available'?kinds:{};
  const ready=discoveryData?.candidates.filter(item=>item.status==='ready').length;
  host.hidden=!Object.keys(choices).length;
  host.innerHTML=Object.entries(choices).map(([key,label])=>{
    const count=ready===undefined||view!=='candidates'?''
      :` <span>${key==='ready'?ready:discoveryData.candidates.length-ready}</span>`;
    return `<button type="button" data-filter="${key}">${label}${count}</button>`;
  }).join('');
  updateFilterState();
}

function renderCards(){
  const host=main.querySelector('#service-cards');
  const search=normalize(main.querySelector('#service-search').value);
  let items;
  let message;
  let cards;
  if(view==='candidates'){
    if(!discoveryData){
      host.innerHTML='';
      return;
    }
    items=discoveryData.candidates.filter(item=>(item.status==='ready')===(candidateState==='ready'));
    cards=item=>discoveryCard(item,discoveryData.can_preview);
    message=candidateState==='ready'
      ?discoveryData.candidates.some(item=>item.status!=='ready')
        ?'暂无可试运行的候选。可切换到「待补充」查看。':'暂无可试运行的候选。'
      :'暂无待补充的候选。';
  }else{
    items=directory.services.filter(item=>view==='mine'?item.owned:item.runnable&&(kind==='all'||item.kind===kind));
    cards=serviceCard;
    message=view==='mine'?'你保存的自定义服务和科研数据集会出现在这里。':'当前权限范围内暂无此类可用服务。';
  }
  const matches=items.filter(item=>[item.name,item.description].some(value=>normalize(value).includes(search)));
  host.innerHTML=matches.length?`<div class="service-grid">${matches.map(cards).join('')}</div>`
    :`<p class="service-empty" role="status">${search?'没有匹配的服务，试试其他关键词。':message}</p>`;
}

function switchView(next,updateUrl=true){
  if(view===next&&main.querySelector('#service-cards'))return;
  view=next;
  clearTimeout(discoveryPoll);
  if(updateUrl){
    const url=new URL(location.href);
    if(view==='available')url.searchParams.delete('view');
    else url.searchParams.set('view',view);
    url.searchParams.delete('trial');
    history.pushState(null,'',url);
  }
  for(const tab of main.querySelectorAll('[data-view]')){
    const active=tab.dataset.view===view;
    tab.setAttribute('aria-selected',String(active));
    tab.tabIndex=active?0:-1;
  }
  const panel=main.querySelector('#service-panel');
  panel.setAttribute('aria-labelledby','service-tab-'+view);
  panel.innerHTML=`
    <div id="service-filters" class="service-filters" role="group" aria-label="服务筛选"></div>
    ${view==='candidates'?`<div id="discovery-status" class="discovery-status"><p role="status">正在读取候选服务…</p></div>
      <p id="discovery-error" role="alert" hidden></p>`:''}
    <div id="service-cards"></div>`;
  renderFilters();
  renderCards();
  if(view==='candidates')loadDiscovery();
}

function currentView(){
  const next=new URLSearchParams(location.search).get('view');
  return Object.hasOwn(tabs,next)?next:'available';
}

async function load(){
  directory=await portalRequest('services');
  main.innerHTML=`
    <div class="service-header">
      <div><h1>数据服务</h1><p>${esc(directory.permission?.label||'按账户权限提供服务')}</p></div>
      <div class="service-tools">
        <input class="field-input" id="service-search" type="search" placeholder="搜索服务名称或说明" aria-label="搜索服务">
        ${directory.can_prepare_custom_service?'<button type="button" id="new-custom-service" class="button primary">新建自定义服务</button>':''}
      </div>
    </div>
    <div class="service-tabs" role="tablist" aria-label="数据服务分类">
      ${Object.entries(tabs).map(([key,label])=>`<button type="button" role="tab" id="service-tab-${key}"
        aria-controls="service-panel" data-view="${key}">${label}</button>`).join('')}
    </div>
    <section id="service-panel" role="tabpanel" tabindex="0"></section>
    <p id="service-error" class="notice error" role="alert" hidden></p>
    <dialog id="custom-service-dialog" class="result-code-dialog dataset-service-dialog custom-service-dialog" aria-labelledby="custom-service-title"></dialog>`;
  switchView(currentView(),false);
  window.addEventListener('popstate',()=>switchView(currentView(),false));
  const resume=new URLSearchParams(location.search).get('trial');
  if(directory.can_prepare_custom_service&&resume){
    try{
      const {flow}=await portalRequest('queries/'+encodeURIComponent(resume));
      if(flow?.custom_service)showCustomService(flow.custom_service,flow.custom_service.trial);
    }catch(error){
      const status=main.querySelector('#service-error');
      status.textContent=error.message;
      status.hidden=false;
    }
  }
}

load().catch(error => {
  main.innerHTML = `<div class="notice error" role="alert">${esc(error.message)}</div>`;
});
