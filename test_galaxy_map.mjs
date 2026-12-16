import test from 'node:test';
import assert from 'node:assert/strict';
import {galaxyLayout, renderGalaxy} from './static/report/galaxy-map.js';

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
