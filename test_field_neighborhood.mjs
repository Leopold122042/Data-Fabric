import test from 'node:test';
import assert from 'node:assert/strict';
import {metadataGraph} from './static/report/metadata-network.js';
import d3 from './static/vendor/d3-7.9.0.min.js';
import {neighborhood, fieldCluster, positionCluster} from './static/report/field-neighborhood.js';

const tables = ['a','b','c','d','e','z'].map(id => ({
  id, display:id, source:id==='d'?'remote':'local',
  fields:[{id:'id',name:'id'},{id:'other',name:'other'}]
}));
const sources = new Map([['local','本地'], ['remote','外部']]);
function link(kind,...ids) {
  const members = ids.map(id => {
    const table = tables.find(t=>t.id===id);
    return {table, field:table.fields[0]};
  });
  return {kind,members,label:'id'};
}
const relations = [
  link('overlap','a','b','c'), link('semantic','a','b'),
  link('reference','b','d'), link('semantic','c','d'), link('confirmed','d','e')
];
function walk(filter='all', source='', name='a', links=relations) {
  const graph = metadataGraph(tables,links,sources,source,filter);
  return neighborhood(graph.nodes.find(n=>n.table?.id===name && n.field?.id==='id'));
}
const ids = layer => layer.map(n=>n.table.id).sort();

test('one relationship group is one hop, regardless of junctions or repeated evidence',()=>{
  const {layers,links} = walk();
  assert.deepEqual(layers.map(ids),[['a'],['b','c'],['d']]);
  assert.ok(layers.flat().every(n=>n.field?.id==='id'));
  assert.equal(links.filter(e=>e.level===1).length,2);
  assert.equal(links.find(e=>e.target.table.id==='b').groups.length,2);
});

test('all shortest routes are retained without duplicate fields, loops or third-hop fields',()=>{
  const {layers,links,depth} = walk();
  assert.equal(layers[2].length,1);
  assert.deepEqual(links.filter(e=>e.level===2).map(e=>e.source.table.id).sort(),['b','c']);
  assert.ok(links.every(e=>depth.get(e.target)===depth.get(e.source)+1));
  assert.equal(depth.size,4);
});

test('filters apply to both hops and isolated fields do not inherit table neighbours',()=>{
  assert.deepEqual(walk('all','local').layers.map(ids),[['a'],['b','c'],[]]);
  assert.deepEqual(walk('registered').layers.map(ids),[['a'],[],[]]);
  assert.deepEqual(walk('semantic').layers.map(ids),[['a'],['b'],[]]);
  assert.deepEqual(walk('registered','','b').layers.map(ids),[['b'],['d'],['e']]);
  assert.deepEqual(walk('all','','z').layers.map(ids),[['z'],[],[]]);
});

test('a direct connection always wins over a longer path',()=>{
  const {layers,links} = walk('all','','a',[...relations,link('semantic','a','d')]);
  assert.deepEqual(layers.map(ids),[['a'],['b','c','d'],['e']]);
  assert.equal(links.filter(e=>e.target.table.id==='d').length,1);
});

test('expanded subgraph keeps lateral edges and junctions, excludes out-of-range fields',()=>{
  const graph = metadataGraph(tables,[...relations,link('semantic','b','c')],sources,'','all');
  const root = graph.nodes.find(n=>n.table?.id==='a' && n.field?.id==='id');
  const data = neighborhood(root);
  const direct = fieldCluster(graph,data,1);
  assert.equal(direct.nodes.filter(n=>n.group).length,1);
  assert.equal(direct.links.filter(l=>l.source.group).length,3);
  assert.ok(direct.links.some(l=>l.source.table?.id==='b' && l.target.table.id==='c'));
  assert.ok(!direct.nodes.some(n=>n.table?.id==='d'));
  const expanded = fieldCluster(graph,data,2);
  assert.ok(expanded.links.every(l=>expanded.nodes.includes(l.source) && expanded.nodes.includes(l.target)));
  assert.equal(expanded.links.length,direct.links.length+2);
  assert.ok(!expanded.nodes.some(n=>n.table?.id==='e'));
});

test('force placement is stable, respects dragged positions and leaves the original graph intact',()=>{
  const graph = metadataGraph(tables,relations,sources,'','all');
  const root = graph.nodes.find(n=>n.table?.id==='a' && n.field?.id==='id');
  const cluster = fieldCluster(graph,neighborhood(root),2);
  const before = graph.nodes.map(n=>[n.index,n.x,n.y]);
  const start = new Map(cluster.nodes.map((n,i)=>[n.key,{x:70+i*22,y:130+i*40}]));
  const pins = new Map([[root.key,{x:180,y:150}]]);
  const bounds = {left:40,top:60,right:600,bottom:320};
  const layout = ()=>[...positionCluster(d3,cluster,start,pins,bounds).values()].map(p=>[p.x,p.y]);
  const positions = layout();
  assert.deepEqual(positions[0],[180,150]);
  assert.ok(positions.every(([x,y])=>x>=40 && x<=600 && y>=60 && y<=320));
  assert.deepEqual(layout(),positions);
  assert.deepEqual(graph.nodes.map(n=>[n.index,n.x,n.y]),before);
});
