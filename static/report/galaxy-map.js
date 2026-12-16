// Positions depend on the visible catalog, never on data rows. Keep indices
// local to a table: different sources can use the same field identifier.
const tau = Math.PI * 2;
const origin = {x: 0, y: 0};
const fieldKey = (table, field) => JSON.stringify([table.id, field.id]);
const registered = link => link.kind === 'confirmed' || link.kind === 'reference';
export const acceptsRelation = (link, filter) =>
  filter === 'all' || (filter === 'registered') === registered(link);
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);
const mean = nodes => ({
  x: nodes.reduce((n, p) => n + p.x, 0) / nodes.length,
  y: nodes.reduce((n, p) => n + p.y, 0) / nodes.length
});

// Prefer central positions for highly connected tables. Place their partners
// nearby, leaving a separate, non-overlapping region for each field cluster.
function positionTables(groups, availableWidth, minHeight) {
  const count = groups.length;
  // The shortest chord must accommodate a 28px button. Expand the canvas
  // for exceptionally wide tables instead of breaking their ring into rows.
  let minCell = 0;
  for (const group of groups) {
    const n = group.fields.length;
    group.radius = Math.max(58 + Math.min(n, 16) * 2, n > 1 ? Math.ceil(14.5 / Math.sin(Math.PI / n)) : 0);
    minCell = Math.max(minCell, 2 * group.radius + 48);
  }
  const width = Math.max(availableWidth, minCell);
  if (!count) return {width, height: minHeight};
  const columns = Math.min(Math.ceil(Math.sqrt(count)), Math.max(1, Math.floor(width / Math.max(228, minCell))));
  const rows = Math.ceil(count / columns);
  const cellWidth = width / columns;
  // Rank in grid units to keep neighbours together when the inspector opens.
  const center = {x: 0, y: (rows - 1) / 2};
  const slots = [];
  for (let r = 0; r < rows; r++) {
    const n = Math.round(count * (r + 1) / rows) - Math.round(count * r / rows);
    const step = Math.min(columns / n, 1.16);
    for (let i = 0; i < n; i++) {
      slots.push({x: (i - (n - 1) / 2) * step, y: r});
    }
  }
  const heights = Array(rows).fill(0);
  const ranked = [...groups].sort((a, b) => b.degree - a.degree || b.fields.length - a.fields.length);
  for (const group of ranked) {
    const nearby = [...group.partners].filter(p => p.slot);
    const score = slot => distance(slot, center) * .25 + nearby.reduce((s, p) => s + distance(slot, p.slot), 0);
    let best = 0;
    for (let i = 1; i < slots.length; i++) if (score(slots[i]) < score(slots[best])) best = i;
    group.slot = slots.splice(best, 1)[0];
    const r = group.slot.y;
    heights[r] = Math.max(heights[r], 2 * group.radius + 44);
  }
  const naturalHeight = heights.reduce((sum, h) => sum + h, 0);
  const height = Math.max(minHeight, naturalHeight);
  const padding = (height - naturalHeight) / rows;
  let top = 0;
  const centers = heights.map(h => {
    top += h + padding;
    return top - (h + padding) / 2;
  });
  for (const group of groups) {
    const room = Math.min(cellWidth - 48, heights[group.slot.y] + padding - 44);
    group.radius = Math.min(room / 2, group.radius * 1.18);
    group.x = width / 2 + group.slot.x * Math.min(cellWidth, Math.max(515, minCell));
    group.y = centers[group.slot.y];
  }
  return {width, height};
}

function positionFields(group) {
  const {fields, radius, x, y} = group;
  const count = fields.length;
  // Put a pair of references to the same parent on the parent's side,
  // even if a same-name candidate also connects one of them elsewhere.
  const facing = count <= 2 && [...group.partners].find(other =>
    fields.every(field => field.partners.has(other)));
  const slots = Array.from({length: count}, (_, i) => {
    const angle = facing ? Math.atan2(facing.y - y, facing.x - x) + (i - (count - 1) / 2) * .94
      : tau * i / count + (group.table.index % 3 - 1) * .27;
    return {x: x + radius * Math.cos(angle), y: y + radius * Math.sin(angle)};
  });
  const linked = fields.filter(f => f.partners.size).sort((a, b) => b.partners.size - a.partners.size);
  for (const field of linked) {
    const toward = mean([...field.partners]);
    let best = 0;
    for (let i = 1; i < slots.length; i++) {
      if (distance(slots[i], toward) < distance(slots[best], toward)) best = i;
    }
    Object.assign(field, slots.splice(best, 1)[0]);
  }
  for (const field of fields) if (!field.partners.size) Object.assign(field, slots.pop());
}

const clamp = (n, min, max) => Math.min(max, Math.max(min, n));

// Keep manual offsets relative to the automatic layout. Polar coordinates
// retain the radius even if the inspector or the viewport changes size.
export function pinAt(group, field, x, y, layout, previous) {
  if (!field) {
    const margin = group.radius + 21;
    return {...previous,
      dx: (clamp(x, margin, layout.width - margin) - group.baseX) / layout.width,
      dy: (clamp(y, margin, layout.height - margin) - group.baseY) / layout.height};
  }
  const angles = new Map(previous?.angles);
  angles.delete(field.field.id);
  angles.set(field.field.id, Math.atan2(y - group.y, x - group.x));
  return {...previous, angles};
}

function applyPin(group, pin, size) {
  group.baseX = group.x;
  group.baseY = group.y;
  if (!pin) return;
  const {fields, radius} = group;
  const margin = radius + 21;
  group.x = clamp(group.x + (pin.dx || 0) * size.width, margin, size.width - margin);
  group.y = clamp(group.y + (pin.dy || 0) * size.height, margin, size.height - margin);
  // Start at the last grabbed field and leave a full hit target between
  // neighbours, nudging only those that would otherwise overlap.
  const [grabbed, anchor = 0] = Array.from(pin.angles || []).at(-1) || [];
  const gap = 2 * Math.asin(14 / radius);
  const positions = fields.map(node => {
    const angle = pin.angles?.get(node.field.id) ?? Math.atan2(node.y - group.baseY, node.x - group.baseX);
    return {node, delta: (angle - anchor + tau) % tau};
  }).sort((a, b) => a.delta - b.delta ||
    Number(b.node.field.id === grabbed) - Number(a.node.field.id === grabbed));
  let last = -gap;
  positions.forEach(({node, delta}, i) => {
    last = pin.angles?.size ? clamp(delta, last + gap, tau - (fields.length - i) * gap) : delta;
    node.x = group.x + radius * Math.cos(anchor + last);
    node.y = group.y + radius * Math.sin(anchor + last);
  });
}

export function galaxyLayout(tables, relations, width, minHeight, pins) {
  const nodes = new Map();
  const groups = tables.map(table => {
    const group = {table, partners: new Set(), degree: 0};
    group.fields = table.fields.map((field, index) => {
      const node = {group, field, index, partners: new Set(), links: []};
      nodes.set(fieldKey(table, field), node);
      return node;
    });
    return group;
  });
  const links = [];
  for (const link of relations) {
    const members = link.members.map(m => nodes.get(fieldKey(m.table, m.field))).filter(Boolean);
    const local = new Set(members.map(n => n.group));
    for (const node of members) {
      node.links.push(link);
      for (const other of local) if (other !== node.group) {
        node.partners.add(other);
        node.group.partners.add(other);
      }
      node.group.degree += local.size - 1;
    }
    if (local.size > 1) links.push({link, members});
  }
  const size = positionTables(groups, width, minHeight);
  for (const group of groups) positionFields(group);
  for (const group of groups) applyPin(group, pins?.get(group.table.id), size);
  return {...size, groups, nodes, links};
}

// A line through an unrelated dot looks like an extra relationship. Try
// curving around the other fields at either end before drawing the link.
function curve(a, b) {
  const length = distance(a, b);
  if (!length) return () => '';
  const dx = (b.x - a.x) / length, dy = (b.y - a.y) / length;
  const bend = Math.min(46, length * .13);
  const offsets = [bend, -bend, 0, 2 * bend, -2 * bend];
  const cost = offsets.map(() => 0);
  for (const group of [a.group, b.group]) {
    if (!group) continue;
    for (const node of group.fields) {
      if (node === a || node === b) continue;
      const x = node.x - a.x, y = node.y - a.y;
      const t = (x * dx + y * dy) / length;
      if (t <= 0 || t >= 1) continue;
      const side = y * dx - x * dy;
      offsets.forEach((offset, i) => {
        cost[i] += Math.max(0, 14 - Math.abs(side - 2 * t * (1 - t) * offset));
      });
    }
  }
  const offset = offsets[cost.indexOf(Math.min(...cost))];
  const cx = (a.x + b.x) / 2 - dy * offset, cy = (a.y + b.y) / 2 + dx * offset;
  // Keep the chosen bend stable while table groups drift.
  return () => {
    const from = a.group?.drift || origin, to = b.group?.drift || origin;
    return `M${a.x + from.x} ${a.y + from.y} Q${cx + (from.x + to.x) / 2} ${cy + (from.y + to.y) / 2} ${b.x + to.x} ${b.y + to.y}`;
  };
}

// A multi-member relation is one group, not a set of confirmed pairwise joins.
function paths({members, link}, active, labels, relationLabels, curves) {
  const hub = members.length > 2 ? mean(members) : null;
  const pairs = hub ? members.map(p => [p, hub]) : [members];
  const segments = pairs.map(([a, b]) => curve(a, b));
  const path = () => segments.map(segment => segment()).join(' ');
  curves.push(path);
  if (active) labels.push({text: relationLabels[link.kind] || link.kind, hub});
  const kind = registered(link) ? 'kg-link-registered' : 'kg-link-candidate';
  return `<path class="${kind}${active ? ' is-active' : ''}" d="${path()}"/>`;
}

export function renderGalaxy({tables, relations, width, minHeight, pick, filter, term, esc, relationLabels, pins}) {
  const {height, width: canvasWidth, groups, nodes, links} = galaxyLayout(tables, relations, width, minHeight, pins);
  const selected = pick && nodes.get(JSON.stringify([pick.tableId, pick.fieldId]));
  const accepts = link => acceptsRelation(link, filter);
  const visible = links.filter(({link}) => accepts(link));
  const active = new Set(selected?.links.filter(accepts));
  const matches = (...names) => !selected && term && names.join(' ').toLowerCase().includes(term);
  const stars = [], spokes = [];
  let found = false;
  for (const {table, fields, x, y, radius} of groups) {
    const tableMatch = matches(table.display, table.name, table.physical_name, table.galaxy?.name, table.source_label, table.source);
    const center = {table, key: 't:' + table.index, x, y, width: 2 * radius - 28, lit: !!tableMatch};
    stars.push(center);
    spokes.push('<g class="kg-spokes">');
    for (const node of fields) {
      const {field, index} = node;
      const lit = !!(node === selected || node.links.some(link => active.has(link))
        || tableMatch || matches(field.name, field.label, field.definition));
      if (lit) center.lit = true;
      spokes.push(`<path class="kg-membership${lit ? ' is-active' : ''}" d="M${x} ${y} L${node.x} ${node.y}"/>`);
      stars.push({key: `a:${table.index}:${index}`, field: true, attributeOf: table.index, index,
        x: node.x, y: node.y, width: 28, size: node === selected ? 24 : lit || node.links.some(accepts) ? 19 : 15,
        selected: node === selected, grade: field.grade, lit,
        label: selected && lit ? field.label || field.name : '',
        description: table.display + ' · ' + (field.label || field.name)});
    }
    spokes.push('</g>');
    if (center.lit) found = true;
  }
  const labels = [], curves = [];
  const pathsMarkup = spokes.join('') + visible.map(edge =>
    paths(edge, active.has(edge.link), labels, relationLabels, curves)).join('');
  const details = selected ? fieldDetails(selected, active, esc, relationLabels) : '';
  return {width: canvasWidth, height, groups, stars, pathsMarkup, labels, curves, details, target: selected, noMatch: term && !found,
    count: `${groups.length} 张逻辑表 · ${nodes.size} 个字段 · ${visible.length} 组关联`};
}

function fieldDetails(node, active, esc, relationLabels) {
  const {field, group: {table}} = node;
  const partners = new Map();
  for (const link of active) {
    for (const member of link.members) {
      const key = fieldKey(member.table, member.field);
      if (key === fieldKey(table, field)) continue;
      if (!partners.has(key)) partners.set(key, {...member, kinds: new Set()});
      partners.get(key).kinds.add(relationLabels[link.kind] || link.kind);
    }
  }
  const rows = [...partners.values()].map(({table: other, field: target, kinds}) =>
    `<button type="button" class="kg-field-row" data-related-table="${other.index}" data-related-field="${esc(target.id)}">
      <b>${esc(other.display)} ↗</b><span>${esc(target.label || target.name)}</span>
      ${target.label && target.name !== target.label ? `<code>${esc(target.name)}</code>` : ''}
      <small>${esc([...kinds].join(' · '))}</small></button>`).join('');
  return `<div class="kg-inspector-heading">
    <button type="button" class="er-dismiss" data-er-close aria-label="关闭字段信息">×</button>
    <p>${esc(table.display)}</p><h3>${esc(field.label || field.name)}</h3>
    <span><code>${esc(field.name)}</code> · ${esc(field.type || '字段')}${field.grade ? ' · L' + esc(field.grade) : ''}</span>
    ${field.definition && ![field.label, field.name].includes(field.definition) ? `<div class="kg-definition">${esc(field.definition)}</div>` : ''}
    <button class="er-open" type="button" data-related-table="${table.index}" data-related-field="${esc(field.id)}">在表中查看 →</button></div>
    <h4 class="kg-relationship-heading">关联字段 · ${partners.size}</h4>
    <div class="kg-field-list">${rows || '<p class="kg-empty">当前筛选下没有关联字段。</p>'}</div>`;
}
