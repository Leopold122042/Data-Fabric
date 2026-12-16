import test from 'node:test';
import assert from 'node:assert/strict';
import {galaxyLayout, pinAt, renderGalaxy} from './static/report/galaxy-map.js';

function entity(index, count) {
  return {index, id: 't' + index, display: 'Table ' + index,
    fields: Array.from({length: count}, (_, i) => ({
      id: 'f' + i, name: 'field_' + i, label: 'Attribute ' + i
    }))};
}
const tables = [entity(0, 4), entity(1, 2), entity(2, 1), entity(3, 0)];
const external = entity(4, 1);
const relation = (kind, ...members) => ({kind, members: members.map(table => ({table, field: table.fields[0]}))});
const relations = [relation('reference', tables[0], tables[1]),
  relation('overlap', ...tables.slice(0, 3)), relation('confirmed', tables[0], external)];
const render = (options = {}) => renderGalaxy({tables, relations, width: 880, minHeight: 420,
  esc: String, relationLabels: {}, filter: 'all', term: '', ...options});

test('each table and attribute is present, with only table names visible by default', () => {
  const {stars, pathsMarkup, details, labels} = render();
  assert.deepEqual(labels, []);
  assert.equal(details, '');
  assert.deepEqual(stars.filter(s => s.table).map(s => s.table.display), tables.map(t => t.display));
  const attrs = stars.filter(s => s.field);
  assert.equal(attrs.length, 7);
  assert.ok(attrs.every(s => !s.label && !s.caption));
  assert.equal(pathsMarkup.match(/class="kg-link-/g).length, 2);
  assert.equal(pathsMarkup.match(/class="kg-membership/g).length, 7);
  assert.equal(attrs[0].description, 'Table 0 · Attribute 0');
});

test('a pick follows only its own relation groups, deduplicates partners and respects filters', () => {
  const pick = {tableId: 't0', fieldId: 'f0'};
  const {stars, details, labels} = render({pick, relationLabels: {reference: '已登记参照', overlap: '同名候选'}});
  assert.equal(stars.filter(s => s.selected).length, 1);
  assert.equal(stars.filter(s => s.field && s.lit).length, 3);
  assert.deepEqual(stars.filter(s => s.label).map(s => s.attributeOf), [0, 1, 2]);
  assert.deepEqual(labels.map(l => l.text), ['已登记参照', '同名候选']);
  assert.ok(labels[1].hub);
  assert.equal(details.match(/class="kg-field-row"/g).length, 3);
  assert.match(details, /Table 4/);
  assert.match(details, /已登记参照 · 同名候选/);
  const filtered = render({pick, filter: 'registered'});
  assert.deepEqual(filtered.stars.filter(s => s.label).map(s => s.attributeOf), [0, 1]);
  assert.deepEqual(filtered.labels.map(l => l.text), ['reference']);
  assert.doesNotMatch(filtered.pathsMarkup, /kg-link-candidate/);
  assert.doesNotMatch(filtered.details, /Table 2|overlap/);
  const isolated = render({pick: {tableId: 't0', fieldId: 'f2'}});
  assert.deepEqual(isolated.stars.filter(s => s.label).map(s => s.label), ['Attribute 2']);
  assert.deepEqual(isolated.labels, []);
  assert.match(isolated.details, /Attribute 2/);
  assert.doesNotMatch(isolated.details, /data-related-field="f0"/);
});

test('all fields lie on one circle per table and have separate hit targets inside the scrollable atlas', () => {
  const many = [...tables, entity(5, 76), entity(6, 35), entity(7, 16)];
  for (const available of [268, 486, 768, 1200, 1500]) {
    const {width, height, nodes, groups} = galaxyLayout(many, relations, available, 380);
    assert.equal(width, Math.max(available, Math.ceil(14.5 / Math.sin(Math.PI / 76)) * 2 + 48));
    for (const group of groups) {
      for (const field of group.fields) {
        const radius = Math.hypot(field.x - group.x, field.y - group.y);
        assert.ok(Math.abs(radius - group.radius) < 1e-6);
      }
    }
    const points = [...nodes.values()];
    assert.equal(points.length, 134);
    points.forEach(({x,y}, i) => {
      assert.ok(x >= 14 && x <= width - 14 && y >= 14 && y <= height - 14);
      for (const other of points.slice(0, i)) {
        assert.ok(Math.hypot(x - other.x, y - other.y) >= 28);
      }
    });
  }
});

test('moving a table translates only its own circle and updates the connecting curves', () => {
  const initial = render();
  const group = initial.groups[0];
  const pin = pinAt(group, null, group.x + 42, group.y + 10, initial);
  const moved = render({pins: new Map([[group.table.id, pin]])});
  for (const [i, point] of moved.groups[0].fields.entries()) {
    assert.ok(Math.abs(point.x - group.fields[i].x - 42) < 1e-6);
    assert.ok(Math.abs(point.y - group.fields[i].y - 10) < 1e-6);
  }
  assert.equal(moved.groups[1].x, initial.groups[1].x);
  assert.notEqual(moved.curves[0](), initial.curves[0]());
  const original = moved.curves[0]();
  moved.groups[0].drift = {x: -4, y: 6};
  assert.notEqual(moved.curves[0](), original);
  moved.groups[0].drift = null;
  assert.equal(moved.curves[0](), original);
});

test('a dragged field keeps its angle on resize and displaces an occupied spot without overlap', () => {
  const initial = render();
  const group = initial.groups[0];
  const [field, destination] = group.fields;
  const angle = Math.atan2(destination.y - group.y, destination.x - group.x);
  const pin = pinAt(group, field, destination.x, destination.y, initial);
  const pins = new Map([[group.table.id, pin]]);
  for (const width of [320, 900, 1500]) {
    const {groups: [after]} = render({pins, width});
    const moved = after.fields[0];
    assert.ok(Math.abs(moved.x - after.x - Math.cos(angle) * after.radius) < 1e-6);
    assert.ok(Math.abs(moved.y - after.y - Math.sin(angle) * after.radius) < 1e-6);
    for (const other of after.fields.slice(1)) {
      assert.ok(Math.hypot(moved.x - other.x, moved.y - other.y) >= 28 - 1e-6);
    }
  }
});
