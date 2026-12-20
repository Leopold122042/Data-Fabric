export function editQuery(service,onSaved){
 const dialog=document.createElement('dialog');
 dialog.className='result-code-dialog dataset-service-dialog custom-service-dialog';
 dialog.setAttribute('aria-labelledby','custom-service-title');
 dialog.innerHTML=`<form>
 <h2 id="custom-service-title"></h2>
 <label>服务名称<input class="field-input" name="name" maxlength="100" required></label>
 <label>查询语句<textarea class="field-input" name="description" rows="6" maxlength="4000" required></textarea></label>
 <p role="alert"></p>
 <div class="result-code-actions"><button type="button" class="button">取消</button>
 <button type="submit" class="button primary">保存</button></div></form>`;
 const form=dialog.querySelector('form'),submit=form.querySelector('[type=submit]');
 dialog.querySelector('h2').textContent=service.id?'编辑自定义服务':'保存自定义服务';
 form.elements.namedItem('name').value=service.name||'';
 form.elements.description.value=service.description||'';
 form.querySelector('[type=button]').onclick=()=>dialog.close();
 dialog.onclose=()=>dialog.remove();
 form.onsubmit=async e=>{
  e.preventDefault();
  if(submit.disabled)return;
  submit.disabled=true;
  try{
   const body=Object.fromEntries(new FormData(form));
   if(service.id)Object.assign(body,{id:service.id,expected_version:service.version});
   const r=await fetch('/api/portal/custom-services',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
   const data=await r.json();
   if(!r.ok)throw Error(data.error||data.detail||'保存失败，请重试');
   dialog.close();
   onSaved();
  }catch(error){form.querySelector('[role=alert]').textContent=error.message}
  finally{submit.disabled=false}
 };
 document.body.append(dialog);
 dialog.showModal();
}
