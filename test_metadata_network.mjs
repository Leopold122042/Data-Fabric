import test from 'node:test';
import assert from 'node:assert/strict';
import d3 from './static/vendor/d3-7.9.0.min.js';
import {metadataGraph, positionNetwork} from './static/report/metadata-network.js';

const sources = new Map([['a','来源甲'],['b','来源乙']]);
const tables = ['a','a','b','b'].map((source, i) => ({
  source, id: 'table' + i, display: '表' + i,
  fields: i === 3 ? [] : [{id: 'key', name: 'patient_id', label: '患者编号'}, {id:'age', name:'age'}]
}));
const link = (kind, ...owners) => ({kind, label:'患者编号',
  members: owners.map(table => ({table, field:table.fields[0]}))});
const relations = [
  link('reference',tables[0],tables[1]),
  link('overlap',...tables.slice(0,3)),
  link('confirmed',tables[0],tables[2]),
  link('candidate',tables[1],tables[2])
];
const model = (source = '', filter = 'all') => metadataGraph(tables,relations,sources,source,filter);

test('uses table-scoped field IDs and includes tables without fields', () => {
  const {nodes, links, byKey} = model();
  assert.equal(byKey.size, nodes.length);
  assert.equal(nodes.filter(n => n.type === 'source').length, 2);
  assert.equal(links.filter(e => e.kind === 'table').length, 4);
  assert.equal(links.filter(e => e.kind === 'field').length, 6);
  const keys = nodes.filter(n => n.text.includes('patient_id'));
  assert.equal(keys.length, 3);
  assert.deepEqual(keys.map(n => n.parent.table.id), ['table0','table1','table2']);
  assert.ok(keys.every(n => n.text.includes('患者编号')));
});

test('multi-table candidates have one junction and no inferred pairwise links', () => {
  const {nodes, groups, links} = model('', 'candidates');
  assert.equal(groups.length, 2);
  const joints = nodes.filter(n => n.type === 'joint');
  assert.equal(joints.length, 1);
  assert.equal(links.filter(e => e.source === joints[0]).length, 3);
  assert.equal(links.filter(e => e.kind === 'candidate' && e.source.type === 'field').length, 1);
  assert.ok(!links.some(e => e.kind === 'registered'));
  assert.deepEqual(model('', 'registered').groups.map(g => g.relation.kind), ['reference','confirmed']);
});

test('source filter prunes hidden endpoints and leaves no orphan links', () => {
  const {nodes,groups,links} = model('a');
  assert.deepEqual(groups.map(g => g.relation.kind), ['reference','overlap']);
  assert.ok(links.every(e => nodes.includes(e.source) && nodes.includes(e.target)));
  assert.ok(!nodes.some(n => n.type === 'joint'));
  assert.equal(model('b').groups.length, 0);
  assert.equal(model('missing').nodes.length, 0);
});

test('layout stays bounded and repeatable after dragging on narrow and wide canvases', () => {
  const graph = model();
  for (const n of graph.nodes) n.labelWidth = 48;
  for (const width of [320,1200]) {
    positionNetwork(d3, graph, width, 460);
    const positions = () => graph.nodes.map(n => [n.x,n.y]);
    const expected = positions();
    assert.ok(expected.every(([x,y]) => x > 0 && x < width && y > 0 && y < 460));
    graph.nodes[0].x = -500;
    positionNetwork(d3, graph, width, 460);
    assert.deepEqual(positions(),expected);
  }
  positionNetwork(d3, model('missing'),320,460);
});
