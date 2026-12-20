import {tabs,metrics,bars,productGraph,trainingProgress,graph} from './flow-view.js'
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
async function api(action,payload={}){
 const r=await fetch('/api/portal/resident/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})
 if(!r.ok){const e=await r.json().catch(()=>({}));throw Error(e.error||e.detail||'加工失败，请重新核对目录版本')}
 return action==='material-download'?r.blob():r.json()
}
const phases={waiting:'等待执行',source:'目录与文件核验',features:'临床身份、检验与单位',fusion:'文档、影像、标签与融合',split:'患者划分与质量验收',pack:'生成交付文件'}
function remember(task){
 if(!document.querySelector('#ask-form'))return
 const url=new URL(location.href);url.searchParams.delete('workflow')
 if(task)url.searchParams.set('training',task);else url.searchParams.delete('training')
 history.replaceState(history.state,'',url)
}
async function watch(root,task,finished){
 let last=''
 while(root.isConnected){
  try{
   const r=await api('material-training-status',{task})
   if(r.status==='failed')throw Error(r.error)
   if(r.status==='done'){
    const result=(await api('material-list')).items.find(x=>x.id===r.product)
    if(!result)throw Error('该版本已被删除。')
    finished(result);return
   }
   if(last!==r.version||!last){trainingProgress(root,r);last=r.version}
  }catch(e){root.textContent=e.message;return}
  await new Promise(resolve=>setTimeout(resolve,1400))
 }
}
export function recover(host,task){
 const area=document.createElement('section');host.append(area)
 watch(area,task,item=>result(area,item))
}
function steps(root,plan,stages={},done=false){
 const keys=Object.keys(phases).slice(1)
 graph(root,keys.map((k,i)=>({id:k,name:phases[k],parents:i?[keys[i-1]]:[],state:done?'done':undefined,
 caption:stages[k]!=null?stages[k]+' 秒':done?'已完成':'待确认',
 detail:[plan.operations[0],[plan.operations[1],plan.operations[3]].join('\n'),[plan.operations[2],plan.operations[4],plan.operations[5]].join('\n'),plan.operations[6],plan.operations[7]][i]})))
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
 tabs(q('[data-panels]'),['产品总览','数据预览','质量报告','加工流程','数据血缘'],(body,i)=>{
  if(i===4)return productGraph(body,info)
  if(i===3)return steps(body,p,info.stages,true)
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
 <details><summary>查看 ${plan.sources.length} 张输入表及字段</summary>${plan.sources.map(s=>'<p><b>'+esc(s.name)+'</b> · '+esc(s.fields.join('、'))+'</p>').join('')}</details>
 <div data-plan></div><p>取检查当天及前 90 天最近有效检验。排除病理不确定、影像损坏或重复、特征缺失超过 20% 的样本。</p></article>
 <form><article><h3>按患者分组 · 保持类别比例</h3><div class="fr">${['训练 %','验证 %','测试 %'].map((k,i)=>field('r'+i,k,plan.ratios[i])).join('')}</div>
 <div class="fr">${field('minimum','填补前整体完整率下限 %',plan.minimum)}<label>影像尺寸<select name="size">${[128,224,256].map(n=>'<option '+(plan.size===n?'selected':'')+'>'+n+'</option>').join('')}</select></label></div></article>
 <div class="fr fp">${plan.missing.length?'<button class="button" type="button" data-rights>查看与申请权限</button><button type="button" class="button" data-check>刷新权限</button>':'<button class="button primary">确认并生成训练集</button>'}</div></form>`
 const q=s=>box.querySelector(s)
 tabs(q('[data-plan]'),['加工流程','计划血缘'],(host,i)=>i?productGraph(host,{plan,lung:true}):steps(host,plan))
 async function update(change=''){
  const f=new FormData(q('form'))
  const prior={ratios:[0,1,2].map(i=>Number(f.get('r'+i))),size:Number(f.get('size')),minimum:Number(f.get('minimum'))}
  const next=(await api('flow-suggest',{goal:plan.goal+'\n修改要求：'+change,prior})).training
  if(!next)throw Error('请核对训练集目标')
  training(box,msg,{...next,parent:plan.parent},esc,panel)
 }
 if(panel)panel.followup=update
 if(plan.missing.length){
  q('[data-rights]').onclick=async()=>{const m=await import('./permissions.js?v=weave1');await m.permissions({apply:true,reason:plan.goal.slice(0,300),notes:[],required:plan.required})}
  q('[data-check]').onclick=async()=>{try{await update()}catch(e){msg.textContent=e.message}}
 }
 q('form').onsubmit=async e=>{
  e.preventDefault();if(plan.missing.length)return
  const f=new FormData(e.target),ratios=[0,1,2].map(i=>Number(f.get('r'+i)))
  if(ratios.reduce((a,b)=>a+b)!==100){msg.textContent='三个比例之和应为 100%。';return}
  const task='TRAIN-'+Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-')
  remember(task)
  const area=document.createElement('div');box.prepend(area)
  q('form').hidden=true
  if(panel)panel.followup=()=>{msg.textContent='请等待当前版本完成后再调整参数。'}
  msg.textContent='可离开本页，随后从产品血缘查看进度。'
  const done=info=>{if(!area.isConnected)return;msg.textContent='';result(box,info)}
  try{
   const request=api('material-lung',{sid:plan.sid,revision:plan.revision,goal:plan.goal,confirmed:true,ratios,task,parent:plan.parent,minimum:Number(f.get('minimum')),size:Number(f.get('size'))})
   watch(area,task,done)
   done(await request)
  }catch(err){if(!area.isConnected)return;area.remove();msg.textContent=err.message;q('form').hidden=false;if(panel)panel.followup=update}
 }
}
