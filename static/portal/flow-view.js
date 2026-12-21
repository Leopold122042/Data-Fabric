import {lineageMap} from './processing.js?v=weave1'
const labels={done:'已完成',running:'执行中',partial:'需核对',failed:'失败',skipped:'未执行'}
const el=(root,tag,text='',cls='')=>{const e=document.createElement(tag);e.textContent=text;e.className=cls;root.append(e);return e}
export function tabs(root,names,paint,initial=0){
 const bar=el(root,'div','','flow-tabs'),body=el(root,'div')
 const choose=i=>{
  Array.from(bar.children).forEach((b,j)=>b.setAttribute('aria-pressed',String(i===j)))
  body.replaceChildren();paint(body,i)
 }
 names.forEach((title,i)=>{const b=el(bar,'button',title);b.type='button';b.onclick=()=>choose(i)})
 choose(initial)
}
export function bars(root,values,max=Math.max(...Object.values(values),1)){
 for(const [key,n] of Object.entries(values)){
  const row=el(root,'div','','flow-bar')
  el(row,'small',key);el(el(row,'span'),'i').style.width=100*n/max+'%';el(row,'b',String(n))
 }
}
export function metrics(root,values){
 const group=el(root,'div','','flow-kpis')
 for(const [title,n] of Object.entries(values)){const tile=el(group,'div');el(tile,'b',String(n));el(tile,'small',title)}
}
export function graph(root,nodes,select){
 if(!nodes.length)return
 root.classList.add('flow-visual')
 const layout=el(root,'div','','flow-layout'),map=el(layout,'div'),detail=el(layout,'aside')
 const anchor=el(map,'div')
 function pick(n,manual=true){
  detail.replaceChildren();el(detail,'strong',n.name)
  el(detail,'p',n.caption);el(detail,'p',n.detail||'')
  if(manual)select?.(n)
 }
 lineageMap(root,{tables:[],nodes,pick}, {},anchor)
 pick(nodes.find(n=>['failed','running','partial'].includes(n.state))||nodes.at(-1),false)
}
const node=(id,name,parents=[],caption='',detail='',state)=>({id,name,parents,caption,detail,state})
export function workflow(steps,catalog,j){
 return steps.map((s,i)=>{
  const r=j?.records[s.id],b=j?.bindings[s.id],t=catalog.tables[s.table]
  const error=j?.issues?.[s.id]||r?.error||b?.blocked
  const state=error&&!r?'partial':r?.status
  const caption=[labels[state]||t?.label||t?.name||'待执行',r?.rows!=null?r.rows+' 行':''].filter(Boolean).join(' · ')
  return {...node(String(s.id),s.id+' · '+catalog.methods[s.op],j?s.deps:[s.input,s.op==='join'?s.right:''].filter(Boolean).map(String),caption,
    [error,t&&t.source+' / '+(t.label||t.name),s.fields?.join('、'),s.method,s.value,r?.ms!=null?r.ms+' ms':''].filter(Boolean).join('\n'),state),i}
 })
}
export function fields(root,j,catalog){
 const outputs=[]
 for(const s of j.steps)for(const k of Object.keys(j.records[s.id]?.lineage||{}))outputs.push({s,k})
 if(!outputs.length){el(root,'p','执行完成后可逐列追踪实际来源。');return}
 const select=el(root,'select');select.setAttribute('aria-label','追溯输出字段')
 outputs.forEach(({s,k},i)=>{el(select,'option',s.id+' · '+k).value=i})
 const area=el(root,'div')
 select.onchange=()=>{
  const {s,k}=outputs[select.selectedIndex],nodes=new Map()
  function trace(step,col){
   const id=step.id+'.'+col
   if(nodes.has(id))return id
   const refs=j.records[step.id]?.lineage?.[col]||[]
   const parents=refs.map(ref=>{
    const dep=step.deps.find(x=>ref.startsWith(x+'.'))
    if(dep)return trace(j.steps.find(a=>a.id===dep),ref.slice(dep.length+1))
    nodes.set('src:'+ref,node('src:'+ref,ref.split('.').at(-1),[],'来源字段',ref))
    return 'src:'+ref
   })
   nodes.set(id,node(id,col,[...new Set(parents)],catalog.methods[step.op],refs.join('\n'),'done'));return id
  }
  trace(s,k);area.replaceChildren();graph(area,[...nodes.values()])
 }
 select.selectedIndex=outputs.length-1;select.onchange()
}
export function productGraph(root,item){
 const p=item.plan,src=p.sources||[]
 const inputs=src.map((s,i)=>node('s'+i,s.name,[],s.fields?.length?s.fields.length+' 个字段':'来源',[s.location||s.table,s.fields?.join('、')].filter(Boolean).join('\n')))
 if(!item.lung){
  const nodes=[...inputs]
  for(const [i,title] of p.operations.entries())nodes.push(node('op'+i,String(title),i?['op'+(i-1)]:inputs.map(n=>n.id),'加工操作'))
  nodes.push(node('end',item.name,nodes.length?[nodes.at(-1).id]:[],'交付产品'));graph(root,nodes);return
 }
 const keys=['index','documents','images','lab','markers','tracking','encounter','exam','identity_map','patient','specimen','checkup','lab_dictionary','sex_dictionary']
 const ids=Object.fromEntries(src.map((s,i)=>[s.key||keys[i],inputs[i].id]))
 const group=(id,title,list,note)=>node(id,title,list.map(k=>ids[k]).filter(Boolean),list.join(' + '),[note,...list.map(k=>src.find(s=>s.key===k)?.location||k)].join('\n'))
 const groups=[group('person','临床与身份',['patient','identity_map','encounter','checkup','sex_dictionary'],'机构 + 本地编号 → 统一患者编号'),group('labs','检验指标',['lab','markers','lab_dictionary'],'机构 + 编码 → 标准单位'),group('docs','病历与影像报告',['documents','index'],'就诊及检查编号 → PDF / DOCX'),group('img','影像文件',['images','exam','index'],'检查编号 → 双幅投影'),group('labels','病理与病灶',['specimen','tracking','documents'],'标本号、检查号及结节号 → 病理标签')]
 const end=[node('features','临床特征',['person','labs'],'18 项特征','检查前 90 天及当日最近有效检验'),node('text','病历文本',['docs'],'目标结节描述','排除病理及随访资料'),node('pixels','双幅影像',['img'],'解码与去重',(p.size||item.report?.image_size||224)+' px'),node('target','病理标签',['labels'],'PDF / OCR','排除不确定结论'),node('merge','病灶级融合',['features','text','pixels','target'],'质量核验'),node('split','按患者划分',['merge'],'训练集拟合参数',(p.ratios||item.report?.ratios||[]).join(' / ')),node('zip','训练数据集',['split'],item.report?item.report.accepted+' 个样本':'ZIP 交付')]
 tabs(root,['产品级','表级','字段级'],(body,i)=>{
  if(i<2){graph(body,i===1?[...inputs,...groups,...end]:[...groups.map(n=>({...n,parents:[]})),...end]);return}
  const paths={
   BMI:[['checkup.height','checkup.height_unit','checkup.weight','checkup.weight_unit'],'身高转米、体重转千克','体重 ÷ 身高²','训练集中位数填补','标准化'],
   年龄:[['patient.birth_date','exam.exam_date'],'计算检查时年龄','训练集中位数填补','标准化'],
   性别:[['patient.site','patient.sex_code','sex_dictionary.code','sex_dictionary.meaning'],'机构内映射','训练集众数填补','标准化'],
   病理标签:[['specimen.sample_id','documents.owner_key','documents.file'],'标本核对','PDF / OCR','良性 0 · 恶性 1'],
   文本:[['encounter.enc_id','exam.exam_id','tracking.target','documents.file'],'病历与结节定位','剔除标签提示'],
   影像:[['images.exam_id','images.file','images.slice_no'],'解码','缩放与去重'],
   患者分组:[['identity_map.site','identity_map.local_id','identity_map.master_id'],'统一身份','按患者分组']
  }
  for(const [i,k] of ['WBC','RBC','Hb','PLT','NEUT','LYMPH','CRP','ALT','AST','ALB','GLU','CREA','CEA','NSE','CYFRA21-1'].entries()){
   const t=i<12?'lab':'markers'
   paths[k]=[[t+'.value',t+'.unit',t+'.code',t+'.collected','lab_dictionary.canonical_unit'],'机构编码与单位统一','最近有效值','训练集中位数填补','标准化']
  }
  const picker=el(body,'select');picker.setAttribute('aria-label','字段血缘');Object.keys(paths).forEach(k=>el(picker,'option',k))
  const panel=el(body,'div')
  picker.onchange=()=>{
   const [cols,...ops]=paths[picker.value]
   const arr=cols.map(c=>node(c,c.split('.')[1],[],c.split('.')[0],c))
   ops.forEach((name,j)=>arr.push(node('n'+j,name,j?['n'+(j-1)]:cols,'字段加工')))
   arr.push(node('out',picker.value,[arr.at(-1).id],'输出'));panel.replaceChildren();graph(panel,arr)
  };picker.onchange()
 })
}
export function trainingProgress(root,r){
 const phases=['waiting','source','features','fusion','split','pack','done'],index=phases.indexOf(r.phase)
 root.replaceChildren()
 const names=['等待执行','核对目录与文件','关联临床与检验','解析、融合与质检','按患者划分','打包与保存','交付']
 el(root,'strong',names[index]||r.error||'等待任务启动')
 el(root,'p',r.phase==='fusion'?'已检查 '+r.count+' / '+r.total+' 份标本 · 已排除 '+r.excluded+' 份':'按实际执行阶段更新')
 if(r.phase==='fusion'){const bar=el(root,'progress');bar.max=r.total;bar.value=r.count}
 const stages=r.stages||{}
 graph(el(root,'div'),phases.map((k,i)=>node(k,names[i],i?[phases[i-1]]:[],stages[k]!=null?stages[k]+' 秒':index===i?'执行中':'等待',null,stages[k]!=null?'done':i===index?'running':null)))
}
