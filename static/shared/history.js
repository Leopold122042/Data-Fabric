const path=location.pathname.includes('/management/')?'/api/portal/maintenance/history-filter':'/api/portal/history-filter';
export async function removed(){
 const res=await fetch(path,{cache:'no-store'});
 if(!res.ok)return new Set();
 return new Set((await res.json()).items);
}
export async function erase(key){
 if(!confirm('从当前账号的列表删除这条记录？原始数据、已保存的产品、授权和审计记录都会保留。'))return false;
 try{
  const res=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({key})});
  if(!res.ok||!(await res.json()).deleted)throw Error();
  return true;
 }catch{alert('删除失败，请检查平台连接并刷新后重试。');return false}
}
