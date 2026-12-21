import {graph,workflow,tabs,fields,metrics,bars} from './flow-view.js?v=training-flow5'
function area(cls=''){const div=document.createElement('div');div.className=cls;return div}
export function editor(box,steps,catalog,current,onselect){
 const cards=[...box.querySelectorAll('[data-step]')]
 if(!cards.length)return
 const stage=area('flow-edit'),map=area()
 cards[0].before(stage);stage.append(map,...cards)
 const focus=i=>{cards.forEach((card,k)=>card.hidden=k!==i);Array.from(nav.children).forEach((b,k)=>b.setAttribute('aria-pressed',String(i===k)));onselect(i)}
 graph(map,workflow(steps,catalog),n=>focus(n.i))
 const nav=area('flow-tabs')
 cards.forEach((card,i)=>{
  const b=document.createElement('button');b.type='button';b.textContent=steps[i].id+' '+catalog.methods[steps[i].op];b.onclick=()=>focus(i);nav.append(b)
 })
 stage.before(nav)
 focus(Math.max(0,Math.min(current,cards.length-1)))
}
export function panels(box,j,catalog,edit,open){
 const steps=j.steps,cards=[...box.querySelectorAll(':scope > article')]
 const nodes=workflow(steps,catalog,j)
 const summary=area('flow-visual'),panel=area()
 const ready=['done','partial'].includes(j.status)
 const n=nodes.filter(n=>n.state==='done').length
 box.querySelector('[data-flow-summary]').replaceWith(summary)
 summary.append(panel)
 const title=document.createElement('strong')
 title.textContent='V'+(j.edition||1)+' · '+(ready?'执行结果':j.status==='running'?'正在执行':'待确认方案')
 summary.prepend(title)

 if(j.parent){
  const prev=document.createElement('button');prev.type='button';prev.className='button small';prev.textContent='查看上一版';prev.onclick=()=>open(j.parent);title.after(prev)
 }
 const metricsBox=area()
 panel.before(metricsBox)
 metrics(metricsBox,{'输入表':new Set(steps.map(s=>s.table).filter(Boolean)).size,'已完成步骤':n+' / '+steps.length,'交付项':steps.filter(s=>s.deliver).length,'待处理':nodes.filter(n=>['partial','failed'].includes(n.state)).length})
 const names=ready?['编织成果','加工流程','数据血缘','质量与耗时']:['加工流程','步骤明细']
 tabs(panel,names,(body,k)=>{
  const mode=names[k]
  cards.forEach((c,i)=>c.hidden=mode==='步骤明细'?false:mode==='编织成果'?!steps[i].deliver&&nodes[i].state==='done':!['partial','failed'].includes(nodes[i].state))
  if(mode==='加工流程'){
   for(const [i,n] of nodes.entries()){
    const blocked=j.bindings[n.id]?.blocked
    if(blocked&&blocked!=='上游权限不足'){
     const line=area('fr')
     line.textContent='🔒 '+n.name+' · 权限不足'
     const b=document.createElement('button')
     b.type='button';b.className='button small';b.textContent='申请权限'
     b.onclick=()=>cards[i].querySelector('[data-do=rights]')?.click()
     line.append(b);body.append(line);cards[i].hidden=true
    }
   }
   graph(body,nodes,node=>{
    if(j.status==='pending')edit(node.i)
    else{cards.forEach((c,i)=>c.hidden=i!==node.i);cards[node.i]?.scrollIntoView({block:'nearest'})}
   })
  }
  if(mode==='数据血缘'){
   tabs(body,['产品级','表级','字段级'],(host,ix)=>{
    if(ix===2)return fields(host,j,catalog)
    const tree=nodes.map((n,i)=>({...n,name:ix===1&&steps[i].table?catalog.tables[steps[i].table]?.label||n.name:n.name}))
    if(!ix)tree.push({id:'__output__',name:'交付结果',caption:steps.filter(s=>s.deliver).length+' 项',parents:steps.filter(s=>s.deliver&&j.records[s.id]?.status==='done').map(s=>s.id)})
    graph(host,tree)
   })
  }
  if(mode==='质量与耗时'){
   const ms={},counts={}
   for(const s of steps){
    const r=j.records[s.id],label=s.id+' · '+catalog.methods[s.op]
    if(r?.ms!=null)ms[label]=r.ms
    if(r?.rows!=null)counts[label]=r.rows
    if(r?.imputation){const p=document.createElement('p');p.textContent=Object.entries(r.imputation).map(([name,x])=>name+' 填补 '+x.rows+' 项').join(' · ');body.append(p)}
   }
   if(Object.keys(ms).length){body.append('步骤耗时（毫秒）');bars(body,ms)}
   if(Object.keys(counts).length){body.append('输出行数');bars(body,counts)}
   if(!body.childNodes.length)body.textContent='当前交付未提供明细质量指标。'
  }
 })
}
export function searchable(root){
 const table=root.querySelector('table')
 if(!table)return
 const input=document.createElement('input')
 input.type='search';input.placeholder='筛选当前页 · 点击列名排序'
 const rows=[...table.tBodies[0].rows]
 input.oninput=()=>rows.forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(input.value.toLowerCase()))
 table.parentNode.before(input)
 Array.from(table.tHead.rows[0].cells).forEach((th,i)=>{
  let asc=false
  const b=document.createElement('button');b.className='button small';b.type='button';b.textContent=th.textContent+' ↕'
  b.onclick=()=>{asc=!asc;rows.sort((x,y)=>{
   const a=x.cells[i].textContent,c=y.cells[i].textContent
   return (asc?1:-1)*(a&&c&&Number.isFinite(+a)&&Number.isFinite(+c)?Number(a)-Number(c):a.localeCompare(c,'zh',{numeric:true}))
  });table.tBodies[0].append(...rows)}
  th.replaceChildren(b)
 })
}
