// The editable sentence mirrors the native textarea used by submission and dictation.
export function mountTemplateOptions(question, container) {
  let tool, sentence, panel, active;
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
  function display(value) {if(Array.isArray(value))return value.map(display).join('、');return value === true ? '是' : value === false ? '否' : String(value);}
  function updateToken(token) {
    const field = token.field;
    const selected = field.keys.map(key => values.get(key));
    let text;
    if (field.range) {
      text = selected.some(value => value !== undefined)
        ? (selected[0] ?? '不限') + ' 至 ' + (selected[1] ?? '不限') + (field.range === 'age' ? '岁' : '')
        : '';
    } else text = selected[0] === undefined ? '' :
      field.choices?.find(choice => choice.value === selected[0])?.label || display(selected[0]);
    token.textContent = field.label + (text ? '（' + text + '）' : '') + '⌄';
    token.dataset.phrase = text ? field.label + '（' + text + '）' : field.inline ? field.anchor : '';
    token.setAttribute('aria-label', field.label + (text ? '，' + text : '，选择条件'));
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
    if (field.choices || field.enum || field.type === 'boolean') {
      const choices = document.createElement('div');
      choices.className = 'template-choice-list';
      const multi = field.multiple === true;
      let picked = [].concat(values.get(field.key) ?? []);
      const entries = field.choices || (field.enum || [true, false]).map(value => ({value, label: display(value)}));
      for (const {value, label} of [{value: undefined, label: field.required ? '清除' : '全部' + field.label}, ...entries]) {
        const option = button(label, () => {
          if (!multi) {apply([value]);return;}
          picked = value === undefined ? [] : picked.includes(value) ? picked.filter(item => item !== value) : [...picked,value];
          for(const item of choices.querySelectorAll('[data-choice]')) item.setAttribute('aria-pressed',String(item.dataset.choice === '' ? !picked.length : picked.includes(item.dataset.choice)));
        });
        option.dataset.choice = value ?? '';
        option.setAttribute('aria-pressed', String(multi ? value === undefined ? !picked.length : picked.includes(value) : values.get(field.key) === value));
        choices.append(option);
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
        input.type = spec.type === 'date' ? 'date' : spec.type === 'integer' ? 'number' : 'text';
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
    const rect = token.getBoundingClientRect();
    const width = panel.offsetWidth;
    panel.style.left = Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)) + 'px';
    panel.style.top = Math.max(12, Math.min(rect.bottom + 8, window.innerHeight - panel.offsetHeight - 12)) + 'px';
    (panel.querySelector('input,select,[aria-pressed="true"]') || panel.querySelector('button')).focus();
  }
  function show(selected) {
    close();
    if (!selected?.template_fields?.length || !selected.template) return;
    tool = selected;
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
      token.setAttribute('aria-haspopup', 'dialog');
      token.setAttribute('aria-expanded', 'false');
      updateToken(token);
      tokens.set(field.key, token);
      sentence.append(token);
    }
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
    sentence.append(' ');
    container.append(sentence, panel);
    container.hidden = false;
    question.hidden = true;
    sync();
  }
  question.addEventListener('input', close);
  return {close, show, parameters: () => tool ? Object.fromEntries(values) : {}, isCurrent: () => Boolean(tool)};
}
