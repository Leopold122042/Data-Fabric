import {enterPage} from '/static/shared/access.js?v=0.1.104';
const main=document.querySelector('#skills'),schedule=document.querySelector('#schedule'),message=document.querySelector('#message');
const esc=value=>{const node=document.createElement('span');node.textContent=value??'';return node.innerHTML.replaceAll('"','&quot;')};
let skillDirectory;
async function portalRequest(path,body){
 const res=await fetch('/api/portal/'+path,{cache:'no-store',...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
 const data=await res.json();
 if(!res.ok)throw Error(data.error||'操作未完成');
 return data;
}
async function loadSkills(){
 skillDirectory=await portalRequest('maintenance/skills');
 main.innerHTML=skillDirectory.skills.map(skillCard).join('');
}
async function check(action,body){
 try{
 const status=await portalRequest(action,body);
 schedule.elements.daily_time.value=status.daily_time;
 message.textContent=status.message||'检查设置已更新';
 }catch(error){message.textContent=error.message}
}
schedule.onsubmit=e=>{e.preventDefault();check('service-discovery/schedule',Object.fromEntries(new FormData(schedule)))};
document.querySelector('#run').onclick=()=>check('service-discovery/run',{});
if(await enterPage('service')){
 check('maintenance/status');
 loadSkills().catch(error=>main.textContent=error.message);
}
function skillCard(item){
  const draft=item.draft;
  const href='/user?page=ask&skill='+encodeURIComponent(item.id);
  const params=new URLSearchParams(location.search);
  const tested=params.get('skill')===item.id?(params.get('tested')||''):'';
  return `<article class="service-card"><div class="skill-head"><h3>${esc(item.name)}</h3><span>已发布 · v${esc(item.version)}</span></div>
    <p class="service-summary">${esc(item.description)}</p>
    ${item.source?`<small>SkillHub · ${esc(item.source.coordinate)} · ${esc(item.source.version)}</small>`:''}
    <div class="actions"><a class="mf-button small" target="_blank" rel="noopener" href="${href}">开始查询</a></div>
    ${skillDirectory.can_manage?`<details class="details" ${tested?'open':''}><summary>编辑技能</summary>
      <form data-skill-draft="${esc(item.id)}" data-revision="${esc(item.revision)}">
        <label>名称<input name="name" value="${esc(draft?.name??item.name)}" maxlength="60" required></label>
        <label>说明<textarea name="description" rows="2" maxlength="160" required>${esc(draft?.description??item.description)}</textarea></label>
        <label>运行指引<textarea name="instructions" rows="5" maxlength="1600" required>${esc(draft?.instructions??item.instructions)}</textarea></label>
        <button class="mf-button small" type="submit">保存草稿</button>
      </form>
      ${draft?`<p>草稿 v${esc(draft.version)}</p>
        <a class="mf-button small" target="_blank" rel="noopener" href="${href}&amp;skill_trial=1">试运行草稿</a>
        <form data-skill-publish="${esc(item.id)}" data-revision="${esc(item.revision)}">
          <label>已完成的试运行编号<input name="flow_id" value="${esc(tested)}" required></label>
          <button class="mf-button primary small" type="submit">发布草稿</button>
        </form>`:''}
      <p class="skill-editor-message" role="status"></p>
    </details>`:''}</article>`;
}

main.addEventListener('submit',async event=>{
  const form=event.target;
  const id=form.dataset.skillDraft||form.dataset.skillPublish;
  if(!id)return;
  event.preventDefault();
  const button=form.querySelector('button');
  const details=form.closest('details');
  const message=details.querySelector('.skill-editor-message');
  for(const action of details.querySelectorAll('button'))action.disabled=true;
  message.textContent='保存中…';
  try{
    const mode=form.dataset.skillDraft?'draft':'publish';
    await portalRequest('skills/'+encodeURIComponent(id)+'/'+mode,{
      ...Object.fromEntries(new FormData(form)),expected_version:Number(form.dataset.revision)});
    if(mode==='publish'){
      const url=new URL(location.href);
      url.searchParams.delete('tested');
      history.replaceState(null,'',url);
    }
    await loadSkills();
    const updated=main.querySelector(`[data-skill-draft="${CSS.escape(id)}"]`)?.closest('details');
    if(updated){
      updated.open=true;
      updated.querySelector('.skill-editor-message').textContent=mode==='draft'?'已保存，可开始试运行。':'试运行版本已发布。';
    }
  }catch(error){
    message.textContent=error.message;
  }finally{
    if(button.isConnected)for(const action of details.querySelectorAll('button'))action.disabled=false;
  }
});


document.querySelector('#wp-eval')?.addEventListener('click',async e=>{
 const el=e.currentTarget,target=document.querySelector('#wp-result');el.disabled=true;target.textContent='正在对照模拟基准…';
 try{
 const r=await fetch('/api/admin/residency',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({exercise:document.querySelector('#wp-case').value})});
 const d=await r.json();
 if(!r.ok)throw Error(d.error||'评测失败');
 target.textContent=d.missing?'模拟改名后缺失字段 '+d.missing.join('、')+'，空气质量相关产品需要重新匹配。':
 '总行数 '+d.total+' · 问题行 '+d.bad+' · 检出 '+d.hit+' · 误报 '+d.false_positive+' · 剔除 '+d.excluded+' · 问题行中 PM2.5 与参考一致 '+d.restored_pm+' · 保留行中浓度仍偏差 '+d.remaining_pm;
 }catch(err){target.textContent=err.message}finally{el.disabled=false}
});

let matVersion=0;
async function matSettings(save=false){
 const input=document.querySelector('#mat-model'),state=document.querySelector('#mat-state')
 try{
  const res=await fetch('/api/admin/residency',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({materials:save?'save':'list',model:input.value,version:matVersion})})
  const data=await res.json()
  if(!res.ok||!data.missing)throw Error(data.error||'请重启平台后再核对解析器')
  matVersion=data.version;input.value=data.model
  state.textContent=(save?'已保存 · ':'')+'每日模拟任务 '+data.active+' 个 · '+(data.missing.length?'缺少 '+data.missing.join('、'):'解析依赖已安装')
 }catch(e){state.textContent=e.message}
}
document.querySelector('#mat-save').onclick=()=>matSettings(true)
matSettings()
async function simulation(op='simulation'){
 const select=document.querySelector('#sample-domain'),daily=document.querySelector('#sample-daily'),msg=document.querySelector('#sample-msg')
 try{
  const domain=select.value
  const r=await fetch('/api/admin/residency',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({materials:op,domain,active:daily.dataset.active!=='true'})})
  const value=await r.json()
  if(!r.ok)throw Error(value.error||'操作失败')
  if(op==='simulation'){
   select.replaceChildren(...value.domains.map(d=>new Option(d,d)))
   if(domain)select.value=domain
   select.onchange=()=>{const on=value.daily.includes(select.value);daily.dataset.active=String(on);daily.textContent=on?'停止每日更新':'从明日起每日更新'}
   select.onchange()
  }else{
   msg.textContent=op==='demo'?'已生成测试样本，使用同一账号在数据服务中选择加工方法。':'更新计划已保存'
   await simulation()
  }
 }catch(e){msg.textContent=e.message}
}
document.querySelector('#sample-daily').onclick=()=>simulation('schedule')
document.querySelector('#sample-generate').onclick=()=>simulation('demo')
simulation()
