import {watchFieldChanges} from '/static/shared/field-change-updates.js?v=1';
import {fieldEvidence, mountMetadataNetwork, mountFullscreen} from './metadata-network.js?v=4';
import {semanticRelations} from './field-semantics.js?v=1';

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[char]));

const sourceNames = {
  his: '医院 HIS', lis: '检验 LIS', pacs: '影像 PACS', iot: '监护 IoT', emr: '电子病历 EMR',
  'SRC-CLINICAL-OPERATIONS': '临床运营主题库', 'doris-nju': '南大医疗 Doris', openalex: 'OpenAlex 文献'
};
const sourceOrder = Object.keys(sourceNames);
const relationLabels = {
  semantic: '语义相关',
  confirmed: '已确认关联',
  reference: '已登记参照',
  candidate: '语义候选',
  overlap: '同名候选'
};
const openalexLabels = {
  openalex_works: '论文', openalex_authors: '作者', openalex_institutions: '研究机构',
  openalex_sources: '出版来源', openalex_authorships: '论文署名', openalex_topics: '论文主题',
  openalex_references: '引用关系', openalex_yearly: '年度统计'
};
function sourceLabel(table) {
  return table.source_label || (Object.hasOwn(sourceNames, table.source) ? sourceNames[table.source] : table.source || '未登记来源');
}
const sessions = new WeakMap();
const graphLoads = new WeakMap();
const changeLabels = {added: '新增', removed: '已移除', renamed: '字段改名', type_changed: '类型变更', definition_changed: '字段口径变更'};
const historyWindow = 7 * 24 * 60 * 60 * 1000;
const changeDate = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
});

async function readGraphJSON(path, signal) {
  const response = await fetch(path, {
    credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}, signal
  });
  if (!response.ok) throw new Error('目录接口返回 ' + response.status);
  return response.json();
}

function changeLabel(field) {
  if (!field) return '';
  const label = field.pending_review && field.kind === 'removed' ? '移除' : changeLabels[field.kind];
  return field.pending_review ? '待发布 · ' + label : label;
}
export async function renderKnowledgeGraph(host) {
  if (!host) return;
  const previous = sessions.get(host);
  graphLoads.get(host)?.abort();
  const load = new AbortController();
  graphLoads.set(host, load);
  if (!previous) host.innerHTML = '<div class="kg-loading" role="status">正在载入图谱…</div>';

  try {
    const catalog = await readGraphJSON('/api/portal/catalog?include_relations=true', load.signal);
    if (load.signal.aborted) return false;
    if (!globalThis.d3) throw new Error('图谱组件加载失败，请刷新页面');
    const session = {controller: new AbortController(), view: previous?.readView?.()};
    const catalogTables = catalog.tables || [];
    const tables = catalogTables.map(table => {
      const shortName = (table.physical_name || table.name).replace(/^cdm\./, '').split('(')[0];
      const alias = table.source === 'openalex' && Object.hasOwn(openalexLabels, table.name) && openalexLabels[table.name];
      const display = table.label && table.label !== table.name ? table.label : alias || shortName;
      return {...table, shortName, display,
        fieldsById: new Map(table.fields.map(field => [field.id, field]))};
    }).sort((a, b) => sourceRank(a.source) - sourceRank(b.source)
      || String(a.source).localeCompare(String(b.source)) || a.name.localeCompare(b.name, 'zh-CN'));
    const tableMap = new Map(tables.map((table, index) => [table.id, {...table, index}]));
    const relations = (catalog.relations || []).map(relation => ({
      ...relation,
      members: relation.members.flatMap(member => {
        const table = tableMap.get(member.table_id);
        const field = table?.fieldsById.get(member.field_id);
        return field ? [{table, field}] : [];
      })
    })).filter(relation => new Set(relation.members.map(member => member.table.id)).size > 1);
    previous?.controller.abort();
    previous?.observer?.disconnect();
    sessions.set(host, session);
    mountGraph(host, session, [...tableMap.values()], relations, catalog.field_changes);
  } catch (error) {
    if (load.signal.aborted) return false;
    if (previous && !previous.controller.signal.aborted) return false;
    host.innerHTML = `<section class="kg-error" role="alert"><p>无法读取字段图谱</p><small>${esc(error.message)}</small>
      <button type="button" class="kg-retry">重试</button></section>`;
    host.querySelector('.kg-retry').addEventListener('click', () => renderKnowledgeGraph(host), {once: true});
    return false;
  } finally {
    if (graphLoads.get(host) === load) graphLoads.delete(host);
  }
  return true;
}

function sourceRank(source) {
  const index = sourceOrder.indexOf(source);
  return index < 0 ? sourceOrder.length : index;
}

function mountGraph(host, session, tables, relations, changes = []) {
  const preferred = tables.find(table => table.source === 'his' && table.shortName === 'patient');
  const linked = new URLSearchParams(location.search);
  const view = session.view;
  const selectedTable = tables.find(table => table.id === (view ? view.tableId : linked.get('table')));
  const semantic = semanticRelations(tables, relations);
  const state = {table: selectedTable || preferred || tables[0],
    fieldId: selectedTable?.fieldsById.has(view?.fieldId) ? view.fieldId : null,
    mode: selectedTable ? (view?.mode || 'focus') : 'network',
    networkView: view?.networkView, search: '', source: '', filter: view?.filter || 'all',
    details: view?.details ?? true, paused: false,
    changeId: selectedTable ? (view ? view.changeId : linked.get('change')) : null};
  const sources = new Map(tables.map(table => [table.source, sourceLabel(table)]));
  host.innerHTML = `<section class="kg-panel kg-is-network" aria-label="数据世界">
    <header class="kg-heading">
      <div><h1>数据世界</h1><p class="kg-instructions"></p></div>
      <dl class="kg-metrics">
        <div><dt>数据来源</dt><dd>${sources.size}</dd></div>
        <div><dt>逻辑表</dt><dd>${tables.length}</dd></div>
        <div><dt>字段</dt><dd>${tables.reduce((sum, t) => sum + t.fields.length, 0)}</dd></div>
        <div><dt>目录关系</dt><dd>${relations.length}</dd></div><div><dt>语义关联</dt><dd>${semantic.length}</dd></div>
      </dl>
    </header>
    <div class="kg-window">
      <div class="kg-toolbar">
        <div class="kg-modes" role="group" aria-label="图谱视图">
          <button type="button" data-graph-mode="network" data-press-feedback="mode"><span class="qj-hover-label">元数据图谱</span></button>
          <button type="button" data-graph-mode="focus" data-press-feedback="mode" ${tables.length ? '' : 'disabled'}><span class="qj-hover-label">字段探索</span></button>
        </div>
        <label class="kg-input-label kg-source-picker"><span>来源</span><select class="kg-search" data-graph-source>
          <option value="">全部来源</option>${[...sources].map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join('')}
        </select></label>
        <label class="kg-input-label kg-table-picker"><span>当前表</span><select class="kg-search" data-graph-table>
          ${tables.map(t => `<option value="${t.index}">${esc(t.display)} · ${esc(sourceLabel(t))}</option>`).join('')}
        </select></label>
        <label class="kg-input-label kg-relation-filter"><span>连线</span><select class="kg-search" data-graph-filter>
          <option value="all">全部关系</option>
          <option value="semantic">仅语义关联</option><option value="catalog">仅目录关系</option>
          <option value="registered">已确认与已登记</option>
          <option value="candidates">同名与语义候选</option>
        </select></label>
        <label class="kg-search-box"><i aria-hidden="true"></i><input class="kg-search" aria-label="查找表名、字段或来源" data-graph-search type="search" placeholder="查找表、字段或来源"></label>
        <button type="button" class="kg-command" data-graph-details data-press-feedback aria-controls="kg-fields"><span class="qj-hover-label">字段详情</span></button>
        <button type="button" class="kg-motion" data-graph-motion data-press-feedback aria-pressed="false" aria-label="暂停图谱动效" title="暂停图谱动效"><i aria-hidden="true"></i></button>
        <button type="button" class="mn-full" aria-pressed="false"><svg width="16" height="16" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 8V2H8 M12 2H18V8 M18 12V18H12 M8 18H2V12" fill="none" stroke="currentColor" stroke-width="1.8"/></svg><span>全屏</span></button>
      </div>
      <div class="kg-layout">
      <div class="mn-stage mn-overview" hidden></div><div class="mn-stage mn-focus" hidden></div>
      <aside id="kg-fields" class="kg-inspector" aria-label="字段与关联详情" hidden></aside></div>
      <footer class="kg-footer"><div class="kg-legend"></div><p class="kg-counts" role="status"></p></footer>
    </div>
  </section>`;

  const {signal} = session.controller;
  const panel = host.querySelector('.kg-panel');
  const aside = panel.querySelector('.kg-inspector');
  const search = panel.querySelector('[data-graph-search]');
  const sourceSelect = panel.querySelector('[data-graph-source]');
  const tablePicker = panel.querySelector('[data-graph-table]');
  const relationFilter = panel.querySelector('[data-graph-filter]');
  const detailsButton = panel.querySelector('[data-graph-details]');
  const motionButton = panel.querySelector('[data-graph-motion]');
  const viewport = host.closest('#main');
  const viewportHeight = () => viewport?.clientHeight ?? document.documentElement.clientHeight;
  const networkOptions = {
    panel, tables, relations: [...relations, ...semantic], sources, relationLabels, search, signal, esc,
    explore(table, fieldId) {
      selectTable(table, fieldId);
      state.details = true;
      draw(0);
      panel.querySelector('[data-graph-mode="network"]').focus({preventScroll: true});
    }
  };
  const network = mountMetadataNetwork({...networkOptions,
    stage: panel.querySelector('.mn-overview'), selection: view?.selection});
  const fieldNetwork = mountMetadataNetwork({...networkOptions,
    stage: panel.querySelector('.mn-focus'),
    onFocus(table, fieldId) {
      if (table.id !== state.table.id) selectTable(table, fieldId);
      else {
        state.fieldId = fieldId;
        setFilters({source: state.source});
      }
      state.details = true;
      draw();
      aside.scrollTop = 0;
    }
  });
  const fullscreen = mountFullscreen(panel, signal, () => draw());
  const activeNetwork = () => state.mode === 'network' ? network : fieldNetwork;
  let lastInspector, lastWidth, lastHeight;
  let resizeFrame = 0;
  let expiryTimer = 0;
  let activeByTable = new Map();

  const recent = mountRecent(network.stage, tables, view, signal, () => state.paused, (event, table) => {
    const field = event.fields.find(item => table.fieldsById.has(item.field_id));
    selectTable(table, field?.field_id);
    state.details = true;
    state.changeId = event.id;
    draw(0);
    panel.querySelector('[data-graph-mode="network"]').focus({preventScroll:true});
  });
  session.readView = () => ({...state, recent: recent.snapshot(), tableId: state.table?.id, search: search.value, selection: network.selection()});

  function updateHighlights(redraw = true) {
    clearTimeout(expiryTimer);
    const now = Date.now();
    const boundaries = [];
    changes = changes.filter(event => Date.parse(event.detected_at) + historyWindow > now)
      .sort((a, b) => Date.parse(b.detected_at) - Date.parse(a.detected_at));
    activeByTable = new Map();
    for (const event of changes) {
      boundaries.push(Date.parse(event.detected_at) + historyWindow);
      const expiry = Date.parse(event.expires_at);
      if (expiry <= now || !Number.isFinite(expiry)) continue;
      if (!activeByTable.has(event.table_id)) activeByTable.set(event.table_id, []);
      activeByTable.get(event.table_id).push(event);
      boundaries.push(expiry);
    }
    recent.update(changes);
    if (boundaries.length) expiryTimer = setTimeout(updateHighlights, Math.max(1, Math.min(...boundaries) - now));
    if (redraw) draw();
  }

  async function refreshChanges() {
    if (signal.aborted || graphLoads.has(host)) return;
    const update = await readGraphJSON('/api/portal/field-changes', signal);
    if (signal.aborted || graphLoads.has(host)) return;
    const next = update.field_changes || [];
    const knownPublished = new Set(changes.filter(event => !event.pending_review).map(event => event.id));
    if (next.some(event => !event.pending_review && !knownPublished.has(event.id))) {
      // Read the published catalog before displaying newly available fields.
      await renderKnowledgeGraph(host);
      return;
    }
    if (JSON.stringify(next) !== JSON.stringify(changes)) {
      changes = next;
      updateHighlights();
    }
  }

  function setFilters({source = '', search: value = ''} = {}) {
    sourceSelect.value = state.source = sources.has(source) ? source : '';
    search.value = value;
    state.search = value.trim().toLowerCase();
  }
  function goBack() {
    state.mode = 'network';
    setFilters(state.networkView);
    state.filter = relationFilter.value = state.networkView?.filter ?? 'all';
    draw(0);
    panel.querySelector('[data-graph-mode="network"]').focus({preventScroll:true});
  }
  function selectTable(table, field = null) {
    if (state.mode === 'network') {
      state.networkView = {source: state.source, search: search.value, filter: state.filter};
    }
    state.mode = 'focus';
    setFilters({source: table.source === state.source ? state.source : ''});
    if (table.id !== state.table?.id) state.changeId = null;
    state.table = table;
    state.fieldId = field;
  }

  function fieldHistory(table) {
    const active = activeByTable.get(table.id) || [];
    const linked = changes.find(event => event.table_id === table.id && event.id === state.changeId);
    const history = linked && !active.includes(linked) ? [linked, ...active] : active;
    const changedFields = new Map([...active].reverse().flatMap(event => event.fields
      .filter(field => field.field_id && (field.kind !== 'removed' || event.pending_review))
      .map(field => [field.field_id, {...field, pending_review: event.pending_review}])));
    return {active, history, changedFields};
  }

  function draw(restoreScroll) {
    const {table, fieldId, source} = state;
    const focus = state.mode === 'focus' && !!table;
    const currentNetwork = activeNetwork();
    network.stage.hidden = focus;
    fieldNetwork.stage.hidden = !focus;
    panel.classList.toggle('kg-is-focus', focus);
    aside.hidden = !focus || !state.details;
    const instructions = focus && !table.fields.length ? '这张表在目录中暂无可见字段。' : '';
    const instructionEl = panel.querySelector('.kg-instructions');
    instructionEl.textContent = instructions;
    instructionEl.hidden = !instructions;
    panel.querySelectorAll('[data-graph-mode]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.graphMode === state.mode));
    });
    detailsButton.setAttribute('aria-expanded', String(!aside.hidden));
    if (table) tablePicker.value = table.index;
    const {stage} = currentNetwork;
    lastWidth = stage.clientWidth;
    lastHeight = viewportHeight();
    const top = panel.querySelector('.kg-layout').getBoundingClientRect().top + viewport.scrollTop - viewport.getBoundingClientRect().top;
    currentNetwork.draw(state, fullscreen.active() ? null : Math.max(400, Math.round(lastHeight - top - 76)));
    if (focus) {
      const {active, history, changedFields} = fieldHistory(table);
      const key = JSON.stringify([table.id, fieldId, state.filter, source, history]);
      if (lastInspector !== key) {
        const groups = currentNetwork.groups();
        const node = fieldId && groups.flatMap(g => g.members).find(n => n.primary && n.field.id === fieldId);
        const visible = groups.map(({relation, members}) => ({...relation, members}));
        const evidence = node && fieldEvidence(node.groups, node).map(({relation,members}) => ({...relation, members}));
        aside.innerHTML = inspector(table, visible, fieldId, changedFields, history, active, evidence);
        aside.querySelector('.kg-table-fields').open = !fieldId;
        aside.scrollTop = 0;
        lastInspector = key;
      }
    }
    if (restoreScroll != null) viewport.scrollTop = restoreScroll;
  }

  search.addEventListener('input', () => {
    state.search = search.value.trim().toLowerCase();
    draw();
  }, {signal});
  sourceSelect.addEventListener('change', () => {
    state.source = sourceSelect.value;
    const next = tables.find(t => t.source === state.source);
    if (state.mode === 'focus' && next && state.table.source !== state.source) {
      state.table = next;
      state.fieldId = null;
      state.changeId = null;
    }
    draw();
  }, {signal});
  tablePicker.addEventListener('change', () => { selectTable(tables[Number(tablePicker.value)]); draw(); }, {signal});
  relationFilter.addEventListener('change', event => {
    state.filter = event.target.value;
    draw();
  }, {signal});
  panel.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.disabled || button.getAttribute('aria-disabled') === 'true') return;
    const data = button.dataset;
    if (button === motionButton) {
      state.paused = !state.paused;
      panel.classList.toggle('kg-paused', state.paused);
      motionButton.setAttribute('aria-pressed', String(state.paused));
      motionButton.title = state.paused ? '继续图谱动效' : '暂停图谱动效';
      motionButton.setAttribute('aria-label', motionButton.title);
      if (state.paused) {
        network.stopMotion();
        fieldNetwork.stopMotion();
      }
      return;
    }
    if (data.graphMode) {
      if (data.graphMode === state.mode) return;
      if (data.graphMode === 'network') goBack();
      else network.exploreCurrent(state.table);
      return;
    }
    if (data.relatedTable != null) {
      selectTable(tables[Number(data.relatedTable)], data.relatedField || null);
    } else if (data.fieldIndex != null) {
      const id = state.table.fields[Number(data.fieldIndex)].id;
      state.fieldId = state.fieldId === id ? null : id;
      setFilters({source:state.source});
    } else if (button === detailsButton) state.details = !state.details;
    else return;
    draw();
  }, {signal});
  panel.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || fullscreen.active() || event.target.matches('input, select')) return;
    if (state.mode === 'network') network.clear();
    else if (state.fieldId) { state.fieldId = null; draw(); }
    else goBack();
  }, {signal});
  const shell = host.closest('.app');
  let railTransition = null;
  const queueResize = () => {
    if (resizeFrame || railTransition) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      const current = activeNetwork().stage;
      if (signal.aborted || (lastWidth === current.clientWidth && lastHeight === viewportHeight() &&
          !(fullscreen.active() && activeNetwork().needsResize()))) return;
      // A moving sidebar changes the viewport every frame. Lay out the graph once at its final width.
      railTransition = shell?.getAnimations().find(animation => animation.transitionProperty === 'grid-template-columns' && animation.playState === 'running');
      if (railTransition) {
        const resume = () => {railTransition = null; if (!signal.aborted) queueResize();};
        railTransition.finished.then(resume, resume);
        return;
      }
      draw();
    });
  };
  if (globalThis.ResizeObserver) {
    session.observer = new ResizeObserver(queueResize);
    session.observer.observe(network.stage);
    session.observer.observe(fieldNetwork.stage);
    if (viewport) session.observer.observe(viewport);
  }
  window.addEventListener('resize', queueResize, {signal});
  signal.addEventListener('abort', () => {
    cancelAnimationFrame(resizeFrame);
    clearTimeout(expiryTimer);
  }, {once: true});
  setFilters(view);
  relationFilter.value = state.filter;
  updateHighlights(false);
  watchFieldChanges(refreshChanges, {signal});
  if (view?.paused) motionButton.click();
  draw();
}

function changeHistory(events, active) {
  return events.map(event => `<section class="kg-change-history${active.includes(event) ? ' is-current' : ''}">
    <h4>${active.includes(event) ? '目录变更' : '历史目录变更'}${event.pending_review ? ' · 待发布' : ''}</h4>
    <time datetime="${esc(event.detected_at)}">${esc(changeDate.format(Date.parse(event.detected_at)))}</time>
    <ul>${event.table_renamed ? `<li><b>${esc(event.table_renamed.before)} → ${esc(event.table_renamed.after)}</b><span>表名变更</span></li>` : ''}${event.fields.map(field => {
      const types = field.before_type === field.after_type ? '' :
        [field.before_type, field.after_type].filter(value => value != null).join(' → ');
      const label = event.pending_review && field.kind === 'removed' ? '移除' : changeLabels[field.kind];
      const name = field.kind === 'renamed' && field.before_name && field.after_name ?
        field.before_name + ' → ' + field.after_name : field.name;
      return `<li><b>${esc(name)}</b><span>${esc(label)}</span>${types ? `<small>${esc(types)}</small>` : ''}</li>`;
    }).join('')}</ul></section>`).join('');
}

function inspector(table, relations, fieldId, changedFields, history, active, evidence) {
  const links = relations.filter(relation => relation.members.some(member => member.table.id === table.id));
  const counts = new Map();
  for (const link of links) {
    for (const member of link.members) {
      if (member.table.id === table.id) counts.set(member.field.id, (counts.get(member.field.id) || 0) + 1);
    }
  }
  const field = table.fieldsById.get(fieldId);
  const fields = table.fields.map((item, index) => {
    const count = counts.get(item.id) || 0;
    const change = changedFields.get(item.id);
    const statusText = [count ? count + ' 组关联' : '', item.status === 'confirmed' ? '' : '定义待确认'].filter(Boolean).join(' · ');
    return `<button type="button" class="kg-field-row ${count ? 'has-relation' : ''} ${item.id === fieldId ? 'is-active' : ''}${change ? ' has-field-change' : ''}"
      data-field-index="${index}" aria-pressed="${item.id === fieldId}">
      <span class="kg-field-heading"><b>${esc(item.label)}</b><code>${esc(item.name)}</code><em>${esc(item.type)}</em></span>
      ${item.definition && [item.label, item.name].includes(item.definition) ? '' : `<small>${esc(item.definition || '字段含义待补充')}</small>`}
      ${statusText ? `<span class="kg-field-status ${item.status === 'confirmed' ? 'confirmed' : ''}">${statusText}</span>` : ''}${change ? `<span class="kg-field-change-label">${esc(changeLabel(change))}</span>` : ''}</button>`;
  }).join('');
  const selected = field ? links.filter(link => link.members.some(member => member.table.id === table.id && member.field.id === fieldId)) : links;
  const details = (evidence || selected).map(relation => {
    const own = member => member.table.id === table.id && (!field || member.field.id === field.id);
    const ownFields = relation.members.filter(own).map(member => member.field.name);
    const partners = relation.members.filter(member => !own(member));
    return `<section class="kg-related-panel">
      <h4>${esc(relation.label)} <span class="kg-relation-kind" data-kind="${esc(relation.kind)}">${esc(relationLabels[relation.kind])}</span></h4>
      <p>${esc(ownFields.join('、'))} · ${esc(relation.note)}</p>
      <ul>${partners.map(member => `<li><button type="button" data-related-table="${member.table.index}"
        data-related-field="${esc(member.field.id)}">
        <span>${esc(sourceLabel(member.table))} · ${esc(member.table.display)}</span>
        <b>${esc(member.field.label)} <code>${esc(member.field.name)}</code></b></button></li>`).join('')}</ul>
    </section>`;
  }).join('');
  const summary = field ? `<p>所属表 · ${esc(table.display)}</p><h3>${esc(field.label || field.name)}</h3>
      <span><code>${esc(field.name)}</code> · ${esc(field.type)}${field.grade ? ' · L' + esc(field.grade) : ''}</span>
      ${field.unit?'<p>单位 · '+esc(field.unit)+(field.unit_mode?' · '+esc(field.source_unit||({embedded:'内嵌单位',column:'按行识别'}[field.unit_mode]||''))+' → '+esc(field.unit):'')+'</p>':''}
      <div class="kg-definition">${esc(field.definition || '字段含义待补充')}</div>
      <span>${field.status === 'confirmed' ? '' : '定义待确认 · '}${selected.length} 组关联</span>`
    : `<p>已选逻辑表</p><h3>${esc(table.display)}</h3>
      <span>${esc(sourceLabel(table))} / ${esc(table.physical_name || table.name)} / ${table.fields.length} 个字段</span>
      ${globalThis.location?.pathname?.startsWith('/static/portal/')?`<a class="kg-query-table" href="/user?page=query&amp;table=${encodeURIComponent(table.id)}">查询此表 →</a>`:''}`;
  return `<div class="kg-inspector-heading">${summary}
    </div>
    ${changeHistory(history, active)}
    <details class="kg-table-fields" open><summary data-press-feedback><span class="qj-hover-label">表字段</span></summary><div class="kg-field-list">${fields || '<p class="kg-empty">目录中暂无可见字段。</p>'}</div></details>
    ${(field||table).permissions?.includes('overview')?'':'<small>🔒 需申请权限</small>'}<button type="button" data-permission-resource="${esc((field||table).id)}">查看或申请权限</button>
    <h4 class="kg-relationship-heading">${field ? esc(field.label) : '本表'}的关联</h4>
    ${details || '<p class="kg-empty">当前筛选下没有关联字段。</p>'}`;
}

function mountRecent(stage, tables, view, signal, paused, locate) {
  const lookup = new Map(tables.map(table => [table.id, table]));
  const box = document.createElement('section');
  box.className = 'mn-recent';
  box.setAttribute('aria-label', '最近变化');
  box.innerHTML = `<header><strong>最近变化</strong><button type="button" hidden>查看全部</button>
    <button type="button" aria-label="收起最近变化">−</button></header>
    <div class="mn-window"><div></div></div>`;
  stage.append(box);
  const [more, toggle] = box.querySelectorAll('button');
  const frame = box.querySelector('.mn-window');
  const list = frame.firstElementChild;
  let folded = view?.recent?.folded ?? matchMedia('(max-width: 700px)').matches;
  let expanded = view?.recent?.expanded ?? false;
  let ids = view?.recent?.ids, events = [], timer, motion;
  function layout() {
    clearInterval(timer);
    motion?.cancel();
    frame.hidden = folded;
    more.hidden = folded || events.length <= 4;
    more.textContent = expanded ? '轮播' : '查看全部';
    toggle.textContent = folded ? '+' : '−';
    toggle.setAttribute('aria-label', (folded ? '展开' : '收起') + '最近变化');
    toggle.setAttribute('aria-expanded', String(!folded));
    frame.classList.toggle('is-all', expanded);
    frame.scrollTop = 0;
    if (more.hidden || expanded) return;
    timer = setInterval(() => {
      if (document.hidden || paused() || !box.offsetWidth || box.matches(':hover') || list.matches(':focus-within')
          || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      list.append(list.firstElementChild);
      motion = list.animate([{transform:'translateY(52px)'}, {transform:'translateY(0)'}],
        {duration:360, easing:'ease-in-out'});
    }, 4000);
  }
  toggle.onclick = () => { folded = !folded; layout(); };
  more.onclick = () => { expanded = !expanded; update(events); };
  list.onclick = e => {
    const button = e.target.closest('[data-event]');
    if (!button) return;
    const event = events[button.dataset.event];
    locate(event, lookup.get(event.table_id));
  };
  signal.addEventListener('abort', () => {clearInterval(timer); motion?.cancel();}, {once:true});
  function update(changes) {
    events = changes.filter(event => lookup.has(event.table_id));
    list.innerHTML = events.map((event, index) => {
      const table = lookup.get(event.table_id);
      const field = event.fields[0];
      const name = event.table_renamed || (field?.kind === 'renamed' && {before:field.before_name, after:field.after_name});
      const summary = name ? name.before + ' → ' + name.after :
        [changeLabels[field?.kind] || '表更新', field?.name].filter(Boolean).join(' ');
      const detail = (event.pending_review ? '待发布 · ' : '') + summary +
        (event.fields.length > 1 ? ' 等' + event.fields.length + '项' : '');
      return `<button type="button" data-event="${index}" class="${ids && !ids.has(event.id) ? 'is-new' : ''}"
        title="${esc(sourceLabel(table) + ' / ' + table.display + ' · ' + detail)}">
        <b>${esc(table.display)}</b><time>${changeDate.format(new Date(event.detected_at))}</time>
        <span>${esc(detail)}</span></button>`;
    }).join('') || '<p>近 7 天暂无表或字段变化</p>';
    ids = new Set(events.map(event => event.id));
    layout();
  }
  return {update, snapshot: () => ({folded, expanded, ids})};
}
