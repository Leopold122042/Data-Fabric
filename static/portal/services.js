const main=document.querySelector('#main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let customServices=new Map();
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
  ].filter(([,values])=>values?.length);
  return `<article class="service-card discovery-card">
    <span class="status">${esc(status[item.status]||item.status)}</span>
    <h3>${esc(item.name)}</h3><p>${esc(item.description)}</p>
    ${item.reason?`<p>${esc(item.reason)}</p>`:''}
    ${item.gap?`<p class="discovery-gap">${esc(item.gap)}</p>`:''}
    <details><summary>查看数据与执行口径</summary><dl>${lines.map(([label,values])=>
      `<dt>${label}</dt><dd>${esc(values.join('、'))}</dd>`).join('')}</dl></details>
    ${item.status==='ready'&&canPreview?`<button type="button" class="button small" data-candidate="${esc(item.id)}" data-version="${item.version}">准备试运行</button>`:''}
  </article>`;
}

async function loadDiscovery() {
  const host=main.querySelector('#service-discovery');
  if(!host)return;
  clearTimeout(discoveryPoll);
  try{
    const data=await portalRequest('service-discovery');
    const checking=['queued','running'].includes(data.phase);
    const stamp=iso=>iso?new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'numeric',day:'numeric',
      hour:'2-digit',minute:'2-digit'}).format(new Date(iso)):'—';
    host.innerHTML=`<div class="discovery-heading">
        <div><h2>候选服务</h2><p>${esc(data.message)} · 上次成功检查 ${esc(stamp(data.last_success_at))}</p>
          ${!checking?`<p>下次计划检查 ${esc(stamp(data.next_check_at))}（上海时间）</p>`:''}</div>
        ${data.can_manage?`<button id="run-service-discovery" class="button small" type="button" ${checking?'disabled':''}>${checking?'检查中…':'立即检查'}</button>`:''}
      </div>
      ${data.can_manage?`<form id="discovery-schedule"><label>每日检查时间（上海时间）
        <input class="field-input" type="time" name="daily_time" value="${esc(data.daily_time)}" required></label>
        <button class="button small" type="submit">保存时间</button></form>`:''}
      <p id="discovery-error" role="alert" hidden></p>
      ${data.candidates.length?`<div class="service-grid">${data.candidates.map(item=>discoveryCard(item,data.can_preview)).join('')}</div>`
        :`<p class="discovery-empty">${checking?'正在分析当前目录。':'当前账户暂未有可见候选服务。'}</p>`}`;
    if(checking)discoveryPoll=setTimeout(loadDiscovery,4000);
  }catch(error){
    host.innerHTML=`<h2>候选服务</h2><p role="alert">${esc(error.message)}</p>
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
    else await loadDiscovery();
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
    output.textContent = '当前记录数 ' + Number(data.count).toLocaleString('zh-CN');
  } catch {
    output.textContent = '实时服务暂不可用，请稍后重试。';
  } finally {
    button.disabled = false;
  }
}

main.addEventListener('click', event => {
  const button = event.target.closest('[data-live-service]');
  if (button) runLive(button);
  if(event.target.closest('#new-custom-service'))showCustomService();
  const action=event.target.closest('[data-custom-service]');
  if(action){
    const service=customServices.get(action.dataset.customService);
    if(service)showCustomService(service,action.dataset.mode==='edit');
  }
  if(event.target.closest('#reload-service-discovery'))loadDiscovery();
  const scan=event.target.closest('#run-service-discovery');
  if(scan)discoveryAction(scan,'service-discovery/run',{});
  const candidate=event.target.closest('[data-candidate]');
  if(candidate)discoveryAction(candidate,'service-discovery/'+encodeURIComponent(candidate.dataset.candidate)+'/preview',
    {expected_version:Number(candidate.dataset.version)},true);
});
main.addEventListener('submit',event=>{
  const form=event.target;
  if(form.id!=='discovery-schedule')return;
  event.preventDefault();
  discoveryAction(form.querySelector('button'),'service-discovery/schedule',
    {daily_time:new FormData(form).get('daily_time')});
});

async function load() {
  const response = await fetch('/api/portal/services', {credentials: 'same-origin'});
  if (!response.ok) throw Error('无法读取服务目录，请刷新后重试。');
  const data = await response.json();
  customServices=new Map(data.services.filter(service=>service.custom_service).map(service=>[service.id,service]));
  const selectable = new Set((data.query_tools || []).map(tool => tool.id));
  const groups = new Map();
  for (const service of data.services) {
    const items = groups.get(service.category) || [];
    items.push(service);
    groups.set(service.category, items);
  }
  const order = new Map([
    ['自定义服务', -1], ['科研数据集', 0], ['医疗运营统计', 1], ['科研统计', 2], ['实时统计', 3], ['医疗小模型', 5]
  ]);
  const sections = Array.from(groups).sort(([left], [right]) =>
    (order.get(left) ?? 4) - (order.get(right) ?? 4));
  main.innerHTML = `
    <section class="service-intro">
      <p class="eyebrow">DATA FABRIC SERVICES</p>
      <div class="service-intro-heading"><h1>数据服务</h1>
        ${data.can_prepare_custom_service?'<button type="button" id="new-custom-service" class="button primary">新建自定义服务</button>':''}
      </div>
      <p>${esc(data.permission?.label || '按账户权限提供服务')}。目录按账户的数据权限显示。</p>
    </section>
    <section class="compose discovery" id="service-discovery" aria-label="候选服务">
      <h2>候选服务</h2><p>正在读取候选服务…</p>
    </section>
    ${sections.map(([category, items]) => `
      <section>
        <h2>${esc(category)}</h2>
        <div class="service-grid">${items.map(service => `
          <article class="service-card">
            <span class="status">${esc(service.status)}</span>
            <h2>${esc(service.name)}</h2>
            <p>${esc(service.description)}</p>
            ${service.custom_service?`<div class="custom-service-actions">
              ${data.can_prepare_custom_service&&service.runnable?`<button type="button" class="button small" data-custom-service="${esc(service.id)}" data-mode="run">运行服务</button>`:''}
              ${data.can_prepare_custom_service&&service.editable?`<button type="button" class="button small" data-custom-service="${esc(service.id)}" data-mode="edit">修改说明</button>`:''}
              ${!service.runnable?'<span>当前数据范围有变化</span>':''}
            </div>`:`<div class="service-meta">
              <span>${service.dataset_service ? '输出科研数据集' : '输入 ' + esc(service.input)}</span>
              ${service.dataset_service || service.live_call || service.query_text ? '' : `<span>${esc(service.id)}</span>`}
            </div>`}
            ${service.source_label ? `<p>数据来源 ${esc(service.source_label)}</p>` : ''}
            ${service.dataset_service && service.dataset_grain ? `<p>数据粒度 ${esc(service.dataset_grain)}</p>` : ''}
            ${service.dataset_service ? (selectable.has(service.id) ? `<p><a class="button small" href="/user?page=ask&amp;service=${encodeURIComponent(service.id)}">生成数据集</a> · 确认流程后执行</p>` : '')
             : service.query_text ? `<p><a class="button small" href="/user?page=ask&question=${encodeURIComponent(service.query_text)}${selectable.has(service.id) ? '&service='+encodeURIComponent(service.id) : ''}">打开统计</a>
              ${service.preview_before_execute ? ' · 确认流程后执行' : ''}</p>` : ''}
            ${service.live_call ? `
              <p><button type="button" data-live-service="${esc(service.id)}">实时查询</button></p>
              <p data-live-result aria-live="polite"></p>` : ''}
          </article>`).join('')}
        </div>
      </section>`).join('')}
    <section class="compose">
      <h2>服务组合</h2>
      <p>数据助手会按当前账户的数据范围安排查询和服务步骤。</p>
    </section>
    <dialog id="custom-service-dialog" class="result-code-dialog dataset-service-dialog custom-service-dialog" aria-labelledby="custom-service-title"></dialog>`;
  loadDiscovery();
  const resume=new URLSearchParams(location.search).get('trial');
  if(data.can_prepare_custom_service&&resume){
    const {flow}=await portalRequest('queries/'+encodeURIComponent(resume));
    const draft=flow?.custom_service;
    if(draft)showCustomService(draft,draft.trial);
  }
}

load().catch(error => {
  main.innerHTML = `<div class="notice error" role="alert">${esc(error.message)}</div>`;
});
