import {inline} from './inline.js';
const time=x=>new Date(x).toLocaleString('zh-CN',{hour12:false});
const call=(api,action,body={})=>api('/api/portal/my-analysis/'+action,body);

export async function bookmark(api,source,title=''){
 const name=prompt('分析名称（只保存查询和版本引用，不复制数据或延长授权）',title.slice(0,60));
 if(name===null)return false;
 await call(api,'save',{...source,name});
 return true;
}

export function analysisSpace({api,esc,research}){
 const d=document.createElement('dialog');
 d.className='research-dialog personal-analysis';
 d.setAttribute('aria-label','我的数据产品');
 d.innerHTML=`<header><strong>我的数据产品</strong><button class="button small">关闭</button></header>
 <section><div class="actions"><button class="button small" data-tab="all">最近分析</button>
 <button class="button small" data-tab="raw">原始查询</button><button class="button small" data-tab="derived">加工产品</button><button class="button small" data-tab="soon">即将过期</button><button class="button small" data-tab="saved">已保存</button><button class="button small" data-tab="jobs">进行中</button>
 <button class="button small" data-refresh>刷新</button></div>
 <p>打开历史版本会复核当前权限。重新取数需确认查询条件。</p>
 <div data-saved-flows></div><div data-items></div><div class="actions"><button class="button small" data-old>历史科研项目</button>
 <button class="button small" data-joint>跨机构联合计算</button></div></section><p role="alert"></p>`;
 document.body.append(d);inline(d);
 const get=s=>d.querySelector(s), area=get('[data-items]'),note=get('[role=alert]');
 let tab='all',items=[],timer,busy=false;
 d.onclose=()=>{clearTimeout(timer);d.remove()};
 get('header button').onclick=()=>d.close();
 const jobActive=t=>['queued','running'].includes(t.status);
 const running=t=>jobActive(t)&&Date.now()-Date.parse(t.job_time)<600000;
 async function refresh(){
  clearTimeout(timer);
  if(!items.length)area.textContent='正在核对分析记录…';
  const {removed}=await import('/static/shared/history.js');
  const hidden=await removed();
  items=(await call(api,'list')).items.filter(t=>!hidden.has('analysis:'+t.delivery));
  const {savedResults}=await import('./composer.js?v=14');
  await savedResults(get('[data-saved-flows]'));
  draw();
  if(d.open&&items.some(running))timer=setTimeout(()=>safe(refresh),8000);
 }
 async function safe(fn){
  if(busy)return;
  busy=true;note.textContent='';
  try{await fn()}catch(e){note.textContent=e.message;if(fn===refresh)area.textContent='加载失败，请刷新重试。'}
  finally{busy=false}
 }
 function draw(){
  get('[data-saved-flows]').hidden=!['all','saved'].includes(tab);
  d.querySelectorAll('[data-tab]').forEach(b=>{b.classList.toggle('primary',b.dataset.tab===tab);b.setAttribute('aria-pressed',String(b.dataset.tab===tab))});
  const previous=new Map([...area.querySelectorAll('article')].map(c=>[c.dataset.task,c.querySelector('select')?.value]));
  area.innerHTML=items.map((t,i)=>{
   if(tab==='saved'&&!t.name&&!t.projects.length||tab==='jobs'&&!running(t))return '';
   const expired=Date.parse(t.expires)<=Date.now()||t.state&&t.state!=='available';
   const soon=!expired&&Date.parse(t.expires)-Date.now()<86400000;
   if(tab==='soon'&&!soon||tab==='raw'&&t.versions.length||tab==='derived'&&!t.versions.length)return '';
   const label=soon?'24 小时内到期':expired?'历史交付已失效':jobActive(t)&&!running(t)?'超过 10 分钟未更新，请刷新或重试':({queued:'排队中',running:'分析中',failed:'分析失败'})[t.status]||'可回看';
   const ids=new Map(t.versions.map((v,j)=>[v.id,j+1]));
   const choices=t.versions.map((v,j)=>{
    const parent=v.parent?(ids.get(v.parent)?'V'+ids.get(v.parent):'上游版本'):'原查询';
    const log=['analysis_report','research_run'].includes(v.kind);
    return '<option value="'+j+'">'+(log?'生成记录 · ':'V'+(j+1)+' · ')+esc(v.label)+' ← '+parent+'</option>';
   }).join('');
   return `<article data-index="${i}" data-task="${esc(t.delivery)}"><div><b>${esc(t.name||t.projects[0]?.name||t.title)}</b>
    <small>${label} · ${time(t.updated)}${t.mode==='fallback'?' · 历史快照':''}${t.expires&&!expired?' · 有效至 '+time(t.expires):''}</small>
    ${t.message?'<p>'+esc(t.message)+'</p>':''}
    ${choices?'<label>处理起点<select><option value="-1">原查询</option>'+choices+'</select></label>':''}
    <small data-hint></small>
    ${t.projects.length?'<small>历史项目可在下方「历史科研项目」中打开或移除。</small>':''}
    <div class="actions">${expired?'':'<button class="button small primary" data-open>继续分析</button>'}
    <button class="button small" data-rerun>用最新数据重跑</button>
    <button class="button small" data-pin>${t.name?'重命名':'保存分析'}</button>
    ${t.name?'<button class="button small" data-remove>取消保存</button>':''}${running(t)?'':'<button class="button small" data-delete>删除记录</button>'}</div></div></article>`;
  }).join('')||'<p>'+(tab==='jobs'?'没有进行中的分析。':tab==='saved'?'暂无保存的分析。':'暂无符合条件的查询或产品。')+'</p>';
  area.querySelectorAll('article').forEach(card=>{
   const t=items[card.dataset.index],source={flow:t.flow,delivery:t.delivery};
   const pick=card.querySelector('select'),hint=card.querySelector('[data-hint]');
   const version=()=>t.versions[pick?.value];
   function describe(){
    const v=version(),log=['analysis_report','research_run'].includes(v?.kind);
    hint.textContent=log?'这是生成记录。继续分析会打开对应输入，报告可重新生成。':['analysis_run','dataset_quality_product','sandbox_version'].includes(v?.kind)?'重跑时会核对现有字段和权限，再尝试复用步骤。':'重跑会重新取数，需重新选择处理方法。';
   }
   if(pick){
    pick.selectedIndex=pick.options.length-1;
    if(previous.has(t.delivery)&&previous.get(t.delivery)!=null)pick.value=previous.get(t.delivery);
    pick.onchange=describe;
   }
   describe();
   const bind=(selector,fn)=>card.querySelector(selector)?.addEventListener('click',()=>safe(fn));
   bind('[data-delete]',async()=>{const {erase}=await import('/static/shared/history.js');if(await erase('analysis:'+t.delivery))await refresh()});
   bind('[data-pin]',async()=>{if(await bookmark(api,source,t.name||t.title))await refresh()});
   bind('[data-remove]',async()=>{await call(api,'remove',source);await refresh()});
   bind('[data-open]',()=>{
    const v=version();
    const run=v?.kind==='analysis_run'?v.id:v?.kind==='analysis_report'&&v.parent!==v.product?v.parent:'';
    sessionStorage.setItem('mf-version:'+t.delivery,JSON.stringify({product:v?.kind==='dataset_quality_product'?v.id:v?.product||'',run}));
    sessionStorage.setItem('mf-sandbox:'+t.delivery+':'+(v?.product||''),v?.kind==='sandbox_version'?v.id:'');
    const params=new URLSearchParams({page:t.page,flow:t.flow,delivery:t.delivery,continue:'1'});
    location.assign('/user?'+params);
   });
   bind('[data-rerun]',async()=>{
    const draft=await call(api,'draft',source),v=version();
    if(!confirm('将带入原查询'+(draft.sql?'语句':'描述')+'，请核对筛选条件、字段和返回范围后再提交。'))return;
    const params=new URLSearchParams({page:draft.sql?'query':'ask'});
    if(['analysis_run','dataset_quality_product','sandbox_version'].includes(v?.kind)){
     try{
      const recipe={...source,run:v.id,kind:v.kind};
      const key=Array.from(crypto.getRandomValues(new Uint32Array(4))).join('-');
      sessionStorage.setItem('mf-replay:'+key,JSON.stringify(recipe));params.set('replay',key);
     }catch(e){if(!confirm(e.message+'。只重新查询数据？'))return}
    }
    sessionStorage.setItem('permissionResume',JSON.stringify(draft));
    location.assign('/user?'+params);
   });
  });
 }
 d.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{tab=b.dataset.tab;draw()});
 get('[data-refresh]').onclick=()=>safe(refresh);
 for(const [selector,joint] of [['[data-old]',false],['[data-joint]',true]])get(selector).onclick=()=>{d.close();research({api,esc,joint})};
 safe(refresh);
}

// Keep the new query visible even when a prior workflow cannot be replayed.
export function offerReplay({api,host,source,key,tools,view}){
 const box=document.createElement('div'),button=document.createElement('button'),status=document.createElement('p');
 box.className='panel';
 box.style.padding='18px 24px';
 button.className='button primary';
 button.textContent='核对并复用上次步骤';
 status.setAttribute('role','status');
 status.textContent=view.data_read?.mode==='fallback'?'实时读取失败。本次使用历史快照，继续将按该快照处理。':'新查询已完成。可检查上次的分析步骤后再执行。';
 box.append(status,button);host.prepend(box);
 let parent='',product='',completed=0;
 button.onclick=async()=>{
  button.disabled=true;
  try{
   const ref=JSON.parse(sessionStorage.getItem('mf-replay:'+key));
   if(!ref)throw Error('找不到上次的步骤，请从「我的数据产品」重新选择。');
   const recipe=await call(api,'recipe',{...ref,target:source.flow,target_delivery:source.delivery});
   const path='/api/portal/queries/'+encodeURIComponent(source.flow)+'/';
   const names=recipe.controlled.map(s=>s.label);
   if(recipe.automatic)names.unshift('按当前规则自动清洗');
   if(recipe.steps.length)names.push('打开 '+recipe.steps.length+' 步分析方案供核对');
   if(!confirm('使用本次查询结果继续？\n'+names.join(' → ')))return;
   if(recipe.automatic&&!product){
    product=(await api(path+'dataset-quality/auto',{delivery_id:source.delivery})).id;
    await tools?.select(product);
   }
   const input={...source,product};
   for(;completed<recipe.controlled.length;completed++){
    const step=recipe.controlled[completed];
    status.textContent='正在处理 '+(completed+1)+' / '+recipe.controlled.length+' · '+step.label;
    const {revision}=await api('/api/portal/sandbox/options',{...input,parent});
    const run=await api('/api/portal/sandbox/run',{...input,parent,revision,method:step.method,fields:step.fields,confirmed:true});
    parent=run.id;
    sessionStorage.setItem('mf-sandbox:'+source.delivery+':'+product,parent);
   }
   if(parent){
    if(view.overview)host.querySelector('.sb-work')?.dispatchEvent(new CustomEvent('analysis-result',{detail:parent}));
    else await tools.start({product});
   }
   if(recipe.steps.length)await tools.start({product,item:null,steps:recipe.steps});
   status.textContent=recipe.steps.length?'方案已带入，请核对步骤后确认运行。':'已按本次结果生成新版本。';
   button.remove();
  }catch(e){status.textContent=(completed?'已完成 '+completed+' 步，可从「我的数据产品」继续。':'')+e.message}
  finally{button.disabled=false}
 };
}
