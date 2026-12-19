// Walk field relationships only. A multi-member relationship is a single hop,
// regardless of whether the overview draws it with a visual junction.
export function neighborhood(root) {
  const layers = [[root], [], []], depth = new Map([[root,0]]), links = [];
  for (let level = 0; level < 2; level++) {
    for (const source of layers[level]) {
      const targets = new Map();
      for (const group of source.groups) for (const target of group.members) {
        if (!depth.has(target)) {
          depth.set(target,level+1);
          layers[level+1].push(target);
        }
        if (depth.get(target) !== level+1) continue;
        if (!targets.has(target)) {
          const edge = {source,target,level:level+1,groups:[]};
          links.push(edge);
          targets.set(target,edge);
        }
        targets.get(target).groups.push(group);
      }
    }
  }
  return {layers, depth, links};
}

// Keep real edges between neighbours, including within the same depth. A
// multi-field relation still goes through its original junction in the graph.
export function fieldCluster(graph, data, level) {
  const nodes = data.layers.slice(0,level+1).flat();
  const members = new Set(nodes);
  const groups = new Set();
  for (const group of graph.groups) {
    if (group.members.filter(n=>members.has(n)).length < 2) continue;
    groups.add(group);
    if (group.joint) {
      nodes.push(group.joint);
      members.add(group.joint);
    }
  }
  const links = graph.links.filter(d=>groups.has(d.group) && members.has(d.target));
  return {nodes, links, groups, data, level};
}

// Simulate a copy in screen pixels. Neither D3's indices nor the user's
// original placements should change when the neighbourhood opens or closes.
export function positionCluster(d3, cluster, start, pins, box) {
  const {nodes,links} = cluster;
  const {left,top,right,bottom} = box;
  const w = Math.max(1,right-left), h = Math.max(1,bottom-top);
  const clamp = (v,min,max) => Math.max(min, Math.min(max, v));
  const origin = start.get(nodes[0].key);
  const aspect = clamp(w/h, .6, 2.4);
  const points = new Map(nodes.map((n,i)=>{
    const p = start.get(n.key);
    return [n.key,{node:n, x:p ? (p.x-origin.x)*.38 : NaN, y:p ? (p.y-origin.y)*.38 : NaN,
      radius: !i ? 30 : n.group ? 11 : 21}];
  }));
  const particles = [...points.values()];
  const edges = links.map(d=>({source:points.get(d.source.key),target:points.get(d.target.key),kind:d.kind}));
  const force = d3.forceSimulation(particles).stop()
    .force('links', d3.forceLink(edges)
      .distance(d=>d.source.node.group ? 55 : d.kind==='registered' ? 70 : 88)
      .strength(d=>d.kind==='semantic' ? .14 : .32))
    .force('repel',d3.forceManyBody().strength(d=>d.node.group ? -85 : -360))
    .force('x',d3.forceX().strength(.05/aspect))
    .force('y',d3.forceY().strength(.05*aspect))
    .force('space',d3.forceCollide(d=>d.radius).iterations(2));
  force.tick(105);
  // Fit the resulting clusters close to the clicked field, leaving room
  // for the inspector, toolbar and path hint. Never force a circular shell.
  for (const [axis,span,min,ideal] of [['x',w,left,115*Math.sqrt(aspect)],['y',h,top,105/Math.sqrt(aspect)]]) {
    const [lo,hi] = d3.extent(particles, p=>p[axis]);
    const size = Math.min(span, ideal*Math.sqrt(nodes.length), (hi-lo)*2.35);
    const scale = size/(hi-lo || 1);
    const offset = clamp(origin[axis] - (particles[0][axis]-lo)*scale, min, min+span-size);
    for (const p of particles) p[axis] = offset + (p[axis]-lo)*scale;
  }
  const spacing = clamp(Math.sqrt(w*h/nodes.length)/86,.32,1);
  for (const p of particles) {
    const pin = pins.get(p.node.key);
    if (pin) {p.fx=pin.x; p.fy=pin.y;}
    p.vx=p.vy=0;
  }
  const settle = d3.forceSimulation(particles).stop()
    .force('x',d3.forceX(p=>p.x).strength(.1))
    .force('y',d3.forceY(p=>p.y).strength(.1))
    .force('space',d3.forceCollide(p=>p.radius*spacing*1.65).iterations(2));
  for (let i=0;i<28;i++) {
    settle.tick();
    for (const p of particles) {
      if (p.fx != null) continue;
      p.x=clamp(p.x,left,right);
      p.y=clamp(p.y,top,bottom);
    }
  }
  return points;
}

const title = n => n.table.display + ' · ' + n.label;

export function mountNeighborhood({stage, signal, choose, close, change}) {
  const region = document.createElement('div');
  region.className = 'nh';
  region.hidden = true;
  region.innerHTML = `<div class="nh-actions" role="group" aria-label="关联范围">
    <button type="button" data-step="1" title="只看与所选字段直接相连的字段">直接关联 <b></b></button>
    <button type="button" data-step="2" title="同时显示通过一个中间字段关联的字段">含间接关联 <b></b></button>
    <button type="button" class="nh-back" title="上一个字段" aria-label="上一个字段">↶</button>
    <button type="button" class="nh-close">收起</button>
  </div>
  <div class="nh-route" role="status" aria-live="polite"></div>`;
  stage.querySelector('.mn-tools').before(region);
  const controls = region.querySelector('.nh-actions');
  const back = controls.querySelector('.nh-back');
  const route = region.querySelector('.nh-route');
  const history = [];
  let graph, root, data, cluster, restoring;
  function render(level) {
    cluster = fieldCluster(graph, data, level);
    region.hidden = false;
    stage.classList.add('mn-expanded-field');
    back.disabled = !history.length;
    for (const button of controls.querySelectorAll('[data-step]')) {
      const i = Number(button.dataset.step);
      button.querySelector('b').textContent = (i===2 ? '+' : '') + data.layers[i].length;
      button.setAttribute('aria-pressed',String(i===level));
      button.disabled = i===2 && !data.layers[i].length;
    }
    describe(null);
    change(cluster);
  }
  function describe(node) {
    const n = node && graph.byKey.get(node.key);
    if (!n || n===root || !(data.depth.get(n)<=cluster.level)) {
      route.textContent = !data.layers[1].length ? '当前筛选下暂无直接关联' :
        !data.layers[2].length ? '没有更多间接关联 · 拖动可调整位置' :
        '拖动调整位置 · 悬停查看路径 · 再点所选字段收起';
      return null;
    }
    const fields = new Set([n.key]), groups = new Set();
    const incoming = data.links.filter(link=>link.target===n);
    for (let depth=data.depth.get(n);depth>0;depth--) {
      for (const link of data.links) if (link.level===depth && fields.has(link.target.key)) {
        fields.add(link.source.key);
        for (const g of link.groups) groups.add(g.relation);
      }
    }
    const via = incoming[0].source;
    route.textContent = (via===root ? [root,n] : [root,via,n]).map(title).join(' → ') +
      (incoming.length>1 ? ' · 共 '+incoming.length+' 条最短路径' : '');
    return {fields,groups};
  }
  controls.addEventListener('click', event=>{
    const button = event.target.closest('button');
    if (!button || button.disabled) return;
    if (button.classList.contains('nh-close')) return close();
    if (button===back) {
      restoring = history.pop();
      choose(graph.byKey.get(restoring.key));
      if (back.disabled) controls.querySelector('[aria-pressed="true"]').focus({preventScroll:true});
    } else if (button.dataset.step && Number(button.dataset.step)!==cluster.level) {
      render(Number(button.dataset.step));
    }
  },{signal});
  function show(next, key, refresh) {
    const node = next.byKey.get(key);
    if (!node?.field) return hide();
    const same = graph===next && root===node;
    if (same && !refresh) return;
    if (graph!==next) history.length = 0;
    else if (root && root!==node && !restoring) history.push({key:root.key,level:cluster.level});
    if (history.length>50) history.shift();
    const level = restoring?.level || (same ? cluster.level : 1);
    restoring = null;
    root = node;
    graph = next;
    data = neighborhood(root);
    render(level);
  }
  function hide() {
    if (region.hidden) return;
    region.hidden = true;
    stage.classList.remove('mn-expanded-field');
    root = graph = data = cluster = null;
    history.length = 0;
    change(null);
  }
  return {show, hide, describe};
}
