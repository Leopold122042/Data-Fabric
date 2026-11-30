const main=document.querySelector('#main');
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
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
});

async function load() {
  const response = await fetch('/api/portal/services', {credentials: 'same-origin'});
  if (!response.ok) throw Error('无法读取服务目录，请刷新后重试。');
  const data = await response.json();
  const selectable = new Set((data.query_tools || []).map(tool => tool.id));
  const groups = new Map();
  for (const service of data.services) {
    const items = groups.get(service.category) || [];
    items.push(service);
    groups.set(service.category, items);
  }
  const order = new Map([
    ['科研数据集', 0], ['医疗运营统计', 1], ['科研统计', 2], ['实时统计', 3], ['医疗小模型', 5]
  ]);
  const sections = Array.from(groups).sort(([left], [right]) =>
    (order.get(left) ?? 4) - (order.get(right) ?? 4));
  main.innerHTML = `
    <section class="service-intro">
      <p class="eyebrow">DATA FABRIC SERVICES</p>
      <h1>数据服务</h1>
      <p>${esc(data.permission?.label || '按账户权限提供服务')}。目录按账户的数据权限显示。</p>
    </section>
    ${sections.map(([category, items]) => `
      <section>
        <h2>${esc(category)}</h2>
        <div class="service-grid">${items.map(service => `
          <article class="service-card">
            <span class="status">${esc(service.status)}</span>
            <h2>${esc(service.name)}</h2>
            <p>${esc(service.description)}</p>
            <div class="service-meta">
              <span>${service.dataset_service ? '输出科研数据集' : '输入 ' + esc(service.input)}</span>
              ${service.dataset_service || service.live_call || service.query_text ? '' : `<span>${esc(service.id)}</span>`}
            </div>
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
    </section>`;
}

load().catch(error => {
  main.innerHTML = `<div class="notice error" role="alert">${esc(error.message)}</div>`;
});
