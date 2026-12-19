// Keep the existing open/close lifecycle without a modal backdrop or focus trap.
export function inline(panel){
 const host=document.querySelector('#main')||document.querySelector('main')||document.body
 panel.classList.add('in-page-work')
 if(!panel.parentNode||panel.parentNode===document.body)host.append(panel)
 if(!panel.open)panel.show()
 const observer=new MutationObserver(()=>{
  if(!panel.isConnected){observer.disconnect();if(panel.open)panel.close()}
 })
 observer.observe(document.body,{subtree:true,childList:true})
 panel.addEventListener('close',()=>observer.disconnect(),{once:true})
 requestAnimationFrame(()=>panel.scrollIntoView({block:'start'}))
 return panel
}
