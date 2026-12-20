function element(parent,tag,text='',cls=''){
 const node=document.createElement(tag);
 node.className=cls;
 node.textContent=text;
 parent.append(node);
 return node;
}
function button(parent,label,action,cls=''){
 const node=element(parent,'button',label,cls);
 node.type='button';
 node.onclick=action;
 return node;
}

export function mountSuggestions(host,question,service,api,onSwitch){
 const header=document.createElement('div');
 header.className='rec-header';
 question.before(header);
 element(header,'strong',service.name);
 const picker=element(header,'select');
 picker.hidden=true;
 picker.setAttribute('aria-label','选择推荐服务');
 const notice=element(header,'small');
 notice.setAttribute('role','status');
 const change=button(header,'更换服务',async()=>{
  if(!picker.hidden){picker.hidden=true;return;}
  change.disabled=true;
  notice.textContent='正在读取…';
  try{
   const result=await api('/api/portal/service-discovery');
   const choices=result.candidates.filter(c=>c.mode==='recommendation'&&c.status==='needs_context'&&c.id!==service.id);
   picker.replaceChildren(new Option('请选择推荐服务',''));
   choices.forEach((item,i)=>picker.add(new Option(item.name,String(i))));
   notice.textContent=choices.length?'':'暂无其他推荐服务';
   picker.hidden=!choices.length;
   if(choices.length)picker.focus();
   picker.onchange=async()=>{
    if(!picker.value)return;
    const c=choices[Number(picker.value)];
    picker.disabled=change.disabled=true;
    try{
     const draft=await api('/api/portal/service-discovery/'+encodeURIComponent(c.id)+'/draft?expected_version='+encodeURIComponent(c.version));
     if(draft.mode!=='recommendation')throw Error('服务已更新，请重新选择。');
     if(host.isConnected)onSwitch(draft);
    }catch(e){notice.textContent=e.message;}
    finally{picker.disabled=change.disabled=false;}
   };
  }catch(e){notice.textContent=e.message;}
  finally{change.disabled=false;}
 });

 const groups=service.suggestions;
 const data=groups.find(g=>g.multiple)?.options||[];
 const time=groups.find(g=>g.label==='时间范围');
 const grain=groups.find(g=>g.label==='时间粒度');
 const methods=groups.find(g=>g.label==='分析方式')?.options||[];
 const example=service.text?.trim().replace(/^我想了解\s*/,'');
 const hint=example&&example!==service.name?'例如，'+example:
   '例如，分析'+service.name.replace(/(?:统计|分析)$/,'')+'的分布'+(time?'及近期变化':'');
 question.placeholder=hint;
 if(question.value)question.setSelectionRange(question.value.length,question.value.length);
 let lastEnd=-1;
 question.addEventListener('input',()=>{lastEnd=-1;notice.textContent='';});
 function insert(value){
  const {selectionStart:a,selectionEnd:b}=question;
  const text=(a===b&&a===lastEnd?'，':'')+value;
  if(question.value.length-b+a+text.length>question.maxLength){
   notice.textContent='输入已达字数上限，请先缩短需求。';
   return;
  }
  question.focus();
  question.setRangeText(text,a,b,'end');
  question.removeAttribute('aria-invalid');
  question.dispatchEvent(new Event('input',{bubbles:true}));
  lastEnd=question.selectionEnd;
  if(lastEnd===question.value.length)question.scrollTop=question.scrollHeight;
 }
 const secondary=value=>/单位|编号|标识|编码|序号|日期|时间|_id$/i.test(value);
 const options=(label,values,multiple=false)=>{
  const section=element(host,'div','','rec-row');
  element(section,'strong',label);
  const list=element(section,'div','','rec-options');
  const more=[];
  for(const [index,value] of values.entries()){
   const control=button(list,value,()=>insert(value));
   if(multiple&&(index>=6||secondary(value))){
    more.push(control);
    control.hidden=true;
   }
  }
  if(more.length===values.length)more.splice(0,4).forEach(b=>b.hidden=false);
  if(more.length){
   const expand=button(list,'更多字段 ＋',()=>{
    const open=expand.getAttribute('aria-expanded')!=='true';
    more.forEach(b=>b.hidden=!open);
    expand.setAttribute('aria-expanded',String(open));
    expand.textContent=open?'收起字段 −':'更多字段 ＋';
   },'rec-more');
   expand.setAttribute('aria-expanded','false');
  }
  return section;
 };
 if(data.length)options('选择数据',[...data].sort((a,b)=>Number(secondary(a))-Number(secondary(b))),true);
 if(time){
  const section=options('时间范围',time.options.filter(v=>v!=='自定义'));
  const range=element(section,'div','','rec-range');
  range.hidden=true;
  const toggle=button(section.querySelector('.rec-options'),'自定义',()=>{
   range.hidden=!range.hidden;
   toggle.setAttribute('aria-expanded',String(!range.hidden));
  });
  toggle.setAttribute('aria-expanded','false');
  const start=element(range,'input');element(range,'span','至');const end=element(range,'input');
  start.type=end.type='date';
  start.setAttribute('aria-label','开始日期');end.setAttribute('aria-label','结束日期');
  const apply=button(range,'填入日期',()=>{
   insert(start.value+' 至 '+end.value);
   toggle.click();
  },'button small');
  apply.disabled=true;
  start.oninput=end.oninput=()=>{
   apply.disabled=!start.value||!end.value||end.value<start.value;
   notice.textContent=end.value&&end.value<start.value?'结束日期不能早于开始日期。':'';
  };
 }
 options('分析方式',[...new Set([...methods,...(time?['趋势分析']:[]),'分布分析','质量检查'])]);
 if(grain){
  const row=options('时间粒度',grain.options);
  const sync=()=>{row.hidden=!/趋势|随时间|逐[日月年]|按[天周月年]/.test(question.value);};
  question.addEventListener('input',sync);
  sync();
 }
}
