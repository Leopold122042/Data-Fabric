import {acceptsRelation, renderGalaxy} from './galaxy-map.js?v=4';
import {clusterKey, mountGalaxyMotion} from './galaxy-motion.js?v=1';
import {overviewLayout} from './topic1-layout.js?v=0.1.57';
import {mountGalaxySky} from './galaxy-sky.js?v=0.1.90';
import {fieldLayout, bindFieldDrag} from './field-constellation.js?v=0.1.146-arc1';
import {mountStarLayer, mountEdgeLayer} from './atlas-stars.js?v=0.1.146-er4';
import {mountOverviewDrag} from './overview-drag.js?v=0.1.57';
import {watchFieldChanges} from '/static/shared/field-change-updates.js?v=1';

const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
}[char]));

const sourceNames = {
  his: '医院 HIS', lis: '检验 LIS', pacs: '影像 PACS', iot: '监护 IoT', emr: '电子病历 EMR',
  'SRC-CLINICAL-OPERATIONS': '临床运营主题库', 'doris-nju': '南大医疗 Doris', openalex: 'OpenAlex 文献'
};
const sourceOrder = Object.keys(sourceNames);
const relationLabels = {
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
const starHue = (grade, galaxy) => grade ? [0,155,211,48,24,355][grade] : galaxy.hue;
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

const medicalSources = new Set(['his', 'lis', 'pacs', 'iot', 'emr', 'SRC-CLINICAL-OPERATIONS']);
// All medical sources belong to one catalog group. Other sources retain a
// stable colour across filters, refreshes and both levels of the atlas.
const portalSourceHues = [190, 204, 221, 236, 254, 273, 294, 317];
function galaxyFor(table, lingzhi) {
  const id = String(table.source ?? '');
  if (medicalSources.has(id)) return {id: 'group:medical', name: '合成医疗演示', hue: lingzhi ? 248 : 186};
  const hash = [...id].reduce((value, char) => Math.imul(value ^ char.codePointAt(0), 16777619), 2166136261);
  let hue = (hash >>> 0) % 360;
  if (lingzhi) hue = portalSourceHues[(hash >>> 0) % portalSourceHues.length];
  if (id === 'openalex') hue = lingzhi ? 198 : 36;
  if (id === 'doris-nju') hue = lingzhi ? 282 : 258;
  return {id: 'source:' + id, name: sourceLabel(table), hue};
}

export async function renderKnowledgeGraph(host) {
  if (!host) return;
  const previous = sessions.get(host);
  graphLoads.get(host)?.abort();
  const load = new AbortController();
  graphLoads.set(host, load);
  if (!previous) host.innerHTML = '<div class="kg-loading" role="status">正在载入星图…</div>';

  try {
    const catalog = await readGraphJSON('/api/portal/catalog?include_relations=true', load.signal);
    if (load.signal.aborted) return false;
    const session = {controller: new AbortController(), lingzhi: host.dataset.sky === 'lingzhi', view: previous?.readView?.(),
      pins: previous?.pins || {galaxies: new Map(), fields: new Map(), groups: new Map(), tables: new Map()}};
    const catalogTables = catalog.tables || [];
    const maxFields = catalogTables.reduce((max, table) => Math.max(max, table.fields.length), 1);
    const tables = catalogTables.map(table => {
      const shortName = (table.physical_name || table.name).replace(/^cdm\./, '').split('(')[0];
      const alias = table.source === 'openalex' && Object.hasOwn(openalexLabels, table.name) && openalexLabels[table.name];
      const display = table.label && table.label !== table.name ? table.label : alias || shortName;
      const starSize = 19 + 17 * Math.sqrt(table.fields.length / maxFields);
      return {...table, shortName, display, starSize, galaxy: galaxyFor(table, session.lingzhi),
        fieldsById: new Map(table.fields.map(field => [field.id, field]))};
    }).sort((a, b) => sourceRank(a.source) - sourceRank(b.source)
      || String(a.source).localeCompare(String(b.source)) || a.name.localeCompare(b.name, 'zh-CN'));
    const tableMap = new Map(tables.map((table, index) => [table.id, {...table, index}]));
    // Keep hand-placed objects across catalog refreshes by ID. Removed tables
    // and fields must not leave a reset handle in a newly scoped catalog.
    for (const id of session.pins.tables.keys()) if (!tableMap.has(id)) session.pins.tables.delete(id);
    for (const [id, pins] of session.pins.fields) {
      for (const fieldId of pins.keys()) if (!tableMap.get(id)?.fieldsById.has(fieldId)) pins.delete(fieldId);
      if (!pins.size) session.pins.fields.delete(id);
    }
    const liveGroups = new Set(tables.map(table => table.galaxy.id));
    for (const id of session.pins.groups.keys()) if (!liveGroups.has(id)) session.pins.groups.delete(id);
    for (const [id, pins] of session.pins.galaxies) {
      if (!liveGroups.has(id)) session.pins.galaxies.delete(id);
      for (const [tableId, pin] of pins) {
        const table = tableMap.get(tableId);
        if (table?.galaxy.id !== id) pins.delete(tableId);
        else if (pin.angles) for (const key of pin.angles.keys()) {
          if (!table.fieldsById.has(key)) pin.angles.delete(key);
        }
      }
    }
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
  const state = {table: selectedTable || preferred || tables[0],
    fieldId: selectedTable?.fieldsById.has(view?.fieldId) ? view.fieldId : null,
    mode: selectedTable ? (view?.mode || 'focus') : 'overview',
    search: '', source: '', filter: view?.filter || 'all', overviewFilters: view?.overviewFilters || {},
    details: view?.details ?? true, paused: false,
    changeId: selectedTable ? (view ? view.changeId : linked.get('change')) : null};
  const galaxies = new Map();
  if (session.lingzhi) for (const table of tables) {
    if (!galaxies.has(table.galaxy.id)) galaxies.set(table.galaxy.id, []);
    galaxies.get(table.galaxy.id).push(table);
  }
  state.galaxyId = galaxies.has(view?.galaxyId) ? view.galaxyId : null;
  state.pick = view?.pick ?? null;
  state.galaxyView = view?.galaxyView;
  state.overviewScroll = view?.overviewScroll ?? 0;
  if (state.mode === 'galaxy' && !state.galaxyId) state.mode = 'overview';
  const sources = new Map(tables.map(table => [table.source, sourceLabel(table)]));
  host.innerHTML = `<section class="kg-panel" aria-label="数据世界">
    <header class="kg-heading">
      <div><h1>${session.lingzhi ? '数据世界' : '数据星图'}</h1><p class="kg-instructions"></p></div>
      <dl class="kg-metrics">
        <div><dt>来源组</dt><dd>${new Set(tables.map(t => t.galaxy.id)).size}</dd></div>
        <div><dt>逻辑表</dt><dd>${tables.length}</dd></div>
        <div><dt>字段</dt><dd>${tables.reduce((sum, t) => sum + t.fields.length, 0)}</dd></div>
      </dl>
    </header>
    <div class="kg-window">
      <div class="kg-toolbar">
        <div class="kg-modes" role="group" aria-label="图谱视图">
          <button type="button" data-graph-mode="overview" data-press-feedback="mode"><span aria-hidden="true">✧</span> <span class="qj-hover-label">星系总览</span></button>
          <button type="button" data-graph-mode="focus" data-press-feedback="mode" ${tables.length ? '' : 'disabled'}><span class="qj-hover-label">字段探索</span></button>
        </div>
        ${session.lingzhi ? '<strong class="er-name" hidden></strong>' : ''}
        <label class="kg-input-label kg-source-picker"><span>来源</span><select class="kg-search" data-graph-source>
          <option value="">全部来源</option>${[...sources].map(([id, label]) => `<option value="${esc(id)}">${esc(label)}</option>`).join('')}
        </select></label>
        <label class="kg-input-label kg-table-picker"><span>当前表</span><select class="kg-search" data-graph-table>
          ${tables.map(t => `<option value="${t.index}">${esc(t.display)} · ${esc(sourceLabel(t))}</option>`).join('')}
        </select></label>
        <label class="kg-input-label kg-relation-filter"><span>连线</span><select class="kg-search" data-graph-filter>
          <option value="all">全部关系</option><option value="registered">已确认与已登记</option>
          <option value="candidates">同名与语义候选</option>
        </select></label>
        <label class="kg-search-box"><i aria-hidden="true"></i><input class="kg-search" aria-label="查找表名、字段或来源" data-graph-search type="search" placeholder="查找表、字段或来源"></label>
        <button type="button" class="kg-command" data-graph-details data-press-feedback aria-controls="kg-fields"><span class="qj-hover-label">字段详情</span></button>
        <button type="button" class="kg-motion" data-graph-motion data-press-feedback aria-pressed="false" aria-label="暂停星图动效" title="暂停星图动效"><i aria-hidden="true"></i></button>
      </div>
      <div class="kg-layout"><div class="kg-scene" aria-label="逻辑表星图">
        <div class="kg-atlas">
          <canvas class="kg-sky" aria-hidden="true"></canvas>
          <svg class="kg-edges" aria-hidden="true"></svg>
          <div class="kg-captions"></div>
          <div class="kg-stars"></div>
          <i class="kg-target" aria-hidden="true" hidden></i>
          <button type="button" class="kg-reset" data-reset-layout hidden><span class="qj-hover-label">还原布局</span></button>
        </div><div class="kg-edge-readout" hidden></div>
      </div><aside id="kg-fields" class="kg-inspector" aria-label="字段与关联详情" hidden></aside></div>
      <footer class="kg-footer"><div class="kg-legend"></div><p class="kg-counts" role="status"></p></footer>
    </div>
  </section>`;

  const {signal} = session.controller;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const panel = host.querySelector('.kg-panel');
  const scene = panel.querySelector('.kg-scene');
  const atlas = panel.querySelector('.kg-atlas');
  const aside = panel.querySelector('.kg-inspector');
  const search = panel.querySelector('[data-graph-search]');
  const sourceSelect = panel.querySelector('[data-graph-source]');
  const tablePicker = panel.querySelector('[data-graph-table]');
  const relationFilter = panel.querySelector('[data-graph-filter]');
  const detailsButton = panel.querySelector('[data-graph-details]');
  const motionButton = panel.querySelector('[data-graph-motion]');
  const captions = atlas.querySelector('.kg-captions');
  const target = atlas.querySelector('.kg-target');
  const svg = atlas.querySelector('.kg-edges');
  const stars = mountStarLayer(atlas.querySelector('.kg-stars'), reducedMotion, signal);
  const edges = mountEdgeLayer(svg, relationLabels, panel.querySelector('.kg-edge-readout'));
  signal.addEventListener('abort', () => edges.clear(), {once: true});
  const fieldButton = 'button[data-star-field], button[data-field-index]';
  function highlightField(node) {
    const button = node?.closest?.(fieldButton);
    edges.highlight(button ? Number(button.dataset.starField ?? button.dataset.fieldIndex) : null);
  }
  for (const name of ['pointerover', 'focusin']) {
    panel.addEventListener(name, event => highlightField(event.target), {signal});
  }
  for (const name of ['pointerout', 'focusout']) {
    panel.addEventListener(name, event => highlightField(event.relatedTarget), {signal});
  }
  const sky = mountGalaxySky(atlas.querySelector('canvas'), signal, session.lingzhi);
  const positions = session.pins.fields;
  // Use the unfiltered catalog so fields stay in place when a relation filter changes.
  const linkedByTable = new Map();
  if (session.lingzhi) {
    for (const {members} of relations) {
      for (const {table, field} of members) {
        if (!linkedByTable.has(table.id)) linkedByTable.set(table.id, new Set());
        linkedByTable.get(table.id).add(field.id);
      }
    }
  }
  const resetButton = panel.querySelector('[data-reset-layout]');
  const overview = mountOverviewDrag(atlas, signal, stars, sky, session.pins, () => draw(false), updateReset);
  const galaxyMotion = session.lingzhi
    ? mountGalaxyMotion(atlas, stars, signal, reducedMotion, () => draw(false)) : null;
  function updateReset() {
    resetButton.hidden = state.mode === 'galaxy' ? !session.pins.galaxies.get(state.galaxyId)?.size :
      state.mode === 'focus' ? !positions.has(state.table?.id) : !overview.hasPins();
  }
  const drag = bindFieldDrag(atlas, signal, positions, (index, point) => {
    const button = atlas.querySelector(`[data-star-field="${index}"]:not(:disabled)`);
    if (button) {
      button.style.left = point.x + 'px';
      button.style.top = point.y + 'px';
    }
    if (state.table.fields[index].id === state.fieldId) {
      target.getAnimations().forEach(animation => animation.cancel());
      placeTarget(point);
    }
    edges.move(index, point);
  }, updateReset);
  const searchable = new Map(tables.map(t => [t.id, [t.source, sourceLabel(t), t.galaxy.name, t.display,
    t.name, t.physical_name, ...t.fields.flatMap(f => [f.name, f.label, f.definition])].join(' ').toLowerCase()]));
  const viewport = session.lingzhi ? host.closest('#main') : null;
  const viewportHeight = () => viewport?.clientHeight ?? document.documentElement.clientHeight;
  let lastScene, lastInspector, lastWidth, lastHeight;
  let resizeFrame = 0;
  let expiryTimer = 0;
  let activeByTable = new Map();

  session.readView = () => ({...state, tableId: state.table?.id, search: search.value});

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
    if (boundaries.length) expiryTimer = setTimeout(updateHighlights, Math.max(1, Math.min(...boundaries) - now));
    if (redraw) draw(false);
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

  function placeTarget(point) {
    target.style.left = point.x + 'px';
    target.style.top = point.y + 'px';
  }
  function setFilters({source = '', search: value = ''} = {}) {
    sourceSelect.value = state.source = source;
    search.value = value;
    state.search = value.trim().toLowerCase();
  }
  function switchMode(mode) {
    if (mode === state.mode) return;
    if (state.mode === 'overview') {
      state.overviewFilters = {source: state.source, search: search.value};
      state.overviewScroll = viewport?.scrollTop ?? 0;
    } else if (state.mode === 'galaxy') {
      state.galaxyView = {search: search.value, filter: state.filter, scroll: viewport.scrollTop, left: scene.scrollLeft};
    }
    if (mode === 'overview') {
      setFilters(state.overviewFilters);
      state.galaxyId = state.pick = state.galaxyView = null;
    } else if (mode === 'galaxy') {
      setFilters(state.galaxyView ?? {});
      state.filter = relationFilter.value = state.galaxyView?.filter ?? 'all';
    } else setFilters();
    state.mode = mode;
  }
  function goBack() {
    const toGalaxy = state.mode === 'focus' && state.galaxyId;
    const fromGalaxy = state.galaxyId;
    switchMode(toGalaxy ? 'galaxy' : 'overview');
    draw(true, toGalaxy ? state.galaxyView?.scroll ?? 0 : state.overviewScroll);
    if (toGalaxy) scene.scrollLeft = state.galaxyView?.left ?? 0;
    const handle = toGalaxy ? atlas.querySelector('[data-er-field][aria-pressed="true"]') ||
      atlas.querySelector(`.kg-table-star[data-table-index="${state.table?.index}"]`) :
      [...atlas.querySelectorAll('[data-drag-galaxy]')].find(b => b.dataset.dragGalaxy === fromGalaxy) ||
      atlas.querySelector(`[data-table-index="${state.table?.index}"]`);
    (handle || panel.querySelector('[data-graph-mode="overview"]')).focus({preventScroll: true});
  }
  function selectTable(table, field = null) {
    switchMode('focus');
    setFilters();
    if (table.id !== state.table?.id) state.changeId = null;
    state.table = table;
    state.fieldId = field;
  }

  function draw(animate = true, restoreScroll) {
    const {table, fieldId, source, search: term} = state;
    const focus = state.mode === 'focus' && !!table;
    const galaxy = state.mode === 'galaxy' && galaxies.get(state.galaxyId);
    const motion = animate && !state.paused && !reducedMotion.matches;
    const previous = motion ? stars.snapshot() : null;
    const previousTarget = motion && !target.hidden ? target.getBoundingClientRect() : null;
    // Cancel a gesture against the old geometry before replacing any paths.
    drag.setLayout(null, null);
    overview.clearScene();
    galaxyMotion?.clear();
    panel.classList.toggle('kg-is-focus', focus);
    panel.classList.toggle('kg-is-galaxy', !!galaxy);
    if (session.lingzhi) {
      const back = panel.querySelector('[data-graph-mode="overview"]');
      const deeper = !!galaxy || focus;
      back.toggleAttribute('data-graph-back', deeper);
      back.querySelector('[aria-hidden]').textContent = deeper ? '←' : '✧';
      back.querySelector('.qj-hover-label').textContent = !deeper ? '星系总览' :
        focus && state.galaxyId ? '返回关系图' : '返回星系总览';
      const heading = panel.querySelector('.er-name');
      heading.hidden = !galaxy;
      if (galaxy) {
        heading.textContent = galaxy[0].galaxy.name;
        if (!galaxy.some(t => t.id === state.pick?.tableId && t.fieldsById.has(state.pick.fieldId))) state.pick = null;
      }
    }
    aside.hidden = galaxy ? !state.pick : !focus || !state.details;
    updateReset();
    const instructions = focus && !table.fields.length ? '这张表在目录中暂无可见字段。' : '';
    const instructionEl = panel.querySelector('.kg-instructions');
    instructionEl.textContent = instructions;
    instructionEl.hidden = !instructions;
    panel.querySelectorAll('[data-graph-mode]').forEach(button => {
      if (button.hasAttribute('data-graph-back')) button.removeAttribute('aria-pressed');
      else button.setAttribute('aria-pressed', String(button.dataset.graphMode === state.mode));
    });
    detailsButton.setAttribute('aria-expanded', String(!aside.hidden));
    if (table) tablePicker.value = table.index;
    if (!galaxy) atlas.style.removeProperty('min-width');
    const width = scene.clientWidth;
    if (width < 120) return;
    // Measure from the scroll origin so redraws keep the same height after scrolling.
    const top = (galaxy ? panel.querySelector('.kg-layout') : atlas).getBoundingClientRect().top + (viewport
      ? viewport.scrollTop - viewport.getBoundingClientRect().top : window.scrollY);
    lastWidth = width;
    lastHeight = viewportHeight();
    const minHeight = Math.max(380, Math.round(lastHeight - top - 76));
    const matched = tables.filter(t => (!source || source === t.source) && (!term || searchable.get(t.id).includes(term)));
    let nodes = [], skies = [], height, caption, countText, legend, origin, prepareMotion;
    const sceneId = focus ? 'table:' + table.id : state.mode;
    const sceneChanged = lastScene !== sceneId;
    if (galaxy) {
      if (!session.pins.galaxies.has(state.galaxyId)) session.pins.galaxies.set(state.galaxyId, new Map());
      const pins = session.pins.galaxies.get(state.galaxyId);
      const build = () => renderGalaxy({tables: galaxy, relations, width, minHeight, pick: state.pick,
        filter: state.filter, term, esc, relationLabels, pins});
      const map = build();
      height = map.height;
      atlas.style.minWidth = map.width + 'px';
      if (sceneChanged && map.width > width) scene.scrollLeft = (map.width - width) / 2;
      const highlighting = !!(state.pick || term);
      atlas.style.setProperty('--kg-hue', galaxy[0].galaxy.hue);
      nodes = map.stars.map(star => {
        const muted = highlighting && !star.lit;
        if (star.field) return {...star, cluster: clusterKey(star.attributeOf), hue: starHue(star.grade, galaxy[0].galaxy), muted};
        const {table, x, y, width} = star;
        return {...tableStar(table, {x, y}, width), label: table.display, cluster: clusterKey(table.index), muted};
      });
      caption = map.noMatch ? '<p class="kg-no-matches">未找到匹配的表或字段</p>' : '';
      countText = map.count;
      legend = '<span><i class="er-field-key"></i>点击星点查看字段，拖动调整位置</span><span><i></i>已确认或已登记</span><span><i class="kg-candidate-key"></i>候选关联</span>';
      if (aside.innerHTML !== map.details) aside.innerHTML = map.details;
      lastInspector = null;
      delete aside.dataset.table;
      edges.drawGalaxy(map, highlighting);
      target.hidden = !map.target;
      if (map.target) placeTarget(map.target);
      prepareMotion = () => galaxyMotion.prepare(map, pins, highlighting, () => {
        const next = build();
        stars.reposition(next.stars);
        edges.drawGalaxy(next, highlighting);
        if (next.target) placeTarget(next.target);
        return next;
      });
    } else if (!focus) {
      const groups = new Map();
      for (const item of matched) {
        if (!groups.has(item.galaxy.id)) groups.set(item.galaxy.id, {...item.galaxy, tables: []});
        groups.get(item.galaxy.id).tables.push(item);
      }
      const layout = overviewLayout([...groups.values()], width, minHeight);
      overview.prepare(layout);
      height = layout.height;
      caption = layout.groups.map(({group, x, y, center, core}) => {
        const cx = x + center.x, cy = y + center.y;
        return `<div class="kg-galaxy-core" style="left:${cx}px;top:${cy}px;width:${core.width}px;--kg-hue:${group.hue}">
          <h2><button type="button" data-drag-galaxy="${esc(group.id)}" aria-label="${session.lingzhi ? '查看关系图' : '移动星系'} · ${esc(group.name)}" aria-keyshortcuts="ArrowLeft ArrowRight ArrowUp ArrowDown"
            title="${esc(group.name)} · ${session.lingzhi ? '点击查看关系图，' : ''}拖动或按方向键移动星系">${esc(group.name)}</button></h2><span>${group.tables.length} 张逻辑表</span></div>`;
      }).join('') || `<p class="kg-no-matches">${tables.length ? '没有找到匹配的表，请更换搜索词或来源。' : '当前账户没有可查看的逻辑表。'}</p>`;
      layout.groups.forEach(({group, x, y, width: w, height: h, center, points, labelWidth, tilt}) => {
        skies.push({id: group.id, x: x + center.x, y: y + center.y, rx: w * .48,
          ry: Math.min(h * .46, w * .29), hue: group.hue, tilt});
        group.tables.forEach((t, index) => nodes.push(tableStar(t,
          {...points[index], cluster: group.id, x: x + points[index].x, y: y + points[index].y}, labelWidth,
          {alerts: activeByTable.get(t.id)})));
      });
      countText = `${groups.size} 个星系 · ${matched.length} 张逻辑表`;
      legend = '<span><i class="kg-legend-star"></i>逻辑表</span><span>星芒大小随字段数量变化</span>';
      edges.clear();
      target.hidden = true;
    } else {
      const visibleRelations = relations.filter(r => acceptsRelation(r, state.filter));
      const visible = new Set(matched.map(item => item.id));
      if (term) {
        const matches = new Set(visible);
        for (const relation of visibleRelations) {
          if (relation.members.some(member => matches.has(member.table.id))) {
            for (const {table: partner} of relation.members) if (!source || partner.source === source) visible.add(partner.id);
          }
        }
      }
      const neighbours = neighboursFor(visibleRelations, visible, table, fieldId);
      if (session.lingzhi) {
        // Align destinations with the first source field they link to.
        const order = new Map(table.fields.map((field, i) => [field.id, i]));
        const rank = new Map();
        for (const [partner, links] of neighbours) {
          let first = table.fields.length;
          for (const {members} of links) for (const member of members) {
            if (member.table.id === table.id) first = Math.min(first, order.get(member.field.id));
          }
          rank.set(partner, first);
        }
        neighbours.sort(([a], [b]) => rank.get(a) - rank.get(b));
      }
      const layout = fieldLayout(table, neighbours, width, minHeight, positions, session.lingzhi, linkedByTable.get(table.id));
      height = layout.height;
      atlas.style.setProperty('--kg-hue', table.galaxy.hue);
      if (!session.lingzhi) skies = [{id: table.galaxy.id, ...layout.center, rx: Math.min(width * .4, layout.fieldAreaHeight * .68),
        ry: layout.fieldAreaHeight * .31, hue: table.galaxy.hue, tilt: -17}];
      const active = activeByTable.get(table.id) || [];
      const linkedChange = changes.find(event => event.table_id === table.id && event.id === state.changeId);
      const history = linkedChange && !active.includes(linkedChange) ? [linkedChange, ...active] : active;
      const changedFields = new Map([...active].reverse().flatMap(event => event.fields
        .filter(field => field.field_id && (field.kind !== 'removed' || event.pending_review))
        .map(field => [field.field_id, {...field, pending_review: event.pending_review}])));
      const current = tableStar(table, layout.header || layout.center, (layout.header || layout.core).width,
        {core: true, alerts: active});
      const sameGrade = layout.header && table.grade && table.fields.length &&
        table.fields.every(field => field.grade === table.grade);
      if (layout.header) {
        const name = table.physical_name || table.name;
        current.label = sameGrade ? table.display : current.label;
        current.caption = [sameGrade ? '全表 L' + table.grade : '', width >= 400 && name !== table.display ? name : ''].filter(Boolean).join(' · ');
        current.size = 30;
      }
      nodes = [current,
        ...table.fields.map((field, index) => ({...layout.fields[index], key: `f:${table.index}:${index}`,
          field: true, above: session.lingzhi, index, hue: starHue(field.grade, table.galaxy), size: field.id === fieldId ? 24 : 17,
          label: (!sameGrade && field.grade ? 'L' + field.grade + ' · ' : '') + (field.label || field.name),
          caption: session.lingzhi && field.label && field.label !== field.name ? field.name : '',
          description: [field.label !== field.name && field.label, field.name, field.type,
            field.grade && 'L' + field.grade, !layout.header && '属于 ' + table.display].filter(Boolean).join(' · '),
          changeLabel: changeLabel(changedFields.get(field.id)), selected: field.id === fieldId})),
        ...neighbours.map(([t, links], i) => {
          const star = tableStar(t, layout.points[i], layout.points[i].width ?? layout.labelWidth, {alerts: activeByTable.get(t.id)});
          const names = [...new Set(links.map(link => link.label))];
          star.caption = names.length === 1 ? names[0] : names.length + ' 组关联';
          star.description += ' · ' + names.join('、');
          return star;
        })];
      origin = previous?.get('t:' + table.index);
      if (!origin) {
        const rect = atlas.getBoundingClientRect();
        origin = {x: rect.left + layout.center.x, y: rect.top + layout.center.y};
      }
      edges.draw(layout, table, neighbours, fieldId);
      const selectedIndex = fieldId == null ? -1 : table.fields.findIndex(f => f.id === fieldId);
      target.hidden = selectedIndex < 0;
      if (!target.hidden) placeTarget(layout.fields[selectedIndex]);
      drag.setLayout(table, layout);
      caption = neighbours.length ? relationDivider(layout) : '';
      countText = `${table.fields.length} 个字段 · ${neighbours.length} 张关联表`;
      legend = (layout.header ? '' : '<span><i class="kg-member-key"></i>字段归属</span>') +
        (neighbours.length ? '<span><i></i>已确认或已登记</span><span><i class="kg-candidate-key"></i>候选关联</span>' : '');
      const inspectorKey = JSON.stringify([table.id, fieldId, state.filter, history]);
      if (lastInspector !== inspectorKey) {
        const sameTable = aside.dataset.table === table.id;
        const oldScroll = sameTable ? aside.scrollTop : 0;
        const listOpen = !sameTable || aside.querySelector('details')?.open;
        aside.innerHTML = inspector(table, visibleRelations, fieldId, changedFields, history, active);
        aside.querySelector('.kg-table-fields').open = listOpen;
        aside.dataset.table = table.id;
        aside.scrollTop = oldScroll;
        if (motion) aside.firstElementChild.animate([{opacity: .45}, {opacity: 1}], {duration: 230});
        lastInspector = inspectorKey;
      }
    }
    atlas.style.height = height + 'px';
    if (viewport && restoreScroll != null) viewport.scrollTop = restoreScroll;
    target.getAnimations().forEach(animation => animation.cancel());
    if (!target.hidden && previousTarget && !sceneChanged) {
      const end = target.getBoundingClientRect();
      target.animate([{translate: `${previousTarget.left - end.left}px ${previousTarget.top - end.top}px`},
        {translate: '0px 0px'}], {duration: 300, easing: 'cubic-bezier(.22,.75,.24,1)'});
    } else if (galaxy && !target.hidden && motion) {
      target.animate([{scale: 1.45, opacity: 0}, {scale: 1, opacity: 1}],
        {duration: 300, easing: 'cubic-bezier(.22,.75,.24,1)'});
    }
    if (captions.innerHTML !== caption) captions.innerHTML = caption;
    if (sceneChanged && motion) captions.animate([{opacity: 0}, {opacity: 1}], {duration: 400});
    if ((focus || galaxy) && motion) svg.animate([{opacity: .1}, {opacity: 1}], {duration: sceneChanged ? 490 : 230});
    sky.setScene(session.lingzhi && focus ? {width: 0, height: 0, galaxies: []} : {width, height, galaxies: skies});
    stars.draw(nodes, previous, origin, motion);
    prepareMotion?.();
    panel.querySelector('.kg-counts').textContent = countText;
    panel.querySelector('.kg-legend').innerHTML = legend + (nodes.some(node => node.changeLabel)
      ? '<span><i class="kg-change-key"></i>24 小时内发现表或字段变化</span>' : '');
    lastScene = sceneId;
  }

  search.addEventListener('input', () => {
    state.search = search.value.trim().toLowerCase();
    if (state.mode === 'galaxy') state.pick = null;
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
    if (button === resetButton) {
      if (state.mode === 'focus') positions.delete(state.table.id);
      else if (state.mode === 'galaxy') session.pins.galaxies.delete(state.galaxyId);
      else overview.reset();
      draw();
      return;
    }
    if (button === motionButton) {
      state.paused = !state.paused;
      panel.classList.toggle('kg-paused', state.paused);
      sky.setPaused(state.paused);
      stars.setPaused(state.paused);
      galaxyMotion?.setPaused(state.paused);
      motionButton.setAttribute('aria-pressed', String(state.paused));
      motionButton.title = state.paused ? '继续星图动效' : '暂停星图动效';
      motionButton.setAttribute('aria-label', motionButton.title);
      return;
    }
    if (button.hasAttribute('data-graph-back')) {
      goBack();
      return;
    }
    if (data.dragGalaxy && session.lingzhi) {
      state.galaxyId = data.dragGalaxy;
      switchMode('galaxy');
      draw(false);
      viewport.scrollTop = 0;
      panel.querySelector('[data-graph-back]').focus({preventScroll: true});
      return;
    }
    if (state.mode === 'galaxy' && data.tableIndex != null) {
      if (!state.paused && !reducedMotion.matches) {
        const ring = target.cloneNode();
        ring.hidden = false;
        ring.style.left = ring.style.top = '50%';
        button.querySelector('.kg-marker').append(ring);
        const pulse = ring.animate([{scale: .65, opacity: 0}, {scale: 1, opacity: 1, offset: .32},
          {scale: 1.45, opacity: 0}], {duration: 490, easing: 'ease-out'});
        pulse.finished.then(() => ring.remove(), () => ring.remove());
      }
      return;
    }
    if (data.erField != null || data.erClose != null) {
      const previousPick = atlas.querySelector('[data-er-field][aria-pressed="true"]')?.dataset;
      const owner = tables[Number(data.erTable)];
      const field = owner?.fields[Number(data.erField)];
      const closing = !field || (state.pick?.tableId === owner.id && state.pick.fieldId === field.id);
      state.pick = closing ? null : {tableId: owner.id, fieldId: field.id};
      draw();
      aside.scrollTop = 0;
      const {erTable, erField} = closing ? previousPick : data;
      const handle = atlas.querySelector(`[data-er-table="${erTable}"][data-er-field="${erField}"]`);
      handle?.scrollIntoView({block: 'nearest'});
      handle?.focus({preventScroll: true});
      return;
    }
    if (data.graphMode) {
      if (data.graphMode === state.mode) return;
      switchMode(data.graphMode);
    } else if (data.tableIndex != null || data.relatedTable != null) {
      selectTable(tables[Number(data.tableIndex ?? data.relatedTable)], data.relatedField || null);
    } else if (data.starField != null || data.fieldIndex != null) {
      const id = state.table.fields[Number(data.starField ?? data.fieldIndex)].id;
      state.fieldId = state.fieldId === id ? null : id;
    } else if (button === detailsButton) {
      state.details = !state.details;
    } else {
      return;
    }
    draw();
    if (data.starField != null || data.relatedTable != null) aside.scrollTop = 0;
    if (data.relatedTable != null || data.tableIndex != null) {
      const core = atlas.querySelector('.is-core:not(:disabled)');
      core?.focus({preventScroll: true});
      if (core) {
        if (viewport) {
          // The star may still be in flight. Its destination is at the top of the atlas.
          const top = atlas.getBoundingClientRect().top;
          const frame = viewport.getBoundingClientRect();
          if (top < frame.top || top + 78 > frame.bottom) panel.querySelector('.kg-window').scrollIntoView({block: 'start'});
        } else {
          const bounds = core.getBoundingClientRect();
          if (bounds.bottom < 0 || bounds.top > window.innerHeight) core.scrollIntoView({block: 'center'});
        }
      }
    } else if (data.fieldIndex != null) {
      aside.querySelector(`[data-field-index="${Number(data.fieldIndex)}"]`)?.focus({preventScroll: true});
    }
  }, {signal});
  panel.addEventListener('keydown', event => {
    if (!session.lingzhi || event.key !== 'Escape' || state.mode === 'overview' || event.target.matches('input, select')) return;
    if (state.mode === 'galaxy' && state.pick) aside.querySelector('[data-er-close]')?.click();
    else goBack();
  }, {signal});
  const shell = session.lingzhi ? host.closest('.app') : null;
  let railTransition = null;
  const queueResize = () => {
    if (resizeFrame || railTransition) return;
    resizeFrame = requestAnimationFrame(() => {
      resizeFrame = 0;
      if (signal.aborted || (lastWidth === scene.clientWidth && lastHeight === viewportHeight())) return;
      // A moving sidebar changes the viewport every frame. Lay out the stars once at its final width.
      railTransition = shell?.getAnimations().find(animation => animation.transitionProperty === 'grid-template-columns' && animation.playState === 'running');
      if (railTransition) {
        const resume = () => {railTransition = null; if (!signal.aborted) queueResize();};
        railTransition.finished.then(resume, resume);
        return;
      }
      draw(false);
    });
  };
  if (globalThis.ResizeObserver) {
    session.observer = new ResizeObserver(queueResize);
    session.observer.observe(scene);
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
  draw(false);
}

function relationDivider({arc, width, relationTop}) {
  if (!arc) return `<div class="kg-relations-divider" style="top:${relationTop}px"><span>关联表</span></div>`;
  const {radius, depth} = arc;
  return `<div class="kg-relations-arc" style="top:${relationTop - depth}px;height:${depth}px">
    <svg aria-hidden="true" width="100%" height="100%" viewBox="0 0 ${width} ${depth}" preserveAspectRatio="none">
      <path d="M0 0 A${radius} ${radius} 0 0 0 ${width} 0"/>
    </svg><span>关联表</span>
  </div>`;
}

function tableStar(table, point, width, {core = false, alerts = []} = {}) {
  const tableRename = alerts.some(event => event.table_renamed);
  const fieldChange = alerts.some(event => event.fields?.length);
  return {...point, width, key: 't:' + table.index, index: table.index, core,
    size: table.starSize + (core ? 26 : 0), label: (table.grade?'L'+table.grade+' · ':'')+table.display, hue: starHue(table.grade, table.galaxy),
    caption: core ? sourceLabel(table) : '',
    changeLabel: tableRename ? (fieldChange ? '表名与字段有变化' : '表名变更') : fieldChange ? '字段有变化' : '',
    description: `${table.display} · ${sourceLabel(table)} · ${table.fields.length} 个字段`};
}

function neighboursFor(relations, visible, table, fieldId) {
  const neighbours = new Map();
  for (const relation of relations) {
    if (!relation.members.some(member => member.table.id === table.id && (!fieldId || member.field.id === fieldId))) continue;
    const partners = new Set(relation.members.map(member => member.table).filter(other => other.id !== table.id && visible.has(other.id)));
    for (const partner of partners) {
      if (!neighbours.has(partner)) neighbours.set(partner, []);
      neighbours.get(partner).push(relation);
    }
  }
  return [...neighbours].sort(([a], [b]) => a.index - b.index);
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

function inspector(table, relations, fieldId, changedFields, history, active) {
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
  const details = selected.map(relation => {
    const ownFields = relation.members.filter(member => member.table.id === table.id).map(member => member.field.name);
    const partners = relation.members.filter(member => member.table.id !== table.id);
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
      <span><code>${esc(field.name)}</code> · ${esc(field.type)}</span>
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
