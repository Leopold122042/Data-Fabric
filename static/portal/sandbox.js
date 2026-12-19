import {inline} from './inline.js';
import {insightHTML} from './insight.js?v=135';
export function sandbox({api,esc,source,delivery,analyze,save,mode,permissions,cleaning,goal,onChange}){
 const dialog=document.createElement('dialog');
 dialog.className='research-dialog analysis-modal';
 dialog.innerHTML='<header><strong>进一步分析</strong><button class="button small">关闭</button></header><section></section><details class="details"><summary>原查询的其他操作</summary><p>以下操作使用原查询结果，不包含后续版本的修改。</p><div class="actions"><button class="button" data-save>保存到我的分析</button><button class="button" data-analysis>更多统计方法</button></div></details><p role="alert"></p>';
 document.body.append(dialog);
 dialog.onclose=()=>dialog.remove();
 dialog.querySelector('button').onclick=()=>dialog.close();
 dialog.querySelector('[data-save]').onclick=()=>task(async()=>{await save()});
 dialog.querySelector('[data-analysis]').onclick=()=>{dialog.close();analyze()};
 inline(dialog);
 const main=dialog.querySelector('section'),alert=dialog.querySelector('[role=alert]');
 const get=s=>main.querySelector(s);
 const key='mf-sandbox:'+source.delivery+':'+(source.product||'');
 let parent='',revision,first=true;
 try{parent=sessionStorage.getItem(key)||''}catch{}
 if(mode==='quality'||cleaning)dialog.querySelector('strong').textContent='构建高质量数据集';
 if(mode==='files')dialog.querySelector('strong').textContent='下载分析产品';
 dialog.querySelector('details').hidden=mode==='files'||!!source.product;
 const call=(action,args={})=>api('/api/portal/sandbox/'+action,{...source,parent,revision,...args});
 async function task(fn){
  main.inert=true;alert.textContent='';
  try{await fn()}catch(e){alert.textContent=e.message}finally{main.inert=false}
 }
 const option=(key,title)=>'<option value="'+esc(key)+'">'+esc(title)+'</option>';
 async function load(){
  let r;
  try{r=await call('options')}catch(e){
   if(!parent||!first)throw e;
   parent='';r=await call('options');alert.textContent='旧版本不可用，已返回原查询。';
  }
  revision=r.revision;
  if(first&&mode==='quality'&&!parent){
   first=false;
   main.textContent='正在按字段定义清洗和检查质量…';
   const v=await call('run',{method:'auto',fields:[],confirmed:true});
   parent=v.id;
   return load();
  }
  first=false;
  try{sessionStorage.setItem(key,parent)}catch{}
  main.innerHTML=`<label>历史版本 · 选择处理起点<select data-version>${option('','原查询')}${r.versions.map((v,i)=>option(v.id,'V'+(i+1)+' · '+v.label+' ← '+(v.parent?'V'+(1+r.versions.findIndex(p=>p.id===v.parent)):'原查询'))).join('')}</select></label>
   <p>清洗和特征处理会生成新版本。统计和报告沿用输入数据，不改变明细。少于 ${r.minimum||5} 条的分组不展示。</p>
   <div data-product></div><div data-editor>
   <label>描述清洗或分析目标（可选）<textarea rows="2" maxlength="1200" placeholder="例如按整行去重"></textarea></label>
   <button class="button small" data-plan>生成处理方案</button>
   <p data-tip role="status"></p><label>继续处理<select data-method>${Object.entries(r.methods).map(([k,v])=>option(k,v)).join('')}</select></label>
   <div class="rs-fields"></div><button class="button primary" data-run>确认并生成产品</button></div>`;
  if(delivery?.grading?.lineage){
   const lineage=document.createElement('button');lineage.className='button small';lineage.textContent='产品血缘';
   lineage.onclick=async()=>{
    const {showLineage}=await import('./processing.js?v=inline1');
    const steps=[],seen=new Set();
    let v=r.versions.find(x=>x.id===parent);
    while(v&&!seen.has(v.id)){seen.add(v.id);steps.unshift(v.label);v=r.versions.find(x=>x.id===v.parent)}
    showLineage(delivery,{product:source.product,sandbox:steps});
   };
   main.prepend(lineage);
  }
  const version=get('[data-version]'),method=get('[data-method]'),fields=get('.rs-fields');
  version.value=parent;
  onChange?.(parent?version.selectedOptions[0]?.textContent:'');
  version.onchange=()=>task(async()=>{parent=version.value;await load()});
  method.onchange=()=>{
   const op=method.value;
   const cols=['trim','drop_missing'].includes(op)?r.columns:r.numbers;
   const n=op.startsWith('skill:')||['quality','profile','dedup','auto'].includes(op)?0:['correlation','regression'].includes(op)?2:1;
   fields.innerHTML=Array.from({length:n},(_,i)=>'<label>字段 '+(i?'Y':'X')+'<select>'+cols.map(c=>option(c,c)).join('')+'</select></label>').join('');
   if(n===2)fields.querySelectorAll('select')[1].selectedIndex=1;
  };
  get('[data-editor]').hidden=mode==='files';
  if(mode==='files'){
   get('[data-product]').textContent='本次不开放原始明细下载。请从上方选择已生成的产品。';
   if(permissions){
    const b=document.createElement('button');b.className='button small';b.textContent='查看可申请的下载权限';
    b.onclick=()=>{dialog.close();permissions()};main.append(b);
   }
  }
  const smart='skill:smart-analysis';
  if(r.methods[smart]&&mode!=='files'){
   const run=document.createElement('button');run.className='button primary';run.textContent='智能综合分析';
   run.onclick=()=>task(async()=>{
    const v=await call('run',{method:smart,fields:[],confirmed:true});
    parent=v.id;await load();
   });
   get('[data-editor]').prepend(run);
   method.querySelector('option[value="skill:smart-analysis"]')?.remove();
  }
  if(r.methods.profile)method.value='profile';
  method.onchange();
  const plan=async()=>{
   const {step}=await call('plan',{goal:get('textarea').value,provider:localStorage.getItem('mf.ai.provider')||undefined});
   method.value=step.op;method.onchange();
   fields.querySelectorAll('select').forEach((el,i)=>el.value=step.fields[i]);
   get('[data-tip]').textContent='请核对处理方法和字段，确认后生成新版本。';
  };
  get('[data-plan]').onclick=()=>task(plan);
  if(goal){get('textarea').value=goal;goal='';try{await plan()}catch(e){alert.textContent=e.message}}
  get('[data-run]').onclick=()=>task(async()=>{
   const v=await call('run',{method:method.value,fields:Array.from(fields.querySelectorAll('select'),s=>s.value),confirmed:true});
   parent=v.id;await load();
  });
  if(!parent)return;
  const v=await call('product'),items=Object.entries(v.metrics);
  const max=Math.max(1,...items.map(([,x])=>Math.abs(x)));
  get('[data-product]').innerHTML='<h3>'+esc(v.label)+'</h3><div class="rs-table"><table>'+items.map(([k,x])=>'<tr><th>'+esc(k)+'</th><td>'+esc(String(x))+'</td><td><meter min="0" max="'+max+'" value="'+Math.abs(x)+'"></meter></td></tr>').join('')+'</table></div>'+(v.can_export?'<button class="button small" data-export>下载产品 JSON</button>':'<p>产品可在线查看，当前范围不提供下载。</p>');
  if(v.insight){
   get('[data-product] h3')?.remove();
   get('[data-product]').insertAdjacentHTML('afterbegin',insightHTML(v.insight,esc));
  }
  if(parent&&mode!=='files'){
   const undo=document.createElement('button');undo.className='button small';undo.textContent='撤销上一步';
   undo.onclick=()=>task(async()=>{parent=r.versions.find(v=>v.id===parent)?.parent||'';await load()});get('[data-product]').append(undo);
  }
  get('[data-export]')?.addEventListener('click',()=>task(async()=>{
   const fresh=await call('export');
   if(!fresh.can_export)throw Error('下载授权已变化');
   const a=document.createElement('a');
   a.href=URL.createObjectURL(new Blob([JSON.stringify(fresh.insight?{metrics:fresh.metrics,insight:fresh.insight}:fresh.metrics,null,2)],{type:'application/json'}));
   a.download='沙箱产品.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }));
 }
 task(load);
}
