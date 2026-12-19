import {mountNeighborhood, positionCluster} from './field-neighborhood.js?v=2';

const fieldKey = (table, field) => JSON.stringify(['field', table.id, field.id]);
const types = {source: '数据来源', table: '逻辑表', field: '字段', joint: '跨表关系'};

export function networkAccepts(relation, filter) {
  if (relation.kind === 'semantic') return filter === 'all' || filter === 'semantic';
  if (filter === 'catalog' || filter === 'all') return true;
  const registered = relation.kind === 'confirmed' || relation.kind === 'reference';
  return filter === 'registered' ? registered : filter === 'candidates' && !registered;
}

// Group matching explanations for a single field without implying links
// between its neighbours. The graph still retains every original pair.
export function fieldEvidence(groups, field) {
  const byReason = new Map(), result = [];
  for (const group of groups) {
    if (group.relation.kind !== 'semantic') {
      result.push(group);
      continue;
    }
    const {note} = group.relation;
    if (!byReason.has(note)) {
      const entry = {relation: group.relation, members:[field]};
      result.push(entry);
      byReason.set(note, entry);
    }
    byReason.get(note).members.push(...group.members.filter(member => member !== field));
  }
  return result;
}

// A relationship is a set, not necessarily a pair. Keep the original membership
// and give larger sets one junction instead of inferring a clique of joins.
export function metadataGraph(tables, relations, sources, source, filter, focus = null) {
  const nodes = [], links = [], groups = [], byKey = new Map();
  const visible = relations.filter(r => networkAccepts(r,filter) &&
    (!focus || r.members.some(m => m.table.id === focus.id)));
  const partners = new Set();
  if (focus) for (const {members} of visible) {
    for (const {table, field} of members) partners.add(fieldKey(table,field));
  }
  function add(type, key, label, data, parent) {
    const node = {type, key, label, ...data, parent, children: [], groups: [], index: nodes.length};
    nodes.push(node);
    byKey.set(key, node);
    if (parent) {
      parent.children.push(node);
      links.push({source: parent, target: node, kind: type});
    }
    return node;
  }
  for (const table of tables) {
    if (source && table.source !== source) continue;
    const fields = !focus || table.id === focus.id ? table.fields :
      table.fields.filter(field => partners.has(fieldKey(table,field)));
    if (focus && table.id !== focus.id && !fields.length) continue;
    const key = JSON.stringify(['source', table.source]);
    const root = focus ? null : byKey.get(key) || add('source', key, sources.get(table.source), {source: table.source});
    const primary = focus?.id === table.id;
    const owner = add('table', JSON.stringify(['table', table.id]), table.display, {table, primary}, root);
    for (const field of fields) {
      add('field', fieldKey(table, field), field.label || field.name, {table, field, primary}, owner);
    }
  }
  for (const relation of visible) {
    const members = relation.members.map(({table, field}) => byKey.get(fieldKey(table, field))).filter(Boolean);
    const semantic = relation.kind === 'semantic';
    if (members.length < 2 || (!semantic && new Set(members.map(n => n.table.id)).size < 2)) continue;
    const kind = semantic ? 'semantic' : networkAccepts(relation, 'registered') ? 'registered' : 'candidate';
    const group = {relation, kind, members};
    groups.push(group);
    for (const node of members) node.groups.push(group);
    if (members.length === 2) {
      links.push({source: members[0], target: members[1], kind, group});
    } else {
      const key = JSON.stringify(['joint', relation.kind, ...members.map(n => n.key)]);
      group.joint = add('joint', key, relation.label, {group});
      for (const node of members) links.push({source: group.joint, target: node, kind, group});
    }
  }
  for (const n of nodes) {
    n.linked = n.groups.some(g => g.kind !== 'semantic');
    n.radius = n.type === 'source' ? 18 : n.type === 'table' ? (n.primary ? 21 : 12) :
      n.type === 'joint' ? 5 : (n.linked ? 6 : 4.5) + Math.min(4, Math.sqrt(n.groups.length));
    const item = n.field || n.table;
    n.text = [n.label, n.source, item?.name, item?.physical_name, item?.definition, ...(item?.aliases || [])]
      .filter(Boolean).join(' ').toLowerCase();
  }
  return {nodes, links, groups, byKey, focus};
}

// Seed related nodes together so disconnected sources also occupy distinct regions.
export function positionNetwork(d3, graph, width, height) {
  const {nodes, links} = graph;
  if (!nodes.length) return;
  const roots = nodes.filter(n => !n.parent && n.type !== 'joint').sort((a,b) => b.children.length - a.children.length);
  const spread = Math.sqrt(nodes.length) * 16;
  const aspect = Math.max(.45, Math.min(3, width / height));
  for (const node of nodes) {
    node.vx = node.vy = 0;
    node.x = node.y = NaN;
  }
  roots.forEach((root, i) => {
    const angle = i * Math.PI * 2 / roots.length;
    root.x = roots.length === 1 ? 0 : Math.cos(angle) * spread * Math.sqrt(aspect);
    root.y = roots.length === 1 ? 0 : Math.sin(angle) * spread / Math.sqrt(aspect);
    root.children.forEach((table, j) => {
      const a = angle + j * Math.PI * 2 / root.children.length;
      table.x = root.x + Math.cos(a) * 105;
      table.y = root.y + Math.sin(a) * 105;
      table.children.forEach((field, k) => {
        const b = a + k * Math.PI * 2 / table.children.length;
        field.x = table.x + Math.cos(b) * 45;
        field.y = table.y + Math.sin(b) * 45;
      });
    });
  });
  const focus = nodes.find(n => n.type === 'table' && n.primary);
  if (focus) focus.fx = focus.fy = 0;
  const distance = {table: 92, field: graph.focus ? 92 : 56, registered: 78, candidate: 92, semantic: 108};
  const strength = {table: .42, field: .48, registered: .23, candidate: .13, semantic: .055};
  const simulation = d3.forceSimulation(nodes).stop()
    .force('link', d3.forceLink(links).distance(d => distance[d.kind]).strength(d => strength[d.kind]))
    .force('charge', d3.forceManyBody().strength(n => n.type === 'source' ? -700 : n.type === 'table' ? -300 : -74))
    .force('x', d3.forceX().strength(.038 / aspect))
    .force('y', d3.forceY().strength(.038 * aspect))
    .force('space', d3.forceCollide(n => n.radius + (n.type === 'field' ? 8 : 17)));
  simulation.tick(nodes.length > 600 ? 65 : 145);
  if (focus) focus.fx = focus.fy = null;
  for (const [axis, size, pad] of [['x', width, width < 620 ? 28 : 54], ['y', height, 42]]) {
    const [lo, hi] = d3.extent(nodes, n => n[axis]);
    const scale = Math.min(graph.focus ? 2.6 : 1.65, Math.max(1, size - 2 * pad) / (hi - lo || 1));
    for (const n of nodes) n[axis] = size / 2 + (n[axis] - (hi + lo) / 2) * scale;
  }
  // Fit the physics coordinates to the viewport, then resolve collisions in
  // actual screen pixels. A narrow screen otherwise compresses entire clusters.
  graph.scale = Math.min(1.15, Math.max(.55, Math.sqrt(width * height / nodes.length) / 52));
  const margin = Math.min(1, graph.scale);
  const radius = n => (n.radius + (n.type === 'source' ? 21 : n.type === 'table' ? 19 : 5)) * margin;
  // Reserve space under the larger hubs using fixed collision points. The
  // points belong to the layout only and are never counted as catalog nodes.
  const spacers = [];
  for (const n of nodes) {
    if (!n.labelWidth || (n.type !== 'source' && (n.type !== 'table' || width < 620))) continue;
    const half = Math.min(n.labelWidth/2, 86);
    for (let dx = -half+6; dx <= half+6; dx += 12) {
      if (Math.abs(dx) > radius(n) * .65) spacers.push({owner:n, dx, fx:n.x, fy:n.y});
    }
  }
  function alignSpacers() {
    for (const s of spacers) {
      s.x = s.fx = s.owner.x + s.dx;
      s.y = s.fy = s.owner.y + s.owner.radius * graph.scale + 12;
    }
  }
  alignSpacers();
  const settle = d3.forceSimulation([...nodes, ...spacers]).stop()
    .force('x', d3.forceX(n => n.x).strength(.12))
    .force('y', d3.forceY(n => n.y).strength(.12))
    .force('space', d3.forceCollide(n => n.owner ? 9 : radius(n)).iterations(2));
  for (let i = 0; i < 36; i++) {
    alignSpacers();
    settle.tick();
    for (const n of nodes) {
      const r = radius(n);
      n.x = Math.min(width-r, Math.max(r, n.x));
      const bottom = n.x > width - 238 - r ? height - 56 : height;
      n.y = Math.min(bottom-r, Math.max(r, n.y));
    }
  }
}

const iconPaths = {
  source: 'M-8 -5.5a8 3 0 1 0 16 0a8 3 0 1 0 -16 0v11a8 3 0 0 0 16 0v-11M-8 0a8 3 0 0 0 16 0',
  table: 'M-6 -5h12v10h-12ZM-6 -1.5h12M-1 -1.5v6.5'
};
const legend = `<span><i class="mn-table"></i>逻辑表</span>
  <span><i class="mn-field"></i>字段</span><span><i class="mn-linked"></i>关联字段</span>
  <span><i class="mn-member"></i>归属</span><span><i class="mn-registered"></i>已确认或已登记</span>
  <span><i class="mn-candidate"></i>候选关系</span>
  <span><i class="mn-semantic"></i>同表语义</span><span><i class="mn-cross"></i>跨表语义</span>`;

export function mountFullscreen(panel, signal, redraw) {
  const frame = panel.querySelector('.kg-window');
  const button = frame.querySelector('.mn-full');
  const active = () => frame.classList.contains('mn-expanded');
  const update = value => {
    if (signal.aborted) return;
    frame.classList.toggle('mn-expanded',value);
    button.setAttribute('aria-pressed',String(value));
    button.querySelector('span').textContent = value ? '退出全屏' : '全屏';
    redraw();
  };
  document.addEventListener('fullscreenchange', () => update(document.fullscreenElement === frame), {signal});
  button.addEventListener('click', async () => {
    if (document.fullscreenElement === frame) return document.exitFullscreen();
    if (active()) return update(false);
    // Embedded browsers can disallow native fullscreen. Fill the viewport there.
    try { await frame.requestFullscreen(); }
    catch { update(true); }
  }, {signal});
  document.addEventListener('keydown', event => {
    if (active() && event.key === 'Escape') {
      if (document.fullscreenElement === frame) document.exitFullscreen();
      else update(false);
    }
  }, {signal});
  return {active};
}

export function mountMetadataNetwork({panel, stage, tables, relations, sources, relationLabels, search, signal, esc, selection, explore, onFocus}) {
  const d3 = globalThis.d3;
  stage.innerHTML = `<svg class="mn-map" role="group" aria-label="元数据图谱，选择节点查看详情"></svg>
    <div class="mn-tip" hidden></div><div class="mn-message" role="status" hidden></div>
    <div class="mn-tools">
      <button type="button" class="mn-names" aria-pressed="false" title="在空白处显示更多字段名">字段名</button>
      <button type="button" data-zoom="out" aria-label="缩小">−</button>
      <button type="button" data-zoom="reset" aria-label="还原视图" title="还原视图">100%</button>
      <button type="button" data-zoom="in" aria-label="放大">+</button>
      <button type="button" data-zoom="fit" aria-label="适应画布" title="适应画布"><svg viewBox="0 0 20 20" width="17" height="17" aria-hidden="true"><path d="M3 8V3H8M12 3H17V8M17 12V17H12M8 17H3V12" fill="none" stroke="currentColor" stroke-width="1.8"/></svg></button>
    </div>
    <aside class="mn-info" aria-label="元数据详情" hidden></aside>`;
  const info = stage.querySelector('.mn-info');
  const message = stage.querySelector('.mn-message');
  const tip = stage.querySelector('.mn-tip');
  const scaleButton = stage.querySelector('[data-zoom="reset"]');
  const namesButton = stage.querySelector('.mn-names');
  const stacked = matchMedia('(max-width:620px)');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const motion = () => !reduced.matches && !panel.classList.contains('kg-paused');
  const counts = panel.querySelector('.kg-counts');
  const svg = d3.select(stage.querySelector('.mn-map'));
  const lines = svg.append('g').attr('aria-hidden', true);
  const glints = svg.append('g').attr('aria-hidden', true).attr('class','mn-glints');
  const points = svg.append('g');
  const labels = svg.append('g').attr('aria-hidden', true).attr('class', 'mn-labels');
  let graph, modelKey, width, height, paths, dots, texts, selected, hovered, matches, term;
  let fieldGraph, fieldScope, scene, cluster, tween, dragging;
  const pins = new Map();
  const close = () => onFocus ? onFocus(graph.focus, null) : clear();
  const hops = mountNeighborhood({
    stage, signal, close, change: expand,
    choose: n => onFocus ? onFocus(n.table, n.field.id) : select(graph.byKey.get(n.key))
  });
  function syncHops(refresh = false) {
    if (selected?.field) hops.show(fieldGraph, selected.key, refresh);
    else hops.hide();
  }

  // The overview and its expanded neighbourhood share nodes, paths, zoom
  // and drag handlers. Add fields beyond a table's local view only as needed.
  function expand(next) {
    svg.interrupt();
    tween?.stop();
    hovered = null;
    tip.hidden = true;
    const previous = new Map(scene.nodes.map(n=>[n.key,n]));
    const anchor = previous.get(selected?.key) || selected;
    const nodes = graph.nodes.slice(), links = graph.links.slice();
    const byKey = new Map(graph.byKey);
    if (next && graph.focus) {
      for (const node of next.nodes) {
        if (byKey.has(node.key)) continue;
        const incoming = next.data.links.find(link=>link.target===node);
        const parent = previous.get(incoming?.source.key) || anchor;
        const n = previous.get(node.key) || {...node,x:anchor.x,y:anchor.y,pos:parent.pos || parent};
        nodes.push(n);
        byKey.set(n.key,n);
      }
      const known = new Set(graph.groups.map(g=>g.relation));
      for (const edge of next.links) {
        if (known.has(edge.group.relation)) continue;
        links.push({...edge,source:byKey.get(edge.source.key),target:byKey.get(edge.target.key)});
      }
    }
    scene = {nodes,links};
    cluster = next;
    const depth = new Map(next?.nodes.map(n=>[n.key,next.data.depth.get(n) ?? -1]));
    const groups = new Set(next && [...next.groups].map(g=>g.relation));
    for (const n of nodes) n.depth = depth.get(n.key);
    for (const d of links) d.inside = groups.has(d.group?.relation) &&
      d.source.depth!=null && d.target.depth!=null;
    bindNodes();
    measureLabels();
    const dest = new Map();
    if (next) {
      const start = new Map();
      const fixed = new Map();
      const screen = p=>({x:view.applyX(p.x),y:view.applyY(p.y)});
      for (const n of nodes) {
        if (n.depth==null) continue;
        // Seed consistently on repeated toggles. Start the animation itself
        // from the current interpolated position, including mid-transition.
        start.set(n.key,screen(n));
        if (pins.has(n.key)) fixed.set(n.key,screen(pins.get(n.key)));
      }
      const right = width - (onFocus || stacked.matches ? 0 : info.offsetWidth+26);
      const floor = height * (!onFocus && stacked.matches ? .7 : 1);
      const margin = Math.min(right*.16, right<520 ? 28 : 60);
      const box = {left:margin,top:Math.min(floor*.33, width<=760 ? 86 : 76),right:right-margin,bottom:floor-74};
      for (const [key,p] of positionCluster(d3,next,start,fixed,box)) {
        dest.set(key,{x:view.invertX(p.x),y:view.invertY(p.y)});
      }
      // Make room around active fields without discarding the surrounding graph.
      const occupied = [...dest.values()];
      for (const n of graph.nodes) {
        if (dest.has(n.key)) continue;
        let {x,y} = n;
        const gap = (n.radius+25)/view.k;
        for (const p of occupied) {
          const dx=x-p.x, dy=y-p.y, dist=Math.hypot(dx,dy);
          if (dist<gap) {
            const a = Math.atan2(dy,dx);
            x=p.x+Math.cos(a)*gap;
            y=p.y+Math.sin(a)*gap;
          }
        }
        dest.set(n.key,{x,y});
      }
    } else pins.clear();
    const moves = nodes.map(n=>{
      const from = n.pos || n;
      const to = dest.get(n.key) || n;
      return {n,x:from.x,y:from.y,dx:to.x-from.x,dy:to.y-from.y,r:n.r};
    });
    function frame(t) {
      for (const m of moves) {
        if (m.n.manual) continue;
        m.n.pos = t===1 && !next ? null : {x:m.x+t*m.dx,y:m.y+t*m.dy};
      }
      paint(t);
      if (t===1) labels.attr('opacity',null);
      else labels.attr('opacity',.12+.88*Math.abs(2*t-1)**3);
    }
    for (const m of moves) {m.n.manual=false; m.n.startRadius=m.r;}
    highlight();
    updateFooter();
    if (!motion()) {tween=null; frame(1); return;}
    frame(0);
    const timer = d3.timer(ms=>{
      const t = Math.min(1,ms/(next?600:440));
      frame(d3.easeCubicInOut(t));
      if (t===1) {timer.stop(); tween=null;}
    });
    tween = {stop:()=>timer.stop(), finish:()=>{timer.stop(); frame(1);}};
  }
  function stopMotion() {
    svg.interrupt();
    tween?.finish();
    tween = null;
    stage.getAnimations({subtree:true}).forEach(a => a.cancel());
  }
  signal.addEventListener('abort', () => {svg.interrupt(); tween?.stop();}, {once:true});
  reduced.addEventListener('change', () => {if (reduced.matches) stopMotion();}, {signal});
  let view = d3.zoomIdentity;
  const zoom = d3.zoom().scaleExtent([.35, 8]).duration(0).on('zoom', event => {
    view = event.transform;
    scaleButton.textContent = Math.round(view.k * 100) + '%';
    tip.hidden = true;
    paint();
  });
  svg.call(zoom).on('dblclick.zoom', null).on('click', () => {
    if (onFocus && selected?.field) onFocus(graph.focus, null);
    else clear();
  });
  const drag = d3.drag().clickDistance(3)
    .on('start', () => {svg.interrupt(); tip.hidden = true;})
    .on('drag', (event, n) => {
      if (!dragging) {
        dragging = n;
        stage.classList.add('mn-dragging');
        hideTip();
      }
      const from = n.pos || n;
      const pos = {x:from.x+event.dx/view.k, y:from.y+event.dy/view.k};
      n.manual = true;
      if (cluster && n.depth!=null) {
        n.pos = pos;
        pins.set(n.key,pos);
      } else {
        Object.assign(n,pos);
        n.pos = null;
      }
      paint();
    })
    .on('end',()=>{
      dragging=null;
      stage.classList.remove('mn-dragging');
    });

  function paint(progress = 1) {
    if (!graph) return;
    const size = Math.min(1.35, (graph.scale || 1) * Math.sqrt(view.k));
    const compact = width<620 || height<380;
    for (const n of scene.nodes) {
      const p = n.pos || n;
      n.sx = view.applyX(p.x);
      n.sy = view.applyY(p.y);
      const r = n.depth===0 ? 18 : n.depth===1 ? 10 : n.depth===2 ? 7.5 : 0;
      const target = r ? r * (compact ? .74 : 1) * Math.min(1.25, Math.max(.8,Math.sqrt(view.k))) : size*n.radius;
      n.r = progress===1 ? target : (n.startRadius || 0)*(1-progress)+target*progress;
    }
    dots.attr('transform', n => `translate(${n.sx},${n.sy}) scale(${n.r/n.radius})`);
    const curve = ({source: a, target: b, group}) => {
      if (!group) return `M${a.sx},${a.sy}L${b.sx},${b.sy}`;
      const bend = group.kind === 'semantic' ? -.14 : .09;
      const cx = (a.sx + b.sx) / 2 + (b.sy - a.sy) * bend;
      const cy = (a.sy + b.sy) / 2 - (b.sx - a.sx) * bend;
      return `M${a.sx},${a.sy}Q${cx},${cy} ${b.sx},${b.sy}`;
    };
    paths.attr('d',curve);
    glints.selectAll('path').attr('d',curve);
    if (progress>0 && progress<1) {
      texts.attr('transform',n=>'translate('+(n.sx+(n.labelDX || 0))+','+(n.sy+(n.labelDY || 0))+')');
    } else placeLabels();
  }

  // Labels stay at reading size while zooming. Reserve node footprints first,
  // then give sources, tables and the current selection priority over leaf labels.
  function placeLabels() {
    const visible = scene.nodes.filter(n => n.sx >= 0 && n.sx <= width && n.sy >= 0 && n.sy <= height &&
      (!cluster || n.depth!=null || n.type==='source' || n.type==='table'));
    const boxes = visible.filter(n=>!cluster || n.depth!=null).map(n => [n.sx-n.r, n.sy-n.r, n.sx+n.r, n.sy+n.r]);
    if (cluster) {
      boxes.push([0,0,width,width<=760?64:52]);
      if (stacked.matches && !onFocus) boxes.push([0,height*.7-40,width,height]);
      else if (!onFocus) boxes.push([width-info.offsetWidth-24,0,width,height]);
      if (width>760) boxes.push([0,height-48,width,height]);
    }
    boxes.push([width-238, height-56, width, height]);
    function priority(n) {
      if (n === selected) return 0;
      if (cluster) return n.depth ?? 3;
      if (matches?.has(n)) return 1;
      if (n.type==='source' || n.primary) return 2;
      return n.type==='table' ? 3 : n.group ? 4 : n.groups.length ? 5 : 6;
    }
    const density = width * height / Math.max(1, visible.length);
    const show = new Set();
    for (const n of visible.sort((a,b) => priority(a) - priority(b))) {
      if (cluster && (n.group || (n.depth==null && (width<760 || (n.type!=='source' && !showNames))))) continue;
      if (!showNames && !n.active && priority(n) > 3 && (
        (width < 620 && view.k < 1.6) ||
        (priority(n) === 5 && view.k < 1.3 && (density < 6500 || n.groups.some(g => g.joint))) ||
        (priority(n) === 6 && view.k < 1.85 && density < 7600)
      )) continue;
      const w = n.labelWidth / 2 + 3, h = n.caption ? 17 : 9, gap = n.r + (n.depth===0 ? 10 : 3);
      const offsets = [[0,gap+h],[0,-gap-h],[gap+w,0],[-gap-w,0],
        [w*.75,gap+h],[-w*.75,gap+h],[w*.75,-gap-h],[-w*.75,-gap-h]];
      for (const [dx,dy] of offsets) {
        const x = n.sx+dx, y = n.sy+dy;
        if (x-w < 0 || y-h < 0 || x+w > width || y+h > height) continue;
        if (boxes.some(([l,t,r,b]) => x+w > l && x-w < r && y+h > t && y-h < b)) continue;
        boxes.push([x-w,y-h,x+w,y+h]);
        n.labelDX = dx;
        n.labelDY = dy-(n.caption?8:0);
        show.add(n);
        break;
      }
    }
    texts.attr('display', n => show.has(n) ? null : 'none')
      .attr('transform',n=>show.has(n) ? 'translate('+(n.sx+n.labelDX)+','+(n.sy+n.labelDY)+')' : null);
  }

  function highlight() {
    if (cluster) {
      const trace = hops.describe(hovered);
      const active = n => n.depth!=null && (!trace || (n.group ? trace.groups.has(n.group.relation) : trace.fields.has(n.key)));
      for (const n of scene.nodes) n.active = active(n);
      dots.classed('is-dim',n=>!n.active).classed('is-selected',n=>n===selected);
      texts.classed('is-dim',n=>!n.active);
      const visible = d=>d.inside && (!trace || (trace.groups.has(d.group.relation) && d.source.active && d.target.active));
      paths.classed('is-dim',d=>!visible(d)).classed('is-active',visible)
        .classed('nh-traced',d=>!!trace && visible(d));
      glints.attr('opacity',1).selectAll('path').attr('visibility',d=>visible(d)?null:'hidden');
      placeLabels();
      return;
    }
    glints.selectAll('path').attr('visibility',null);
    const active = new Set(), center = hovered || selected;
    const activeGroups = new Set();
    const seeds = center ? [center] : matches || [];
    for (const n of seeds) {
      active.add(n);
      for (let p = n.parent; p; p = p.parent) active.add(p);
      for (const child of n.children) active.add(child);
      const groups = n.group ? [n.group] : n.type === 'table' ? n.children.flatMap(c => c.groups) : n.groups;
      for (const group of groups) {
        activeGroups.add(group);
        if (group.joint) active.add(group.joint);
        for (const member of group.members) {
          active.add(member);
          active.add(member.parent);
        }
      }
    }
    const dim = !!(center || matches);
    glints.attr('opacity',dim ? 0 : 1);
    for (const n of graph.nodes) n.active = active.has(n);
    dots.classed('is-dim', n => dim && !n.active).classed('is-selected', n => n === selected || !!matches?.has(n));
    const connected = d => d.group ? activeGroups.has(d.group) : d.source.active && d.target.active;
    paths.classed('is-dim', d => dim && !connected(d)).classed('is-active', connected);
    texts.classed('is-dim', n => dim && !n.active);
    placeLabels();
  }

  function showTip(n) {
    if (dragging || tween) return;
    hovered = n;
    highlight();
    const name = n.field?.name || n.table?.name;
    const detail = n.group ? relationLabels[n.group.relation.kind] : types[n.type];
    tip.textContent = [detail, n.parent?.label, n.label, name !== n.label && name].filter(Boolean).join(' · ');
    tip.hidden = false;
    tip.style.left = Math.max(4, Math.min(width - tip.offsetWidth - 4, n.sx - tip.offsetWidth/2)) + 'px';
    tip.style.top = (n.sy > tip.offsetHeight + n.r + 12 ? n.sy - tip.offsetHeight - n.r - 7 : n.sy + n.r + 7) + 'px';
  }
  function hideTip() {
    tip.hidden = true;
    hovered = null;
    highlight();
  }
  function clear() {
    selected = selection = null;
    info.hidden = true;
    syncHops();
    hideTip();
    updateFooter();
  }
  function activate(n, locate) {
    if (n.field && selected?.key===n.key && cluster) return close();
    select(n,locate);
  }
  function select(n, locate = false, refresh = false) {
    if (onFocus && n.table) {
      onFocus(n.table, n.field?.id ?? null);
      return;
    }
    selected = n;
    selection = n.key;
    hideTip();
    const button = (other, label) => `<button type="button" data-node="${other.index}">${esc(label || other.label)}</button>`;
    const groupList = n.group ? [n.group] : fieldEvidence(n.groups, n);
    const item = n.field || n.table;
    info.innerHTML = `<button type="button" class="mn-close" aria-label="关闭详情">×</button>
      <small>${types[n.type]}${item?.grade ? ' · L' + esc(item.grade) : ''}</small>
      <h3>${esc(n.label)}</h3>
      ${item ? `<code>${esc(item.name)}${n.field ? ' · ' + esc(n.field.type) : ''}</code>` : ''}
      ${n.parent ? `<p>所属${types[n.parent.type]} ${button(n.parent)}</p>` : ''}
      ${n.field ? `<p>${esc(n.field.definition || '字段含义待补充')}${n.field.unit ? '（' + esc(n.field.unit) + '）' : ''}</p>` : ''}
      ${n.table ? '<button type="button" class="mn-explore">进入字段探索 →</button>' : ''}
      ${n.children.length ? `<h4>${types[n.children[0].type]} · ${n.children.length}</h4>${n.children.map(c => button(c)).join('')}` : ''}
      ${groupList.map(({relation, members}) => `<h4>${esc(relationLabels[relation.kind])} · ${esc(relation.label)}</h4>
        <p>${esc(relation.note)}</p>${members.filter(m => m !== n).map(m => button(m, m.parent.label + ' · ' + m.label)).join('')}`).join('')}`;
    info.hidden = false;
    info.scrollTop = 0;
    if (motion()) info.animate([{opacity:0,transform:'translateX(16px)'},{opacity:1,transform:'none'}],
      {duration:320,easing:'cubic-bezier(.2,.8,.2,1)'});
    syncHops(refresh);
    updateFooter();
    if (n.field) return;
    const right = width - info.offsetWidth - 32;
    const bottom = height - info.offsetHeight - 25;
    const compact = width <= 620;
    if (locate || (compact ? n.sy > bottom : n.sx > right)) {
      const k = locate ? Math.max(1.5,view.k) : view.k;
      const x = compact ? width/2 : right/2, y = compact ? bottom/2 : height/2;
      svg.interrupt();
      const camera = motion() ? svg.transition().duration(460).ease(d3.easeCubicInOut) : svg;
      camera.call(zoom.transform, d3.zoomIdentity.translate(x - n.x*k, y - n.y*k).scale(k));
    }
  }
  info.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.matches('.mn-close')) clear();
    else if (button.matches('.mn-explore')) explore(selected.table, selected.field?.id ?? null);
    else if (button.dataset.node) select(graph.nodes[Number(button.dataset.node)], true);
  }, {signal});
  let showNames = !!onFocus;
  namesButton.setAttribute('aria-pressed', String(showNames));
  namesButton.addEventListener('click', () => {
    showNames = !showNames;
    namesButton.setAttribute('aria-pressed', String(showNames));
    placeLabels();
  }, {signal});
  stage.querySelector('.mn-tools').addEventListener('click', event => {
    const action = event.target.closest('button')?.dataset.zoom;
    if (!action) return;
    const factor = action === 'in' ? 1.3 : action === 'out' ? 1/1.3 : 0;
    svg.interrupt();
    if (factor) (motion() ? svg.transition().duration(280).ease(d3.easeCubicOut) : svg).call(zoom.scaleBy, factor);
    else if (cluster) {
      if (action==='fit') pins.clear();
      svg.call(zoom.transform,d3.zoomIdentity);
      syncHops(true);
    }
    else {
      clear();
      if (action === 'fit') positionNetwork(d3, graph, width, height);
      if (onFocus) onFocus(graph.focus, null);
      svg.call(zoom.transform, d3.zoomIdentity);
    }
  }, {signal});
  search.addEventListener('keydown', event => {
    if (stage.hidden || event.isComposing || event.key !== 'Enter' || !matches?.size) return;
    const list = [...matches];
    select(list[(list.indexOf(selected) + 1) % list.length], true);
  }, {signal});

  function bindNodes() {
    // Only a handful of real links carry a travelling highlight at once.
    const ranked = scene.links.filter(d=>cluster ? d.inside : d.group || d.kind==='table');
    const stride = Math.max(1, Math.ceil(ranked.length/14));
    glints.selectAll('path').data(ranked.filter((_,i)=>i%stride===0)).join('path')
      .attr('pathLength',1).style('animation-delay',(_,i)=> (-i*.69)+'s');
    paths = lines.selectAll('path').data(scene.links).join('path').attr('class', d => 'mn-edge mn-' + d.kind)
      .attr('data-scope', d => d.kind === 'semantic' ? (d.source.table === d.target.table ? 'local' : 'cross') : null);
    paths.selectAll('title').data(d => d.group ? [d] : []).join('title')
      .text(d => `${d.source.label} ↔ ${d.target.label} · ${relationLabels[d.group.relation.kind]}\n${d.group.relation.note}`);
    dots = points.selectAll('g').data(scene.nodes, n => n.key).join(enter=>{
      const g = enter.append('g');
      g.append('circle').attr('class','mn-halo');
      g.append('circle').attr('class','mn-wave');
      g.append('circle').attr('class','mn-dot');
      g.filter(n => iconPaths[n.type]).append('path').attr('d',n => iconPaths[n.type]);
      return g;
    })
      .attr('data-depth', n=>n.depth)
      .attr('aria-expanded',n=>n.field ? String(n.depth===0) : null)
      .attr('class', n => 'mn-node mn-' + (n.linked ? 'linked' : n.type))
      .attr('role','button').attr('tabindex', 0)
      .attr('aria-label', n => [types[n.type], n.parent?.label, n.label].filter(Boolean).join(' · '))
      .on('click', (event,n) => {event.stopPropagation(); activate(n);})
      .on('keydown', (event,n) => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        event.preventDefault();
        activate(n, true);
      })
      .on('pointerenter focus', (event,n) => showTip(n))
      .on('pointerleave blur', hideTip).call(drag);
    dots.select('.mn-halo').attr('r', n => Math.max(10,n.radius+4));
    dots.select('.mn-wave').attr('r', n => n.radius+2);
    dots.select('.mn-dot').attr('r', n => n.radius);
    if (cluster) dots.filter(n=>n.depth!=null).raise();
    texts = labels.selectAll('text').data(scene.nodes,n=>n.key).join('text')
      .attr('data-depth',n=>n.depth)
      .on('pointerenter',(event,n)=>showTip(n)).on('pointerleave',hideTip)
      .on('click',(event,n)=>{event.stopPropagation(); activate(n);}).call(drag)
      .attr('class', n => 'mn-' + n.type + (n.primary ? ' mn-primary' : ''));
  }
  function measureLabels() {
    const names = new Map();
    for (const n of cluster?.nodes || []) {
      if (n.field) names.set(n.label,(names.get(n.label) || 0)+1);
    }
    texts.text(n => {
      n.caption = width>=620 && n.depth!=null && n.field && names.get(n.label)>1;
      const name = width < 1200 && n.type === 'source' ? n.label.split(' · ')[0] : n.label;
      const limit = width < 620 ? 8 : 22;
      return name.length > limit ? name.slice(0,limit-1)+'…' : name;
    });
    texts.filter(n=>n.caption).append('tspan').attr('class','mn-caption').attr('x',0).attr('dy',16)
      .text(n=>n.table.display.length>14 ? n.table.display.slice(0,13)+'…' : n.table.display);
    texts.attr('display', null).each(function(n) {n.labelWidth = this.getBBox().width;});
  }
  function draw(state, nextHeight) {
    stage.style.height = nextHeight == null ? '' : nextHeight + 'px';
    nextHeight = stage.clientHeight;
    const nextWidth = stage.clientWidth;
    if (!nextWidth) return;
    const focus = onFocus ? state.table : null;
    const key = JSON.stringify([state.source, state.filter, focus?.id]);
    const changed = modelKey !== key;
    const resized = width !== nextWidth || height !== nextHeight;
    const prior = changed && cluster && fieldScope===JSON.stringify([state.source,state.filter]) ?
      new Map(scene.nodes.map(n=>[n.key,n.pos || n])) : null;
    if (changed || resized) {
      tween?.stop();
      tween=null;
      labels.attr('opacity',null);
      if (!prior || resized) pins.clear();
      cluster = null;
    }
    if (changed) {
      graph = metadataGraph(tables, relations, sources, state.source, state.filter, focus);
      const scope = JSON.stringify([state.source,state.filter]);
      if (scope !== fieldScope) {
        fieldScope = scope;
        fieldGraph = focus ? metadataGraph(tables,relations,sources,state.source,state.filter) : graph;
      }
      modelKey = key;
      hovered = null;
      tip.hidden = true;
    }
    if (changed || resized) {
      scene=graph;
      for (const n of graph.nodes) {n.depth=null; n.pos=prior?.get(n.key);}
      for (const edge of graph.links) edge.inside=false;
      bindNodes();
      width = nextWidth;
      height = nextHeight;
      measureLabels();
      positionNetwork(d3, graph, width, height);
      svg.interrupt().call(zoom.transform, d3.zoomIdentity);
      if (changed && !prior && motion()) {
        dots.each(function(n) {
          const delay = Math.hypot(n.x-width/2,n.y-height/2) * .48;
          this.querySelector('.mn-dot').animate([
            {opacity:0,transform:'scale(.15)'},{opacity:1,transform:'scale(1.22)',offset:.68},
            {opacity:1,transform:'scale(1)'}
          ], {duration:480,delay,fill:'backwards',easing:'ease-out'});
        });
        lines.node().animate([{opacity:0},{opacity:1}],{duration:720,easing:'ease-out'});
        svg.node().animate([{transform:'scale(.93)'},{transform:'scale(1)'}],
          {duration:720,easing:'cubic-bezier(.2,.7,.2,1)'});
      }
    }
    if (term !== undefined && term !== state.search) clear();
    term = state.search;
    matches = term ? new Set(graph.nodes.filter(n => n.text.includes(term))) : null;
    if (focus) {
      hovered = null;
      info.hidden = tip.hidden = true;
      selected = term ? null : graph.nodes.find(n => n.primary && n.field && n.field.id === state.fieldId);
    } else if (changed || resized) {
      const n = graph.byKey.get(selection);
      if (n) select(n,false,true);
      else clear();
    }
    syncHops(!!focus && (changed || resized));
    highlight();
    updateFooter();
    message.hidden = graph.nodes.length > 0 && matches?.size !== 0;
    message.textContent = !graph.nodes.length ? '当前目录暂无可见元数据' : '未找到匹配节点，请更换关键词或来源';
  }
  function updateFooter() {
    if (stage.hidden || !graph) return;
    const key = panel.querySelector('.kg-legend');
    if (cluster) {
      const fields = cluster.nodes.filter(n=>n.field).length-1;
      counts.textContent = `已展开 ${fields} 个关联字段 · ${cluster.links.length} 条连线`;
      key.innerHTML = '<span><i class="nh-key-root"></i>所选字段</span><span><i class="nh-key-one"></i>直接关联</span><span><i class="nh-key-two"></i>间接关联</span><span><i class="mn-registered"></i>已确认或已登记</span><span><i class="mn-candidate"></i>候选关系</span><span><i class="mn-semantic"></i>同表语义</span><span><i class="mn-cross"></i>跨表语义</span>';
      return;
    }
    const fields = graph.nodes.filter(n => n.type === 'field').length;
    const owners = graph.nodes.filter(n => n.type === 'table').length;
    const semantic = graph.groups.filter(g => g.kind === 'semantic').length;
    counts.textContent = (matches ? `匹配 ${matches.size} 个节点 · ` : '') + `${owners} 张表 · ${fields} 个字段 · ${graph.groups.length - semantic} 组目录关系 · ${semantic} 条语义关联`;
    key.innerHTML = (graph.focus ? '' : '<span><i class="mn-source"></i>数据来源</span>') + legend;
  }
  function exploreCurrent(previous) {
    const n = selected || matches?.values().next().value;
    const table = n?.table || n?.group?.members[0].table || n?.children[0]?.table ||
      graph.nodes.find(node => node.table === previous)?.table || graph.nodes.find(node => node.table)?.table;
    if (table) explore(table, n?.field?.id ?? null);
  }
  return {stage, draw, clear, exploreCurrent, stopMotion, selection: () => selection, groups: () => graph.groups,
    needsResize: () => height !== stage.clientHeight};
}
