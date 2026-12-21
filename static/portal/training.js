import {tabs,metrics,bars,productGraph,trainingProgress} from './flow-view.js?v=training-flow5'
const style=document.createElement('link')
style.rel='stylesheet';style.href=new URL('./training-flow.css',import.meta.url);document.head.append(style)
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
async function api(action,payload={}){
 const r=await fetch('/api/portal/resident/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
 if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(e.error||e.detail||'加工失败，请重新核对目录版本')}
 return action==='material-download'?r.blob():r.json()
}
function remember(task){
 if(!document.querySelector('#ask-form'))return
 const url=new URL(location.href);url.searchParams.delete('workflow')
 if(task)url.searchParams.set('training',task);else url.searchParams.delete('training')
 history.replaceState(history.state,'',url)
}
async function watch(root,task,finished,plan){
 let last=''
 while(root.isConnected){
  try{
   const r=await api('material-training-status',{task})
   if(r.status==='failed'&&!r.plan)throw Error(r.error)
   if(r.status==='done'){
    const result=(await api('material-list')).items.find(x=>x.id===r.product)
    if(!result)throw Error('该版本已被删除。')
    finished(result);return
   }
   if(last!==r.version||!last){if(r.plan||plan)steps(root,{...plan,...r.plan,size:r.size||plan?.size,ratios:r.ratios||plan?.ratios,minimum:r.minimum||plan?.minimum},null,r)
    else trainingProgress(root,r)
    if(r.status==='failed')return
    last=r.version}
  }catch(e){root.textContent=e.message;return}
  await new Promise(resolve=>setTimeout(resolve,1400))
 }
}
export function recover(host,task){
 const area=document.createElement('section');host.append(area)
 watch(area,task,item=>result(area,item))
}
function sourceDetails(p){
 const when=p.updated?' · 登记更新 '+new Date(p.updated).toLocaleString():''
 return `<details style="overflow-wrap:anywhere"><summary>${esc(p.source_name||p.sid)} · ${p.sources.length} 张输入表及字段</summary>
 <p>${esc(p.source_url||p.sid)}${esc(when)}<br>目录版本 ${esc(p.revision)}</p>
 ${p.sources.map(s=>'<p><b>'+esc(s.name)+'</b> · '+esc(s.location||s.table)+'<br>'+esc(s.fields.join('、'))+'</p>').join('')}</details>`
}
function accessLog(p){
 if(!p.access)return '此历史版本未记录专项审批信息'
 return p.access.approvals.map(a=>esc(a.id)+' · '+esc(a.approver)+' 于 '+esc(new Date(a.approved_at).toLocaleString())+' 批准 · '+(a.expires?'有效至 '+esc(new Date(a.expires).toLocaleString()):'长期')).join('<br>')||'使用已有授权'
}
function steps(root,p,r,live,refresh){
 const a=r?.processed||{}, sources=Object.fromEntries(p.sources.map(s=>[s.key,s]))
 const missing=p.missing?.length
 const nodes=[]
 function add(id,name,parents,caption,keys,text){
  const refs=keys.map(k=>sources[k]).filter(Boolean).map(s=>(s.location||s.table)+' · '+s.fields.join('、'))
  nodes.push({id,name,parents,caption,detail:[text,...refs].join('\n'),state:r?'done':id==='permit'&&missing?'partial':undefined})
 }
 const count=(n,fallback)=>n==null?fallback:n+' 份标本'
 add('source','01 定位训练目录',[],p.source_name||p.sid,['index'],(p.source_url||p.sid)+'\n按文件索引核验归档与 SHA-256。目录版本 '+p.revision)
 add('permit','02 病理专项授权',['source'],missing?'待授权':p.access?'已核验':'历史版本',['specimen','documents'],'按标本号提取病理标签，仅交付标签，不交付病理原文。'+(missing?'授权通过后才开始读取。':''))
 add('identity','03 跨机构身份统一',['permit'],count(a.mapped,'机构 + 本地编号'),['identity_map','patient','encounter'],'按 site + local_id 映射 master_id，缺少映射的标本不纳入。')
 add('link','04 定位目标结节',['identity'],count(a.tracked,'检查号 + 结节号'),['exam','tracking','specimen'],'按 enc_id 连接就诊和检查，按 exam_id + target 核对结节追踪与标本，排除采样早于检查的记录。')
 add('clinical','05 计算临床特征',['link'],'年龄、性别、BMI',['patient','checkup','sex_dictionary'],'按检查日期计算周岁，按机构映射性别。使用不晚于检查日的体检值，体重千克 ÷ 身高米的平方。')
 add('lab','06 统一检验单位',['link'],r?r.lab.converted+' 条换算':'检查前 90 天',['lab','markers','lab_dictionary'],'按机构和项目编码匹配字典。g/dL 转 g/L 乘 10，按就诊和指标保留检查当日及前 90 天最近有效值。'+(r?'无效检验 '+r.lab.invalid+' 条。':''))
 add('docs','07 提取病史与描述',['link'],count(a.texts,'门诊、入院、影像报告'),['documents','tracking'],'按就诊号提取门诊和入院病历，按检查号和目标结节定位影像报告段落，剔除含标签提示的文本。')
 add('images','08 处理双幅投影',['link'],count(a.pairs,p.size+' × '+p.size+' px'),['images','exam'],'核对检查号及两个不同序号，解码为灰度图，等比例补边至 '+p.size+' × '+p.size+'，按处理后的图像哈希去重。')
 add('label','09 核验病理标签',['link'],count(a.labels,'良性 0 · 恶性 1'),['specimen','documents'],'按 sample_id 匹配唯一病理报告，用 PDF 文本或 OCR 回核标本号，排除结论不确定的标本。')
 add('merge','10 融合与质量验收',['clinical','lab','docs','images','label'],r?r.accepted+' 个有效样本':'完整率 ≥ '+p.minimum+'%',[],'每枚结节融合 18 项特征、病史、双幅影像与标签。单例特征完整率至少 80%，全体填补前至少 '+p.minimum+'%。')
 add('split','患者级划分与交付',['merge'],p.ratios.join(' / '),[],'按统一患者编号分组，按患者最高标签分层。只用训练集拟合中位数、性别众数与标准化参数，检查跨集合重复后生成 ZIP。')
 const waiting=p.access?.pending||{}
 const groups=p.sources.filter(s=>s.resources?.some(k=>!waiting[k]))
 const pending=Object.keys(waiting).length>0
 const status=p.access?.status
 const locked=missing&&!r&&!live
 const stage={waiting:[],source:[0],features:[2],link:[3],clinical:[4],labs:[5],fusion:[6,7,8],split:[9],pack:[9]}
 const current=stage[live?.failed_phase||live?.phase]||[]
 const labels=['数据定位','授权核验','患者身份统一','多表关联','临床特征构建','检验标准化','文档解析','影像预处理','病理标签生成','样本融合与划分']
 const names=['source','permit','identity','link','clinical','lab','docs','images','label','merge']
 const state=i=>{
  if(r)return 'done'
  if(i===1)return locked?'locked':'done'
  if(current.includes(i))return live?.status==='failed'?'failed':'running'
  return i===0||i<current[0]?'done':'waiting'
 }
 const card=i=>{
  const n=nodes[i],s=state(i)
  let value=n.caption
  if(i===0)value=p.sources.length+' 张逻辑表'
  if(i===1&&locked)value=pending?'等待审批':status==='已批准'?'部分授权':status==='已拒绝'?'未通过':status||'权限不足'
  if(i===1&&live)value='已核验'
  if(i===9)value+=" · "+p.ratios.join(':')
  return `<button type="button" class="train-step" data-step-key="${names[i]}" data-phase="${s}" aria-expanded="false"><i>${({done:'✓ ',locked:'🔒 ',failed:'! '})[s]||''}${String(i+1).padStart(2,'0')}</i><b>${labels[i]}</b><small>${esc(value)}</small></button>`
 }
 const line=i=>'<div class="train-line '+(state(i)==='running'?'live':'')+'"></div>'
 const action=locked&&groups.length?`<button type="button" class="button small train-apply" data-rights>${status==='已批准'?'补充申请':status==='已过期'?'重新申请':'申请权限'}</button>`:''
 const picker=action?`<div class="train-picker" hidden>${groups.map((s,i)=>'<label><input type="checkbox" value="'+i+'" checked>'+esc(s.request_name||s.name)+'</label>').join('')}
 <div class="fr"><button type="button" class="button small" data-cancel>取消</button><button type="button" class="button primary small" data-send>提交申请</button></div></div>`:''
 const selected=root.querySelector('[aria-expanded=true]')?.dataset.stepKey
 root.classList.add('train-map')
 root.innerHTML=[0,1,2,3].map(i=>'<div class="train-row">'+card(i)+(i===1?action:'')+'</div>'+(i===1?picker:'')+line(i+1)).join('')+
 '<div class="train-fork">'+[4,5,6,7,8].map(card).join('')+'</div>'+line(9)+'<div class="train-row">'+card(9)+'</div><div class="train-detail" hidden></div><div role="status"></div>'
 if(r)root.insertAdjacentHTML('beforeend','<div class="train-line"></div><div class="train-row"><strong>✓ 多模态训练集 · '+Number(r.accepted)+' 个样本</strong></div>')
 const detail=root.querySelector('.train-detail')
 const buttons=[...root.querySelectorAll('[data-step-key]')]
 buttons.forEach((b,i)=>{
  b.onclick=()=>{
   const open=b.getAttribute('aria-expanded')!=='true'
   buttons.forEach(x=>x.setAttribute('aria-expanded','false'))
   detail.hidden=!open;b.setAttribute('aria-expanded',String(open))
   detail.textContent=[nodes[i].detail,i===9&&nodes[10].detail,i===1&&p.access?.reply].filter(Boolean).join('\n')
   b.parentElement.after(detail)
  }
  if(b.dataset.stepKey===selected)b.click()
 })
 if(locked&&status==='已拒绝'&&p.access.reply){
  const reason=document.createElement('details'),summary=document.createElement('summary')
  summary.textContent='查看未通过原因';reason.append(summary,document.createTextNode(p.access.reply))
  root.querySelector('[data-step-key=permit]').parentElement.after(reason)
 }
 if(live){
  const note=root.querySelector('[role=status]')
  note.textContent=live.error||({waiting:'等待执行',source:'正在核验归档',fusion:'已检查 '+live.count+' / '+live.total+' 份标本 · 排除 '+live.excluded+' 份',pack:'正在打包'})[live.phase]||'正在加工'
  if(live.phase==='fusion'&&live.total){const bar=document.createElement('progress');bar.max=live.total;bar.value=live.count;note.prepend(bar)}
 }
 if(!action)return
 const panel=root.querySelector('.train-picker'),send=panel.querySelector('[data-send]')
 root.querySelector('[data-rights]').onclick=()=>panel.hidden=!panel.hidden
 panel.querySelector('[data-cancel]').onclick=()=>panel.hidden=true
 panel.onchange=()=>send.disabled=!panel.querySelector(':checked')
 send.onclick=async()=>{
  const selected=[...panel.querySelectorAll(':checked')].map(b=>groups[Number(b.value)].key)
  send.disabled=true
  try{
   const res=await fetch('/api/portal/permissions/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({sid:p.sid,training:p.access.binding,groups:selected})})
   const data=await res.json()
   if(!res.ok)throw Error(data.error||'申请失败')
   for(const g of groups.filter(x=>selected.includes(x.key)))for(const id of g.resources)p.access.pending[id]=data.id
   await refresh()
  }catch(e){send.disabled=false;root.querySelector('[role=status]').textContent=e.message}
 }
}

export function result(root,info,start=0){
 const r=info.report,p=info.plan
 root.classList.add('fc')
 root.innerHTML=`<article><span class="tag">已保存到产品血缘 · V${Number(info.edition||1)}</span><h2>${esc(info.name)}</h2>
 <div data-kpis></div><div data-panels></div><div role="alert"></div>
 <div class="fr"><button type="button" class="button" data-preview>预览样本索引</button><button type="button" class="button" data-revise>继续加工</button>
 ${info.parent?'<button class="button" data-previous>查看上一版</button>':''}<button type="button" class="button primary" data-zip>下载训练集 ZIP</button></div><pre hidden></pre></article>`
 const q=s=>root.querySelector(s)
 metrics(q('[data-kpis]'),{'有效样本':r.accepted,'影像数量':r.images,'结构化特征':18,'填补前完整率':r.coverage+'%'})
 tabs(q('[data-panels]'),['产品总览','数据预览','质量报告','加工流程','数据血缘','授权记录'],(body,i)=>{
  if(i===5){
   body.innerHTML=sourceDetails(p)+'<h3>生成时的授权核验</h3><p>'+accessLog(p)+'</p><p>用途为肺结节分类训练，病理原文不随包交付。预览和下载时重新核验权限。</p>'
   return
  }
  if(i===4)return productGraph(body,info)
  if(i===3)return steps(body,p,r)
  if(i===0){
   body.innerHTML='<p>按患者分组 · '+Number(r.patients)+' 位合成患者 · 跨集合重复 '+Number(r.patient_overlap)+' 人</p>'
   const values={}
   for(const [j,key] of ['train','validation','test'].entries()){
    const counts=r.split[key]
    const label=['训练','验证','测试'][j]
    values[label+'集']=counts[0]+counts[1]
   }
   bars(body,values,r.accepted)
   body.insertAdjacentHTML('beforeend','<table><tr><th>集合</th><th>良性</th><th>恶性</th></tr>'+['train','validation','test'].map((k,j)=>'<tr><td>'+['训练','验证','测试'][j]+'</td><td>'+Number(r.split[k][0])+'</td><td>'+Number(r.split[k][1])+'</td></tr>').join('')+'</table>')
   return
  }
  if(i===2){
   metrics(body,{'原始标本':r.total,'排除':r.total-r.accepted,'填补项':r.filled,'单位换算':r.lab.converted})
   if(r.processed)metrics(body,{'身份已匹配的标本':r.processed.mapped,'标签已核验':r.processed.labels,'已提取病史与描述':r.processed.texts,'双图已解码':r.processed.pairs})
   if(r.after_coverage!=null)body.append('特征填补后完整率 '+r.after_coverage+'%。各阶段按通过该项检查的标本计数，最终以有效样本为准。')
   bars(body,r.excluded)
   body.append('填补前完整率 '+r.coverage+'%，验收下限 '+r.minimum+'%。缺失值填补和标准化参数仅由训练集拟合。')
   return
  }
  async function sample(index){
   body.textContent='正在核对访问权限并读取样本…'
   try{
    const x=await api('material-sample',{id:info.id,index})
    body.innerHTML=`<p>样本 ${x.index+1} / ${x.total} · ${esc(x.split)} · ${x.label?'恶性':'良性'} · 合成示意图</p><div class="fr">${x.images.map(s=>'<img width="192" alt="检查投影" src="data:image/png;base64,'+s+'">').join('')}</div><p style="white-space:pre-line">${esc(x.text)}</p><div class="fr">${Object.entries(x.features).map(([k,v])=>'<span class="tag">'+esc(k)+' · '+esc(v)+'</span>').join('')}</div><div class="fr"><button class="button" type="button" ${index?'':'disabled'}>上一例</button><button class="button" type="button" ${index+1<x.total?'':'disabled'}>下一例</button></div>`
    body.querySelectorAll('button').forEach((b,k)=>b.onclick=()=>sample(index+(k?1:-1)))
   }catch(e){body.textContent=e.message}
  }
  sample(0)
 },start)
 const bind=(sel,fn)=>{const b=q(sel);if(b)b.onclick=async()=>{b.disabled=true;try{await fn()}catch(e){q('[role=alert]').textContent=e.message}finally{b.disabled=false}}}
 bind('[data-preview]',async()=>{q('pre').hidden=false;q('pre').style.cssText='overflow:auto;max-height:300px';q('pre').textContent=JSON.stringify(await api('material-preview',{id:info.id}),null,2)})
 bind('[data-zip]',async()=>{const a=document.createElement('a');a.href=URL.createObjectURL(await api('material-download',{id:info.id}));a.download='lung-training.zip';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),60000)})
 bind('[data-previous]',async()=>{const old=(await api('material-list')).items.find(x=>x.id===info.parent);if(!old)throw Error('上一版已移除');result(root,old)})
 const panel=root.closest('.fc.in-page-work')
 async function revise(text=''){
  const goal=(info.goal||info.name)+(text?'\n修改要求：'+text:'')
  const next=(await api('flow-suggest',{goal,prior:{ratios:r.ratios,size:r.image_size,minimum:r.minimum}})).training
  if(!next)throw Error('请说明要调整的训练集参数')
  if(!/比例|划分|训练集|[:：]/.test(text))next.ratios=r.ratios
  if(!/尺寸|大小|像素|边长/.test(text))next.size=r.image_size
  if(!/完整/.test(text))next.minimum=r.minimum
  next.parent=info.id
  const msg=document.createElement('p');root.before(msg)
  training(root,msg,next,esc,panel)
 }
 bind('[data-revise]',()=>revise())
 if(panel)panel.followup=revise
}
export function training(box,msg,plan,escape,panel){
 const field=(name,title,v)=>'<label>'+title+'<input type="number" name="'+name+'" min="1" max="100" required value="'+Number(v)+'"></label>'
 box.classList.add('fc')
 box.innerHTML=`<article><span class="tag">合成科研数据 · 病理标签</span><h2>${esc(plan.name)}</h2><p>${esc(plan.goal)}</p>
 <p>每例对应一枚已核验结节，含两幅检查级合成投影、就诊病历、目标结节描述和 18 项特征。无病灶分割标注。</p>
 ${sourceDetails(plan)}
 <div data-plan></div></article>
 <form><article><h3>按患者分组 · 保持类别比例</h3><div class="fr">${['训练 %','验证 %','测试 %'].map((k,i)=>field('r'+i,k,plan.ratios[i])).join('')}</div>
 <div class="fr">${field('minimum','填补前整体完整率下限 %',plan.minimum)}<label>影像尺寸<select name="size">${[128,224,256].map(n=>'<option '+(plan.size===n?'selected':'')+'>'+n+'</option>').join('')}</select></label></div></article>
 <div class="fr fp">${plan.missing.length?'<button type="submit" class="button">确认方案，授权后自动执行</button>':'<button class="button primary">确认并生成训练集</button>'}</div></form>`
 const q=s=>box.querySelector(s)
 const marker=q('form')
 let refreshing=false
 const active=()=>marker.isConnected&&box.querySelector('form')===marker&&!marker.hidden
 async function refresh(pollOnly=false){
  if(refreshing||!active())return
  refreshing=true
  try{
   const pending=pollOnly?[...new Set(Object.values(plan.access.pending))]:[]
   const next=await api('material-training-access',{sid:plan.sid,revision:plan.revision,pending})
   if(next.unchanged)return
   if(!active())return
   if(!next.access||!Array.isArray(next.missing))throw Error('无法核验审批状态')
   Object.assign(plan,next)
   if(plan.access.status==='已拒绝'&&confirmed)marker.querySelector('button[type=submit]').click()
   draw()
   if(!plan.missing.length){
    marker.querySelector('button[type=submit]').textContent='确认并生成训练集'
    if(confirmed)marker.requestSubmit()
   }
  }finally{refreshing=false}
 }
 let confirmed=false
 marker.addEventListener('input',()=>{if(confirmed)marker.querySelector('button[type=submit]').click()})
 function poll(){
  if(!active())return
  if(!document.hidden&&Object.keys(plan.access?.pending||{}).length)refresh(true).catch(e=>msg.textContent=e.message)
  if(plan.missing.length)setTimeout(poll,6000)
 }
 if(plan.missing.length)setTimeout(poll,6000)
 function draw(){
  const area=q('[data-plan]'),f=new FormData(q('form'))
  const current={...plan,ratios:[0,1,2].map(i=>Number(f.get('r'+i))),minimum:Number(f.get('minimum')),size:Number(f.get('size'))}
  const tab=area.querySelector('.flow-tabs button:last-child[aria-pressed=true]')?1:0
  area.replaceChildren()
  tabs(area,['加工流程','计划血缘'],(host,i)=>i?productGraph(host,{plan:current,lung:true}):steps(host,current,null,null,refresh),tab)
 }
 draw()
 q('form').onchange=draw
 async function update(change=''){
  const f=new FormData(q('form'))
  const prior={ratios:[0,1,2].map(i=>Number(f.get('r'+i))),size:Number(f.get('size')),minimum:Number(f.get('minimum'))}
  const next=(await api('flow-suggest',{goal:change?plan.goal+'\n修改要求：'+change:plan.goal,prior})).training
  if(!next)throw Error('请核对训练集目标')
  training(box,msg,{...next,...(change?{}:prior),parent:plan.parent},esc,panel)
 }
 if(panel)panel.followup=update
 q('form').onsubmit=async e=>{
  e.preventDefault()
  const f=new FormData(e.target),ratios=[0,1,2].map(i=>Number(f.get('r'+i)))
  if(ratios.reduce((a,b)=>a+b)!==100){msg.textContent='三个比例之和应为 100%。';return}
  if(plan.missing.length){
   confirmed=!confirmed
   marker.querySelectorAll('input,select').forEach(x=>x.readOnly=confirmed)
   marker.querySelector('select').style.pointerEvents=confirmed?'none':''
   marker.querySelector('button[type=submit]').textContent=confirmed?'取消自动执行':'确认方案，授权后自动执行'
   msg.textContent=confirmed?'等待授权，请保持此页面打开。':''
   return
  }
  const task='TRAIN-'+Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')
  remember(task)
  const area=document.createElement('div');box.prepend(area)
  q('form').hidden=true;box.querySelector('article').hidden=true
  if(panel)panel.followup=()=>{msg.textContent='请等待当前版本完成后再调整参数。'}
  msg.textContent='可离开本页，随后从产品血缘查看进度。'
  const done=info=>{if(!area.isConnected)return;msg.textContent='';result(box,info,3)}
  try{
   const request=api('material-lung',{sid:plan.sid,revision:plan.revision,goal:plan.goal,confirmed:true,ratios,task,parent:plan.parent,minimum:Number(f.get('minimum')),size:Number(f.get('size'))})
   watch(area,task,done,{...plan,ratios,size:Number(f.get('size')),minimum:Number(f.get('minimum'))})
   done(await request)
  }catch(err){if(!area.isConnected)return;area.remove();msg.textContent=err.message;q('form').hidden=false;box.querySelector('article').hidden=false;if(panel)panel.followup=update}
 }
}
