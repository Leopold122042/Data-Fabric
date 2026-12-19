import {inline} from './inline.js';
/** Configure, preview and confirm cleaning against one authorized delivery. */
const operations = {
  missing_report:'检查缺失', flag_outliers:'标记范围外数值', trim:'去除首尾空白',
  date_iso:'统一日期', fill_missing:'填补空值', drop_missing:'删除空值所在行', scale:'按倍数换算',
};

export async function openResultCleaning({dialog, deliveryId, request, esc, label, date, download, qr}) {
  const data = await request('cleaning?'+new URLSearchParams({delivery_id:deliveryId}));
  if (!dialog.isConnected) return;
  const fields = new Map(data.fields.map(field=>[field.name,field]));
  const rows = [];
  let preview = null;
  let active = false;
  dialog.innerHTML = `<header><div><h2 id="result-cleaning-title">清洗数据</h2>
    <p>处理本次返回的明细。确认后生成带清洗报告的新版本。</p></div>
    <form method="dialog"><button class="button small" aria-label="关闭清洗">关闭</button></form></header>
    <div class="cleaning-history"></div>
    <form class="cleaning-form">
      <label data-template-picker ${data.templates.length?'':'hidden'}>复用清洗方案<select class="field-input" data-template></select></label>
      <div data-cleaning-rules></div>
      <div class="cleaning-actions">
        <button class="button small" type="button" data-add-rule>添加规则</button>
        <label><input type="checkbox" data-cleaning-dedup> 按全部输出列整行去重</label>
      </div>
      <button class="button primary small" type="submit">预览清洗影响</button>
    </form>
    <p class="cleaning-message" role="status" hidden></p>
    <div class="cleaning-output" aria-live="polite"></div>`;
  const get = selector => dialog.querySelector(selector);
  const list = get('[data-cleaning-rules]');
  const form = get('.cleaning-form');
  const output = get('.cleaning-output');
  const dedup = get('[data-cleaning-dedup]');
  const message = (text,error=false) => {
    const note = get('.cleaning-message');
    note.textContent = text;
    note.hidden = !text;
    note.classList.toggle('error',error);
  };
  const defaultRule = field => ({field,op:'missing_report'});
  const changed = (forgetTemplate = true) => {
    preview = null;
    output.replaceChildren();
    message('');
    if (forgetTemplate && get('[data-template]')) get('[data-template]').value = '';
  };
  const parameters = rule => {
    if (rule.op==='fill_missing') {
      if (fields.get(rule.field).type==='BOOLEAN') {
        return `<label>填充值<select class="field-input" data-param="value" required><option value="">请选择</option>
          <option value="true" ${rule.value===true?'selected':''}>是</option><option value="false" ${rule.value===false?'selected':''}>否</option></select></label>`;
      }
      const type = fields.get(rule.field).type==='VARCHAR' ? 'text' : 'number';
      return `<label>填充值<input class="field-input" type="${type}" step="any" data-param="value" required value="${esc(rule.value??'')}"></label>`;
    }
    const input = (key,name) => `<label>${name}<input class="field-input" type="number" step="any" data-param="${key}" required value="${esc(rule[key]??'')}"></label>`;
    if (rule.op==='flag_outliers') return input('min','下限')+input('max','上限');
    if (rule.op==='scale') return input('factor','换算倍数');
    return '';
  };
  const renderRules = () => {
    list.innerHTML = rows.map((rule,index)=>`<fieldset class="cleaning-rule" data-rule="${index}"><legend>规则 ${index+1}</legend>
      <label>字段<select class="field-input" data-field>${data.fields.map(field=>`<option value="${esc(field.name)}" ${field.name===rule.field?'selected':''}>${esc(label(field.name))}</option>`).join('')}</select></label>
      <label>操作<select class="field-input" data-operation>${fields.get(rule.field).operations.map(op=>`<option value="${op}" ${op===rule.op?'selected':''}>${operations[op]}</option>`).join('')}</select></label>
      ${parameters(rule)}<button class="button small" type="button" data-remove aria-label="删除规则 ${index+1}">删除</button></fieldset>`).join('');
  };
  const showTemplates = () => {
    get('[data-template-picker]').hidden = !data.templates.length;
    get('[data-template]').innerHTML = `<option value="">手动配置规则</option>
      ${data.templates.map(item=>`<option value="${esc(item.id)}" ${item.applicable?'':'disabled'}>${esc(item.name)}${item.applicable?'':'（字段或版本不匹配）'}</option>`).join('')}`;
  };
  const showHistory = () => {
    get('.cleaning-history').innerHTML = data.products.length ? `<label>已有清洗结果<select class="field-input" data-product>
      <option value="">选择一个版本</option>${[...data.products].reverse().map(item=>
      `<option value="${esc(item.id)}">${esc(date(item.created_at))} · ${item.output_rows} 条 · ${esc(item.id.slice(-6))}</option>`).join('')}</select></label>` : '';
  };
  const compare = report => `<div class="cleaning-metrics"><span>清洗行数 <b>${report.input_rows} → ${report.output_rows}</b></span>
    <span>删除缺失 <b>${report.deleted_missing}</b></span><span>去除重复 <b>${report.deduplicated_rows}</b></span>
    <span>改值 <b>${report.changed_rows}</b></span><span>标记 <b>${report.flagged_rows}</b></span></div>
    <details open><summary>查看字段缺失与规则命中</summary><div class="table-scroll"><table class="result-table"><thead>
    <tr><th>字段</th><th>处理前缺失</th><th>处理后缺失</th></tr></thead><tbody>${report.columns.map(item=>`<tr><td>${esc(label(item.name))}</td><td>${item.missing_before}</td><td>${item.missing_after}</td></tr>`).join('')}</tbody></table></div>
    ${report.rules.length?`<ul>${report.rules.map(item=>`<li>${esc(label(item.field))} · ${esc(item.label)} · ${item.affected} 条</li>`).join('')}</ul>`:''}</details>`;
  const samples = ({report,sample}) => {
    const labels = sample.columns.map(name=>esc(label(name)));
    const cells = row => row.map(value=>`<td>${esc(value??'—')}</td>`).join('');
    const head = labels.map(name=>`<th scope="col">${name}</th>`).join('');
    const pairs = report.samples.map(item=>
      `<tr><th scope="row">第 ${item.row} 行 · ${esc(item.action)} · 原值</th>${cells(item.before)}</tr>`+
      (item.after?`<tr><th scope="row">第 ${item.row} 行 · 处理后</th>${cells(item.after)}</tr>`:'' )).join('');
    return `${pairs?`<details><summary>查看受影响的样例</summary><div class="table-scroll"><table class="result-table">
      <thead><tr><th scope="col">处理</th>${head}</tr></thead><tbody>${pairs}</tbody></table></div></details>`:''}
      ${sample.rows.length?`<details><summary>查看清洗后前 ${sample.rows.length} 条</summary><div class="table-scroll"><table class="result-table">
        <thead><tr>${head}</tr></thead><tbody>${sample.rows.map(row=>`<tr>${cells(row)}</tr>`).join('')}</tbody></table></div></details>`:''}`;
  };
  const paint = (item, saved=false) => {
    output.innerHTML = `<section class="cleaning-impact"><h3>${saved?'清洗结果已生成':'清洗影响预览'}</h3>${compare(item.report)}${samples(item)}
      <div class="cleaning-actions">${saved ? `${download?'<button type="button" data-download class="button small">下载清洗结果</button>':''}
      ${qr?'<button type="button" data-qr class="button small">生成清洗结果二维码</button>':''}`
      : `${data.can_save_template?'<label>另存为方案（可选）<input class="field-input" data-template-name maxlength="80" placeholder="方案名称"></label>':''}
       <button type="button" class="button primary small" data-confirm-cleaning>确认生成清洗结果</button>`}</div></section>`;
    if (saved) {
      if (download) get('[data-download]').onclick = () => run(()=>download(item.id));
      if (qr) get('[data-qr]').onclick = () => run(()=>qr(item.id));
    } else {
      get('[data-confirm-cleaning]').onclick = () => run(async()=>{
        if (!preview) return;
        const result = await request('cleaning/apply', {delivery_id:deliveryId, confirmed:true,
          preview_token:preview.preview_token, ...preview.options,
          template_name:get('[data-template-name]')?.value.trim()||''});
        if (!dialog.open) return;
        const updated = await request('cleaning?'+new URLSearchParams({delivery_id:deliveryId}));
        data.products = updated.products;
        data.templates = updated.templates;
        showTemplates();
        preview = null;
        showHistory();
        paint(result,true);
      });
    }
  };
  const run = async task => {
    if (active) return;
    active = true;
    message('处理中…');
    const controls = [...dialog.querySelectorAll('button,select,input')].filter(node=>!node.disabled);
    controls.forEach(node=>{node.disabled=true;});
    try {
      await task();
      message('');
    } catch (error) { message(error.message,true); }
    finally {
      active = false;
      controls.forEach(node=>{node.disabled=false;});
    }
  };
  form.onsubmit = event => {
    event.preventDefault();
    run(async()=>{
      const item = await request('cleaning/preview',{delivery_id:deliveryId,rules:rows,deduplicate:dedup.checked});
      if (!dialog.open) return;
      preview = item;
      paint(item);
    });
  };
  get('[data-add-rule]').onclick = () => {
    if (rows.length>=30) return message('每次最多添加 30 项清洗规则。',true);
    rows.push(defaultRule(data.fields[0].name));
    changed();
    renderRules();
    list.lastElementChild?.querySelector('select')?.focus();
  };
  dedup.onchange = () => changed();
  list.oninput = event => {
    const target = event.target;
    const rule = rows[Number(target.closest('[data-rule]').dataset.rule)];
    const key = target.dataset.param;
    if (key === undefined) return;
    rule[key] = target.type==='number' ? target.valueAsNumber :
      fields.get(rule.field).type==='BOOLEAN' ? target.value==='true' : target.value;
    changed();
  };
  list.onchange = event => {
    const target = event.target;
    const index = Number(target.closest('[data-rule]').dataset.rule);
    if (target.hasAttribute('data-field')) rows[index] = defaultRule(target.value);
    else if (target.hasAttribute('data-operation')) rows[index] = {field:rows[index].field,op:target.value};
    else return;
    changed();
    renderRules();
    list.children[index]?.querySelector(target.hasAttribute('data-field')?'[data-field]':'[data-operation]')?.focus();
  };
  list.onclick = event => {
    const remove = event.target.closest('[data-remove]');
    if (!remove) return;
    rows.splice(Number(remove.closest('[data-rule]').dataset.rule),1);
    changed();
    renderRules();
  };
  showHistory();
  showTemplates();
  get('.cleaning-history').onchange = event => {
    if (!event.target.value) return;
    run(async()=>{
      const item = await request('cleaning/'+encodeURIComponent(event.target.value)+'?'+new URLSearchParams({delivery_id:deliveryId}));
      if (dialog.open) paint(item,true);
    });
  };
  if (get('[data-template]')) get('[data-template]').onchange = event => {
    const item = data.templates.find(candidate=>candidate.id===event.target.value);
    if (!item) return;
    rows.splice(0,rows.length,...item.options.rules.map(rule=>({...rule})));
    dedup.checked = item.options.deduplicate;
    changed(false);
    renderRules();
  };
  inline(dialog);
}
