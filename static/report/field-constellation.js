import {bindAtlasDrag} from './atlas-drag.js?v=0.1.57';

const edgeInset = 10;
const clamp = (value, low, high) => Math.max(low, Math.min(high, value));

// Measure separation in label widths and heights. This leaves more room near
// the top and bottom of an ellipse, where adjacent names would otherwise touch.
function orbit(count, rx, ry, phase, center, labelWidth, fieldHeight) {
  const arc = [0];
  const samples = 96;
  let lastX = rx / labelWidth, lastY = 0;
  for (let i = 1; i <= samples; i++) {
    const angle = i * 2 * Math.PI / samples;
    const x = rx * Math.cos(angle) / labelWidth;
    const y = ry * Math.sin(angle) / fieldHeight;
    arc.push(arc[i - 1] + Math.hypot(x - lastX, y - lastY));
    lastX = x;
    lastY = y;
  }
  return Array.from({length: count}, (_, i) => {
    const distance = ((phase + i / count) % 1) * arc[samples];
    const next = Math.max(1, arc.findIndex(length => length >= distance));
    const fraction = (distance - arc[next - 1]) / (arc[next] - arc[next - 1]);
    const angle = (next - 1 + fraction) * 2 * Math.PI / samples;
    return {x: Math.round(center.x + rx * Math.cos(angle)),
      y: Math.round(center.y + ry * Math.sin(angle)), width: labelWidth};
  });
}

function orbitalFields(count, width, areaHeight, labelWidth, core, fieldHeight) {
  if (!count || count > 30) return null;
  const center = {x: width / 2, y: areaHeight / 2 - 3};
  const rx = Math.max(1, (width - labelWidth) / 2 - edgeInset - width * .025);
  const ry = Math.max(1, areaHeight / 2 - fieldHeight + 3);
  const innerCount = count > 11 ? Math.round(count * .33) : 0;
  for (const phase of [.62, .69, .75, .81, .87, .94]) {
    const fields = [
      ...orbit(innerCount, rx * .55, ry * .55, phase + .08, center, labelWidth, fieldHeight),
      ...orbit(count - innerCount, rx, ry, phase, center, labelWidth, fieldHeight)
    ];
    const crowded = fields.some((p, i) =>
      (Math.abs(p.x - center.x) < (core.width + labelWidth) / 2 + 6 &&
        Math.abs(p.y - center.y) < fieldHeight + 25) ||
      fields.slice(0, i).some(q => Math.abs(p.x - q.x) < labelWidth + 5 &&
        Math.abs(p.y - q.y) < fieldHeight));
    if (!crowded) return {center, fields};
  }
  return null;
}

// Dense catalogs or narrow viewports get staggered rows above and below the
// selected table. More fields extend the atlas vertically at constant type size.
function staggeredFields(count, width, areaHeight, columns, labelWidth, rowHeight) {
  const center = {x: width / 2, y: areaHeight / 2 - 3};
  const upper = Math.ceil(count / 2);
  const fields = Array.from({length: count}, (_, i) => {
    const above = i < upper;
    const index = above ? i : i - upper;
    const row = Math.floor(index / columns);
    const inRow = Math.min(columns, (above ? upper : count - upper) - row * columns);
    const pitch = Math.min(labelWidth * 1.55, (width - 2 * edgeInset) / inRow);
    return {x: Math.round(center.x + ((index % columns) - (inRow - 1) / 2) * pitch),
      y: Math.round(center.y + (above ? -1 : 1) * (87 + rowHeight * row)),
      width: labelWidth};
  });
  return {center, fields};
}

function boundedPoint(x, y, fieldWidth, layout) {
  const margin = fieldWidth / 2 + edgeInset;
  x = clamp(x, margin, layout.width - margin);
  const bottom = layout.arc ? layout.relationTop - layout.arc.rise(x) : layout.fieldAreaHeight;
  return {x, y: clamp(y, layout.topInset, bottom - layout.bottomInset), width: fieldWidth};
}

// The divider, field rows and destinations share a circular segment. A point
// at either end of the chord sits "depth" pixels above its midpoint.
function circularArc(width) {
  const depth = Math.min(142, Math.round(width * .13));
  const radius = (width ** 2 / 4 + depth ** 2) / (2 * depth);
  const rise = x => radius - Math.sqrt(radius ** 2 - (x - width / 2) ** 2);
  return {depth, radius, rise};
}

function portalLayout(table, relatedCount, width, minHeight, linkedFields) {
  const headerWidth = Math.min(400, Math.max(width - 118, width * .6));
  const header = {x: 20 + headerWidth / 2, y: 35, width: headerWidth, height: 78};
  const arc = circularArc(width);
  const available = width - 2 * edgeInset;
  const columns = Math.max(1, Math.floor(available / (width < 480 ? 122 : 154)));
  const tableColumns = Math.max(1, Math.floor(available / 124));
  const plain = [], linked = [];
  table.fields.forEach((field, i) => (linkedFields.has(field.id) ? linked : plain).push(i));

  // Balance the arcs and give the outside row any extra fields. Keep original
  // indices for selection, the inspector and saved positions.
  function split(indices, capacity) {
    const count = Math.ceil(indices.length / capacity);
    return Array.from({length: count}, (_, i) => indices.slice(
      Math.floor(i * indices.length / count), Math.floor((i + 1) * indices.length / count)));
  }
  const rows = [...split(plain, columns), ...split(linked, columns)];
  const destinations = split(Array.from({length: relatedCount}, (_, i) => i), tableColumns);
  const hasLinks = linked.length > 0 || relatedCount > 0;
  const lane = hasLinks ? 108 : 34;
  function place(rows, firstY, spacing, inset = 0) {
    const points = [];
    let previous = [], baseline = firstY;
    rows.forEach((row, r) => {
      const spread = rows.length === 1 || width < 480 ? 1 : .76 + .24 * r / (rows.length - 1);
      const step = Math.min(available / row.length, 420);
      const labelWidth = Math.min(240, Math.floor(step) - 10);
      const span = Math.min(available - labelWidth, (row.length - 1) * 470) * spread;
      const dx = row.length === 1 ? 0 : span / (row.length - 1);
      const w = dx ? Math.min(labelWidth, Math.floor(dx) - 8) : labelWidth;
      const rowPoints = row.map((index, i) => {
        const x = Math.round((width - span) / 2 + i * dx);
        points[index] = {x, y: -Math.round(arc.rise(x)), width: w};
        return points[index];
      });
      // Different arc spans can put one row's outer labels near the preceding row.
      if (r > 0) baseline += spacing;
      for (const point of rowPoints) {
        if (inset) baseline = Math.max(baseline, inset - point.y);
        for (const other of previous) {
          if (Math.abs(point.x - other.x) < (point.width + other.width) / 2 + 4) {
            baseline = Math.max(baseline, other.y + spacing - point.y);
          }
        }
      }
      for (const point of rowPoints) point.y += baseline;
      previous = rowPoints;
    });
    return {points, baseline};
  }
  const topInset = header.height + 82;
  const {points: fields, baseline} = place(rows, 0, 100, topInset);
  const relationTop = Math.max(baseline + lane, minHeight - (hasLinks ? 108 : 0));
  const spare = relationTop - baseline - lane;
  rows.forEach((row, i) => {
    for (const index of row) fields[index].y += Math.round(spare * (i + .5) / rows.length);
  });
  const related = place(destinations, relationTop + 40, 98);
  const height = Math.max(minHeight, related.points.length ? related.baseline + 68 : relationTop);
  return {width, height, header, arc, fields, points: related.points,
    center: {x: width / 2, y: (header.height + relationTop) / 2},
    fieldAreaHeight: relationTop, relationTop, topInset, bottomInset: 30};
}

function reportLayout(count, relatedCount, width, minHeight) {
  const fieldWidth = Math.min(width - 2 * edgeInset, clamp(Math.round(width * .18), 78, 118));
  const columns = Math.max(1, Math.floor((width - 2 * edgeInset) / (fieldWidth + 10)));
  const rowsPerSide = Math.ceil(Math.ceil(count / 2) / columns);
  const fieldAreaHeight = Math.ceil(Math.max(minHeight * .79, 278, 258 + 124 * Math.max(0, rowsPerSide - 1)));
  const core = {width: Math.min(172, width * .50), height: 100};
  const {center, fields} = orbitalFields(count, width, fieldAreaHeight, fieldWidth, core, 54) ||
    staggeredFields(count, width, fieldAreaHeight, columns, fieldWidth, 62);
  const labelWidth = Math.min(width - 2 * edgeInset, clamp(Math.round(width * .19), 86, 134));
  const tableColumns = Math.max(1, Math.floor((width - 2 * edgeInset) / (labelWidth + 12)));
  const points = Array.from({length: relatedCount}, (_, i) => {
    const row = Math.floor(i / tableColumns);
    const inRow = Math.min(tableColumns, relatedCount - row * tableColumns);
    const pitch = Math.min(labelWidth * 1.68, (width - 2 * edgeInset) / inRow);
    return {x: Math.round(center.x + ((i % tableColumns) - (inRow - 1) / 2) * pitch),
      y: fieldAreaHeight + 42 + 66 * row};
  });
  const height = Math.max(minHeight, (points.at(-1)?.y ?? fieldAreaHeight) + 42);
  return {width, height, fieldAreaHeight, relationTop: fieldAreaHeight, center, core, labelWidth, points, fields, topInset: 24, bottomInset: 39};
}

export function fieldLayout(table, neighbours, width, minHeight, positions, portal = false, linkedFields = new Set()) {
  const layout = portal ? portalLayout(table, neighbours.length, width, minHeight, linkedFields)
    : reportLayout(table.fields.length, neighbours.length, width, minHeight);
  const saved = positions.get(table.id);
  if (saved) layout.fields.forEach((point, i) => {
    const pin = saved.get(table.fields[i].id);
    if (pin) layout.fields[i] = boundedPoint(pin.x * width, pin.y * layout.fieldAreaHeight, point.width, layout);
  });
  return layout;
}

export function bindFieldDrag(atlas, signal, positions, onMove, onCommit) {
  let table, layout;
  const cancel = bindAtlasDrag(atlas, '[data-star-field]', signal, node => {
    if (!layout) return;
    const index = Number(node.dataset.starField);
    const start = layout.fields[index];
    if (!start) return;
    // Grab a field in mid-flight from its displayed position.
    const flights = node.getAnimations().filter(a => a.playState === 'running'
      && a.effect?.getKeyframes().some(frame => 'translate' in frame));
    for (const flight of flights) flight.pause();
    const offset = flights.length ? getComputedStyle(node).translate.split(' ').map(parseFloat) : [];
    return {
      start() { for (const flight of flights) flight.cancel(); },
      move(dx, dy) {
        const point = boundedPoint(start.x + (offset[0] || 0) + dx, start.y + (offset[1] || 0) + dy,
          start.width, layout);
        layout.fields[index] = point;
        onMove(index, point);
      },
      finish(moved, commit, repaint) {
        if (!moved) {
          for (const flight of flights) if (flight.playState === 'paused') flight.play();
        } else if (commit) {
          if (!positions.has(table.id)) positions.set(table.id, new Map());
          const {x, y} = layout.fields[index];
          positions.get(table.id).set(table.fields[index].id, {x: x / layout.width, y: y / layout.fieldAreaHeight});
          onCommit?.();
        } else {
          layout.fields[index] = start;
          if (repaint) onMove(index, start);
        }
      }
    };
  });
  return {setLayout(nextTable, nextLayout) {
    cancel(false);
    table = nextTable;
    layout = nextLayout;
  }};
}
