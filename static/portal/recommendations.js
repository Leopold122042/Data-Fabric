// Suggestions edit the textarea only. Removing a phrase removes its effect.
export function mountSuggestions(host, question, groups) {
 const note=document.createElement('small');
 note.textContent='可选。点击添加或取消，也可以直接改写问题。';
 host.append(note);
 const refresh=[];
 for(const group of groups){
  const box=document.createElement('details'),summary=document.createElement('summary');
  summary.textContent=group.label;
  box.append(summary);
  const list=document.createElement('div');
  const phrases=group.options.map(value=>group.multiple?'关注'+value:value);
  for(const [i,value] of group.options.entries()){
   const chip=document.createElement('button');
   chip.type='button';
   chip.textContent=value;
   const phrase=phrases[i];
   const lines=()=>question.value.split('\n');
   refresh.push(()=>chip.setAttribute('aria-pressed',String(lines().includes(phrase))));
   chip.onclick=()=>{
    const parts=lines(),remove=parts.includes(phrase);
    const kept=parts.filter(line=>group.multiple?line!==phrase:!phrases.includes(line));
    if(!remove)kept.push(phrase);
    const text=kept.join('\n').replace(/^\n/,'');
    if(text.length>question.maxLength){note.textContent='内容过长，请先缩短问题。';return;}
    question.value=text;
    question.dispatchEvent(new Event('input',{bubbles:true}));
    question.scrollTop=question.scrollHeight;
   };
   list.append(chip);
  }
  box.append(list);
  host.append(box);
 }
 const sync=()=>refresh.forEach(f=>f());
 question.addEventListener('input',sync);
 sync();
}
