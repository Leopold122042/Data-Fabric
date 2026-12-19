import {enterPage, readable, currentAccess, allowed} from '/static/shared/access.js?v=0.1.104';
import {icon} from '/static/shared/icons.js';
import {notifyFieldChanges} from '/static/shared/field-change-updates.js?v=1';

const get = id => document.getElementById(id);
const endpoint = '/api/management/data-sources';
const statuses = {
  ready: '可连接',
  empty: '范围内无数据表',
  metadata: '仅目录',
  pending: '待配置',
  failed: '连接异常',
  running: '扫描中',
  partial: '有待处理项',
};
const kinds = {
  sqlite: 'SQLite', csv: 'CSV', json: 'JSON', local: '服务器文件', upload: '上传文件',
  xls: 'Excel', xlsx: 'Excel', parquet: 'Parquet', github: 'GitHub 文件',
  doris: 'Doris', openalex: 'OpenAlex', cloud: '云盘',
  synthetic: '演示数据', builtin: '内置来源', logical: '逻辑表',
  imaging: '远端影像目录',
  postgresql: 'PostgreSQL', mysql: 'MySQL / MariaDB', sqlserver: 'SQL Server', oracle: 'Oracle',
  s3: 'S3 / MinIO', sftp: 'SFTP', rest: '通用 REST API',
};
const routes = [
  {id: 'file', title: '本地文件', icon: 'file', description: '上传文件或读取服务器已有文件'},
  {id: 'external', title: '外部数据源', icon: 'database', description: '接入数据库、对象存储、API、云盘和 GitHub'},
];
const stepLabels = ['选择来源', '测试连接', '选表并预览', '发布到目录'];
const scanStates = {ready: '已完成', queued: '已排队', running: '扫描中', failed: '扫描失败', skipped: '已跳过', review: '待发布', partial: '部分完成'};
const scanInProgress = state => state === 'queued' || state === 'running';
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', dateStyle: 'medium', timeStyle: 'short',
});
let inventory = {};
let draft;
let busy = false;
let scanPoll;
let inventoryRequest = 0;
const queuedScans = new Set();
const scanDrafts = new Map();
const issuePages = new Map();
const formatViews = new Map();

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

function informScanResult(sourceId, state) {
  if (scanInProgress(state)) queuedScans.add(sourceId);
  else if (state !== 'failed' && state !== 'skipped') notifyFieldChanges();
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

function removeRegistration(path, version) {
  return request(path, {
    method: 'DELETE', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({expected_version: version}),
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

let category='';
const hints={'文档':'提取正文、表格、页码或段落位置，扫描页自动识别文字。','影像':'图片识别文字和尺寸，DICOM、NIfTI 提取影像元数据。','音视频':'音频按秒提取响度特征，视频按秒采样亮度与尺寸。','半结构化':'按记录展开字段，发布前核对层级和字段类型。','结构化':'数据库、工作簿、表格和科研数组元数据。'};
function renderInventory() {
  const items = inventory.items || [];
  const search = get('sourceSearch').value.trim().toLocaleLowerCase();
  const selection = get('sourceStatus').value;
  const groups=inventory.file_groups||{};
  const tabs=['',...Object.keys(groups)].map(k=>{
    const b=button((k||'全部')+' · '+items.filter(t=>!k||t.asset_group===k).length,()=>{category=k;renderInventory()});
    b.setAttribute('aria-pressed',String(k===category));
    if(k===category)b.classList.add('mf-button-primary');
    return b;
  });
  if(category&&inventory.can_upload)tabs.push(button('接入'+category+'文件',()=>openWizard('file')));
  get('assetGroups').replaceChildren(...tabs);
  get('assetHint').textContent=hints[category]||'';
  const matching = items.filter(item =>
    (!category || item.asset_group===category) &&
    (!selection || item.status === selection) &&
    [item.id, item.name, sourceKind(item)].some(value => String(value || '').toLocaleLowerCase().includes(search))
  );
  get('sourceListCount').textContent = search || selection || category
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
    title.append(element('strong', item.name || item.id), element('small', [item.id,item.asset_group,item.file_format?.toUpperCase()].filter(Boolean).join(' · ')));
    const current = statuses[item.status] ? item.status : 'pending';
    const status = element('td');
    status.append(element('span', statuses[current], 'source-status source-status-' + current));
    const time = element('td', describeDate(item.last_scan));
    time.className = 'source-time';
    const note = element('td', item.detail || '—', 'source-detail');
    if (item.imaging) note.append(imagingProgress(item));
    if (item.can_scan !== undefined || item.can_remove_tables || item.can_remove_source) {
      const actions = element('div', '', 'source-change-actions');
      if (item.can_scan) {
        const refresh = button('立即扫描', () => imagingAction(refresh, async () => {
          let result;
          try {
            result = await post('/' + encodeURIComponent(item.id) + '/scan', {});
          } catch (error) {
            await reloadInventory({keepMessage: true});
            throw error;
          }
          informScanResult(item.id, result.state);
          setMessage('sourceMessage', result.state==='review'?'发现来源变化，打开变更记录即可复核。'
            :result.state==='queued'?'已加入扫描队列。':'扫描已完成。');
          await reloadInventory({keepMessage: true});
        }));
        actions.append(refresh);
      }
      if (item.can_scan !== undefined) {
        const changes = button('变更记录', () => imagingAction(changes, () => openSourceChanges(item)));
        actions.append(changes);
      }
      if (item.can_remove_tables) {
        actions.append(button('管理数据表', () => openSourceTables(item.id)));
      }
      if (item.can_remove_source) {
        const remove = button('移除数据源', () => {
          const name = item.name || item.id;
          if (!confirm('移除数据源「' + name + '」？平台将移除该来源的全部接入表并停止扫描。此操作仅处理平台内的接入登记。')) return;
          return imagingAction(remove, async () => {
            try {
              await removeRegistration('/' + encodeURIComponent(item.id), item.version);
            } catch (error) {
              await reloadInventory({keepMessage: true});
              throw error;
            }
            setMessage('sourceMessage', '已移除数据源「' + name + '」。');
            await reloadInventory({keepMessage: true});
          });
        });
        actions.append(remove);
      }
      note.append(actions);
    } else if (item.managed) {
      const refresh = button('立即扫描', () => imagingAction(refresh, async () => {
        try {
          await post('/connectors/' + encodeURIComponent(item.id) + '/refresh', {});
        } catch (error) {
          await reloadInventory({keepMessage: true});
          throw error;
        }
        notifyFieldChanges();
        setMessage('sourceMessage', '已刷新「' + item.name + '」');
        await reloadInventory({keepMessage: true});
      }));
      note.append(refresh);
    }
    row.append(title, element('td', sourceKind(item)), status, element('td', String(item.table_count ?? '—')), time, note);
    return row;
  }));
}

function openSourceTables(initialSourceId = '') {
  const sources = (inventory.items || []).filter(source => source.can_remove_tables);
  if (!sources.length) return;
  const dialog = element('dialog', '', 'source-dialog');
  dialog.setAttribute('aria-label', '管理接入表');
  const title = element('header', '', 'source-dialog-heading');
  const close = button('关闭', () => dialog.close());
  title.append(element('h2', '管理接入表'), close);
  const body = element('div', '', 'source-stage source-table-manager');
  const filters = element('div', '', 'source-table-manager-filters');
  const chooseSource = element('select');
  chooseSource.setAttribute('aria-label', '数据源');
  const placeholder = element('option', '请选择数据源');
  placeholder.value = '';
  chooseSource.append(placeholder, ...sources.map(source => {
    const option = element('option', (source.name || source.id) + ' · ' + sourceKind(source));
    option.value = source.id;
    return option;
  }));
  chooseSource.value = sources.some(source => source.id === initialSourceId) ? initialSourceId : '';
  const search = element('input');
  search.type = 'search';
  search.placeholder = '搜索表名';
  search.setAttribute('aria-label', '搜索表名');
  filters.append(chooseSource, search);
  const feedback = element('p', '', 'source-form-note');
  feedback.setAttribute('role', 'status');
  const list = element('ul', '', 'source-managed-tables');
  body.append(filters, feedback, list);
  dialog.append(title, body);
  dialog.addEventListener('close', () => dialog.remove(), {once: true});
  get('sourcesWorkspace').append(dialog);

  let tables = [];
  let pending = false;
  function setBusy(value) {
    pending = value;
    chooseSource.disabled = value;
    search.disabled = value || !chooseSource.value;
    list.setAttribute('aria-busy', String(value));
    for (const control of list.querySelectorAll('button')) control.disabled = value;
  }

  function renderTables() {
    const term = search.value.trim().toLocaleLowerCase();
    const results = tables.filter(table => [table.label, table.name].some(value =>
      String(value || '').toLocaleLowerCase().includes(term)));
    list.replaceChildren(...results.map(table => {
      const name = table.label || table.name;
      const entry = element('li', '', 'source-preview-table source-managed-table');
      const description = element('span', '', 'source-managed-table-name');
      description.append(element('strong', name));
      if (name !== table.name) description.append(element('small', table.name, 'source-form-note'));
      const remove = button('移除', async () => {
        if (!confirm('将「' + name + '」从平台目录移除？这项操作只影响平台目录。引用此表的查询、逻辑表和服务可能需要调整。')) return;
        feedback.textContent = '';
        const path = '/' + encodeURIComponent(chooseSource.value) + '/tables';
        setBusy(true);
        try {
          await removeRegistration(path + '/' + encodeURIComponent(table.id), table.version);
          tables = tables.filter(item => item.id !== table.id);
          renderTables();
          const message = '已移除「' + name + '」。';
          setMessage('sourceMessage', message);
          feedback.textContent = message;
          await reloadInventory({keepMessage: true});
        } catch (error) {
          feedback.textContent = error.message;
        } finally {
          try {
            await loadTables();
            if (dialog.open) close.focus();
          } catch {
            feedback.textContent += ' 数据表列表暂时无法刷新。';
          }
          setBusy(false);
        }
      });
      remove.disabled = pending;
      remove.setAttribute('aria-label', '移除 ' + name);
      entry.append(description, remove);
      return entry;
    }));
    if (!results.length) list.append(element('li', tables.length ? '没有匹配的表。' : '该数据源暂无已接入的表。', 'source-form-note'));
  }

  async function loadTables() {
    const {items} = await request('/' + encodeURIComponent(chooseSource.value) + '/tables');
    tables = items;
    renderTables();
  }

  async function selectSource() {
    tables = [];
    search.value = '';
    list.replaceChildren();
    if (!chooseSource.value) {
      search.disabled = true;
      feedback.textContent = '';
      return;
    }
    setBusy(true);
    feedback.textContent = '正在读取接入表…';
    try {
      await loadTables();
      feedback.textContent = '';
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      setBusy(false);
    }
  }

  dialog.showModal();
  chooseSource.addEventListener('change', selectSource);
  search.addEventListener('input', renderTables);
  return selectSource();
}

function quantity(value) {
  return Number(value || 0).toLocaleString('zh-CN');
}

const changedAttributes = {type:'类型', unit:'单位', description:'业务定义', key:'主键'};

function describeSourceChange(change) {
  const item = element('section', '', 'source-change-table');
  item.append(element('strong', change.label || change.table));
  if (change.kind==='added_table' || change.kind==='removed_table') {
    item.append(element('p', change.kind==='added_table'?'新增数据表':'来源移除数据表'));
  }
  if (change.table_renamed) {
    item.append(element('p', '表名 ' + change.table_renamed.before + ' → ' + change.table_renamed.after));
  }
  if (change.rows) {
    const row = change.rows;
    const count = row.mode==='count'?'记录总数变化 '+(row.difference>0?'+':'')+row.difference
      :'新增 '+quantity(row.added)+' · 移除 '+quantity(row.removed)
        +(row.modified===null?' · 按整行比对': ' · 修改 '+quantity(row.modified));
    item.append(element('p',count));
  }
  if (change.fields.length) {
    const fields = element('ul');
    for (const field of change.fields) {
      const message = field.kinds.map(kind=>{
        if (kind==='added') return '新增字段';
        if (kind==='removed') return '移除字段';
        if (kind==='renamed') return '字段改名 ' + field.before_name + ' → ' + field.name;
        const show = value => kind==='key'?(value?'是':'否'):(value||'未登记');
        return changedAttributes[kind]+' '+show(field.before?.[kind])+' → '+show(field.after?.[kind]);
      }).join(' · ');
      fields.append(element('li',field.name+' · '+message));
    }
    item.append(fields);
  }
  return item;
}

async function openSourceChanges(item) {
  const path = '/'+encodeURIComponent(item.id);
  const dialog = element('dialog', '', 'source-dialog source-changes-dialog');
  dialog.setAttribute('aria-label',item.name+'变更记录');
  const title = element('header', '', 'source-dialog-heading');
  title.append(element('h2',item.name+' · 变更记录'),button('关闭',()=>dialog.close()));
  const body = element('div','','source-stage source-changes-body');
  const feedback = element('p');
  feedback.setAttribute('role','status');
  dialog.append(title,feedback,body);
  dialog.addEventListener('close',()=>dialog.remove(),{once:true});
  get('sourcesWorkspace').append(dialog);
  const run = async (control, callback) => {
    control.disabled = true;
    feedback.textContent = '';
    try { await callback(); }
    catch (error) { feedback.textContent=error.message; }
    finally { control.disabled=false; }
  };

  async function load() {
    const result = await request(path+'/changes');
    body.replaceChildren();
    const top = element('div','','source-change-actions');
    if (item.can_scan) {
      const scan = button('立即扫描',()=>run(scan,async()=>{
        const result = await post(path+'/scan',{});
        informScanResult(item.id, result.state);
        await load();
        feedback.textContent=result.state==='review'?'来源版本等待复核。'
          :result.state==='queued'?'已加入扫描队列。':'扫描已完成。';
        await reloadInventory({keepMessage:true});
      }));
      top.append(scan);
    }
    if (item.can_configure_scan) {
      const interval=element('input');
      interval.type='number';
      interval.min='0';
      interval.max='10080';
      interval.value=result.refresh_minutes;
      const save=button('保存间隔',()=>run(save,async()=>{
        if (!interval.value.trim() || !interval.reportValidity()) throw Error('请填写有效的分钟数。');
        await post(path+'/scan-settings',{minutes:Number(interval.value)});
        await load();
        feedback.textContent='自动扫描间隔已保存。';
      }));
      top.append(labeledInput('自动扫描间隔（分钟）',interval,'0 表示手动扫描'),save);
    }
    body.append(top);
    if (result.pending) {
      const pending=result.pending;
      const review = element('section','','source-change-table');
      review.append(element('h3','新版本待复核'),element('p','当前查询可继续使用已发布版本。核对下方差异后再处理。'));
      for (const change of pending.changes) review.append(describeSourceChange(change));
      const controls=element('div','','source-change-actions');
      for (const [decision,label] of [['normalize','换算到原单位并发布'],['publish','确认原样发布']]) {
        if (decision==='normalize' && !result.can_normalize) continue;
        const apply=button(label,()=>run(apply,async()=>{
          if (!confirm('确认'+label+'？')) return;
          await post(path+'/changes/review',{decision,digest:pending.digest});
          notifyFieldChanges();
          await load();
          feedback.textContent='已发布来源版本，变更记录保留处理结果。';
          await reloadInventory({keepMessage:true});
        }));
        controls.append(apply);
      }
      review.append(controls);
      body.append(review);
    }
    if (!result.items.length) body.append(element('p','暂无变化记录。首次成功扫描用作基线。'));
    for (const entry of result.items) {
      const event=element('details','','source-change-event');
      const state={pending:'发现待复核版本',reviewed:'已审核发布',published:'发现变化并更新',removed:'管理员移除表'}[entry.state] || entry.state;
      event.append(element('summary',describeDate(entry.detected_at)+' · '+state));
      if (entry.digest) event.append(element('p','内容指纹 '+entry.digest));
      if (entry.commit) event.append(actionLink('查看 GitHub 提交',entry.commit,'mf-button'));
      if (entry.origin) event.append(actionLink('打开 GitHub 来源文件',entry.origin,'mf-button'));
      for (const change of entry.changes) event.append(describeSourceChange(change));
      for (const rule of entry.rules) event.append(element('p',rule.field+' · '+rule.from+' → '+rule.to));
      if (entry.impact.length) {
        event.append(element('strong','受影响的下游'));
        for (const target of entry.impact) {
          const href=target.kind==='logical_table'?'/static/platform/resources.html?logical_table='+encodeURIComponent(target.id)
            :target.kind==='service'?'/static/management/services.html?selected='+encodeURIComponent(target.id)
            :'/static/execution/index.html?tab=view&selected='+encodeURIComponent(target.id);
          event.append(actionLink(target.name,href,'mf-button'));
        }
      }
      body.append(event);
    }
  }
  try { await load(); dialog.showModal(); }
  catch (error) { dialog.remove(); throw error; }
}

async function imagingAction(control, action, errorTarget = 'sourceMessage') {
  control.disabled = true;
  try {
    await action();
  } catch (error) {
    setMessage(errorTarget, error.message, true);
  } finally {
    control.disabled = false;
  }
}

function imagingFormats(item) {
  const details = element('details');
  const content = element('div', '', 'imaging-formats');
  const labels = ['格式', '已发现', '已读取', '系统附属', '仅清单', '失败', '待处理'];
  const numbers = ['total', 'read', 'auxiliary', 'inventory_only', 'failed', 'pending'];
  const path = '/imaging/' + encodeURIComponent(item.id) + '/formats';

  function render(result) {
    const refresh = button('刷新统计', () => imagingAction(refresh, fetchFormats));
    if (!result.items.length) {
      content.replaceChildren(element('p', '扫描盘点文件后会显示格式统计。'), refresh);
      return;
    }
    const table = element('table');
    const heading = table.createTHead().insertRow();
    for (const label of labels) {
      const column = element('th', label);
      column.scope = 'col';
      heading.append(column);
    }
    const body = table.createTBody();
    for (const format of result.items) {
      const row = body.insertRow();
      row.append(element('th', format.format));
      row.firstChild.scope = 'row';
      for (const key of numbers) row.append(element('td', quantity(format[key])));
    }
    content.replaceChildren(table);
    if (result.archives.length) {
      const members = result.archives.map(row => row.format + ' ' + quantity(row.total) + ' 个');
      content.append(element('p', 'ZIP 内部文件 · ' + members.join(' · ')));
    }
    content.append(refresh);
  }

  async function fetchFormats() {
    const result = await request(path);
    if (!details.open || !details.isConnected) return;
    formatViews.set(item.id, result);
    render(result);
  }

  details.append(element('summary', '格式统计'), content);
  const previous = formatViews.get(item.id);
  if (previous) {
    details.open = true;
    render(previous);
  }
  details.addEventListener('toggle', () => {
    if (!details.open) {
      formatViews.delete(item.id);
    } else if (!formatViews.has(item.id)) {
      content.textContent = '正在读取格式统计…';
      fetchFormats().catch(error => { content.textContent = error.message; });
    }
  });
  return details;
}

function imagingProgress(item) {
  const state = item.imaging;
  const source = encodeURIComponent(item.id);
  const area = element('div', '', 'imaging-progress');
  const stages = {inventory: '盘点全部目录', metadata: '读取文件记录', catalog: '发布逻辑表与定义', complete: '目录核对完成'};
  if (state.stage) area.append(element('small', (stages[state.stage] || state.stage) + ' · 已发现 '
      + quantity(state.discovered) + ' · 已处理 ' + quantity(state.processed) + ' · 失败 '
      + quantity(state.failed) + ' · 仅清单 ' + quantity(state.inventory_only)
      + ' · 系统附属 ' + quantity(state.auxiliary)));
  const controls = element('div', '', 'imaging-controls');
  const daily = makeInput('time', scanDrafts.get(item.id) || state.daily_time, value => scanDrafts.set(item.id, value));
  daily.setAttribute('aria-label', '每日扫描时间（北京时间）');
  const scan = button('立即扫描', () => imagingAction(scan, async () => {
    issuePages.delete(item.id);
    formatViews.delete(item.id);
    await post('/imaging/' + source + '/scan', {});
    informScanResult(item.id, 'queued');
    await reloadInventory({keepMessage: true});
  }));
  scan.disabled = ['queued','running'].includes(state.phase);
  const save = button('保存时间', () => imagingAction(save, async () => {
    await post('/imaging/' + source + '/schedule', {daily_time: daily.value});
    scanDrafts.delete(item.id);
    setMessage('sourceMessage', '已保存每日扫描时间（北京时间）。');
    await reloadInventory({keepMessage: true});
  }));
  controls.append(scan, element('small', '每日扫描（北京）'), daily, save);
  area.append(controls, imagingFormats(item));
  if (state.issue_count) {
    const issues = element('details');
    issues.append(element('summary', '扫描问题 ' + quantity(state.issue_count)));
    const content = element('div', '', 'imaging-issues');
    const page = issuePages.get(item.id);
    async function readPage(offset) {
      const answer = await request('/imaging/' + source + '/issues?offset=' + offset);
      const selected = {offset, items: answer.items};
      issuePages.set(item.id, selected);
      renderPage(selected);
    }
    function renderPage(selected) {
      const rows = selected.items.map(row => element('li', row.path + ' · ' + row.reason));
      const list = element('ul');
      list.append(...rows);
      const paging = element('div', '', 'imaging-controls');
      const prev = button('上一页', () => imagingAction(prev, () => readPage(Math.max(selected.offset - 50, 0))));
      const next = button('下一页', () => imagingAction(next, () => readPage(selected.offset + 50)));
      prev.disabled = !selected.offset;
      next.disabled = selected.offset + selected.items.length >= state.issue_count;
      paging.append(prev, next);
      content.replaceChildren(list, paging);
    }
    if (page) {
      issues.open = true;
      renderPage(page);
    }
    issues.addEventListener('toggle', () => {
      if (issues.open && !issuePages.has(item.id)){
        readPage(0).catch(error => {content.textContent = error.message;});
      } else if (!issues.open) {
        issuePages.delete(item.id);
      }
    });
    issues.append(content);
    area.append(issues);
  }
  return area;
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
  clearTimeout(scanPoll);
  const generation = ++inventoryRequest;
  const refresh = get('sourceRefresh');
  refresh.disabled = true;
  if (!keepMessage) setMessage('sourceMessage', '');
  try {
    const next = await request();
    if (generation !== inventoryRequest) return;
    inventory = next;
    if (inventory.can_manage_imaging) refreshDirectories();
    let completed = false;
    for (const item of inventory.items || []) {
      const phase = item.imaging?.phase;
      if (!queuedScans.has(item.id) || !phase || scanInProgress(phase)) continue;
      queuedScans.delete(item.id);
      completed ||= phase === 'ready' || phase === 'partial';
    }
    if (completed) notifyFieldChanges();
    renderMetrics(inventory.items || []);
    renderInventory();
    get('sourceFilters').hidden = false;
    get('sourceCatalogLink').hidden = !readable('object');
    get('sourceAdd').hidden = !inventory.can_create;
    get('checkUserChanges').hidden = !inventory.can_check_user_changes;
    get('manageSourceTables').hidden = !inventory.items?.some(source => source.can_remove_tables);
    get('sourceRoutesPanel').hidden = !inventory.can_create;
  } catch (error) {
    if (generation === inventoryRequest) {
      if (!inventory.items) get('sourceListCount').textContent = '暂时无法读取来源状态';
      const summary = keepMessage && get('sourceMessage').textContent;
      setMessage('sourceMessage', summary ? summary + ' 列表暂时无法刷新。' : error.message, true);
    }
  } finally {
    if (generation === inventoryRequest) {
      refresh.disabled = false;
      if (inventory.items?.some(item => scanInProgress(item.imaging?.phase))) {
        scanPoll = setTimeout(() => reloadInventory({keepMessage: true}), 5000);
      }
    }
  }
}

async function scanAllSources(control) {
  const detail = get('sourceScanResults');
  const label = control.textContent;
  control.textContent = '扫描中…';
  control.setAttribute('aria-busy', 'true');
  detail.hidden = true;
  setMessage('sourceMessage', '正在扫描全部已登记的数据源并检查字段变化…');
  try {
    const result = await post('/user-field-changes/check', {});
    const entries = result.results || [];
    const failed = entries.filter(item => item.state === 'failed').length;
    const skipped = entries.filter(item => item.state === 'skipped').length;
    const waiting = entries.filter(item => scanInProgress(item.state));
    for (const item of waiting) queuedScans.add(item.id);
    if (result.new_alerts || entries.some(item => ['ready', 'review', 'partial'].includes(item.state))) notifyFieldChanges();

    detail.querySelector('ul').replaceChildren(...entries.map(item => {
      const row = element('li', '', item.state === 'failed' ? 'scan-failed' : '');
      row.append(element('strong', (item.name || item.id) + ' · ' + (scanStates[item.state] || item.state)));
      if (item.error) row.append(element('small', item.error));
      return row;
    }));
    detail.open = failed > 0;
    detail.hidden = !entries.length;
    const summary = '已检查 ' + result.checked_sources + ' 个来源，新增 ' + result.new_alerts + ' 条用户页变化提醒。';
    setMessage('sourceMessage', summary + (waiting.length ? ' ' + waiting.length + ' 个来源将在后台继续扫描。' : '') +
      (skipped ? ' 已跳过 ' + skipped + ' 个来源。' : '') +
      (failed ? ' ' + failed + ' 个来源扫描失败，原因见下方。' : ''), failed > 0);
    await reloadInventory({keepMessage: true});
  } finally {
    control.textContent = label;
    control.removeAttribute('aria-busy');
  }
}

function openWizard(route = '') {
  draft = {step: 1, route: '', method: '', localMethod: inventory.can_upload ? 'upload' : 'server',
    externalMethod: inventory.can_manage_imaging ? 'connector' : 'cloud',
    connector: 'sqlite', path: '', githubPath: '', file: null, name: '', sourceId: '', tables: [], selected: new Set()};
  get('sourceDialog').showModal();
  if (route) selectRoute(route);
  else showStep(1);
}

function selectRoute(route) {
  draft.route = route;
  draft.method = route === 'external' ? draft.externalMethod : draft.localMethod;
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
  if (draft.route === 'file') return fileConnection();
  const view = element('div');
  const kind = element('select');
  const options = [['cloud', '云盘（WebDAV）'], ['github', 'GitHub 文件']];
  if (inventory.can_manage_imaging) options.push(['githubDir','GitHub 仓库或目录'],['cloudDir','云盘目录扫描'],['remoteDir','SFTP 或对象存储目录']);
  if (inventory.can_manage_imaging) options.unshift(['connector', '数据库、对象存储、SFTP 或 API']);
  for (const [value, label] of options) {
    const option = element('option', label);
    option.value = value;
    kind.append(option);
  }
  kind.id = 'sourceExternalKind';
  kind.value = draft.method;
  kind.addEventListener('change', () => {
    draft.method = draft.externalMethod = kind.value;
    showStep(2, {focus: false});
    get('sourceExternalKind').focus();
  });
  view.append(labeledInput('外部来源类型', kind));
  if (draft.method === 'connector') view.append(connectorConnection());
  else if (draft.method === 'cloud') view.append(cloudConnection());
  else if (draft.method.endsWith('Dir')) view.append(directoryForm(draft.method.slice(0,-3)));
  else view.append(fileConnection());
  return view;
}

function fileConnection() {
  const {method} = draft;
  const form = element('form');
  const github = method === 'github';
  form.append(stageHeading(github ? '连接 GitHub 文件' : '连接本地文件'));
  if (!github && inventory.can_upload) {
    const choices = element('fieldset', '', 'source-methods');
    choices.append(element('legend', '文件位置'));
    const locations = [['upload','上传文件'],['server','服务器已有文件']];
    if (inventory.can_manage_imaging) locations.push(['uploadDir','上传文件夹'],['batchDir','多文件'],['serverDir','服务器目录']);
    for (const [value, title] of locations) {
      const option = element('input');
      option.type = 'radio';
      option.name = 'file-method';
      option.checked = method === value;
      option.addEventListener('change', () => {
        draft.method = draft.localMethod = value;
        showStep(2, {focus: false});
        get('sourceStage').querySelector('input[type="radio"]:checked')?.focus();
      });
      const label = element('label');
      label.append(option, element('span', title));
      choices.append(label);
    }
    form.append(choices);
  }
  if (method.endsWith('Dir')) {
    form.onsubmit=e=>e.preventDefault();
    form.append(directoryForm(method.slice(0,-3)));
    return form;
  }
  if (method === 'upload') {
    if (!draft.picker) {
      const picker = element('input');
      picker.type = 'file';
      const groups=inventory.file_groups||{};
      picker.accept=(groups[category]||Object.values(groups).flat()).map(k=>'.'+k).join(',');
      picker.required = true;
      picker.addEventListener('change', () => { draft.file = picker.files[0] || null; });
      draft.picker = picker;
    }
    const picker = draft.picker;
    form.append(labeledInput('数据文件', picker, '支持 '+picker.accept+'，单个文件上限 20 MiB。'));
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
    const pathKey = github ? 'githubPath' : 'path';
    const path = makeInput(github ? 'url' : 'text', draft[pathKey], value => { draft[pathKey] = value; });
    path.placeholder = github ? 'https://github.com/组织/仓库/blob/分支/文件.csv' : '例如 imports/records.db';
    path.maxLength = github ? 2048 : 512;
    form.append(labeledInput(github ? '公开 GitHub 文件地址' : '相对路径', path, github
      ? '支持 GitHub 仓库文件链接或 raw 链接，单个文件上限 20 MiB。'
      : '相对于平台数据目录填写路径。'));
  }
  const {footer, submit} = sourceFormButtons('测试连接并发现表');
  form.append(footer);
  form.addEventListener('submit', event => {
    event.preventDefault();
    perform(submit, '正在发现表…', inspect);
  });
  return form;
}

function connectorConnection() {
  const form = element('form');
  form.append(stageHeading('配置外部来源', '填写连接地址、读取范围和只读凭据。发布时平台保存本次连接。'));
  const pick = element('select');
  const directOption = element('option', '新建端点');
  directOption.value = '__direct';
  pick.append(directOption);
  const inputs = element('div');
  form.append(labeledInput('接入端点', pick), inputs);
  const {footer, submit} = sourceFormButtons('测试连接并扫描');
  form.append(footer);
  const databasePorts = {postgresql:5432, mysql:3306, sqlserver:1433, oracle:1521};
  const choices = [...Object.keys(databasePorts), 's3', 'sftp', 'rest'];
  let endpoints = [];
  let localAccess = false;
  const controls = () => {
    const direct = pick.value === '__direct';
    const entry = endpoints.find(item => item.id === pick.value);
    if (direct && !draft.remote?.direct) {
      draft.remote = {direct:{kind:'', classification:'sensitive'}, scope:'', auth:'none', refresh_hours:24};
    } else if (!direct && entry && draft.remote?.endpoint !== entry.id) {
      draft.remote = {endpoint:entry.id, scope:'', auth:'none', refresh_hours:24};
    }
    const config = draft.remote;
    const endpoint = config.direct;
    const kind = direct ? endpoint.kind : entry.kind;
    draft.remoteKind = kind;
    draft.remoteName = direct ? kinds[kind] : entry.name;
    const select = (label, items, value, changed) => {
      const node = element('select');
      node.required = true;
      for (const [id, title] of items) {
        const option = element('option', title);
        option.value = id;
        node.append(option);
      }
      node.value = value;
      node.addEventListener('change', () => changed(node.value));
      inputs.append(labeledInput(label, node));
      return node;
    };
    const add = (label, key, {type = 'text', required = true, hint = '', target = config} = {}) => {
      const node = makeInput(type, String(target[key] ?? ''), value => { target[key] = type === 'number' ? Number(value) : value; });
      node.required = required;
      if (type === 'password') node.autocomplete = 'new-password';
      inputs.append(labeledInput(label, node, hint));
      return node;
    };
    inputs.replaceChildren();
    if (direct) {
      select('来源类型', [['','请选择类型'], ...choices.map(id => [id,kinds[id]])], kind, value => {
        config.direct = {kind:value, classification:endpoint.classification, port:databasePorts[value] || 22};
        config.scope = '';
        config.database = '';
        config.username = '';
        config.secret = '';
        controls();
        inputs.querySelector('select')?.focus();
      });
    }
    submit.disabled = !kind;
    if (!kind) return;
    const database = Object.hasOwn(databasePorts, kind);
    if (direct) {
      if (kind === 'rest' || kind === 's3') {
        const url = add(kind === 's3' ? 'S3 服务地址' : 'API 基础地址', 'url', {type:'url', target:endpoint});
        url.placeholder = kind === 's3' ? 'https://storage.example.org' : 'https://api.example.org/v1';
      } else {
        add('主机名或 IP', 'host', {target:endpoint});
        const port = add('连接端口', 'port', {type:'number', target:endpoint});
        port.min = 1;
        port.max = 65535;
        port.step = 1;
      }
      if (kind === 'sftp') {
        add('远端根目录', 'root', {target:endpoint, hint:'例如 /shared/data'});
        add('SFTP 主机 SHA256 指纹', 'fingerprint', {target:endpoint});
      }
      if (database && localAccess) {
        const tls = element('input');
        tls.type = 'checkbox';
        tls.checked = endpoint.tls === false;
        tls.addEventListener('change', () => { endpoint.tls = !tls.checked; });
        const label = element('label');
        label.append(tls, element('span', '连接本机无 TLS 的测试数据库'));
        inputs.append(label);
      }
      select('数据分类', [['sensitive','敏感数据'], ['health','医疗健康数据'], ['internal','内部非敏感数据']],
        endpoint.classification, value => { endpoint.classification = value; });
    }
    const scopeLabel = database ? 'Schema' : kind === 'rest' ? '相对接口路径' : '目录或对象前缀';
    if (database || kind === 's3') add(kind === 's3' ? '存储桶' : kind === 'oracle' ? '服务名' : '数据库', 'database');
    add(scopeLabel, 'scope', {required:database || kind === 'rest'});
    if (kind === 'rest') {
      select('鉴权方式', [['none','无鉴权'], ['bearer','Bearer 令牌'], ['api_key','API Key 请求头'], ['basic','HTTP Basic']],
        config.auth, value => {
          config.auth = value;
          config.secret = '';
          config.username = '';
          controls();
          inputs.querySelectorAll('select')[direct ? 2 : 0]?.focus();
        });
      if (['api_key','basic'].includes(config.auth)) add(config.auth === 'api_key' ? 'API Key 请求头名称' : '用户名', 'username');
      if (config.auth !== 'none') add('密码或令牌', 'secret', {type:'password'});
      add('记录所在 JSON 路径', 'records_path', {required:false, hint:'例如 data.items。接口直接返回数组时留空。'});
      add('下一页游标所在 JSON 路径', 'cursor_path', {required:false});
      add('请求的游标参数名', 'cursor_param', {required:false});
    } else {
      add(kind === 's3' ? 'Access Key ID' : '只读用户名', 'username');
      add(kind === 's3' ? 'Secret Access Key' : '密码', 'secret', {type:'password', required:!database});
    }
    const interval = add('自动刷新间隔（小时）', 'refresh_hours', {type:'number', hint:'0 表示手动刷新。'});
    interval.min = 0;
    interval.max = 168;
    interval.step = 1;
  };
  pick.addEventListener('change', controls);
  const savedEndpoint = draft.remote?.endpoint;
  if (!savedEndpoint) controls();
  else submit.disabled = true;
  request('/connectors').then(result => {
    if (!form.isConnected) return;
    endpoints = result.items;
    localAccess = result.local_access === true;
    for (const entry of endpoints) {
      const option = element('option', entry.name + ' · ' + (kinds[entry.kind] || entry.kind));
      option.value = entry.id;
      pick.append(option);
    }
    if (savedEndpoint && endpoints.some(entry => entry.id === savedEndpoint)) pick.value = savedEndpoint;
    controls();
  }).catch(() => { if (form.isConnected) controls(); });
  form.addEventListener('submit', event => {
    event.preventDefault();
    perform(submit, '正在扫描…', inspect);
  });
  return form;
}

function cloudConnection() {
  const view = element('div');
  view.append(stageHeading('连接云盘', '登录 WebDAV 后，选择目录并扫描需要接入的文件或工作表。'));
  const footer = element('div', '', 'source-stage-actions');
  footer.append(button('上一步', () => showStep(1)),
    actionLink('打开云盘接入', '/static/platform/connections.html?connect=1#extDiscoveryPanel', 'mf-button mf-button-primary'));
  view.append(footer);
  return view;
}

function connectionPayload() {
  if (draft.method === 'github') return {connector:'github', path:draft.githubPath.trim()};
  return {connector:draft.connector, path:draft.path.trim()};
}

async function inspect() {
  let result;
  if (draft.method === 'connector') {
    result = await post('/connectors/inspect', draft.remote);
    draft.skipped = result.ignored_objects || 0;
  } else if (draft.method === 'upload') {
    if (!draft.file || !draft.file.size) throw Error('请选择有内容的数据文件。');
    if (draft.file.size > 20 * 1024 * 1024) throw Error('请选择不超过 20 MiB 的文件。');
    result = await sendFile('/inspect-upload', {filename: draft.file.name});
  } else {
    const payload = connectionPayload();
    if (!payload.path) throw Error('请填写数据位置。');
    result = await post('/inspect', payload);
  }
  if (!Array.isArray(result.tables) || !result.tables.length) {
    throw Error('没有发现可接入的数据表，请检查数据文件。');
  }
  if (draft.method !== 'upload' && (typeof result.revision !== 'string' || !result.revision)) {
    throw Error('无法核对来源版本，请重新预览。');
  }
  const inspectedSource = draft.method === 'connector' ? (draft.remote.endpoint || JSON.stringify(draft.remote.direct))
    : draft.method === 'upload' ? draft.file : JSON.stringify(connectionPayload());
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
    let name = draft.method === 'connector' ? draft.remoteName : draft.method === 'upload' ? draft.file.name : draft.path;
    if (draft.method === 'github') name = new URL(draft.githubPath).pathname;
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
  if (draft.method === 'connector' && draft.skipped) view.append(element('p', `发现 ${draft.skipped} 个当前无法解析的文件。`, 'source-form-note'));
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
      const type = field.type || '未识别';
      const detail = field.inferred ? `${type} · 根据记录识别` : type;
      columns.append(element('dt', field.name), element('dd', detail));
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
  const hint = draft.method === 'connector' ? '发布后字段自动进入字段库。可以在资源目录查看和编辑定义。'
    : draft.mode === 'catalog' ? '发布后可在资源目录查看表结构。'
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
  if (draft.method==='github' || draft.method==='connector' && ['s3','sftp','rest'].includes(draft.remoteKind)) {
    const keep=element('input');
    keep.type='checkbox';
    keep.checked=!!draft.keepSnapshot;
    keep.onchange=()=>{draft.keepSnapshot=keep.checked;};
    const label=element('label');
    label.append(keep,element('span','保留已发布的数据副本，允许在源端临时不可用时回退'));
    form.append(label);
  }
  if (draft.method === 'connector' && draft.selected.size === draft.tables.length) {
    const all = element('input');
    all.type = 'checkbox';
    all.checked = draft.publishAll === true;
    all.addEventListener('change', () => { draft.publishAll = all.checked; });
    const label = element('label');
    label.append(all, element('span', '定期刷新时自动发布登记范围内新增的数据表'));
    form.append(label);
  }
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
  if (draft.method === 'connector') {
    result = await post('/connectors/publish', {...draft.remote, refresh_hours: Number(draft.remote.refresh_hours),
      source_id: sourceId, keep_snapshot:!!draft.keepSnapshot, name, tables, revision: draft.revision,
      publish_all: draft.publishAll === true && draft.selected.size === draft.tables.length});
  } else if (draft.method === 'upload') {
    const params = new URLSearchParams({filename: draft.file.name, source_id: sourceId, name});
    for (const table of tables) params.append('table', table);
    result = await sendFile('/publish-upload', params);
  } else {
    const payload = {...connectionPayload(), source_id: sourceId, keep_snapshot:!!draft.keepSnapshot, name, tables, revision: draft.revision};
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
  if(Number(currentAccess().principal?.level)===5&&allowed('relation.create')){
    const review = element('a', '关联待办', 'mf-button');
    review.href = '/static/management/catalog.html?relations=review';
    add.before(review);
  }
  add.prepend(icon('database'));
  add.addEventListener('click', () => openWizard());
  get('manageSourceTables').addEventListener('click', () => openSourceTables());
  get('sourceRefresh').addEventListener('click', () => reloadInventory());
  const check = get('checkUserChanges');
  check.addEventListener('click', () => imagingAction(check, () => scanAllSources(check)));
  get('sourceSearch').addEventListener('input', renderInventory);
  get('sourceStatus').addEventListener('change', renderInventory);
  get('sourceClose').addEventListener('click', () => get('sourceDialog').close());
  get('sourceDialog').addEventListener('cancel', event => { if (busy) event.preventDefault(); });
  await reloadInventory();
  get('sourceRoutes').replaceChildren(...routes.map(route => routeCard(route, () => openWizard(route.id))));
  const selected = new URLSearchParams(location.search).get('changes');
  const source = inventory.items?.find(item => item.id===selected && item.can_scan!==undefined);
  if (source) {
    try { await openSourceChanges(source); }
    catch (error) { setMessage('sourceMessage',error.message,true); }
  }
}

initialize();

let directoryTimer;
async function sendFiles(id,files,status) {
  let i=0;
  while (i<files.length) {
    const chunk=[];
    let bytes=0;
    while (i<files.length && chunk.length<200 && (!chunk.length || bytes+files[i].size<8*1024**2)) {
      const f=files[i++];
      bytes+=f.size;
      chunk.push(f);
    }
    const meta=new TextEncoder().encode(JSON.stringify(chunk.map(f=>[
      f.webkitRelativePath ? f.webkitRelativePath.split('/').slice(1).join('/') : f.name,f.size
    ])));
    const header=new DataView(new ArrayBuffer(4));
    header.setUint32(0,meta.length);
    await request('/directories/'+id+'/batch',{method:'POST',
      body:new Blob([header,meta,...chunk],{type:'application/octet-stream'})});
    status.textContent='已上传 '+i+' / '+files.length+'，请保持页面打开';
  }
}

function directoryForm(kind) {
  const box=element('div','', 'source-directory');
  const upload=['upload','batch'].includes(kind);
  const cfg={kind:upload?'upload':kind,minutes:0};
  const add=(key,title,placeholder='',type='text',parent=box)=>{
    const input=makeInput(type,'',value=>{cfg[key]=value;});
    input.required=false;
    input.placeholder=placeholder;
    parent.append(labeledInput(title,input));
    return input;
  };
  const name=add('name','数据源名称','输入便于识别的名称');
  let picker;
  if (upload) {
    picker=element('input');
    picker.type='file';
    picker.multiple=true;
    if (kind==='upload') picker.setAttribute('webkitdirectory','');
    picker.onchange=()=>{
      if (!name.value && picker.files.length) name.value=picker.files[0].webkitRelativePath?.split('/')[0]||'批量文件';
    };
    box.append(labeledInput(kind==='upload'?'选择整个文件夹':'选择多个文件',picker,'保留相对路径。上传后使用本次文件副本。'));
  } else {
    if (kind==='remote') {
      const select=element('select');
      box.append(labeledInput('已配置的 SFTP 或 S3 端点',select));
      request('/connectors').then(({items})=>{
        for (const item of items.filter(x=>['s3','sftp'].includes(x.kind))) select.add(new Option(item.name,item.id));
        select.onchange=()=>{cfg.endpoint=select.value;};
        select.onchange();
        if (!select.length) select.add(new Option('请先配置 SFTP 或 S3 接入端点',''));
      }).catch(e=>setMessage('sourceDialogError',e.message,true));
      add('database','存储桶（仅 S3）');
    }
    add('path',kind==='github'?'仓库或目录链接':'相对目录',kind==='github'?'https://github.com/组织/仓库/tree/main/目录':kind==='server'?'数据根目录下的子目录，例如 imports/project':'留空扫描授权根目录');
    if (kind==='github') add('ref','分支、标签或提交号（可选）','默认使用链接中的版本');
    if (['cloud','remote'].includes(kind)) {
      add('username','用户名或访问标识');
      add('secret','密码或访问密钥','','password');
    }
    const cycle=element('select');
    for (const [n,label] of [[0,'手动检查'],[15,'每 15 分钟'],[60,'每小时'],[360,'每 6 小时'],[1440,'每天']]) cycle.add(new Option(label,n));
    cycle.onchange=()=>{cfg.minutes=Number(cycle.value);};
    box.append(labeledInput('发布后检查更新',cycle));
  }
  const extra=element('details');
  extra.append(element('summary','扫描范围与文件规则'));
  for (const [key,title] of [['keep_snapshot','保留完整结构化数据副本，供连接中断时使用'],['recursive','包含子目录'],['archives','展开 ZIP 和 TAR（最多两层）'],['merge','合并同目录同结构的 CSV / TSV 分片（如 sales_part01），请确保口径、单位一致']]) {
    const input=element('input');
    input.type='checkbox';
    input.checked=cfg[key]=key==='recursive';
    input.onchange=()=>{cfg[key]=input.checked;};
    const label=element('label');
    label.append(input,document.createTextNode(title));
    extra.append(label);
  }
  add('include','只包含（可选）','例如 *.csv,*.xlsx','text',extra);
  add('exclude','排除（可选）','例如 tmp/*,*.bak','text',extra);
  box.append(extra,element('small','首次扫描后预览并确认发布。文档、图片等按路径建立文件索引。单文件最大 128 MiB，每次最多 10 万项、4 GiB。'));
  const status=element('p');
  const submit=button('测试连接并扫描',async()=>{
    submit.disabled=true;
    try {
      cfg.name=name.value.trim();
      const files=picker?Array.from(picker.files):[];
      if (picker && !files.length) throw Error('请选择要上传的文件或目录');
      if (files.length>100000 || files.some(f=>f.size>128*1024**2) || files.reduce((n,f)=>n+f.size,0)>4*1024**3) throw Error('上传超过限制，请按子目录拆分');
      const job=await post('/directories',cfg);
      if (picker) await sendFiles(job.id,files,status);
      await post('/directories/'+job.id+'/scan',picker?{expected:files.length}:{});
      get('sourceDialog').close();
      await refreshDirectories();
      get('directoryJobs').scrollIntoView({block:'start'});
    } catch(e) {status.textContent=e.message;refreshDirectories();}
    finally {submit.disabled=false;}
  },'mf-button mf-button-primary');
  box.append(status,button('上一步',()=>showStep(1)),submit);
  return box;
}

async function refreshDirectories() {
  clearTimeout(directoryTimer);
  const box=get('directoryJobs');
  try {
    const {items}=await request('/directories');
    const nodes=[];
    for (const s of items) {
      const card=element('details','','source-directory');
      card.id='job_'+s.id;
      card.open=get(card.id)?.open ?? s.phase!=='已发布';
      card.append(element('summary',s.name+' · '+s.phase+' · '+(s.files??s.uploaded)+' 个文件'));
      if (s.message || s.current) card.append(element('p',s.message||s.current));
      if (s.bytes!=null) card.append(element('p',[(s.bytes/1048576).toFixed(2)+' MiB', '异常 '+s.errors, '变动 '+(s.changed??0),'移除 '+(s.removed??0),'移动 '+(s.moved??0)].join(' · ')));
      if (s.tables?.length) {
        const list=element('details');
        list.append(element('summary','查看 '+s.tables.length+' 张逻辑表和文件异常'));
        for (const t of s.tables) list.append(element('div',t.name+' · '+t.rows+' 行'));
        for (const [key,state] of s.issues) list.append(element('div',state+' · '+key));
        if (s.errors>20) list.append(element('p','仅列出前 20 项，完整状态见目录文件索引'));
        card.append(list);
      }
      if (['待发布','已发布'].includes(s.phase)) {
        const files=element('details');
        files.hidden=true;
        const load=async(offset,issues)=>{
          try {
            const page=await request('/directories/'+s.id+'/files?offset='+offset+'&issues='+issues);
            files.replaceChildren(element('summary','文件清单 · 第 '+(offset/100+1)+' 页'));
            for (const [key,size,state] of page.items) files.append(element('div',key+' · '+size+' B · '+state));
            if (offset) files.append(button('上一页',()=>load(offset-100,issues)));
            if (page.more) files.append(button('下一页',()=>load(offset+100,issues)));
            files.hidden=false;
            files.open=true;
          } catch(e) {setMessage('sourceMessage',e.message,true);}
        };
        card.append(button('浏览文件',()=>load(0,false)));
        if (s.errors) card.append(button('查看全部异常',()=>load(0,true)));
        card.append(files);
      }
      const op=(key,title)=>card.append(button(title,async e=>{
        if (key==='cancel' && !confirm('停止本次扫描或移除未发布任务？已发布版本会保留。')) return;
        e.currentTarget.disabled=true;
        try {await post('/directories/'+s.id+'/'+key,{});await reloadInventory();}
        catch(err) {setMessage('sourceMessage',err.message,true);refreshDirectories();}
      }));
      if (s.phase==='待发布') op('publish',s.published?'确认替换已发布版本':'确认发布到目录');
      if (s.phase==='扫描中') op('pause','暂停');
      else if (s.phase==='已暂停') op('resume','继续');
      else if (s.phase!=='待上传') op('scan','重新扫描');
      if (s.phase!=='已发布') op('cancel',s.phase==='扫描中'?'停止扫描':'取消任务');
      nodes.push(card);
    }
    box.replaceChildren(...nodes);
    if (items.some(s=>s.phase==='扫描中')) directoryTimer=setTimeout(refreshDirectories,1800);
  } catch(e) {box.textContent='目录任务加载失败 · '+e.message;}
}
