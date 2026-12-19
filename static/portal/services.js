import {icon} from '/static/shared/icons.js?v=0.1.50';

const main=document.querySelector('#main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const tabs={available:'可用服务',mine:'我的服务',skills:'技能',products:'数据产品',tasks:'我的任务'};
const personalStates={owned:'我创建的',shared:'共享给我'};
const candidateStates={all:'全部',ready:'可查询',needs_context:'查询推荐',restricted:'需授权',offline:'来源离线',needs_review:'待复核'};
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
  if(!response.ok)throw Error((data.category_label?data.category_label+' · ':'')+(data.error||data.detail||'服务暂时不可用，请稍后重试。'));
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
  const entries=capabilities.map((service,index)=>{
    const params=new URLSearchParams({page:'ask'});
    if(service.query_text)params.set('question',service.query_text);
    const glyph={query:'network',deduplicate:'layers',clean:'sliders',statistics:'chart'}[service.id]||'database';
    const id='common-info-'+index;
    return `<li class="common-service">
      <a class="common-service-link" href="/user?${esc(params.toString())}" aria-describedby="${id}">
        ${icon(glyph).outerHTML}<strong>${esc(service.name)}</strong>${icon('arrow').outerHTML}
      </a>
      <button type="button" class="common-toggle" aria-expanded="false" aria-controls="${id}" aria-label="${esc(service.name)}说明"></button>
      <div class="common-info" id="${id}" hidden>${esc(service.description)}
        ${service.query_text?`<small>示例 · ${esc(service.query_text)}</small>`:''}
      </div></li>`;
  });
  return `<article class="service-card common-services"><h2>通用服务</h2>
    <ul class="common-service-list" style="--service-count:${entries.length}">${entries.join('')}</ul></article>`;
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
  const status=runnable?(item.sandbox_only&&!plan.metrics?.length?'受控分析':'可查询'):item.status==='restricted'?'需授权':candidateStates[item.status];
  const queryLabel=canComplete?'编辑问题':'查询';
  const params=new URLSearchParams({page:'ask',candidate:item.id,candidate_version:item.version});
  const detail=canComplete?[['推荐依据',item.reason],['参考来源',item.sources?.join('、')]]:[
    ['交付范围',item.grading_hint],
    ['数据来源',item.sources?.join('、')],

    ['已匹配字段',item.fields?.join('、')],
    ['筛选范围',plan.all_records?'当前授权范围内的全部记录':(plan.filters||[])
      .map(filter=>filter.field+' '+filter.op+' '+filter.value).join('；')],
    ['分组字段',plan.groups?.join('、')],
    ['统计指标',plan.metrics?.join('、')],
    ['输出列',plan.outputs?.join('、')],
    ['返回上限',plan.limit?(plan.groups?.length?plan.limit+' 组':plan.limit+' 条'):''],
    ['关联路径',(plan.join_path||[]).map(link=>link.from_table+'.'+link.from_field+' → '+link.to_table+'.'+link.to_field).join('；')],
    ['调用模块',plan.modules?.join('、')],
    ['计算方式',plan.method?.join('；')],
    ['可核对的关联字段',(item.hints||[]).map(hint=>hint.join(' ↔ ')).join('；')],
    ['推荐依据',item.reason],
  ];
  return `<article class="service-card discovery-card">
    <div class="service-card-heading"><h2>${esc(item.name)}</h2>
      ${status?`<span class="service-kind" data-kind="${runnable?'ready':'pending'}">${esc(status)}</span>`:''}</div>
    <p class="service-summary">${esc(item.description)}</p>

    ${item.gap?`<p class="service-summary" role="status">${esc(item.gap)}</p>`:''}
    ${canRun&&(runnable||canComplete)?`<div class="service-card-actions">
      <a class="button small primary" href="/user?${esc(params.toString())}">${queryLabel}</a></div>`:''}
    ${!runnable&&item.permission_request?`<div class="service-card-actions">
      <button type="button" class="button small" data-request-candidate="${esc(item.id)}">申请${esc(item.permission_request.actions.filter(a=>!['discover','overview'].includes(a)).map(a=>({compute:'统计计算',sandbox:'受控分析',join:'组合查询',view:'查看明细',mask:'脱敏预览'})[a]||a).join('、')||'数据总览')}</button></div>`:''}
    ${detail.some(([,value])=>value)?`<details><summary data-press-feedback><span class="qj-hover-label">详情</span></summary>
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
    host.hidden=true;
    host.innerHTML='';
    if(candidatesChanged){
      renderFilters();
      renderCards();
    }
    if(checking)discoveryPoll=setTimeout(loadDiscovery,4000);
  }catch(error){
    if(!host.isConnected)return;
    host.hidden=false;
    host.innerHTML=`<p role="alert">${esc(error.message)}</p>
      <button class="button small" type="button" id="reload-service-discovery">重新加载</button>`;
  }
}

function toggleCommonInfo(tile,open){
  tile.querySelector('.common-toggle').setAttribute('aria-expanded',String(open));
  tile.querySelector('.common-info').hidden=!open;
}

main.addEventListener('pointerover',event=>{
  const link=event.target.closest('.common-service-link');
  if(link&&event.pointerType==='mouse'&&!link.contains(event.relatedTarget)){
    toggleCommonInfo(link.closest('.common-service'),true);
  }
});
for(const type of ['pointerout','focusout']){
  main.addEventListener(type,event=>{
    const tile=event.target.closest('.common-service');
    if(tile&&!tile.contains(event.relatedTarget)&&event.pointerType!=='touch')toggleCommonInfo(tile,false);
  });
}
main.addEventListener('focusin',event=>{
  if(event.target.matches('.common-service-link:focus-visible'))toggleCommonInfo(event.target.closest('.common-service'),true);
});
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')main.querySelectorAll('.common-toggle[aria-expanded=true]').forEach(button=>toggleCommonInfo(button.parentElement,false));
});

main.addEventListener('click', event => {
  const toggle=event.target.closest('.common-toggle');
  if(toggle){toggleCommonInfo(toggle.parentElement,toggle.getAttribute('aria-expanded')!=='true');return;}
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
const normalize=value=>String(value??'').normalize('NFKC').trim().toLowerCase();

function updateFilterState(){
  for(const button of main.querySelectorAll('[data-filter]')){
    button.setAttribute('aria-pressed',String(button.dataset.filter===(view==='mine'?personalState:candidateState)));
  }
}

function skillCard(item){
  const href='/user?page=ask&skill='+encodeURIComponent(item.id);
  return `<article class="service-card"><h2>${esc(item.name)}</h2>
    <p class="service-summary">${esc(item.description)}</p><p>已发布 · v${esc(item.version)}</p>
    ${item.source?`<small>SkillHub · ${esc(item.source.coordinate)} · ${esc(item.source.version)}</small>`:''}
    <div class="service-card-actions"><a class="button small" href="${href}">开始查询</a></div>
    </article>`;
}

async function loadSkills(){
  try{
    skillDirectory=await portalRequest('skills');
  }catch(error){
    skillDirectory={error:error.message,skills:[]};
  }
  if(view==='skills')renderCards();
}

function renderFilters(){
  const host=main.querySelector('#service-filters');
  const choices=view==='skills'?{}:view==='mine'?personalStates:candidateStates;
  host.hidden=!Object.keys(choices).length;
  host.innerHTML=Object.entries(choices).map(([key,label])=>{
    const candidates=discoveryData?.candidates;
    if(view==='available'&&candidates&&key!=='all'&&!candidates.some(item=>item.status===key)){
      if(candidateState===key)candidateState='all';
      return '';
    }
    const count=view==='available'&&candidates
      ?` <span>${key==='all'?candidates.length:candidates.filter(item=>item.status===key).length}</span>`:'';
    return `<button type="button" data-filter="${key}" data-press-feedback><span class="qj-hover-label">${label}${count}</span></button>`;
  }).join('');
  updateFilterState();
}

function renderCards(){
  const host=main.querySelector('#service-cards');
  if(!host)return;
  const search=normalize(main.querySelector('#service-search').value);
  let items;
  let message;
  let cards;
  if(view==='skills'){
    if(!skillDirectory||skillDirectory.error){
      host.innerHTML=`<p role="status">${esc(skillDirectory?.error||'正在读取技能…')}</p>`;
      return;
    }
    items=skillDirectory.skills;
    cards=skillCard;
    message='当前没有已发布的技能。';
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
    const processing=candidateState==='all'?[['table','清洗与合并'],['training','训练数据集构建'],['forecast','随机森林分类评估'],['rag','文档切片与检索索引']].filter(([,name])=>normalize(name).includes(search)).map(([mode,name])=>
      `<article class="service-card"><span class="service-kind">数据加工</span><h2>${name}</h2><p class="service-summary">使用已保存的查询结果，核对字段后运行。</p><div class="service-card-actions"><button class="button small primary" data-processing="${mode}">运行服务</button></div></article>`).join(''):'';
    const entries=common+processing+candidates.map(item=>discoveryCard(item,discoveryData.can_run)).join('');
    const empty=candidateState==='needs_context'&&!search
      ?'当前账户暂无查询推荐。':'没有匹配的服务。';
    host.innerHTML=entries?`<div class="service-grid">${entries}</div>`:
      discoveryData?`<p class="service-empty" role="status">${empty}</p>`:'';
    host.querySelectorAll('[data-processing]').forEach(b=>b.onclick=async()=>{
      let area=host.querySelector('[data-operation]');
      if(!area){area=document.createElement('div');area.dataset.operation='';host.prepend(area)}
      const m=await import('./materials.js?v=2');await m.renderProducts(area,b.dataset.processing);area.scrollIntoView()
    });
    host.querySelectorAll('[data-request-candidate]').forEach(b=>b.onclick=async()=>{
      const item=candidates.find(c=>c.id===b.dataset.requestCandidate);
      const {permissions}=await import('./permissions.js?v=6');
      await permissions({apply:true,candidate:{id:item.id,version:item.version},...item.permission_request});
    });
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
  const products=view==='products'||view==='tasks';
  main.querySelector('.service-tools').style.display=products?'none':'';
  if(products){
    const host=document.createElement('div');panel.replaceChildren(host);
    const target=view;
    const flows=document.createElement('div');panel.prepend(flows);
    import('./composer.js?v=10').then(m=>m.history(flows)).catch(()=>{});
    import('./weave.js?v=6').then(m=>m.mount(host,target)).catch(()=>host.textContent='产品中心加载失败，请刷新。');
    return;
  }
  panel.innerHTML=`
    <div id="service-filters" class="service-filters" role="group" aria-label="服务筛选"></div>
    ${view==='available'?`<div id="discovery-status" class="discovery-status" hidden></div>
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
    </div></header>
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
