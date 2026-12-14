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
 d.innerHTML='<style>.perm-area{font-size:14px;line-height:1.7}.perm-area article{padding:12px 0;border-bottom:1px solid #dfebe6;overflow-wrap:anywhere}.perm-area button,.perm-area input:not([type=checkbox]),.perm-area textarea,.perm-area select{padding:8px 12px;border:1px solid #ccdcd8;border-radius:8px;background:white;margin:4px;color:#175c50;font:inherit}.perm-area button{cursor:pointer}.perm-area button:hover,.perm-area button.primary{background:#186b59;color:white}.perm-area label{display:inline-block;margin:4px}.perm-area input[type=checkbox]{width:auto;display:inline}.perm-area small{display:block;color:#5e776e}.perm-area input[type=search],.perm-area textarea{width:96%}</style><div class="perm-area"><button style="float:right">关闭</button><h2>我的权限</h2><p role="alert"></p><section>正在核对权限…</section></div>';
 document.body.append(d);d.showModal();d.onclose=()=>d.remove();d.querySelector('button').onclick=()=>d.close();
 const main=d.querySelector('section'),msg=d.querySelector('[role=alert]'),get=s=>main.querySelector(s);
 let data,items,requests;
 const labels=keys=>keys.map(k=>data.actions[k]).join('、');
 async function refresh(){
  data=await call('mine');items=Object.fromEntries(data.resources.map(r=>[r.id,r]));requests=data.requests.slice().reverse();
 }
 function list(){
  main.innerHTML='<b>A'+data.level+' · '+(data.level===5?'管理员拥有全部平台资源权限':'按资源核验使用范围')+'</b><p>'+(data.level<5?'<button class="primary" data-apply>申请权限</button>':'')+' <button data-grants>令牌与专项申请</button></p><h3>我的申请</h3>'+
  (requests.map((r,i)=>'<article><b>'+esc(r.expired?'已过期':r.status)+'</b> · '+esc(r.reason)+'<small>'+esc((r.approved||r.resources).map(k=>items[k]?.name||'当前不可见').join('、'))+' · '+esc(labels(r.actions||r.requested))+' · '+esc(r.reply||'等待管理员处理')+(r.status==='已批准'?' · '+esc(date(r.expires)):'')+'</small>'+(r.status==='已批准'&&!r.expired&&(r.flow||r.draft)?'<button data-resume="'+i+'">继续原查询</button>':'')+(r.status==='已批准'?'<button data-renew="'+i+'">申请续期</button>':'')+'</article>').join('')||'暂无申请')+
  '<h3>个人授权</h3>'+data.rules.map(r=>'<article>'+esc(items[r.resource]?.name)+' · '+esc(labels(r.actions))+' · '+esc(date(r.expires))+'</article>').join('')+
  '<h3>可发现资源</h3><input type="search" placeholder="搜索数据源、表、字段"><div id="resources"></div>';
  function filter(){
   get('#resources').innerHTML=data.resources.filter(r=>r.name.toLowerCase().includes(get('input').value.toLowerCase())).map(r=>'<article>'+esc(r.name)+' · L'+r.grade+'<small>'+esc(labels(r.rights)||'仅部分字段可见')+'</small>'+(data.level<5?'<button data-for="'+esc(r.id)+'">申请此资源</button>':'')+'</article>').join('')||'暂无可发现资源，可按用途申请。';
  }
  get('input').oninput=filter;filter();
  get('[data-grants]').onclick=async()=>{d.close();const {accessDialog}=await import('./data-access.js?v=0.1.1291');accessDialog({esc,api:call})};
  main.onclick=e=>{
   const b=e.target.dataset;
   if(b.for||b.apply!==undefined)form({...context,resources:b.for?[b.for]:context.resources});
   if(b.renew){const r=requests[b.renew];form({...r,resources:r.approved})}
   if(b.resume){
    const r=requests[b.resume];d.close();
    if(r.flow){location.assign('/user?page='+(r.sql?'query':'ask')+'&flow='+encodeURIComponent(r.flow));return}
    sessionStorage.setItem('permissionResume',JSON.stringify({sql:r.sql,text:r.draft}));location.assign('/user?page='+(r.sql?'query':'ask'));
   }
  };
 }
 function form(ctx){
  main.onclick=null;
  const selected=new Set((ctx.resources||[]).filter(k=>items[k])),actions=ctx.actions||['discover','overview',ctx.operation||'compute'];
  main.innerHTML='<form><h3>申请资源使用权限</h3><p>可合并申请多项资源。找不到资源时请说明用途，由管理员指定范围。</p><input type="search" placeholder="搜索资源"><div style="max-height:160px;overflow:auto" id="choices"></div><h3>数据使用范围</h3><select id="scope"><option value="use">数据沙箱 · 分析并查看产品</option><option value="mask">增加脱敏预览</option><option value="view">增加明细查看</option><option value="product">申请汇总产品下载</option><option value="custom">自定义范围</option></select><details><summary>查看或调整细项</summary>'+
    Object.entries(data.actions).map(([k,v])=>'<label><input name="actions" type="checkbox" value="'+k+'" '+(actions.includes(k)?'checked':'')+'> '+esc(v)+'</label>').join('')+
    '</details><p><label>有效天数 <input name="days" type="number" min="0" max="3650" value="'+(ctx.days??7)+'" required></label> 0 为长期</p><textarea name="reason" placeholder="说明研究目的和数据范围" rows="3" maxlength="300" required>'+esc(ctx.reason||'')+'</textarea>'+
    (ctx.draft?'<label><input type="checkbox" name="save" checked> 保存原查询以便审批后继续</label>':'')+'<p><button type="button">返回</button><button class="primary">提交申请</button></p></form>';
  const filter=()=>{get('#choices').innerHTML=data.resources.filter(r=>r.name.toLowerCase().includes(get('input').value.toLowerCase())).sort((a,b)=>Number(selected.has(b.id))-Number(selected.has(a.id))).map(r=>'<div><label><input type="checkbox" value="'+esc(r.id)+'" '+(selected.has(r.id)?'checked':'')+'> '+esc(r.name)+'</label></div>').join('')};
  get('input').oninput=filter;filter();
  const scope=get('#scope'),base=['discover','overview','compute','model','sandbox','join'];
  scope.onchange=()=>{
   const mode=scope.value;
   if(mode==='custom'){get('details').open=true;return}
   get('form').querySelectorAll('[name=actions]').forEach(c=>c.checked=base.includes(c.value)||mode===c.value);
  };
  if(actions.some(a=>!base.includes(a))||ctx.actions&&ctx.reason){scope.value='custom';scope.onchange()}else scope.onchange();
  get('details').onchange=()=>scope.value='custom';
  get('#choices').onchange=e=>e.target.checked?selected.add(e.target.value):selected.delete(e.target.value);
  get('button').onclick=list;
  get('form').onsubmit=async e=>{
   e.preventDefault();const f=new FormData(e.target);main.inert=true;
   try{
    await call('apply',{resources:[...selected].filter(k=>items[k]),actions:f.getAll('actions'),days:Number(f.get('days')),reason:f.get('reason'),flow:ctx.flow||null,draft:f.has('save')?ctx.draft:'',sql:ctx.sql});
    await refresh();msg.textContent='已提交，可在这里查看审批结果。';list();
   }catch(err){msg.textContent=err.message}finally{main.inert=false}
  };
 }
 try{await refresh();if(context.apply&&data.level<5)form(context);else list()}catch(err){main.textContent=err.message}
}
