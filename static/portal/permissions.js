const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const date=v=>v?new Date(v).toLocaleString('zh-CN'):'长期';
async function call(action,body={}){
 const res=await fetch(action.startsWith('/api/portal/data-access/')?action:'/api/portal/permissions/'+action,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 const r=await res.json();if(!res.ok)throw Error(r.error||'操作失败');return r;
}
let active;
export async function permissions(context={}){
 if(active?.open)return;
 const d=active=document.createElement('dialog');
 d.style.cssText='width:min(700px,94vw);padding:24px;border:1px solid #d9e5e2;border-radius:18px;color:#173632;max-height:86vh;overflow:auto;background:white;box-shadow:0 24px 85px #0f352e25';
 d.innerHTML='<style>.perm-area{font-size:14px;line-height:1.7}.perm-area article{padding:12px 0;border-bottom:1px solid #dfebe6;overflow-wrap:anywhere}.perm-area button,.perm-area input:not([type=checkbox]),.perm-area textarea,.perm-area select{padding:8px 12px;border:1px solid #ccdcd8;border-radius:8px;background:white;margin:4px;color:#175c50;font:inherit}.perm-area button{cursor:pointer}.perm-area button:hover,.perm-area button.primary{background:#186b59;color:white}.perm-area label{display:inline-block;margin:4px}.perm-area input[type=checkbox]{width:auto;display:inline}.perm-area small{display:block;color:#5e776e}.perm-area input[type=search],.perm-area textarea{width:96%}</style><div class="perm-area"><button style="float:right">关闭</button><h2>我的权限</h2><small>仅适用于单次查询或服务版本的授权，请在「我的申请」查看生效范围。</small><p role="alert"></p><section>正在核对权限…</section></div>';
 document.body.append(d);d.showModal();d.onclose=()=>d.remove();d.querySelector('button').onclick=()=>d.close();
 const main=d.querySelector('section'),msg=d.querySelector('[role=alert]'),get=s=>main.querySelector(s);
 let data,items,requests,hidden;
 const {removed,erase}=await import('/static/shared/history.js');
 const labels=keys=>keys.map(k=>k==='sandbox'?'受控分析':data.actions[k]).join('、');
 async function refresh(picker=false){
  [data,hidden]=await Promise.all([call('mine',{picker}),removed()]);items=Object.fromEntries(data.resources.map(r=>[r.id,r]));requests=data.requests.filter(r=>!hidden.has('permission:'+r.id)).sort((a,b)=>String(b.updated_at).localeCompare(String(a.updated_at)));
 }
 let tab=context.requests?'requests':'owned';
 function list(){
  const groups=new Map();
  for(const r of data.resources){
   if(r.kind!=='field')continue;
   const rights=r.rights.filter(k=>k!=='discover');
   if(!rights.length)continue;
   const key=JSON.stringify([r.parent,r.grade,rights]);
   if(!groups.has(key))groups.set(key,{table:items[r.parent]?.name,grade:r.grade,rights,fields:[]});
   groups.get(key).fields.push(r.name.split(' / ').at(-1));
  }
  const owned=data.level===5?'<p>管理员可管理全部资源。查看和下载结果时仍会核对交付条件。</p>':
   [...groups.values()].map(g=>'<article><b>'+esc(g.table)+' · L'+g.grade+'</b><small>'+esc(labels(g.rights))+'</small><details><summary>'+g.fields.length+' 个字段</summary>'+esc(g.fields.join('、'))+'</details></article>').join('')||'<p>暂无已生效的数据权限。</p>';
  main.innerHTML='<div><button data-tab="owned">已拥有</button><button data-tab="requests">我的申请</button><button data-grants>访问凭证</button></div>'+
   (tab==='owned'?'<p>账户等级 A'+data.level+' · 当前有效范围</p>'+owned:
   '<button data-special>查看和使用专项授权</button><div data-special-list>正在核对专项申请…</div><h3>资源申请</h3>'+
   (requests.map((r,i)=>'<article><b>'+esc(r.status==='已批准'&&r.expired?'已过期':r.status)+'</b> · '+esc(r.reason)+'<small>'+esc((r.approved||r.resources).map(k=>items[k]?.name||'当前不可见').join('、'))+' · '+esc((r.status==='已批准'?({training:'指定训练服务与目录版本',query:'仅本次查询',service:'指定服务版本',resource:'指定数据资源'}[r.scope||'resource']+' · '):'')+labels(r.actions||r.requested))+' · '+esc(r.reply||(r.status==='待审批'?'等待管理员处理':''))+(r.status==='已批准'?' · '+esc(date(r.expires)):'')+'</small>'+
   ((r.granted_fields||r.requested_fields)?'<details><summary>各资源的权限</summary>'+Object.entries(r.granted_fields||r.requested_fields).map(([k,v])=>'<small>'+esc(items[k]?.name||'当前不可见')+' · '+esc(labels(v))+'</small>').join('')+'</details>':'')+
   (r.status==='待审批'?'<button data-withdraw="'+i+'">撤回申请</button>':'')+
   (r.status==='已批准'&&!r.expired&&(r.flow||r.draft||r.candidate)?'<button data-resume="'+i+'">继续原查询</button>':'')+(r.status==='已批准'?'<button data-renew="'+i+'">申请续期</button>':'')+(r.status==='待审批'?'':'<button data-erase="permission:'+esc(r.id)+'">删除记录</button>')+'</article>').join('')||'暂无资源申请'));
  get('[data-tab="'+tab+'"]').className='primary';
  if(tab==='requests'){
   const area=get('[data-special-list]');
   call('/api/portal/data-access/list').then(({requests})=>{
    area.innerHTML=requests.filter(r=>!hidden.has('special:'+r.id)).reverse().map(r=>{
     const expired=Date.parse(r.expires)<=Date.now();
     const status=expired&&['待复核','已批准','已批准单次计数'].includes(r.status)?'已过期':r.status;
     const label={preview:'查看获批结果',special_download:'下载获批文件'}[r.kind];
     const canUse=label&&r.status==='已批准'&&!expired&&r.remaining>0;
     const scope=r.kind==='plan'?[r.selected.join('、'),date(r.expires)+' 到期']:r.kind?[r.selected?.join('、'), '剩余 '+r.remaining+' 次', date(r.expires)+' 到期']:[];
     return '<article><b>'+esc(status)+'</b> · '+esc(r.service||'专项使用')+
      '<small>'+esc([r.reason,r.reply,...scope].filter(Boolean).join(' · '))+'</small>'+
      (canUse?'<button data-approved="'+esc(r.id)+'">'+label+'</button>':'')+(status==='待复核'?'':'<button data-erase="special:'+esc(r.id)+'">删除记录</button>')+'</article>';
    }).join('')||'暂无专项申请';
    area.querySelectorAll('[data-approved]').forEach(btn=>btn.onclick=async()=>{
     const {accessDialog}=await import('./data-access.js?v=7');
     accessDialog({esc,api:call,mode:'approved',source:requests.find(r=>r.id===btn.dataset.approved),
                   onUsed:()=>{if(tab==='requests')list()}});
    });
   }).catch(e=>area.textContent=e.message);
  }
  main.onclick=async e=>{
   const b=e.target.dataset;
   msg.textContent='';
   if(b.erase){if(await erase(b.erase)){await refresh();list()}return}
   if(b.tab){tab=b.tab;list();return}
   if(b.grants!==undefined||b.special!==undefined){
    const {accessDialog}=await import('./data-access.js?v=7');
    return accessDialog({esc,api:call,mode:b.grants!==undefined?'credentials':'specials'});
   }
   if(b.withdraw!==undefined){
    try{await call('withdraw',{id:requests[b.withdraw].id});await refresh();list()}catch(e){msg.textContent=e.message}
    return;
   }
   if(b.renew){
    const r=requests[b.renew];
    try{await refresh(true);form({...r,resources:r.approved,renewing:true})}catch(e){msg.textContent=e.message}
   }
   if(b.resume){
    const r=requests[b.resume];d.close();
    if(r.candidate){
     location.assign('/user?'+new URLSearchParams({page:'ask',candidate:r.candidate.id,candidate_version:r.candidate.version}));return;
    }
    if(r.flow){location.assign('/user?page='+(r.sql?'query':'ask')+'&flow='+encodeURIComponent(r.flow));return}
    sessionStorage.setItem('permissionResume',JSON.stringify({sql:r.sql,text:r.draft}));location.assign('/user?page='+(r.sql?'query':'ask'));
   }
  };
 }
 function form(ctx){
  main.onclick=null;
  if(ctx.required){
   const fields={},all=Object.keys(ctx.required);
   if(all.some(k=>!items[k])){main.textContent='字段范围已变化，请重新核对编织方案。';return}
   for(const k of all){
    const owned=items[k].rights;
    const missing=ctx.required[k].filter(a=>!owned.includes(a)&&!(a==='summary'&&owned.includes('view')));
    if(missing.length)fields[k]=['discover','overview',...missing];
   }
   const explicit=ctx.notes.some(n=>n.includes('申请查看明细'));
   if(explicit)for(const k of all)if(ctx.required[k].includes('view'))
    fields[k]=[...new Set([...(fields[k]||['discover','overview']),'view'])];
   const review=!Object.keys(fields).length||data.level===5;
   if(review)for(const k of all)fields[k]=['discover','overview',...ctx.required[k]];
   ctx={...ctx,review,fields,resources:Object.keys(fields),actions:[...new Set(Object.values(fields).flat())]};
  }
  const selected=new Set((ctx.resources||[]).filter(k=>items[k])),actions=ctx.actions||['discover','overview',ctx.operation||'compute'];
  if(ctx.compact&&ctx.required&&(!ctx.review||ctx.applySpecial)){
   const groups=new Map()
   for(const id of selected){
    const parent=items[id].parent||id
    if(!groups.has(parent))groups.set(parent,[])
    groups.get(parent).push(id)
   }
   const title=d.querySelector('h2')
   title.textContent='申请权限'
   title.nextElementSibling.hidden=true
   const entries=[...groups]
   main.innerHTML='<form>'+entries.map(([id,keys],i)=>'<div><label><input type="checkbox" value="'+i+'" checked '+(ctx.applySpecial?'disabled':'')+'> '+esc(items[id]?.name||items[keys[0]].name)+'</label></div>').join('')+'<p><button type="button">取消</button><button class="primary">提交申请</button></p></form>'
   get('button').onclick=()=>d.close()
   get('form').onsubmit=async e=>{
    e.preventDefault()
    const ids=[...main.querySelectorAll(':checked')].flatMap(c=>entries[Number(c.value)][1])
    if(!ids.length){msg.textContent='请勾选数据';return}
    main.inert=true
    try{
     const reason=ctx.reason?.trim()||'编织方案加工'
     if(ctx.applySpecial)await ctx.applySpecial(reason)
     if(!ctx.review){
      const mapped=Object.fromEntries(ids.map(k=>[k,ctx.fields[k]]))
      await call('apply',{resources:ids,requested_fields:mapped,actions:[...new Set(Object.values(mapped).flat())],days:7,reason})
     }
     d.close();ctx.onSubmitted?.()
    }catch(err){msg.textContent=err.message}finally{main.inert=false}
   }
   return
  }
  main.innerHTML='<form><h3>申请资源使用权限</h3><p>可合并申请多项资源。找不到资源时请说明用途，由管理员指定范围。</p><input type="search" placeholder="搜索资源"><div style="max-height:160px;overflow:auto" id="choices"></div><h3>数据使用范围</h3><select id="scope"><option value="use">受控分析（产品按等级查看）</option><option value="mask">增加脱敏预览</option><option value="view">增加明细查看</option><option value="product">申请汇总产品下载</option><option value="custom">自定义范围</option></select><details><summary>查看或调整细项</summary>'+
    Object.entries(data.actions).map(([k,v])=>'<label><input name="actions" type="checkbox" value="'+k+'" '+(actions.includes(k)?'checked':'')+'> '+esc(v)+'</label>').join('')+
    '</details><p><label>有效天数 <input name="days" type="number" min="0" max="3650" value="'+(ctx.days??7)+'" required></label> 0 为长期</p><textarea name="reason" placeholder="说明研究目的和数据范围" rows="3" maxlength="300" required>'+esc(ctx.reason||'')+'</textarea>'+
    (ctx.draft?'<label><input type="checkbox" name="save" checked> 保存原查询以便审批后继续</label>':'')+'<p><button type="button">返回</button><button class="primary">提交申请</button></p></form>';
  const targeted=ctx.actions?.length&&ctx.resources?.length;
  if(targeted){
   if(selected.size!==new Set(ctx.resources).size){
    main.innerHTML='<p>申请范围已发生变化，请重新打开原查询核对所需权限。</p><button>返回</button>';
    get('button').onclick=list;return;
   }
   get('h3').textContent='申请'+(labels(actions.filter(a=>!['discover','overview'].includes(a)))||'数据总览');
   get('p').textContent='已列出本次操作所需的资源和权限。批准后仍按实际结果复核。';
   get('input').hidden=true;get('#scope').hidden=true;
   get('details').querySelector('summary').textContent='本次申请的权限';
   get('details').querySelectorAll('label').forEach(l=>{l.hidden=!l.querySelector('input').checked});
   get('details').replaceChildren(Object.assign(document.createElement('summary'),{textContent:'本次申请的权限'}),
    document.createTextNode(labels(actions)));
  }
  const filter=()=>{get('#choices').innerHTML=data.resources.filter(r=>!targeted||selected.has(r.id)).filter(r=>r.name.toLowerCase().includes(get('input').value.toLowerCase())).sort((a,b)=>Number(selected.has(b.id))-Number(selected.has(a.id))).map(r=>'<div><label><input type="checkbox" value="'+esc(r.id)+'" '+(selected.has(r.id)?'checked':'')+'> '+esc(r.name)+'</label></div>').join('')};
  get('input').oninput=filter;filter();
  if(ctx.required){
   get('h3').textContent=ctx.review?'本次方案所需权限':'申请所需权限';
   get('p').textContent=ctx.review?'当前账号已具备普通资源权限。':'已勾选需授权的字段，可取消不需要的项。';
   if(ctx.notes.some(n=>n.includes('专项')))get('p').textContent+=' 该组合另需专项审批，普通资源授权不能替代专项审批。';
   else if(ctx.review)get('p').textContent+=' '+ctx.notes.join(' ');
   if(ctx.applySpecial){
    get('p').textContent+=' 本次将同时提交专项申请，按方案组合审批，最长 24 小时，不含下载。';
    get('button.primary').textContent=ctx.review?'提交专项申请':'提交权限及专项申请';
    get('#choices').querySelectorAll('input').forEach(c=>c.disabled=true);
   }
   get('details').hidden=true;
   get('#choices').querySelectorAll('label').forEach(label=>{
    const k=label.querySelector('input').value;
    label.append(' · '+labels(ctx.fields[k].slice(2)));
   });
   if(ctx.review){
    get('textarea').hidden=!ctx.applySpecial;get('button.primary').hidden=!ctx.applySpecial;
    get('form').querySelector('[name=days]').closest('p').hidden=true;

   }
  }
  const scope=get('#scope'),base=['discover','overview','compute','model','sandbox','join'];
  scope.onchange=()=>{
   const mode=scope.value;
   if(mode==='custom'){get('details').open=true;return}
   get('form').querySelectorAll('[name=actions]').forEach(c=>c.checked=base.includes(c.value)||mode===c.value);
  };
  if(ctx.actions||actions.some(a=>!base.includes(a))){scope.value='custom';scope.onchange()}else scope.onchange();
  get('details').onchange=()=>scope.value='custom';
  get('#choices').onchange=e=>e.target.checked?selected.add(e.target.value):selected.delete(e.target.value);
  get('button').onclick=list;
  get('form').onsubmit=async e=>{
   e.preventDefault();const f=new FormData(e.target);main.inert=true;
   try{
    if(targeted&&!selected.size)throw Error('请至少选择一项本次所需的资源');
    const resources=[...selected].filter(k=>items[k]);
    let ops=targeted?actions:f.getAll('actions'),mapped;
    if(ctx.required){
     if(ctx.applySpecial){
      await ctx.applySpecial(f.get('reason'));
      if(ctx.review){d.close();return}
     }
     if(ctx.review)return;
     mapped=Object.fromEntries(resources.map(k=>[k,ctx.fields[k]]));
     ops=[...new Set(Object.values(mapped).flat())];
    }else if(targeted&&ops.includes('overview')){
     const entries=resources.map(k=>[k,ctx.renewing?ctx.granted_fields?.[k]||ops:ops.filter(a=>['discover','overview'].includes(a)||!items[k].rights.includes(a))]);
     mapped=Object.fromEntries(entries.filter(([,v])=>v.length>2||ops.length<=2));
     if(!Object.keys(mapped).length)throw Error('所需资源权限已具备，请刷新原查询核对交付策略。');
     ops=[...new Set(Object.values(mapped).flat())];
    }
    await call('apply',{resources:mapped?Object.keys(mapped):resources,requested_fields:mapped,actions:ops,days:Number(f.get('days')),reason:f.get('reason'),flow:ctx.flow||null,candidate:ctx.candidate,draft:f.has('save')?ctx.draft:'',sql:ctx.sql});
    await refresh();tab="requests";msg.textContent='已提交，可在这里查看审批结果。';list();
   }catch(err){msg.textContent=err.message}finally{main.inert=false}
  };
 }
 try{await refresh(!!context.apply);if(context.apply&&(data.level<5||context.required))form(context);else list()}catch(err){main.textContent=err.message}
}
