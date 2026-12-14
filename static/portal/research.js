import {accessDialog} from '/static/portal/data-access.js?v=0.1.135';
export function research({api,esc,source,analysis=false}){
 const dialog=document.createElement('dialog');
 dialog.className='research-dialog';
 dialog.setAttribute('aria-label','数据沙箱');
 dialog.innerHTML=`<header><strong>数据沙箱</strong><button class="button small" type="button">关闭</button></header><section></section><p role="alert"></p>`;
 document.body.append(dialog);
 dialog.addEventListener('close',()=>dialog.remove());
 dialog.querySelector('header button').onclick=()=>dialog.close();
 if(analysis){
  dialog.setAttribute('aria-label','复杂分析');
  dialog.querySelector('strong').textContent='复杂分析';
 }
 dialog.showModal();
 const main=dialog.querySelector('section'),alert=dialog.querySelector('[role=alert]');
 const get=s=>main.querySelector(s);
 const call=(action,body={})=>api('/api/portal/research/'+action,body);
 async function task(fn){
  alert.textContent='';main.inert=true;main.setAttribute('aria-busy','true');
  try{await fn()}catch(e){alert.textContent=e.message}
  finally{main.inert=false;main.removeAttribute('aria-busy')}
 }
 const expiry=x=>new Date(x).toLocaleString('zh-CN',{hour12:false});
 async function list(){
  const {items}=await call('list');
  main.innerHTML=`<div class="research-actions">
   <button type="button" class="button primary" data-federation>跨机构联合计算</button>
   <button type="button" class="button" data-grants>令牌与申请</button>
  </div><h2>我的科研项目</h2><p>在查询结果的「更多」中选择「保存原查询为项目」，或在「进一步分析」中保存项目。每次分析都会复核原交付权限。</p>
   ${items.map((r,i)=>`<article><div><b>${esc(r.name)}</b><small>${Date.parse(r.expires)<=Date.now()?'已到期':'有效至 '+esc(expiry(r.expires))}</small></div><button class="button small" data-open="${i}" ${Date.parse(r.expires)<=Date.now()?'disabled':''}>打开</button><button class="button small" data-remove="${i}">移除</button></article>`).join('')||'<p>暂无项目</p>'}`;
  get('[data-grants]').onclick=()=>accessDialog({api,esc});
  get('[data-federation]').addEventListener('click',()=>task(federate));
  main.querySelectorAll('[data-open]').forEach(b=>b.onclick=()=>task(async()=>show(await call('open',{id:items[b.dataset.open].id}))));
  main.querySelectorAll('[data-remove]').forEach(b=>b.onclick=()=>task(async()=>{
   if(!confirm('移除这个科研项目引用？原始查询结果会保留。'))return;
   await call('archive',{id:items[b.dataset.remove].id});await list();
  }));
 }
 async function federate(){
  const send=(action,body={})=>api('/api/portal/federation/'+action,body);
  const config=await send('options');
  const heading=r=>`<button class="button small" data-back>全部项目</button><h2>跨机构联合计算</h2>
   <strong>${esc(r.label)}</strong><p>${r.sites.map(esc).join(' ＋ ')} · ${r.demo?'本机模拟，不读取已保存的项目':'远端授权数据'}</p>`;
  const back=()=>{get('[data-back]').onclick=()=>task(list)};
  main.innerHTML=heading(config)+`<p>使用两端预先约定的字段。X 为 ${esc(config.x)}，Y 为 ${esc(config.y)}。</p>
   <label>计算方法<select>${Object.entries(config.methods).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select></label>
   <button class="button primary" data-preview>预览计算方案</button>`;
  back();
  get('[data-preview]').onclick=()=>task(async()=>{
   const p=await send('preview',{method:get('select').value});
   const regression=p.method==='regression';
   main.innerHTML=heading(p)+`<h3>${esc(p.title)}</h3>
    <ol><li>每端读取约定范围内的${esc(p.x)}${regression?'和'+esc(p.y):''}，跳过缺失行，数值保留三位小数。</li>
    <li>分别计算并遮蔽统计量，原始行保留在节点内。</li>
    <li>两端全部成功后合并，${regression?'用 X 预测 Y，返回斜率、截距和训练集指标。':'返回有效行数、X 均值和总体标准差。'}</li></ol>
    <p>按行合并，不跨机构去重。方案 5 分钟内有效。</p>
    <button class="button primary" data-run>确认并运行</button> <button class="button" data-change>更换方法</button><div aria-live="polite" data-result></div>`;
   back();
   get('[data-change]').onclick=()=>task(federate);
   get('[data-run]').onclick=()=>task(async()=>{
    const run=get('[data-run]'),out=get('[data-result]');
    run.disabled=true;run.textContent='等待两端计算…';
    try{
     const r=await send('run',{id:p.id,confirmed:true});
     run.textContent='两端已完成';
     out.innerHTML=`<h3>联合结果</h3><dl>${Object.entries(r.metrics).map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${Number(v).toLocaleString('zh-CN',{maximumSignificantDigits:8})}</dd></div>`).join('')}</dl><small>任务编号 ${esc(r.id)}</small>`;
    }catch(e){run.textContent='未交付结果';get('[data-change]').textContent='重新预览';throw e}
   });
  });
 }

 function show(r){
  if(!Object.keys(r.methods).length)throw new Error('当前权限和字段类型下没有可用的分析方法。');
  const options=fields=>fields.map(f=>`<option value="${esc(f)}">${esc(f)} · ${esc(r.types[f])}</option>`).join('');
  main.innerHTML=`<button class="button small" data-back>全部项目</button> ${r.can_token?'<button class="button small" data-token>签发计算令牌</button>':''}<h2>${esc(r.name)}</h2>
  ${r.revision?'<p>L'+esc(String(r.level))+' · 使用数据沙箱分析本次交付的全部记录，只返回授权汇总。页面临时筛选不参与计算。</p>':''}
  <p>原交付共 ${r.rows} 行 · ${r.fields.length} 个字段 · 有效至 ${esc(expiry(r.expires))}</p>
  <label>可用分析方法<select name="method">${Object.entries(r.methods).map(([k,v])=>`<option value="${esc(k)}">${esc(v)}</option>`).join('')}</select></label>
  <div class="rs-fields"><label>字段 X<select name="x"></select></label><label>字段 Y<select name="y"></select></label></div>
  <label data-rules hidden>分类规则，每行一类<textarea rows="4" maxlength="2000" placeholder="呼吸道：咳嗽、咳痰&#10;消化道：腹痛、腹泻"></textarea></label>
  <p data-note></p><button class="button primary" data-run>确认并运行</button><div aria-live="polite" data-output></div>`;
  get('[data-back]').onclick=()=>task(list);
  if(r.can_token)get('[data-token]').onclick=()=>accessDialog({api,esc,mode:'compute',project:r});
  const method=get('[name=method]'),x=get('[name=x]'),y=get('[name=y]'),output=get('[data-output]');
  const notes={summary:'统计 X 的集中趋势和离散程度。',correlation:'计算 X 与 Y 的线性相关程度。',regression:'用 X 预测 Y。按行随机划分约 80% 训练、20% 测试，随机种子 42。同一对象多次出现可能影响评估，仅供探索。',add:'逐行计算 X + Y 后汇总。',subtract:'逐行计算 X − Y 后汇总。',multiply:'逐行计算 X × Y 后汇总。',divide:'逐行计算 X ÷ Y 后汇总，跳过分母为零的行。',
   frequency:'按不同取值统计行数和占比。',cross:'按 X 和 Y 的每个组合统计行数，占比以两列均有效的行数为分母。',
   month:'按年月排列，统计各月记录数。',year:'按年份统计记录数。',day:'按日期统计记录数。',weekday:'合并各周，查看星期一至星期日的记录分布。',season:'合并各年份，查看各月份的记录分布。',
   keywords:'提取中文短语片段和英文词，按出现的记录数取前 20 项。每行同一词只计一次，不同词的占比可以重叠。',
   classify:'按从上到下的顺序匹配关键词，命中任一词即归入首个符合的类别。其余计入未匹配。',
   distinct:'统计不同取值数量和重复行数，不显示原值。',association:'统计每个标识 X 对应的不同 Y 值数量，汇总单一关联和多重关联，不展示标识。'};
  function clear(){output.replaceChildren();alert.textContent=''}
  function chooseY(){
   clear();
   const fields=r.options[method.value].y.filter(f=>f!==x.value);
   y.parentElement.hidden=!fields.length;
   y.innerHTML=options(fields);
  }
  function change(){
   const previous=x.value,fields=r.options[method.value].x;
   x.innerHTML=options(fields);
   if(fields.includes(previous))x.value=previous;
   chooseY();
   get('[data-rules]').hidden=method.value!=='classify';
   get('[data-note]').textContent=notes[method.value]+' 排除缺失及无效值。';
  }
  method.onchange=change;x.onchange=chooseY;y.onchange=clear;get('textarea').oninput=clear;change();
  get('[data-run]').onclick=()=>task(async()=>{
   clear();
   const spec={id:r.id,method:method.value,x:x.value,y:y.value};
   if(method.value==='classify')spec.rules=get('textarea').value;
   const result=r.revision?await call('analysis-run',{...source,...spec,revision:r.revision,confirmed:true}):await call('run',spec);
   const table=result.table;
   const detail=table?`<div class="rs-table"><table><thead><tr>${table.columns.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead>
    <tbody>${table.rows.map(row=>`<tr>${row.map(v=>`<td>${esc(v)}</td>`).join('')}</tr>`).join('')}</tbody></table>${table.rows.length?'':'<p>没有可交付的分组。</p>'}</div>`:'';
   output.innerHTML=`<h3>${esc(result.label)}</h3>${esc(result.notice||"")}<dl>${Object.entries(result.metrics).map(([k,v])=>`<div><dt>${esc(k)}</dt><dd>${Number(v).toLocaleString('zh-CN',{maximumSignificantDigits:8})}</dd></div>`).join('')}</dl>${detail}${r.can_export?'<button class="button small" data-export>下载统计结果 JSON</button>':'<small>本次授权仅允许在线查看</small>'}`;
   const follow=document.createElement('details');
   follow.innerHTML='<summary>继续处理汇总结果</summary><label>选择展示方式<select><option>指标表</option><option>指标图</option><option>概况报告</option></select></label><section></section>';
   output.append(follow);
   const picker=follow.querySelector('select'),panel=follow.querySelector('section');
   picker.onchange=()=>{
    const entries=Object.entries(result.metrics).filter(([,v])=>typeof v==='number'&&Number.isFinite(v));
    const max=Math.max(1,...entries.map(([,v])=>Math.abs(v)));
    panel.replaceChildren();
    for(const [k,v] of entries){
     const line=document.createElement('p');
     line.textContent=picker.selectedIndex===2?result.label+'中，'+k+'为 '+v+'。':k+' · '+v+' ';
     if(picker.selectedIndex===1){
      const meter=document.createElement('meter');meter.max=max;meter.value=Math.abs(v);line.append(meter);
     }
     panel.append(line);
    }
    if(!entries.length)panel.textContent='本次未返回可展示的数值指标。';
   };
   picker.onchange();
   if(r.can_export)get('[data-export]').onclick=()=>task(async()=>{
    const data=await call('export',spec);
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
    a.download='research.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
   });
  });
 }
 if(analysis)return task(async()=>show(await call('analysis-options',source)));
 if(!source)return task(list);
 main.innerHTML=`<h2>创建科研项目</h2><p>使用原交付的全部行，不应用页面上的临时筛选。只保存引用，不复制明细或延长授权。</p><label>项目名称<input maxlength="60" required placeholder="例如 随访指标分析"></label><button class="button primary" data-create>保存并选择分析方法</button>`;
 get('[data-create]').onclick=()=>task(async()=>show(await call('save',{...source,name:get('input').value})));
 get('input').focus();
}
