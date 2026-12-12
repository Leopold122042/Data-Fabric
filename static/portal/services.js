import {icon} from '/static/shared/icons.js?v=0.1.50';

const main=document.querySelector('#main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const tabs={available:'可用服务',mine:'我的服务',skills:'Skill'};
const personalStates={owned:'我创建的',shared:'共享给我'};
const candidateStates={all:'全部',ready:'可运行',needs_context:'需补充'};
let directory;
let view='available';
let personalState='owned';
let candidateState='all';
let discoveryData;
let discoveryPoll;
let skillDirectory;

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

function definitionList(lines){
  return '<dl>'+lines.filter(([,value])=>value).map(([label,value])=>
    `<dt>${label}</dt><dd>${esc(value)}</dd>`).join('')+'</dl>';
}

function commonServices(capabilities){
  const entries=capabilities.map(service=>{
    const params=new URLSearchParams({page:'ask'});
    if(service.query_text)params.set('question',service.query_text);
    const glyph={query:'network',deduplicate:'layers',clean:'sliders',statistics:'chart'}[service.id]||'database';
    return `<li><a class="common-service-link" href="/user?${esc(params.toString())}">
      <span class="common-service-icon" aria-hidden="true">${icon(glyph).outerHTML}</span>
      <span><strong>${esc(service.name)}</strong><small>${esc(service.description)}</small></span>
      ${icon('arrow').outerHTML}</a></li>`;
  });
  return `<article class="service-card common-services"><h2>通用服务</h2>
    <ul class="common-service-list">${entries.join('')}</ul></article>`;
}

function serviceCard(service){
  const status=service.status!==service.shared_label?service.status:'';
  return `<article class="service-card">
    <div class="service-card-heading">
      <span class="service-kind" data-kind="${esc(service.kind)}">${service.kind==='analysis'?'统计分析':'查询'}</span>
      <span class="service-sharing">${esc(service.shared_label)}</span>
    </div>
    <h2>${esc(service.name)}</h2><p class="service-summary">${esc(service.description)}</p>
    ${status?`<p class="service-state">${esc(status)}</p>`:''}
    <div class="service-card-actions">
      ${service.runnable?`<button type="button" class="button small primary" data-custom-service="${esc(service.id)}">运行服务</button>`:''}
      ${service.editable&&directory.can_prepare_custom_service?`<button type="button" class="button small" data-custom-service="${esc(service.id)}"
        data-mode="edit">修改说明</button>`:''}
    </div>
    <details><summary data-press-feedback><span class="qj-hover-label">服务详情</span></summary>${definitionList([['说明',service.description]])}</details>
  </article>`;
}

function discoveryCard(item,canRun) {
  const plan=item.plan||{};
  const runnable=item.status==='ready',canComplete=item.status==='needs_context';
  const params=new URLSearchParams({page:'ask',candidate:item.id,candidate_version:item.version});
  const lines=[
    ['数据来源',item.sources?.join('、')],
    ['使用范围',item.grading_hint],
    ['筛选范围',plan.all_records?'当前授权范围内的全部记录':(plan.filters||[])
      .map(filter=>filter.field+' '+filter.op+' '+filter.value).join('；')],
    ['分组字段',plan.groups?.join('、')],
    ['统计指标',plan.metrics?.join('、')],
    ['输出列',plan.outputs?.join('、')],
    ['返回上限',plan.limit?(plan.groups?.length?plan.limit+' 组':plan.limit+' 条'):''],
  ];
  const detail=[
    ['已匹配字段',item.fields?.join('、')],
    ['关联路径',(plan.join_path||[]).map(link=>link.from_table+'.'+link.from_field+' → '+link.to_table+'.'+link.to_field).join('；')],
    ['调用模块',plan.modules?.join('、')],
    ['计算方式',plan.method?.join('；')],
    ['可核对的关联字段',(item.hints||[]).map(hint=>hint.join(' ↔ ')).join('；')],
    ['推荐依据',item.reason],
  ];
  return `<article class="service-card">
    <div class="service-card-heading"><h2>${esc(item.name)}</h2>
      ${runnable||canComplete?`<span class="service-kind" data-kind="${runnable?'query':'analysis'}">${runnable?'可运行':'需补充'}</span>`:''}</div>
    <p class="service-summary">${esc(item.description)}</p>
    ${definitionList(lines)}
    ${item.gap?`<p class="service-summary" role="status">${esc(item.gap)}</p>`:''}
    ${canRun&&(runnable||canComplete)?`<div class="service-card-actions">
      <a class="button small primary" href="/user?${esc(params.toString())}">${runnable?'带入查询':'补充后查询'}</a></div>`:''}
    ${detail.some(([,value])=>value)?`<details><summary data-press-feedback><span class="qj-hover-label">候选详情</span></summary>
      ${definitionList(detail)}
    </details>`:''}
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
      ||data.can_run!==discoveryData?.can_run;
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
        <summary data-press-feedback><span class="qj-hover-label">检查设置</span></summary>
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

async function discoveryAction(button,path,body) {
  const status=main.querySelector('#discovery-error');
  button.disabled=true;
  status.hidden=true;
  try{
    await portalRequest(path,body);
    if(view==='available')await loadDiscovery();
  }catch(error){
    status.textContent=error.message;
    status.hidden=false;
  }finally{
    button.disabled=false;
  }
}
main.addEventListener('click', event => {
  const tab=event.target.closest('[data-view]');
  if(tab){switchView(tab.dataset.view);return;}
  const filter=event.target.closest('[data-filter]');
  if(filter){
    if(view==='available')candidateState=filter.dataset.filter;
    else if(view==='mine')personalState=filter.dataset.filter;
    updateFilterState();
    renderCards();
    return;
  }
  if(event.target.closest('#new-custom-service'))showCustomService();
  const action=event.target.closest('[data-custom-service]');
  if(action){
    const service=directory.services.find(item=>item.id===action.dataset.customService);
    if(service)showCustomService(service,action.dataset.mode==='edit');
  }
  if(event.target.closest('#reload-service-discovery'))loadDiscovery();
  const scan=event.target.closest('#run-service-discovery');
  if(scan)discoveryAction(scan,'service-discovery/run',{});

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
    button.setAttribute('aria-pressed',String(button.dataset.filter===(view==='mine'?personalState:candidateState)));
  }
}

function skillCard(item){
  const draft=item.draft;
  const href='/user?page=ask&skill='+encodeURIComponent(item.id);
  const params=new URLSearchParams(location.search);
  const tested=params.get('skill')===item.id?(params.get('tested')||''):'';
  return `<article class="service-card"><h2>${esc(item.name)}</h2>
    <p class="service-summary">${esc(item.description)}</p><p>已发布 · v${esc(item.version)}</p>
    ${item.source?`<small>SkillHub · ${esc(item.source.coordinate)} · ${esc(item.source.version)}</small>`:''}
    <div class="actions"><a class="button small" href="${href}">开始查询</a></div>
    ${skillDirectory.can_manage?`<details class="details" ${tested?'open':''}><summary>维护 Skill</summary>
      <form data-skill-draft="${esc(item.id)}" data-revision="${esc(item.revision)}">
        <label>名称<input class="field-input" name="name" value="${esc(draft?.name??item.name)}" maxlength="60" required></label>
        <label>说明<textarea class="field-input" name="description" rows="2" maxlength="160" required>${esc(draft?.description??item.description)}</textarea></label>
        <label>运行指引<textarea class="field-input" name="instructions" rows="5" maxlength="1600" required>${esc(draft?.instructions??item.instructions)}</textarea></label>
        <button class="button small" type="submit">保存草稿</button>
      </form>
      ${draft?`<p>草稿 v${esc(draft.version)}</p>
        <a class="button small" href="${href}&amp;skill_trial=1">试运行草稿</a>
        <form data-skill-publish="${esc(item.id)}" data-revision="${esc(item.revision)}">
          <label>已完成的试运行编号<input class="field-input" name="flow_id" value="${esc(tested)}" required></label>
          <button class="button primary small" type="submit">发布草稿</button>
        </form>`:''}
      <p class="skill-editor-message" role="status"></p>
    </details>`:''}</article>`;
}

async function loadSkills(){
  try{
    skillDirectory=await portalRequest('skills');
  }catch(error){
    skillDirectory={error:error.message,skills:[]};
  }
  if(view==='skills')renderCards();
}

main.addEventListener('submit',async event=>{
  const form=event.target;
  const id=form.dataset.skillDraft||form.dataset.skillPublish;
  if(!id)return;
  event.preventDefault();
  const button=form.querySelector('button');
  const details=form.closest('details');
  const message=details.querySelector('.skill-editor-message');
  for(const action of details.querySelectorAll('button'))action.disabled=true;
  message.textContent='保存中…';
  try{
    const mode=form.dataset.skillDraft?'draft':'publish';
    await portalRequest('skills/'+encodeURIComponent(id)+'/'+mode,{
      ...Object.fromEntries(new FormData(form)),expected_version:Number(form.dataset.revision)});
    if(mode==='publish'){
      const url=new URL(location.href);
      url.searchParams.delete('tested');
      history.replaceState(null,'',url);
    }
    await loadSkills();
    const updated=main.querySelector(`[data-skill-draft="${CSS.escape(id)}"]`)?.closest('details');
    if(updated){
      updated.open=true;
      updated.querySelector('.skill-editor-message').textContent=mode==='draft'?'已保存，可开始试运行。':'试运行版本已发布。';
    }
  }catch(error){
    message.textContent=error.message;
  }finally{
    if(button.isConnected)for(const action of details.querySelectorAll('button'))action.disabled=false;
  }
});

function renderFilters(){
  const host=main.querySelector('#service-filters');
  const choices=view==='skills'?{}:view==='mine'?personalStates:candidateStates;
  host.hidden=!Object.keys(choices).length;
  host.innerHTML=Object.entries(choices).map(([key,label])=>{
    const candidates=discoveryData?.candidates;
    const count=view==='available'&&candidates
      ?` <span>${key==='all'?candidates.length:candidates.filter(item=>item.status===key).length}</span>`:'';
    return `<button type="button" data-filter="${key}" data-press-feedback><span class="qj-hover-label">${label}${count}</span></button>`;
  }).join('');
  updateFilterState();
}

function renderCards(){
  const host=main.querySelector('#service-cards');
  const search=normalize(main.querySelector('#service-search').value);
  let items;
  let message;
  let cards;
  if(view==='skills'){
    if(!skillDirectory||skillDirectory.error){
      host.innerHTML=`<p role="status">${esc(skillDirectory?.error||'正在读取 Skill…')}</p>`;
      return;
    }
    items=skillDirectory.skills;
    cards=skillCard;
    message='当前没有已发布的 Skill。';
  }else if(view==='mine'){
    items=directory.services.filter(item=>item.custom_service&&(personalState==='owned'?item.owned:!item.owned&&item.shared));
    cards=serviceCard;
    message=personalState==='owned'?'你保存的自定义服务会出现在这里。':'当前没有共享给你的服务。';
  }else{
    const capabilities=(directory.capabilities||[]).filter(item=>[item.name,item.description,'通用服务']
      .some(value=>normalize(value).includes(search)));
    const common=candidateState==='all'&&capabilities.length?commonServices(capabilities):'';
    const candidates=(discoveryData?.candidates||[]).filter(item=>
      (candidateState==='all'||item.status===candidateState)&&[item.name,item.description]
        .some(value=>normalize(value).includes(search)));
    const entries=common+candidates.map(item=>discoveryCard(item,discoveryData.can_run)).join('');
    const empty=candidateState==='needs_context'&&!search
      ?'当前账户暂无需要补充条件的服务。':'没有匹配的服务。';
    host.innerHTML=entries?`<div class="service-grid">${entries}</div>`:
      discoveryData?`<p class="service-empty" role="status">${empty}</p>`:'';
    return;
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
    ${view==='available'?`<div id="discovery-status" class="discovery-status"><p role="status">正在读取候选服务…</p></div>
      <p id="discovery-error" role="alert" hidden></p>`:''}
    <div id="service-cards"></div>`;
  renderFilters();
  renderCards();
  if(view==='available')loadDiscovery();
  if(view==='skills')loadSkills();
}

function currentView(){
  const next=new URLSearchParams(location.search).get('view');
  return Object.hasOwn(tabs,next)?next:'available';
}

async function load(){
  directory=await portalRequest('services');
  main.innerHTML=`
    <header class="section-heading"><div class="section-heading-copy">
      <h1 class="section-title">数据服务</h1>
      <p class="section-intro">${esc(directory.permission?.label||'按账户权限提供服务')}</p>
    </div><span class="section-display" lang="en" aria-hidden="true">Service Catalog</span></header>
    <div class="catalog-toolbar">
      <div class="service-tabs" role="tablist" aria-label="数据服务分类">
        ${Object.entries(tabs).map(([key,label])=>`<button type="button" role="tab" id="service-tab-${key}"
          aria-controls="service-panel" data-view="${key}" data-press-feedback="mode"><span class="qj-hover-label">${label}</span></button>`).join('')}
      </div>
      <div class="service-tools">
        <input class="field-input" id="service-search" type="search" placeholder="搜索服务名称或说明" aria-label="搜索服务">
        ${directory.can_prepare_custom_service?'<button type="button" id="new-custom-service" class="button primary">新建自定义服务</button>':''}
      </div>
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
