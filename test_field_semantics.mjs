import test from 'node:test';
import assert from 'node:assert/strict';
import d3 from './static/vendor/d3-7.9.0.min.js';
import {semanticRelations} from './static/report/field-semantics.js';
import {fieldEvidence, metadataGraph, positionNetwork} from './static/report/metadata-network.js';

const field = (name, data = {}) => ({name, id:name, ...data});
const table = (id, ...fields) => ({id, display:id, source:id, fields});
const a = table('A', field('birth_date'),field('age_years'),field('misc'));
const b = table('B', field('年龄段'),field('other'));
const c = table('C', field('gender'));
const tables = [a,b,c];
const sources = new Map(tables.map(t=>[t.id,t.source]));
const catalog = [{kind:'reference', members:[a,b].map(t => ({table:t, field:t.fields[0]}))}];
const semantic = semanticRelations(tables,catalog);
const graph = (filter, focus, source='') => metadataGraph(tables,[...catalog,...semantic],sources,source,filter,focus);

test('deduplicate topic and alias signals with explanations and no automatic joins', () => {
  const left = table('Left', field('exam_date',{aliases:['检查日期']}));
  const right = table('Right', field('检查日期'));
  const links = semanticRelations([left,right],[]);
  assert.equal(links.length,1);
  assert.equal(links[0].kind,'semantic');
  assert.match(links[0].note,/名称或别名「检查日期」/);
  assert.match(links[0].note,/影像检查/);
  assert.equal(semanticRelations([left],[]).length,0);
});

test('no artificial matches from generic tokens, unreviewed definitions or broad terms', () => {
  const left = table('Left',field('id'),field('status'),field('x',{definition:'影像检查', status:'draft'}));
  const right = table('Right',field('id'),field('status'),field('影像检查'));
  assert.deepEqual(semanticRelations([left,right],[]),[]);
  left.fields[2].status = 'confirmed';
  assert.equal(semanticRelations([left,right],[]).length,1);
  const common = Array.from({length:50},(_,i) => table(String(i),field('common_tag')));
  assert.deepEqual(semanticRelations(common,[]),[]);
});

test('do not double-count pairs already covered by a catalog group', () => {
  assert.equal(semantic.length,5);
  const multi = [{kind:'overlap',members:tables.map(t => ({table:t,field:t.fields[0]}))}];
  const remaining = semanticRelations(tables,multi);
  assert.equal(remaining.length,3);
  assert.ok(remaining.every(r => r.members.some(m => m.field.name === 'age_years')));
});

test('relation filters keep catalog, intra-table and cross-table semantic links distinct', () => {
  assert.equal(graph('all').groups.length,6);
  assert.equal(graph('catalog').groups.length,1);
  assert.equal(graph('registered').groups.length,1);
  assert.equal(graph('candidates').groups.length,0);
  assert.equal(graph('semantic').groups.length,5);
  const scoped = graph('all',null,'A');
  assert.equal(scoped.groups.length,1);
  assert.ok(scoped.groups[0].members.every(n=>n.table === a));
});

test('exploration keeps the whole primary table and direct partners only', () => {
  const focused = graph('all',a);
  assert.equal(focused.groups.length,5);
  assert.equal(focused.nodes.filter(n => n.field && n.primary).length,3);
  assert.ok(!focused.nodes.some(n => n.field?.name === 'other'));
  const age = focused.nodes.find(n => n.field?.name === 'age_years');
  const evidence = fieldEvidence(age.groups,age);
  assert.equal(evidence.length,1);
  assert.equal(evidence[0].members.length,4);
  assert.equal(age.groups.length,3);
  for (const width of [340,1280]) {
    positionNetwork(d3, focused, width, 480);
    assert.ok(focused.nodes.every(n=>n.x > 0 && n.x < width && n.y > 0 && n.y < 480));
  }
  const single = graph('registered',c);
  positionNetwork(d3,single,800,420);
  assert.equal(single.nodes.length,2);
  assert.ok(single.nodes.every(n=>Number.isFinite(n.x+n.y)));
});
