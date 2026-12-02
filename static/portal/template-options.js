// The editable sentence mirrors the native textarea used by submission and dictation.
export function mountTemplateOptions(question, container) {
  let tool, sentence, panel, active, baseline, resize;
  const values = new Map();
  const tokens = new Map();
  function button(label, action, className = 'button small') {
    const element = document.createElement('button');
    element.type = 'button';
    element.className = className;
    element.textContent = label;
    element.onclick = action;
    return element;
  }
  function dismiss() {
    panel?.hidePopover();
    active?.setAttribute('aria-expanded', 'false');
    active = null;
  }
  function close() {
    dismiss();
    tool = null;
    resize?.disconnect();
    values.clear();
    tokens.clear();
    container.replaceChildren();
    container.hidden = true;
    question.hidden = false;
  }
  function sync() {
    // Deleted chips must also lose their structured parameter bindings.
    for (const [key, token] of tokens) {
      if (!sentence.contains(token)) {
        for (const name of token.field.keys) values.delete(name);
        tokens.delete(key);
      }
    }
    const copy = sentence.cloneNode(true);
    for (const token of copy.querySelectorAll('[data-phrase]')) {
      token.replaceWith(document.createTextNode(token.dataset.phrase));
    }
    question.value = copy.innerText.trim();
    question.removeAttribute('aria-invalid');
  }
  function signature() {
    const copy = sentence.cloneNode(true);
    for (const token of copy.querySelectorAll('[data-template-key]')) {
      token.replaceWith(document.createTextNode('{{'+token.dataset.templateKey+'}}'));
    }
    return copy.textContent.trim();
  }
  function display(value) {if(Array.isArray(value))return value.map(display).join('、');return value === true ? '是' : value === false ? '否' : String(value);}
  function updateToken(token) {
    const field = token.field;
    const selected = field.keys.map(key => values.get(key));
    let text;
    if (field.range) {
      text = selected.some(value => value !== undefined)
        ? (selected[0] ?? '不限') + ' 至 ' + (selected[1] ?? '不限') + (field.range === 'age' ? '岁' : '')
        : '';
    } else if (field.type === 'filters') {
      text = (selected[0] || []).map(condition => {
        const label = field.choices.find(choice => choice.value === condition.field)?.label || condition.field;
        const shown = Array.isArray(condition.value) && condition.op==='between'
          ? condition.value.map(display).join(' 至 ') : display(condition.value ?? '待选择');
        return label+' '+field.operators[condition.op]+' '+shown;
      }).join('；') || (field.required ? '' : '不限');
    } else if (selected[0] !== undefined) {
      const labels = new Map((field.choices || []).map(choice => [choice.value,choice.label]));
      text = [].concat(selected[0]).map(value => labels.get(value) ?? display(value)).join('、');
    } else text = '';
    token.textContent = field.label + (text ? '（' + text + '）' : '') + '⌄';
    token.dataset.phrase = text ? field.label + '（' + text + '）' : field.inline ? field.anchor : '';
    token.setAttribute('aria-label', field.label + (text ? '，' + text : '，选择条件'));
  }
  function editFilters(field, apply) {
    const current = (values.get(field.key) || []).map(condition => ({...condition}));
    const filters = document.createElement('div');
    filters.className = 'template-filters';
    const choose = (label, entries, value) => {
      const select = document.createElement('select');
      select.setAttribute('aria-label',label);
      for (const item of entries) select.add(new Option(item.label,item.value));
      select.value = value;
      return select;
    };
    const add = button('添加筛选条件', () => {
      if (current.length>=20 || !field.choices.length) return;
      const first=field.choices[0];
      current.push({field:first.value,op:first.type==='date'?'between':'=',value:null});
      draw();
    });
    const commit = button('应用筛选', () => {
      for (const input of filters.querySelectorAll('input')) {
        if (!input.reportValidity()) return;
      }
      apply([current]);
    }, 'button primary small');
    function draw() {
      filters.replaceChildren();
      current.forEach((condition,index) => {
        const box = document.createElement('fieldset');
        box.className = 'template-filter';
        const legend = document.createElement('legend');
        legend.textContent = '条件 '+(index+1);
        const spec = field.choices.find(choice => choice.value===condition.field);
        if (!spec) return;
        const selected = choose('筛选字段',field.choices,condition.field);
        selected.onchange = () => {
          const next=field.choices.find(choice=>choice.value===selected.value);
          current[index]={field:selected.value,op:next.type==='date'?'between':'=',value:null};
          draw();
        };
        const operators = Object.entries(field.operators).filter(([op]) =>
          op===condition.op || (spec.type!=='date'&&spec.type!=='datetime') || !['in','prefix'].includes(op));
        const operation = choose('比较方式',operators.map(([value,label])=>({value,label})),condition.op);
        operation.onchange = () => {
          condition.op=operation.value;
          condition.value=null;
          draw();
        };
        box.append(legend,selected,operation);
        const raw = condition.value;
        const date = spec.type==='date';
        const time = spec.type==='datetime';
        const number = ['integer','number'].includes(spec.type);
        const list = condition.op==='in';
        const range = condition.op==='between';
        const labels = range?['起始值','结束值']:[list?'多个筛选值':'筛选值'];
        const prior = range ? (Array.isArray(raw)?raw:[]) : [Array.isArray(raw)?raw.join('、'):raw];
        const inputs = labels.map((label,position) => {
          const input = document.createElement('input');
          input.type = list?'text':date?'date':time?'datetime-local':number?'number':'text';
          if (number&&!list) input.step=spec.type==='integer'?'1':'any';
          input.required=true;
          input.maxLength=300;
          input.setAttribute('aria-label',label);
          input.placeholder=list?'多个值用逗号或顿号分隔':label;
          input.value=time && typeof prior[position]==='string' ? prior[position].replace(' ','T') : prior[position] ?? '';
          return input;
        });
        const read = input => !input.value.trim()?null:number?Number(input.value.trim()):
          time?input.value.replace('T',' '):input.value.trim();
        const update = () => {
          const rawValue=inputs[0].value.trim();
          condition.value=range?inputs.map(read):list?rawValue.split(/[、，,]/).map(value=>value.trim())
            .filter(Boolean).map(value=>number?Number(value):value):read(inputs[0]);
        };
        for (const input of inputs) {
          input.oninput=update;
          box.append(input);
        }
        if (spec.choices?.length&&!range&&!list) {
          const preset=choose('可选条件值',[{value:'',label:'选择已登记值（也可输入）'},...spec.choices],raw ?? '');
          preset.onchange=()=>{if(preset.value){inputs[0].value=preset.value;update();}};
          box.append(preset);
        }
        box.append(button('移除条件 '+(index+1),()=>{current.splice(index,1);draw();},'button small'));
        filters.append(box);
      });
      add.disabled=current.length>=20 || !field.choices.length;
    }
    draw();
    const actions=document.createElement('div');
    actions.className='template-panel-actions';
    actions.append(add,commit);
    panel.append(filters,actions);
    panel.onkeydown=event=>{
      if(event.key==='Enter'&&!event.isComposing&&event.target.matches('input')){
        event.preventDefault();
        commit.click();
      }
    };
  }
  function place() {
    if (!active || !panel.matches(':popover-open')) return;
    const rect=active.getBoundingClientRect();
    const width=panel.offsetWidth;
    panel.style.left=Math.max(12,Math.min(rect.left,window.innerWidth-width-12))+'px';
    panel.style.top=Math.max(12,Math.min(rect.bottom+8,window.innerHeight-panel.offsetHeight-12))+'px';
  }
  function open(token) {
    if (active === token && panel.matches(':popover-open')) {dismiss();return;}
    dismiss();
    active = token;
    const field = token.field;
    panel.replaceChildren();
    const heading = document.createElement('div');
    heading.className = 'template-panel-heading';
    const title = document.createElement('strong');
    title.textContent = field.label;
    heading.append(title, button('关闭', dismiss, 'template-panel-close'));
    panel.append(heading);
    const apply = selected => {
      field.keys.forEach((key, index) => {
        const value = selected[index];
        if (value === undefined) values.delete(key);
        else values.set(key, value);
      });
      updateToken(token);
      sync();
      dismiss();
      token.focus();
    };
    panel.onkeydown = null;
    if (field.type === 'filters') {
      editFilters(field, apply);
    } else if (field.choices || field.enum || field.type === 'boolean') {
      const choices = document.createElement('div');
      choices.className = 'template-choice-list';
      const multi = field.multiple === true;
      let picked = [].concat(values.get(field.key) ?? []);
      const entries = field.choices || (field.enum || [true, false]).map(value => ({value, label: display(value)}));
      const rows = [{value: undefined, label: '清除选择'}, ...entries];
      const buttons = new Map();
      for (const {value, label} of rows) {
        const option = button(label, () => {
          if (!multi) {apply([value]);return;}
          picked = value === undefined ? [] : picked.includes(value) ? picked.filter(item => item !== value) : [...picked,value];
          for(const [value,item] of buttons) item.setAttribute('aria-pressed',String(value===undefined ? !picked.length : picked.includes(value)));
        });
        option.dataset.choice = value ?? '';
        buttons.set(value,option);
        option.setAttribute('aria-pressed', String(multi ? value === undefined ? !picked.length : picked.includes(value) : values.get(field.key) === value));
        choices.append(option);
      }
      if (entries.length>12) {
        const search=document.createElement('input');
        search.type='search';
        search.placeholder='搜索'+field.label;
        search.setAttribute('aria-label',search.placeholder);
        search.oninput=()=>{
          const term=search.value.trim().toLowerCase();
          for (const [value,option] of buttons) {
            option.hidden=value!==undefined&&!option.textContent.toLowerCase().includes(term)
              && !String(value).toLowerCase().includes(term);
          }
        };
        panel.append(search);
      }
      panel.append(choices);
      if (multi) {
        const actions = document.createElement('div');
        actions.className = 'template-panel-actions template-multi-actions';
        actions.append(button('应用所选', () => apply([picked.length ? picked : undefined]), 'button primary small'));
        panel.append(actions);
      }
      if (field.allow_custom) {
        const custom = document.createElement('div');
        custom.className = 'template-custom-input';
        custom.hidden = true;
        const input = document.createElement('input');
        input.type = 'text';
        input.maxLength = 80;
        input.setAttribute('aria-label', '其他' + field.label);
        input.placeholder = field.key === 'diagnosis_prefix' ? '疾病名称或诊断编码，如 E11' :
          field.key === 'lab_code' ? '检验项目名称或编码，如 HBA1C' : '请输入' + field.label;
        const saved = values.get(field.key);
        if (saved !== undefined && !entries.some(item => item.value === saved)) input.value = saved;
        const commit = () => {
          input.setCustomValidity(input.value.trim() ? '' : '请填写' + field.label);
          if (input.reportValidity()) {
            if(multi) {picked=[...new Set([...picked,input.value.trim()])];apply([picked]);}
            else apply([input.value.trim()]);
          }
        };
        custom.append(input, button('应用', commit, 'button primary small'));
        const other = button('其他', () => {
          custom.hidden = !custom.hidden;
          other.setAttribute('aria-expanded', String(!custom.hidden));
          if (!custom.hidden) input.focus();
        });
        other.setAttribute('aria-expanded', 'false');
        choices.append(other);
        const footer = panel.querySelector('.template-multi-actions');
        if (footer) panel.insertBefore(custom, footer);
        else panel.append(custom);
        input.oninput = () => input.setCustomValidity('');
        input.onkeydown = event => {
          if (event.key === 'Enter' && !event.isComposing) {event.preventDefault();commit();}
        };
      }
    } else {
      const inputs = [];
      const row = document.createElement('div');
      row.className = field.range ? 'template-boundaries' : 'template-single-input';
      field.keys.forEach((key, index) => {
        const label = document.createElement('label');
        label.textContent = field.range ? (index === 0 ? '左边界' : '右边界') : field.label;
        const spec = tool.template_fields.find(item => item.key === key);
        const input = document.createElement('input');
        input.type = spec.type === 'date' ? 'date' : ['integer','number'].includes(spec.type) ? 'number' : 'text';
        if (spec.type==='number') input.step='any';
        input.maxLength = 300;
        if (spec.minimum !== undefined) input.min = spec.minimum;
        if (spec.maximum !== undefined) input.max = spec.maximum;
        input.placeholder = '不限';
        input.value = values.get(key) ?? '';
        input.setAttribute('aria-label', field.label + (field.range ? (index === 0 ? '左边界' : '右边界') : ''));
        input.oninput = () => inputs.forEach(item => item.setCustomValidity(''));
        inputs.push(input);
        label.append(input);
        row.append(label);
      });
      const commit = () => {
        const selected = inputs.map(input => input.value === '' ? undefined :
          input.type === 'number' ? Number(input.value) : input.value.trim());
        if (field.range && selected[0] !== undefined && selected[1] !== undefined && selected[0] > selected[1]) {
          inputs[1].setCustomValidity('右边界须大于或等于左边界');
        }
        if (inputs.every(input => input.reportValidity())) apply(selected);
      };
      const actions = document.createElement('div');
      actions.className = 'template-panel-actions';
      actions.append(button('清除', () => apply([])), button('应用', commit, 'button primary small'));
      panel.append(row, actions);
      if (field.range === 'age') {
        const hint = document.createElement('small');
        hint.className = 'template-range-hint';
        hint.textContent = '当前数据按十岁年龄组保存，请完整包含年龄组，如 40 至 59 岁。';
        panel.append(hint);
      }
      panel.onkeydown = event => {
        if (event.key === 'Enter' && !event.isComposing) {event.preventDefault();commit();}
      };
    }
    token.setAttribute('aria-expanded', 'true');
    panel.setAttribute('aria-label', field.label);
    panel.showPopover();
    place();
    (panel.querySelector('input,select,[aria-pressed="true"]') || panel.querySelector('button')).focus();
  }
  function show(selected) {
    close();
    if (!selected?.template || (!selected.template_fields?.length && !selected.initial_values)) return;
    tool = selected;
    for (const [key,value] of Object.entries(selected.initial_values||{})) values.set(key,value);
    sentence = document.createElement('div');
    sentence.className = 'template-sentence';
    sentence.contentEditable = 'true';
    sentence.setAttribute('role', 'textbox');
    sentence.setAttribute('aria-label', '查询问题，可直接编辑');
    sentence.setAttribute('aria-multiline', 'true');
    sentence.oninput = sync;
    sentence.onkeydown = event => {
      if (!event.isComposing && event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        question.form.requestSubmit();
      }
    };
    panel = document.createElement('div');
    panel.className = 'template-popover';
    panel.setAttribute('popover', 'auto');
    panel.setAttribute('role', 'dialog');
    panel.addEventListener('toggle', event => {
      if (event.newState === 'closed') active?.setAttribute('aria-expanded', 'false');
    });
    const fields = tool.template_fields.filter(field => !['age_band', 'age_min', 'age_max', 'start_date', 'end_date',
      'publication_year', 'publication_year_start', 'publication_year_end'].includes(field.key))
      .map(field => ({...field, keys: [field.key]}));
    if (tool.template_fields.some(field => field.key === 'age_min')) {
      fields.push({key: 'age', keys: ['age_min', 'age_max'], label: '年龄段', anchor: '年龄段', range: 'age'});
    } else {
      const age = tool.template_fields.find(field => field.key === 'age_band');
      if (age) fields.push({...age, keys: [age.key]});
    }
    const dates = tool.template_fields.filter(field => ['start_date', 'end_date'].includes(field.key));
    if (dates.length === 2) fields.push({key: 'dates', keys: ['start_date', 'end_date'],
      label: tool.id === 'SVC-CLINICAL-COHORT-STATS' ? '入组日期' : '日期范围', range: 'date'});
    else fields.push(...dates.map(field => ({...field, keys: [field.key]})));
    if (tool.template_fields.some(field => field.key === 'publication_year_start')) {
      fields.push({key: 'years', keys: ['publication_year_start', 'publication_year_end'],
        label: '发表年份', anchor: '发表年份', range: 'year'});
    } else {
      const year = tool.template_fields.find(field => field.key === 'publication_year');
      if (year) fields.push({...year, keys: [year.key]});
    }
    function addToken(field) {
      const token = button('', () => open(token), 'template-word');
      token.contentEditable = 'false';
      token.field = field;
      token.dataset.templateKey = field.key;
      token.setAttribute('aria-haspopup', 'dialog');
      token.setAttribute('aria-expanded', 'false');
      updateToken(token);
      tokens.set(field.key, token);
      sentence.append(token);
    }
    if (selected.initial_values) {
      const byKey=new Map(fields.map(field=>[field.key,field]));
      for (const part of tool.template.split(/(\{\{[^{}]+\}\})/)) {
        const field=part.startsWith('{{')&&byKey.get(part.slice(2,-2));
        if(field)addToken(field);
        else sentence.append(part);
      }
    } else {
      const inline = fields.map(field => ({field, start: field.anchor ? tool.template.indexOf(field.anchor) : -1}))
        .filter(item => item.start >= 0).sort((a,b) => a.start - b.start);
      let end = 0;
      for (const {field, start} of inline) {
        sentence.append(tool.template.slice(end, start));
        addToken({...field, inline: true});
        end = start + field.anchor.length;
      }
      sentence.append(tool.template.slice(end));
      for (const field of fields.filter(field => !tokens.has(field.key)).sort((a,b) =>
        (a.key === 'dates' ? -1 : 0) - (b.key === 'dates' ? -1 : 0))) {
        sentence.append(' ');
        addToken(field);
      }
    }
    sentence.append(' ');
    container.append(sentence, panel);
    resize=new ResizeObserver(place);
    resize.observe(panel);
    container.hidden = false;
    question.hidden = true;
    baseline=signature();
    sync();
  }
  question.addEventListener('input', close);
  return {close, show, parameters: () => tool ? Object.fromEntries(values) : {}, isCurrent: () => Boolean(tool),
    manual:()=>Boolean(tool && signature()!==baseline)};
}
