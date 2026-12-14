export function sandbox({api,esc,source,analyze,save}){
 const dialog=document.createElement('dialog');
 dialog.className='research-dialog analysis-modal';
 dialog.innerHTML='<header><strong>进一步分析</strong><button class="button small">关闭</button></header><section></section><details class="details"><summary>原查询的其他操作</summary><p>以下操作使用原查询结果，不包含后续版本的修改。</p><div class="actions"><button class="button" data-save>保存为项目</button><button class="button" data-analysis>复杂分析</button></div></details><p role="alert"></p>';
 document.body.append(dialog);
 dialog.onclose=()=>dialog.remove();
 dialog.querySelector('button').onclick=()=>dialog.close();
 dialog.querySelector('[data-save]').onclick=()=>{dialog.close();save()};
 dialog.querySelector('[data-analysis]').onclick=()=>{dialog.close();analyze()};
 dialog.showModal();
 const main=dialog.querySelector('section'),alert=dialog.querySelector('[role=alert]');
 const get=s=>main.querySelector(s);
 let parent='',revision;
 const call=(action,args={})=>api('/api/portal/sandbox/'+action,{...source,parent,revision,...args});
 async function task(fn){
  main.inert=true;alert.textContent='';
  try{await fn()}catch(e){alert.textContent=e.message}finally{main.inert=false}
 }
 const option=(key,title)=>'<option value="'+esc(key)+'">'+esc(title)+'</option>';
 async function load(){
  const r=await call('options');
  revision=r.revision;
  main.innerHTML=`<label>历史版本 · 选择处理起点<select data-version>${option('','原查询')}${r.versions.map((v,i)=>option(v.id,'V'+(i+1)+' · '+v.label+' ← '+(v.parent?'V'+(1+r.versions.findIndex(p=>p.id===v.parent)):'原查询'))).join('')}</select></label>
   <p>清洗和特征处理会生成新版本。统计和报告沿用输入数据，不改变明细。少于 5 条的分组不展示。</p>
   <div data-product></div><label>继续处理<select data-method>${Object.entries(r.methods).map(([k,v])=>option(k,v)).join('')}</select></label>
   <div class="rs-fields"></div><button class="button primary" data-run>确认并生成产品</button>`;
  const version=get('[data-version]'),method=get('[data-method]'),fields=get('.rs-fields');
  version.value=parent;
  version.onchange=()=>task(async()=>{parent=version.value;await load()});
  method.onchange=()=>{
   const op=method.value;
   const cols=['trim','drop_missing'].includes(op)?r.columns:r.numbers;
   const n=op.startsWith('skill:')||['quality','profile','dedup'].includes(op)?0:['correlation','regression'].includes(op)?2:1;
   fields.innerHTML=Array.from({length:n},(_,i)=>'<label>字段 '+(i?'Y':'X')+'<select>'+cols.map(c=>option(c,c)).join('')+'</select></label>').join('');
   if(n===2)fields.querySelectorAll('select')[1].selectedIndex=1;
  };
  method.onchange();
  get('[data-run]').onclick=()=>task(async()=>{
   const v=await call('run',{method:method.value,fields:Array.from(fields.querySelectorAll('select'),s=>s.value),confirmed:true});
   parent=v.id;await load();
  });
  if(!parent)return;
  const v=await call('product'),items=Object.entries(v.metrics);
  const max=Math.max(1,...items.map(([,x])=>Math.abs(x)));
  get('[data-product]').innerHTML='<h3>'+esc(v.label)+'</h3><div class="rs-table"><table>'+items.map(([k,x])=>'<tr><th>'+esc(k)+'</th><td>'+esc(String(x))+'</td><td><meter min="0" max="'+max+'" value="'+Math.abs(x)+'"></meter></td></tr>').join('')+'</table></div>'+(v.can_export?'<button class="button small" data-export>下载产品 JSON</button>':'<p>产品可在线查看，当前范围不提供下载。</p>');
  get('[data-export]')?.addEventListener('click',()=>task(async()=>{
   const fresh=await call('export');
   if(!fresh.can_export)throw Error('下载授权已变化');
   const a=document.createElement('a');
   a.href=URL.createObjectURL(new Blob([JSON.stringify(fresh.metrics,null,2)],{type:'application/json'}));
   a.download='沙箱产品.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }));
 }
 task(load);
}
