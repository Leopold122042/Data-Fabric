import {enterPage, readable} from '/static/shared/access.js?v=0.1.45';
import {icon} from '/static/shared/icons.js';

const get = id => document.getElementById(id);
const endpoint = '/api/management/data-sources';
const statuses = {
  ready: '可连接',
  metadata: '仅目录',
  pending: '待配置',
  failed: '连接异常',
};
const kinds = {
  sqlite: 'SQLite', csv: 'CSV', json: 'JSON', local: '服务器文件', upload: '上传文件',
  xls: 'Excel', xlsx: 'Excel', parquet: 'Parquet', github: 'GitHub 文件',
  doris: 'Doris', openalex: 'OpenAlex', cloud: '云盘',
  synthetic: '演示数据', builtin: '内置来源',
};
const routes = [
  {id: 'file', title: '本地文件', icon: 'file', description: '上传文件或读取服务器已有文件'},
  {id: 'private', title: '私有数据库', icon: 'database', description: '连接已配置的 Doris 来源'},
  {id: 'gateway', title: '内网网关', icon: 'network', description: '为仅在机构内网可达的库部署接入'},
  {id: 'public', title: '公开数据', icon: 'layers', description: '从公开 GitHub 链接读取文件'},
  {id: 'api', title: '第三方 API', icon: 'route', description: '查询 OpenAlex 的配置和同步状态'},
  {id: 'cloud', title: '云盘', icon: 'package', description: '连接 WebDAV 并选择目录'},
];
const stepLabels = ['选择来源', '测试连接', '选表并预览', '发布到目录'];
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
});
let inventory = {};
let draft;
let busy = false;

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, onClick, className = 'mf-button') {
  const control = element('button', label, className);
  control.type = 'button';
  control.addEventListener('click', onClick);
  return control;
}

function actionLink(label, href, className = 'mf-button') {
  const control = element('a', label, className);
  control.href = href;
  return control;
}

function describeDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(+date) ? '—' : dateFormat.format(date);
}

function setMessage(id, message, error = false) {
  const target = get(id);
  target.textContent = message;
  target.hidden = !message;
  target.classList.toggle('is-error', error);
}

async function request(path = '', options = {}) {
  const response = await fetch(endpoint + path, {
    credentials: 'same-origin', cache: 'no-store', ...options,
  });
  let data;
  try { data = await response.json(); }
  catch { throw Error('平台没有返回有效结果，请稍后重试。'); }
  if (!response.ok) {
    throw Error(typeof data.error === 'string' ? data.error : typeof data.detail === 'string'
      ? data.detail : '请求未完成，请检查输入后重试。');
  }
  return data;
}

function post(path, payload) {
  return request(path, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
  });
}

function sendFile(path, params) {
  const query = new URLSearchParams(params);
  return request(path + '?' + query, {
    method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: draft.file,
  });
}

function sourceKind(item) {
  return kinds[item.kind] || item.kind || '数据源';
}

function renderMetrics(items) {
  const metrics = [
    ['已登记来源', items.length, 'database'],
    ['可连接', items.filter(item => item.status === 'ready').length, 'check'],
    ['待配置或连接异常', items.filter(item => ['pending', 'failed'].includes(item.status)).length, 'activity'],
  ];
  get('sourceMetrics').replaceChildren(...metrics.map(([label, value, glyph]) => {
    const card = element('article', '', 'source-metric');
    const badge = element('span', '', 'source-metric-icon');
    badge.append(icon(glyph));
    const fields = element('div', '', 'source-metric-values');
    fields.append(element('span', label), element('strong', String(value)));
    card.append(badge, fields);
    return card;
  }));
}

function renderInventory() {
  const items = inventory.items || [];
  const search = get('sourceSearch').value.trim().toLocaleLowerCase();
  const selection = get('sourceStatus').value;
  const matching = items.filter(item =>
    (!selection || item.status === selection) &&
    [item.id, item.name, sourceKind(item)].some(value => String(value || '').toLocaleLowerCase().includes(search))
  );
  get('sourceListCount').textContent = search || selection
    ? '显示 ' + matching.length + ' 个来源，共 ' + items.length + ' 个'
    : '共 ' + items.length + ' 个来源';
  get('sourceTableWrap').hidden = !matching.length;
  const empty = get('sourceEmpty');
  empty.hidden = !!matching.length;
  empty.textContent = items.length ? '没有匹配的来源，试试清除筛选。'
    : inventory.can_create ? '暂无登记来源，可从「添加数据源」开始。' : '暂无可查看的数据源。';
  get('sourceTableBody').replaceChildren(...matching.map(item => {
    const row = element('tr');
    const title = element('td');
    title.append(element('strong', item.name || item.id), element('small', item.id || ''));
    const current = statuses[item.status] ? item.status : 'pending';
    const status = element('td');
    status.append(element('span', statuses[current], 'source-status source-status-' + current));
    const time = element('td', describeDate(item.last_scan));
    time.className = 'source-time';
    const note = element('td', item.detail || '—', 'source-detail');
    row.append(title, element('td', sourceKind(item)), status, element('td', String(item.table_count ?? '—')), time, note);
    return row;
  }));
}

function routeCard(route, handler) {
  const control = button('', handler, 'source-route');
  const symbol = element('span', '', 'source-route-icon');
  symbol.append(icon(route.icon));
  const copy = element('span', '', 'source-route-copy');
  copy.append(element('strong', route.title), element('small', route.description));
  control.append(symbol, copy, icon('arrow', 'source-route-arrow'));
  return control;
}

async function reloadInventory({keepMessage = false} = {}) {
  const refresh = get('sourceRefresh');
  refresh.disabled = true;
  if (!keepMessage) setMessage('sourceMessage', '');
  try {
    inventory = await request();
    renderMetrics(inventory.items || []);
    renderInventory();
    get('sourceFilters').hidden = false;
    get('sourceCatalogLink').hidden = !readable('object');
    get('sourceAdd').hidden = !inventory.can_create;
    get('sourceRoutesPanel').hidden = !inventory.can_create;
  } catch (error) {
    if (!inventory.items) get('sourceListCount').textContent = '暂时无法读取来源状态';
    const summary = keepMessage && get('sourceMessage').textContent;
    setMessage('sourceMessage', summary ? summary + ' 列表暂时无法刷新。' : error.message, true);
  } finally {
    refresh.disabled = false;
  }
}

function openWizard(route = '') {
  draft = {step: 1, route: '', method: inventory.can_upload ? 'upload' : 'server',
    connector: 'sqlite', path: '', file: null, name: '', sourceId: '', tables: [], selected: new Set()};
  get('sourceDialog').showModal();
  if (route) selectRoute(route);
  else showStep(1);
}

function selectRoute(route) {
  draft.route = route;
  if (route === 'public') {
    draft.method = 'github';
  } else if (!['upload', 'server'].includes(draft.method)) {
    draft.method = inventory.can_upload ? 'upload' : 'server';
    draft.path = '';
  }
  showStep(2);
}

function showStep(step, {focus = true} = {}) {
  draft.step = step;
  setMessage('sourceDialogError', '');
  get('sourceSteps').replaceChildren(...stepLabels.map((label, index) => {
    const state = index + 1 < step ? 'is-complete' : index + 1 === step ? 'is-current' : '';
    const item = element('li', '', state);
    const marker = element('span', String(index + 1), 'source-step-marker');
    if (state === 'is-complete') marker.replaceChildren(icon('check'));
    marker.setAttribute('aria-hidden', 'true');
    if (state === 'is-current') item.setAttribute('aria-current', 'step');
    item.append(marker, element('span', label));
    return item;
  }));
  const views = [chooseSource, connectionView, previewView, publishView];
  const view = views[step - 1]();
  get('sourceStage').replaceChildren(view);
  if (focus) view.querySelector('h3')?.focus();
}

function stageHeading(title, hint) {
  const wrapper = element('div', '', 'source-stage-heading');
  const heading = element('h3', title);
  heading.tabIndex = -1;
  wrapper.append(heading);
  if (hint) wrapper.append(element('p', hint));
  return wrapper;
}

function chooseSource() {
  const view = element('div');
  const grid = element('div', '', 'source-routes');
  grid.append(...routes.map(route => routeCard(route, () => selectRoute(route.id))));
  view.append(stageHeading('选择数据来源'), grid);
  return view;
}

function sourceFormButtons(label) {
  const footer = element('div', '', 'source-stage-actions');
  const submit = element('button', label, 'mf-button mf-button-primary');
  submit.type = 'submit';
  footer.append(button('上一步', () => showStep(draft.step - 1)), submit);
  return {footer, submit};
}

function labeledInput(title, input, hint) {
  const label = element('label', '', 'source-input');
  label.append(element('span', title), input);
  if (hint) label.append(element('small', hint));
  return label;
}

function makeInput(type, value, changed) {
  const input = element('input');
  input.type = type;
  input.value = value;
  input.required = true;
  input.addEventListener('input', () => changed(input.value));
  return input;
}

function connectionView() {
  const {route, method} = draft;
  if (!['file', 'public'].includes(route)) return setupView(route);
  const form = element('form');
  const github = method === 'github';
  form.append(stageHeading(github ? '读取公开数据' : '连接本地文件'));
  if (route === 'file' && inventory.can_upload) {
    const choices = element('fieldset', '', 'source-methods');
    choices.append(element('legend', '文件位置'));
    for (const [value, title] of [['upload', '上传文件'], ['server', '服务器已有文件']]) {
      const option = element('input');
      option.type = 'radio';
      option.name = 'file-method';
      option.checked = method === value;
      option.addEventListener('change', () => {
        draft.method = value;
        showStep(2, {focus: false});
        get('sourceStage').querySelector('input[type="radio"]:checked')?.focus();
      });
      const label = element('label');
      label.append(option, element('span', title));
      choices.append(label);
    }
    form.append(choices);
  }
  if (method === 'upload') {
    if (!draft.picker) {
      const picker = element('input');
      picker.type = 'file';
      picker.accept = '.xls,.xlsx,.csv,.tsv,.json,.jsonl,.ndjson,.txt,.parquet';
      picker.required = true;
      picker.addEventListener('change', () => { draft.file = picker.files[0] || null; });
      draft.picker = picker;
    }
    const picker = draft.picker;
    form.append(labeledInput('数据文件', picker, '支持 Excel、CSV、TSV、JSON、JSONL、NDJSON、TXT 和 Parquet，单个文件上限 20 MiB。'));
  } else {
    if (!github) {
      const connector = element('select');
      for (const value of ['sqlite', 'csv', 'json']) {
        const option = element('option', kinds[value]);
        option.value = value;
        connector.append(option);
      }
      connector.value = draft.connector;
      connector.addEventListener('change', () => { draft.connector = connector.value; });
      form.append(labeledInput('文件类型', connector));
    }
    const path = makeInput(github ? 'url' : 'text', draft.path, value => { draft.path = value; });
    path.placeholder = github ? 'https://github.com/组织/仓库/blob/分支/文件.csv' : '例如 imports/records.db';
    path.maxLength = github ? 2048 : 512;
    form.append(labeledInput(github ? '公开 GitHub 文件地址' : '相对路径', path, github
      ? '支持 GitHub 仓库文件链接或 raw 链接，单个文件上限 20 MiB。'
      : '相对于平台数据目录填写路径。'));
    if (github) {
      form.append(element('p', openAlexStatus(), 'source-form-note'));
    }
  }
  const {footer, submit} = sourceFormButtons('测试连接并发现表');
  form.append(footer);
  form.addEventListener('submit', event => {
    event.preventDefault();
    perform(submit, '正在发现表…', inspect);
  });
  return form;
}

function openAlexStatus() {
  const state = inventory.openalex || {};
  if (state.last_success_at) return 'OpenAlex 最近同步于 ' + describeDate(state.last_success_at) + '。';
  if (state.configured) return 'OpenAlex 已配置，等待同步。';
  return 'OpenAlex 可由管理员在服务端配置 OPENALEX_API_KEY。';
}

function setupView(route) {
  const view = element('div');
  const details = {
    private: ['私有数据库', inventory.doris?.configured
      ? '已有 Doris 配置。连接和扫描状态显示在已登记来源列表。'
      : '由管理员在服务端配置 Doris 只读连接和可访问表，配置后刷新来源状态。',
    'PostgreSQL、MySQL 和 SQL Server 需要启用对应连接器。'],
    gateway: ['内网网关', '由数据方部署能访问内网数据库的网关，并开放获准的数据读取路径。',
      '当前管理页可接入机构定期交付的文件。'],
    api: ['第三方 API', openAlexStatus(), '其他 API 需要管理员启用相应适配器。'],
    cloud: ['云盘', '在外部数据接入页连接南大云盘 WebDAV，浏览目录并扫描选定表。',
      '扫描完成后，可从资源目录查看纳管状态。'],
  };
  const [title, text, note] = details[route];
  view.append(stageHeading(title), element('p', text, 'source-setup-copy'), element('p', note, 'source-form-note'));
  const footer = element('div', '', 'source-stage-actions');
  footer.append(button('上一步', () => showStep(1)));
  if (route === 'cloud') footer.append(actionLink('前往云盘接入', '/static/platform/connections.html?connect=1#extDiscoveryPanel', 'mf-button mf-button-primary'));
  else if (route === 'gateway') footer.append(button('转到文件接入', () => selectRoute('file'), 'mf-button mf-button-primary'));
  else footer.append(button('返回来源列表', () => get('sourceDialog').close(), 'mf-button mf-button-primary'));
  view.append(footer);
  return view;
}

function connectionPayload() {
  return {connector: draft.method === 'github' ? 'github' : draft.connector, path: draft.path.trim()};
}

async function inspect() {
  let result;
  if (draft.method === 'upload') {
    if (!draft.file || !draft.file.size) throw Error('请选择有内容的数据文件。');
    if (draft.file.size > 20 * 1024 * 1024) throw Error('请选择不超过 20 MiB 的文件。');
    result = await sendFile('/inspect-upload', {filename: draft.file.name});
  } else {
    if (!draft.path.trim()) throw Error('请填写数据位置。');
    result = await post('/inspect', connectionPayload());
  }
  if (!Array.isArray(result.tables) || !result.tables.length) {
    throw Error('没有发现可接入的数据表，请检查数据文件。');
  }
  if (draft.method !== 'upload' && (typeof result.revision !== 'string' || !result.revision)) {
    throw Error('无法核对来源版本，请重新预览。');
  }
  const inspectedSource = draft.method === 'upload' ? draft.file : JSON.stringify(connectionPayload());
  const sourceChanged = draft.inspectedSource !== inspectedSource;
  const revisionChanged = draft.revision !== result.revision;
  draft.tables = result.tables;
  draft.mode = result.mode;
  draft.revision = result.revision;
  if (sourceChanged || revisionChanged) {
    draft.selected = new Set(result.tables.slice(0, 100).map(table => table.name));
  }
  if (sourceChanged) {
    draft.inspectedSource = inspectedSource;
    let name = draft.method === 'upload' ? draft.file.name : draft.path;
    if (draft.method === 'github') name = new URL(draft.path).pathname;
    const base = name.split(/[\/\\]/).pop()?.replace(/\.[^.]+$/, '') || '数据来源';
    draft.name = base.slice(0, 100);
    const compactId = base.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^[-_]+|[-_]+$/g, '');
    draft.sourceId = (compactId && !/^[a-z]/.test(compactId) ? 'source-' + compactId : compactId).slice(0, 48);
  }
  showStep(3);
}

function previewView() {
  const view = element('div');
  const modeNote = draft.mode === 'catalog'
    ? '所选表会登记在资源目录。该格式通过服务器路径接入时仅登记结构。'
    : '勾选要发布的表，展开查看字段名称和类型。';
  view.append(stageHeading('选择要发布的数据表', modeNote));
  const list = element('div', '', 'source-preview-list');
  const toolbar = element('div', '', 'source-preview-tools');
  const count = element('span', '', 'source-form-note');
  count.setAttribute('aria-live', 'polite');
  const next = button('继续发布', () => showStep(4), 'mf-button mf-button-primary');
  const update = () => {
    count.textContent = '已选择 ' + draft.selected.size + ' 张表'
      + (draft.tables.length > 100 ? '，每次可发布 100 张' : '');
    next.disabled = draft.selected.size === 0;
  };
  const selectors = [];
  for (const [index, table] of draft.tables.entries()) {
    const row = element('article', '', 'source-preview-table');
    const select = element('input');
    select.type = 'checkbox';
    select.checked = draft.selected.has(table.name);
    select.addEventListener('change', () => {
      if (select.checked && draft.selected.size >= 100) {
        select.checked = false;
        setMessage('sourceDialogError', '每次最多发布 100 张表，请先取消一张。', true);
        return;
      }
      setMessage('sourceDialogError', '');
      if (select.checked) draft.selected.add(table.name);
      else draft.selected.delete(table.name);
      update();
    });
    selectors.push([select, table.name]);
    const label = element('label', '', 'source-preview-select');
    label.append(select, element('strong', table.label || table.name));
    const meta = element('small', table.columns.length + ' 个字段' +
      (table.rows == null ? '' : ' · ' + table.rows + ' 行'));
    label.append(meta);
    const details = element('details');
    details.open = index === 0;
    details.append(element('summary', '查看字段'));
    const columns = element('dl', '', 'source-columns');
    for (const field of table.columns) {
      columns.append(element('dt', field.name), element('dd', field.type || '未识别'));
    }
    details.append(columns);
    row.append(label, details);
    list.append(row);
  }
  const choose = checked => {
    draft.selected.clear();
    for (const [index, [select, name]] of selectors.entries()) {
      select.checked = checked && index < 100;
      if (select.checked) draft.selected.add(name);
    }
    setMessage('sourceDialogError', '');
    update();
  };
  toolbar.append(count, button(draft.tables.length > 100 ? '选择前 100 张' : '全选', () => choose(true)), button('清空', () => choose(false)));
  const footer = element('div', '', 'source-stage-actions');
  footer.append(button('上一步', () => showStep(2)), next);
  view.append(toolbar, list, footer);
  update();
  return view;
}

function publishView() {
  const form = element('form');
  const hint = draft.mode === 'catalog' ? '发布后可在资源目录查看表结构。'
    : '发布后可在资源目录查看表结构。新字段需要在字段库确认后用于查询。';
  form.append(stageHeading('发布所选数据表', hint));
  const name = makeInput('text', draft.name, value => { draft.name = value; });
  name.maxLength = 100;
  const id = makeInput('text', draft.sourceId, value => { draft.sourceId = value; });
  id.maxLength = 48;
  id.autocomplete = 'off';
  id.spellcheck = false;
  form.append(labeledInput('来源名称', name), labeledInput('来源编号', id, '以英文字母开头，最多 48 个字符，可使用字母、数字、下划线和连字符。'));
  const selected = element('div', '', 'source-publish-selection');
  selected.append(element('strong', '将发布 ' + draft.selected.size + ' 张表'));
  const list = element('ul');
  for (const table of draft.tables) {
    if (draft.selected.has(table.name)) list.append(element('li', table.label || table.name));
  }
  selected.append(list);
  form.append(selected);
  const {footer, submit} = sourceFormButtons('发布到目录');
  form.append(footer);
  form.addEventListener('submit', event => {
    event.preventDefault();
    perform(submit, '正在发布…', publish);
  });
  return form;
}

async function publish() {
  const sourceId = draft.sourceId.trim();
  const name = draft.name.trim();
  if (!/^[A-Za-z][A-Za-z0-9_-]{0,47}$/.test(sourceId)) throw Error('请填写以英文字母开头的来源编号。');
  if (!name) throw Error('请输入来源名称。');
  const tables = [...draft.selected];
  if (!tables.length) throw Error('请至少选择一张表。');
  let result;
  if (draft.method === 'upload') {
    const params = new URLSearchParams({filename: draft.file.name, source_id: sourceId, name});
    for (const table of tables) params.append('table', table);
    result = await sendFile('/publish-upload', params);
  } else {
    const payload = {...connectionPayload(), source_id: sourceId, name, tables, revision: draft.revision};
    result = await post('/publish', payload);
  }
  get('sourceDialog').close();
  get('sourceSearch').value = '';
  get('sourceStatus').value = '';
  setMessage('sourceMessage', '已发布「' + name + '」，共 ' + result.table_count + ' 张表。');
  await reloadInventory({keepMessage: true});
}

async function perform(control, label, handler) {
  if (busy) return;
  busy = true;
  const initial = control.textContent;
  const enabled = [...control.closest('form').querySelectorAll('button, input, select')]
    .filter(item => !item.disabled);
  enabled.forEach(item => { item.disabled = true; });
  control.textContent = label;
  get('sourceClose').disabled = true;
  setMessage('sourceDialogError', '');
  try { await handler(); }
  catch (error) { setMessage('sourceDialogError', error.message, true); }
  finally {
    busy = false;
    enabled.forEach(item => { item.disabled = false; });
    control.textContent = initial;
    get('sourceClose').disabled = false;
  }
}

async function initialize() {
  if (!await enterPage('source')) return;
  const add = get('sourceAdd');
  add.prepend(icon('database'));
  add.addEventListener('click', () => openWizard());
  get('sourceRefresh').addEventListener('click', () => reloadInventory());
  get('sourceSearch').addEventListener('input', renderInventory);
  get('sourceStatus').addEventListener('change', renderInventory);
  get('sourceClose').addEventListener('click', () => get('sourceDialog').close());
  get('sourceDialog').addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  get('sourceRoutes').replaceChildren(...routes.map(route => routeCard(route, () => openWizard(route.id))));
  await reloadInventory();
}

initialize();
