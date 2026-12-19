import {inline} from './inline.js';
export async function openAnalysis(request, esc, provider, canDownload, initialGoal, editor={}) {
  const {operations, columns, fields, rows} = await request('options', {});
  const dialog = document.createElement('dialog');
  dialog.className = 'analysis-workspace';
  document.body.append(dialog);
  dialog.addEventListener('close', () => dialog.remove(), {once:true});
  dialog.innerHTML = `
    <header><strong>继续处理 · ${esc(editor.title||"当前结果")}</strong><button class="button small" data-close>关闭</button></header>
    <p>输入共 ${rows} 行 · ${columns.length} 列。分析仅覆盖这次返回的记录。</p>
    <textarea aria-label="分析目标" rows="3" maxlength="1200" placeholder="例如：先按整行去重，再按月份汇总温度，同时检查去重后的数据质量"></textarea>
    <div class="analysis-actions"><button class="button primary" data-plan>生成分析方案</button>
    <button class="button" data-check>检查数据质量</button></div>
    <details><summary>手动组合步骤</summary>
    <label>输入表<select data-source></select></label>
    <label>处理方法<select data-op></select></label>
    <p data-hint></p><div data-fields></div>
    <label hidden data-cost>总预算<input type="number" min="0" step="any"></label>
    <button class="button" data-add>添加步骤</button></details>
    <div data-list></div><div role="status"></div>
    <div class="analysis-actions"><button class="button" data-undo hidden>撤回末步</button>
    <button class="button primary" data-run hidden>确认并执行</button></div>
    <div data-results></div>`;
  const find = selector => dialog.querySelector(selector);
  const op = find('[data-op]'), source = find('[data-source]');
  const note = find('[role=status]'), goal = find('textarea');
  const run = find('[data-run]'), undo = find('[data-undo]');
  const results = find('[data-results]');
  if(editor.cleaning){
    find('strong').textContent='调整清洗规则 · '+editor.title;
    goal.placeholder='例如按组用中位数填补缺失值，或按全部字段整行去重';
    find('[data-plan]').textContent='预览清洗方案';
    find('[data-check]').hidden=true;
  }
  let plan = {steps:[],schemas:[columns]};
  const label = c => fields[c]?.label && fields[c].label !== c ? fields[c].label+' ('+c+')' : c;
  const selected = [];
  const sections = {
    '质量与整理':'quality drop_missing dedup trim median group_median latest date_iso remove_columns outlier fusion sensitivity split',
    '统计与比较':'describe group count correlation welch anova drift contribution did',
    '时序与队列':'monthly rolling trend cohort retention lag',
    '特征与建模':'ratio scale distance cluster pca predict classify importance',
    '网络、文本与影像':'network keywords text_group image',
    '决策优化':'optimize','图表与报告':'chart report'
  };
  for(const [title,keys] of Object.entries(sections)){
    const group=document.createElement('optgroup');
    group.label=title;
    for(const key of keys.split(' ')){
      if(operations[key]) group.append(new Option(operations[key][0],key));
    }
    if(group.childElementCount) op.append(group);
  }
  function showFields(){
    selected.length=0;
    const [,min,max,hint] = operations[op.value];
    find('[data-hint]').textContent = hint + (max ? '。按计算顺序选择 '+(min===max?min:min+'–'+max)+' 列。' : '');
    find('[data-cost]').hidden = op.value!=='optimize';
    const area = find('[data-fields]');
    area.replaceChildren();
    if(!max) return;
    for(const name of plan.schemas[Number(source.value)]){
      const item=document.createElement('button');
      item.type='button';
      item.className='button small';
      item.textContent=label(name);
      item.onclick=()=>{
        const index=selected.indexOf(name);
        if(index>=0) selected.splice(index,1);
        else if(selected.length<max) selected.push(name);
        Array.from(area.children).forEach((el,i)=>{
          const field=plan.schemas[Number(source.value)][i];
          const position=selected.indexOf(field);
          el.classList.toggle('primary',position>=0);
          el.textContent=(position>=0?(position+1)+' · ':'')+label(field);
        });
      };
      area.append(item);
    }
  }
  function render(next){
    plan=next;
    results.replaceChildren();
    source.replaceChildren(new Option('当前版本','0'));
    plan.steps.forEach((s,i)=>source.add(new Option('第 '+(i+1)+' 步 · '+operations[s.op][0],String(i+1))));
    source.value=String(plan.steps.length);
    showFields();
    run.hidden=undo.hidden=!plan.steps.length;
    find('[data-list]').innerHTML=plan.steps.map((s,i)=>{
      const [title,,,help]=operations[s.op];
      return `<article><strong>${i+1}. ${esc(title)}</strong> · ${s.input?'来自第 '+s.input+' 步':'来自当前版本'} ${s.op==='compare'?'及第 '+(s.right||0)+' 步':''}
       <p>${esc(help)} ${esc(s.fields.map(label).join(' → '))} ${s.budget!=null?'预算 '+esc(String(s.budget)):''}</p>
       <small>输出 · ${esc(plan.schemas[i+1].map(label).join('、'))}</small></article>`;
    }).join('');
    if(plan.impact){
      const {before,after}=plan.impact;
      const p=document.createElement('p');
      p.textContent='预计 '+before+' → '+after+' 行。'+(before>after?'将移除 '+(before-after)+' 行，请核对。':'')+'保留原版本。';
      find('[data-list]').append(p);
    }
  }
  function action(selector, message, fn){
    find(selector).onclick=async()=>{
      const controls=dialog.querySelectorAll('button:not([data-close]),input,select,textarea');
      controls.forEach(el=>el.disabled=true);
      note.textContent=message;
      results.replaceChildren();
      try{await fn(); note.textContent='';}
      catch(error){note.textContent=error.message;}
      finally{controls.forEach(el=>el.disabled=false);}
    };
  }
  async function update(steps){
    render(steps.length?await request('plan',{steps}):{steps:[],schemas:[columns]});
  }
  find('[data-close]').onclick=()=>dialog.close();
  goal.oninput=()=>{if(plan.steps.length)render({steps:[],schemas:[columns]});note.textContent='';};
  op.onchange=source.onchange=showFields;
  action('[data-plan]','正在匹配可用方法…',async()=>{
    render({steps:[],schemas:[columns]});
    render(await request('plan',{goal:goal.value,provider}));
  });
  action('[data-check]','正在核对字段…',()=>update([{op:'quality',fields:[],input:0}]));
  action('[data-add]','正在校验步骤…',()=>{
    const step={op:op.value,fields:[...selected],input:Number(source.value)};
    if(step.op==='optimize')step.budget=find('[data-cost] input').valueAsNumber;
    return update([...plan.steps,step]);
  });
  action('[data-undo]','正在更新…',()=>update(plan.steps.slice(0,-1)));
  action('[data-run]','正在执行已确认的分析…',async()=>{
    const {records,id}=await request('run',{steps:plan.steps,revision:plan.revision,confirmed:true});
    if(editor.done){dialog.close();await editor.done(id);return;}
    results.innerHTML=records.map((record,i)=>`
      <details open><summary>${i+1}. ${esc(operations[plan.steps[i].op][0])} · 已完成 · ${record.ms} ms · ${record.rows} 行</summary>
      ${record.rows>30?'<p>预览前 30 行，后续步骤使用所有行。</p>':''}
      <div class="analysis-table"><table><thead><tr>${record.columns.map(c=>'<th>'+esc(label(c))+'</th>').join('')}</tr></thead>
      <tbody>${record.preview.map(row=>'<tr>'+row.map(v=>'<td>'+esc(v==null?'—':String(v))+'</td>').join('')+'</tr>').join('')}</tbody></table></div>
      </details>`).join('');
    if(canDownload){
      const download=document.createElement('button');
      download.className='button';
      download.textContent='导出全部步骤 XLSX';
      const completed=plan;
      download.onclick=async()=>{
        download.disabled=true;
        try{
          const {xlsx}=await request('export',{steps:completed.steps,revision:completed.revision,confirmed:true,run_id:id});
          const link=document.createElement('a');
          const bytes=Uint8Array.from(atob(xlsx),c=>c.charCodeAt(0));
          link.href=URL.createObjectURL(new Blob([bytes],{type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'}));
          link.download='分析结果.xlsx';
          link.click();
          setTimeout(()=>URL.revokeObjectURL(link.href),30000);
        }catch(error){note.textContent=error.message;}
        finally{download.disabled=false;}
      };
      results.prepend(download);
    }
    results.scrollIntoView({block:'nearest'});
  });
  render(plan);
  inline(dialog);
  if(editor.steps)await update(editor.steps).catch(e=>note.textContent=e.message);
  if(editor.op){op.value=editor.op;showFields();find("details").open=true;}
  if(initialGoal){
    goal.value=initialGoal;
    find('[data-plan]').click();
  }
}
