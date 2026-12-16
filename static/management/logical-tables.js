import {api, element, table} from '/static/platform/common.js?v=0.1.28';

const endpoint = '/api/management/logical-tables';
const review = '/api/management/join-review';
const typeLabels = {string:'文本', integer:'整数', number:'数值', boolean:'布尔'};
const operations = {copy:'引用原字段', lower:'转为小写', upper:'转为大写', abs:'取绝对值',
                    as_text:'转换为文本', as_number:'转换为数值（无效值留空）'};
const cleaningLabels = {trim:'去除首尾空白', date_iso:'统一日期格式', drop_missing:'删除空值行', fill_missing:'填补空值', scale:'按倍数换算'};
const filterLabels = {'=':'等于', '!=':'不等于', '>':'大于', '>=':'大于等于', '<':'小于', '<=':'小于等于', prefix:'以前缀开头'};
const svgNS = 'http://www.w3.org/2000/svg';
const equalPair = (a,b) => a.includes(b[0]) && a.includes(b[1]);

export function logicalTableWorkspace(onChange) {
  const dialog = element('dialog', '', 'lt-workbench');
  dialog.setAttribute('aria-labelledby', 'lt-workspace-title');
  const heading = element('header', '', 'lt-heading');
  const title = element('h2', '逻辑表工作台');
  title.id = 'lt-workspace-title';
  const toolbar = element('div', '', 'lt-actions');
  heading.append(title, toolbar);
  const feedback = element('p', '', 'lt-feedback');
  feedback.setAttribute('role', 'status');
  const layout = element('div', '', 'lt-layout');
  const shelf = element('nav', '', 'lt-shelf');
  shelf.setAttribute('aria-label', '来源与逻辑表');
  const scroll = element('div', '', 'lt-scroll');
  const canvas = element('div', '', 'lt-canvas');
  const lines = document.createElementNS(svgNS, 'svg');
  lines.classList.add('lt-lines');
  const cards = element('div', '', 'lt-cards');
  canvas.append(lines, cards);
  scroll.append(canvas);
  const detail = element('aside', '', 'lt-detail');
  detail.setAttribute('aria-label', '当前选中项');
  layout.append(shelf, scroll, detail);
  dialog.append(heading, feedback, layout);
  document.body.append(dialog);

  let data, draft, selected, linkedFrom, positions, draftTouched, draftHidden, openGroups;
  const ports = new Map();
  const cardsById = new Map();
  let fields = new Map();
  let tables = new Map();
  let busy = false;
  let selectionRequest = 0;

  function say(message, error=false) {
    feedback.textContent = message;
    feedback.classList.toggle('lt-error', error);
  }

  function action(label, callback, {primary=false, plain=false}={}) {
    const button = element('button', label, plain?'lt-plain':'mf-button'+(primary?' mf-button-primary':''));
    button.type = 'button';
    button.onclick = async () => {
      if (busy) return;
      busy = true;
      button.disabled = true;
      try { await callback(); }
      catch (error) { say(error.message, true); }
      finally { busy = false; button.disabled = false; }
    };
    return button;
  }

  function controls(parent, ...children) {
    const group = element('div', '', 'lt-actions');
    group.append(...children);
    parent.append(group);
  }

  function labeled(parent, label, value, update, {options, multiline=false, toggle=false}={}) {
    const input = element(options?'select':multiline?'textarea':'input');
    if (options) for (const [key, name] of options) input.append(new Option(name, key));
    if (toggle) { input.type = 'checkbox'; input.checked = value; }
    else input.value = value ?? '';
    if (multiline) input.rows = 3;
    if (update) input.addEventListener(toggle || options?'change':'input', () => update(toggle?input.checked:input.value));
    const wrap = element('label', '', toggle?'lt-check':'lt-control');
    wrap.append(element('span', label), input);
    parent.append(wrap);
    return input;
  }

  function unitPicker(...hints) {
    const groups = new Map(Object.entries(data.unit_groups || {}).map(([name, units])=>[name, units.split(' ')]));
    const canonical = value=>{
      const key = (value || '').trim().replaceAll('μ','µ').replace(/\s*\/\s*/g,'/')
        .replace(/\bu(?=[gmL])/g,'µ').replace(/([cm])\^?([23])\b/g,(_,u,n)=>u+(n==='2'?'²':'³'));
      return data.unit_aliases?.[key] || key;
    };
    const category = hints.map(canonical).map(unit=>[...groups].find(([,list])=>list.includes(unit))?.[0]).find(Boolean);
    const controls = [];
    const picker = labeled(detail,'单位类别',category || '',name=>{
      for (const {fill,update} of controls) {
        fill(name,'');
        update?.('');
      }
    },{options:[['','请先选择类别'],...[...groups.keys()].map(name=>[name,name])]});
    return (label,value,update)=>{
      const select = labeled(detail,label,'',update,{options:[]});
      function fill(name,current) {
        const units = groups.get(name) || [];
        select.replaceChildren(new Option(name?'请选择单位':'请先选择类别',''));
        for (const unit of units) select.add(new Option(unit,unit));
        if (current && !units.includes(current)) select.add(new Option(current+'（原值）',current));
        select.value = current || '';
        select.disabled = !name && !current;
      }
      fill(picker.value,value);
      controls.push({fill,update});
      return select;
    };
  }

  function fieldLabel(id) {
    const field = fields.get(id);
    return field ? tables.get(field.table).label+' / '+field.label : '已移除字段';
  }

  function beginDraft(name='新逻辑表', columns=[]) {
    if (draftTouched && !confirm('继续会替换当前未发布的修改，继续吗？')) return;
    draft = {name, description:'', columns, joins:[], filters:[], cleaning:[], distinct:false};
    draftTouched = false;
    focus({type:'draft'});
    cardsById.get('draft')?.scrollIntoView({block:'nearest',inline:'nearest'});
  }

  function fromDesign(design) {
    const view = design.view;
    return {id:design.id, expected_version:design.version, name:design.name,
      description:design.description, columns:structuredClone(design.columns), joins:structuredClone(view.joins),
      filters:structuredClone(view.filters), cleaning:structuredClone(view.workbench_cleaning), distinct:view.distinct};
  }

  async function refresh(id='') {
    data = await api(endpoint+'?table='+encodeURIComponent(id));
    tables = new Map(data.tables.map(item => [item.id,item]));
    fields = new Map(data.tables.flatMap(item => item.fields.map(field => [field.id,{...field,table:item.id}])));
    for (const oid of positions.keys()) if (!tables.has(oid)) positions.delete(oid);
  }

  async function open(id='') {
    positions = new Map();
    openGroups = new Set();
    draft = selected = linkedFrom = null;
    draftTouched = false;
    draftHidden = false;
    await refresh(id);
    if (tables.has(id)) {
      putTable(id);
      openGroups.add(tables.get(id).source);
      const neighbors = new Set();
      for (const edge of data.edges) {
        if (edge.state !== 'active') continue;
        const a = fields.get(edge.left)?.table;
        const b = fields.get(edge.right)?.table;
        if (a === id) neighbors.add(b);
        if (b === id) neighbors.add(a);
      }
      for (const neighbor of [...neighbors].slice(0, 5)) putTable(neighbor);
      selected = {type:'table', id};
    }
    if (data.design?.status === 'active') {
      draft = fromDesign(data.design);
      for (const fid of data.design.view.fields) putTable(fields.get(fid)?.table);
      selected = {type:'draft'};
    }
    if (!dialog.open) dialog.showModal();
    say('拖表头移动表卡片，拖字段到另一张表连线，点击表、字段或连线进行编辑。');
    draw();
  }

  function putTable(id) {
    if (!tables.has(id) || positions.has(id)) return;
    positions.set(id, nextPosition());
  }

  function visiblePositions() {
    return draft?.position && !draftHidden ? [...positions.values(), draft.position] : [...positions.values()];
  }

  function nextPosition() {
    const occupied = visiblePositions();
    for (let index=0;;index++) {
      const point = {x:24+(index%3)*284,y:28+Math.floor(index/3)*418};
      if (!occupied.some(p=>Math.abs(p.x-point.x)<260 && Math.abs(p.y-point.y)<400)) return point;
    }
  }

  function focus(next) {
    selected = next;
    if (next?.type==='draft' || next?.type==='column') draftHidden=false;
    selectionRequest++;
    draw();
  }

  function selectTable(id) {
    putTable(id);
    focus({type:'table', id});
    cardsById.get(id)?.scrollIntoView({block:'nearest', inline:'nearest'});
  }

  function fillToolbar() {
    toolbar.replaceChildren(action('新建逻辑表', () => beginDraft(), {primary:!draft}));
    if (draft && draftHidden) {
      const reopen = action('打开草稿', ()=>{
        focus({type:'draft'});
        cardsById.get('draft')?.scrollIntoView({block:'nearest',inline:'nearest'});
        cardsById.get('draft')?.querySelector('.lt-table-title')?.focus();
      });
      reopen.dataset.openDraft = '';
      toolbar.append(reopen);
    }
    toolbar.append(
      action('刷新目录', async () => {await refresh(draft?.id); draw(); say('目录和关联已刷新。');}),
      action('关闭', () => {if (!draftTouched || confirm('关闭并放弃未发布的修改？')) dialog.close();})
    );
  }

  function draw() {
    fillToolbar();
    fillShelf();
    fillCards();
    fillDetail();
  }

  function closeCard(id) {
    const draftCard = id==='draft';
    const ownsField = fieldId => fields.get(fieldId)?.table===id;
    const edgeTouchesCard = edge => edge && [edge.left,edge.right].some(ownsField);
    const wasSelected = draftCard ? ['draft','column'].includes(selected?.type)
      : selected?.type==='table' && selected.id===id
        || selected?.type==='field' && ownsField(selected.id)
        || selected?.type==='edge' && (edgeTouchesCard(selected.edge) || edgeTouchesCard(selected.replace));
    if (draftCard) {
      draftHidden=true;
      delete draft.position;
    }
    else {
      positions.delete(id);
      if (ownsField(linkedFrom)) linkedFrom=null;
      openGroups.add(tables.get(id).source);
    }
    if (wasSelected) focus(null);
    else {
      fillToolbar();
      fillShelf();
      fillCards();
    }
    if (draftCard) toolbar.querySelector('[data-open-draft]')?.focus();
    else shelf.querySelector(`[data-open-table="${CSS.escape(id)}"]`)?.focus();
    say(draftCard?'草稿已收起，可从顶部打开。':'表卡片已关闭，可从左侧重新打开。');
  }

  dialog.addEventListener('cancel', e => {if (draftTouched && !confirm('关闭并放弃未发布的修改？')) e.preventDefault();});

  function fillShelf() {
    shelf.replaceChildren(element('h3', '数据表'));
    const sources = new Map();
    for (const row of data.tables) {
      if (!sources.has(row.source)) sources.set(row.source, []);
      sources.get(row.source).push(row);
    }
    for (const [source, members] of sources) {
      const group = element('details');
      group.open = openGroups.has(source);
      group.append(element('summary', (source==='logical-workbench'?'平台逻辑表':source)+' · '+members.length));
      group.ontoggle = () => group.open?openGroups.add(source):openGroups.delete(source);
      for (const item of members) {
        const row = action(item.label, () => selectTable(item.id), {plain:true});
        row.dataset.openTable = item.id;
        if (positions.has(item.id)) row.classList.add('lt-on-canvas');
        group.append(row);
      }
      shelf.append(group);
    }
    if (data.retired.length) {
      const retired = element('details');
      retired.append(element('summary', '已下线 · '+data.retired.length));
      for (const item of data.retired) retired.append(action(item.name, () => focus({type:'history',id:item.id,version:item.version}),{plain:true}));
      shelf.append(retired);
    }
  }

  function sizeCanvas() {
    const active = visiblePositions();
    canvas.style.width = Math.max(scroll.clientWidth, ...active.map(p=>p.x+260))+'px';
    canvas.style.height = Math.max(scroll.clientHeight, ...active.map(p=>p.y+400))+'px';
  }

  function moveHeader(header, card, position) {
    header.onpointerdown = event => {
      if (event.button !== 0) return;
      const start = {x:event.clientX,y:event.clientY};
      const origin = {...position};
      let moved = false;
      header.setPointerCapture(event.pointerId);
      header.onpointermove = e => {
        const dx = e.clientX-start.x, dy = e.clientY-start.y;
        if (!moved && Math.hypot(dx,dy)<4) return;
        moved = true;
        position.x = Math.max(10,origin.x+dx);
        position.y = Math.max(10,origin.y+dy);
        card.style.left = position.x+'px';
        card.style.top = position.y+'px';
        sizeCanvas();
        paintLines();
      };
      header.onpointerup = header.onpointercancel = () => {
        if (moved) header.addEventListener('click', e => e.stopImmediatePropagation(), {capture:true,once:true});
        header.onpointermove = header.onpointerup = header.onpointercancel = null;
      };
    };
  }

  function cardFor(id, caption, subtitle, position, callback) {
    const card = element('section', '', 'lt-table');
    const titleButton = action('', callback, {plain:true});
    titleButton.classList.add('lt-table-title');
    titleButton.append(element('strong',caption),element('small',subtitle),element('span','⠿','lt-grip'));
    moveHeader(titleButton, card, position);
    card.style.left = position.x+'px';
    card.style.top = position.y+'px';
    const close = action('×', ()=>closeCard(id), {plain:true});
    close.classList.add('lt-card-close');
    close.setAttribute('aria-label', id==='draft'?'关闭草稿卡片':'关闭表卡片 '+caption);
    close.title = '从画布关闭';
    card.append(titleButton, close);
    const rows = element('div','','lt-field-list');
    rows.addEventListener('scroll', paintLines);
    card.append(rows);
    cards.append(card);
    cardsById.set(id,card);
    return rows;
  }

  function fillCards() {
    ports.clear();
    cardsById.clear();
    cards.replaceChildren();
    for (const [id,position] of positions) {
      const item = tables.get(id);
      const rows = cardFor(id,item.label,item.source==='logical-workbench'?'已发布逻辑表':item.source,position,
                           ()=>focus({type:'table',id}));
      for (const f of item.fields) {
        const row = element('div','','lt-field');
        row.dataset.sourceField=f.id;
        if (selected?.id === f.id) row.classList.add('lt-picked');
        const body = action(f.label,()=>focus({type:'field',id:f.id}),{plain:true});
        body.append(element('small',(typeLabels[f.type] || f.type)+(f.unit?' · '+f.unit:f.unit_hint?' · 待核实 '+f.unit_hint:'')));
        const handles = ['left','right'].map(side=>{
          const port = action('',()=>choosePort(f.id),{plain:true});
          port.setAttribute('aria-label','关联 '+fieldLabel(f.id)+(side==='left'?'（左侧）':''));
          port.tabIndex = side==='left'?-1:0;
          port.classList.add('lt-port');
          port.classList.toggle('lt-picked', f.id===linkedFrom);
          port.dataset.field = f.id;
          port.append(element('span'));
          wirePort(port, f.id);
          return port;
        });
        ports.set(f.id,handles);
        wirePort(body, f.id, handles[1]);
        row.append(handles[0],body,handles[1]);
        rows.append(row);
      }
    }
    if (draft && !draftHidden) {
      draft.position ||= nextPosition();
      const rows = cardFor('draft',draft.name||'新逻辑表','编辑草稿',draft.position,()=>focus({type:'draft'}));
      const card = cardsById.get('draft');
      card.classList.add('lt-draft');
      if (!draft.columns.length) rows.append(element('p','点来源字段即可加入输出。','lt-empty'));
      for (const [index,col] of draft.columns.entries()) {
        const row = element('div','','lt-field');
        if (selected?.type==='column' && selected.index===index) row.classList.add('lt-picked');
        row.append(action(col.label,()=>focus({type:'column',index}),{plain:true}));
        const handle=element('span','⠿','lt-reorder');
        handle.draggable=true;
        handle.setAttribute('aria-hidden','true');
        handle.ondragstart=e=>e.dataTransfer.setData('application/x-medfabric-column',String(index));
        row.ondragover=e=>{if(e.dataTransfer.types.includes('application/x-medfabric-column'))e.preventDefault();};
        row.ondrop=e=>{
          const value=e.dataTransfer.getData('application/x-medfabric-column');
          if (!/^\d+$/.test(value)) return;
          e.preventDefault();
          moveColumn(Number(value),index);
        };
        row.append(handle);
        rows.append(row);
      }
      rows.append(action('＋ 添加字段',()=>{focus({type:'draft'});detail.querySelector('select')?.focus();},{plain:true}));
    }
    if (!cards.childElementCount) cards.append(element('p','从左侧点选数据表，在画布上查看字段。','lt-canvas-empty'));
    sizeCanvas();
    paintLines();
  }

  function coordinates(port) {
    const box = port.getBoundingClientRect();
    const bounds = canvas.getBoundingClientRect();
    const view = port.closest('.lt-field-list').getBoundingClientRect();
    const y = Math.max(view.top+1,Math.min(view.bottom-1,box.top+box.height/2));
    const left=port===ports.get(port.dataset.field)?.[0];
    const card=port.closest('.lt-table').getBoundingClientRect();
    return {x:(left?card.left:card.right)-bounds.left,y:y-bounds.top};
  }

  function curve(a,b) {
    const middle=(a.x+b.x)/2;
    return 'M'+a.x+' '+a.y+' C'+middle+' '+a.y+' '+middle+' '+b.y+' '+b.x+' '+b.y;
  }

  function paintLines() {
    lines.replaceChildren();
    const visibleEdges = selected?.edge?.state==='draft' ? [...data.edges, selected.edge] : data.edges;
    for (const edge of visibleEdges) {
      if (!ports.has(edge.left) || !ports.has(edge.right)) continue;
      const base = document.createElementNS(svgNS,'path');
      const left = ports.get(edge.left), right = ports.get(edge.right);
      const leftFirst = left[0].getBoundingClientRect().x < right[0].getBoundingClientRect().x;
      base.setAttribute('d',curve(coordinates(left[leftFirst?1:0]),coordinates(right[leftFirst?0:1])));
      base.classList.add('lt-edge','lt-'+edge.state);
      if (draft?.joins.some(pair=>equalPair(pair,[edge.left,edge.right]))) base.classList.add('lt-in-design');
      const hit = base.cloneNode();
      hit.classList.add('lt-edge-target');
      hit.setAttribute('tabindex','0');
      hit.setAttribute('role','button');
      hit.setAttribute('aria-label','查看关联 '+fieldLabel(edge.left)+' 与 '+fieldLabel(edge.right));
      hit.onclick = () => focus({type:'edge', edge});
      hit.onkeydown = e => {if (e.key==='Enter' || e.key===' ') {e.preventDefault(); hit.onclick();}};
      lines.append(base,hit);
    }
  }

  function choosePort(id) {
    if (!linkedFrom || linkedFrom === id) {
      linkedFrom = linkedFrom?null:id;
      say(linkedFrom?'点击另一张表的字段圆点完成连线。':'已取消连线。');
      for (const [oid,handles] of ports) {
        for (const port of handles) port.classList.toggle('lt-picked', oid===linkedFrom);
      }
      return;
    }
    const from = linkedFrom;
    linkedFrom = null;
    connect(from,id);
  }

  function wirePort(control,id,port=control) {
    control.onpointerdown = event => {
      if (event.button !== 0) return;
      const line = document.createElementNS(svgNS,'path');
      line.classList.add('lt-edge','lt-candidate');
      const start = coordinates(port);
      let dragging = false;
      const move = e => {
        if (!dragging && Math.hypot(e.clientX-event.clientX,e.clientY-event.clientY)<4) return;
        dragging = true;
        const rect = canvas.getBoundingClientRect();
        line.setAttribute('d',curve(start,{x:e.clientX-rect.left,y:e.clientY-rect.top}));
        lines.append(line);
      };
      const end = e => {
        window.removeEventListener('pointermove',move);
        window.removeEventListener('pointerup',end);
        window.removeEventListener('pointercancel',end);
        line.remove();
        if (!dragging || e.type==='pointercancel') return;
        const target = document.elementFromPoint(e.clientX,e.clientY)?.closest('[data-source-field]');
        if (target && target.dataset.sourceField!==id) {
          linkedFrom = null;
          connect(id,target.dataset.sourceField);
        }
      };
      window.addEventListener('pointermove',move);
      window.addEventListener('pointerup',end);
      window.addEventListener('pointercancel',end);
    };
  }

  function connect(left,right) {
    const a = fields.get(left), b = fields.get(right);
    if (!a || !b || a.table===b.table || a.type!==b.type || !['string','integer'].includes(a.type)) {
      say('请选择不同表中类型相同的文本或整数字段。',true);
      draw();
      return;
    }
    const previous = selected?.replace;
    const existing = data.edges.find(edge=>equalPair([edge.left,edge.right],[left,right]));
    focus({type:'edge', edge:{...existing,left,right,state:existing?.state || 'draft'}, replace:previous});
    say(existing?'已选中关联。':'已连线。核验后可以保存关联。');
  }

  function fillDetail() {
    detail.replaceChildren();
    if (!selected) {
      detail.append(element('h3','表与字段'),element('p','点选画布上的表、字段或连线，设置会显示在这里。'));
      return;
    }
    const {type,id,edge,index} = selected;
    if (type==='table') showTable(tables.get(id));
    if (type==='field') showField(fields.get(id));
    if (type==='edge') showEdge(edge);
    if (type==='draft') showDraft();
    if (type==='column') showColumn(index);
    if (type==='history') showHistory(id,selected.version);
  }

  function updateDraft(key,value) {
    draft[key] = value;
    draftTouched = true;
  }

  async function notifyChange() {
    try { await onChange?.(); }
    catch (error) { say('已保存。资源目录刷新失败，可手动刷新。'+error.message,true); }
  }

  function showTable(item) {
    if (!item) return;
    detail.append(element('h3',item.label),element('p',item.fields.length+' 个字段 · '+item.source));
    const known=item.fields.filter(f=>f.unit||f.unit_hint);
    if(known.length){
      const box=element('details');
      box.append(element('summary','单位检查 · '+known.length+' 个字段'));
      for(const f of known)box.append(action(f.label+' · '+(f.unit||'待核实 '+f.unit_hint),()=>focus({type:'field',id:f.id}),{plain:true}));
      detail.append(box);
    }
    if (item.editable) {
      const loadDesign = async () => {
        if (draftTouched && !confirm('切换会替换当前未发布的修改，继续吗？')) return;
        await refresh(item.id);
        return data.design;
      };
      controls(detail,
        action('编辑逻辑表',async()=> {
          const design = await loadDesign();
          if (!design) return;
          draft = fromDesign(design);
          draftTouched = false;
          for (const fid of design.view.fields) putTable(fields.get(fid)?.table);
          focus({type:'draft'});
        },{primary:true}),
        action('复制配置',async()=>{
          const design = await loadDesign();
          if (!design) return;
          draft = fromDesign(design);
          delete draft.id;
          delete draft.expected_version;
          draft.name += '（副本）';
          draft.columns.forEach(col=>delete col.id);
          for (const fid of design.view.fields) putTable(fields.get(fid)?.table);
          draftTouched = true;
          focus({type:'draft'});
        })
      );
      controls(detail,action('版本记录',()=>focus({type:'history',id:item.id,version:item.version})),
        action('下线逻辑表',async()=>{
          const design = await loadDesign();
          if (!design || !confirm('下线「'+design.name+'」？已引用此表的查询需重新确认。')) return;
          await api(endpoint+'/'+item.id+'/retire',{expected_version:design.version});
          if (draft?.id===item.id) {draft=null; draftTouched=false;}
          selected = null;
          await refresh();
          draw();
          await notifyChange();
          say('逻辑表已下线，历史版本可恢复。');
        }));
    } else {
      const name = labeled(detail,'目录显示名称',item.label);
      controls(detail,action('保存目录名称',async()=>{
        if (!name.value.trim()) throw Error('请填写表名称。');
        await api('/api/management/catalog/'+item.id+'/annotate',{meaning:name.value,expected_version:item.version});
        await refresh();
        draw();
        await notifyChange();
        say('目录名称已更新。');
      }));
      if (item.queryable) controls(detail,action('由此表新建逻辑表',()=>beginDraft(item.label+'（逻辑表）',
        item.fields.length<=30?item.fields.map(f=>({source:f.id,label:f.label,definition:f.definition,operator:'copy'})):[])));
    }
    const peers = new Set();
    for (const edge of data.edges) {
      const a=fields.get(edge.left)?.table, b=fields.get(edge.right)?.table;
      if (a===item.id) peers.add(b);
      if (b===item.id) peers.add(a);
    }
    if (peers.size) controls(detail,action('展开关联表',()=>{for (const id of peers) putTable(id); draw();}));
    controls(detail,action('查看上下游',()=>showImpact(item.id)),
      action('立即检查关联',async()=>{
        await api(review+'/scan',{table_ids:[item.id]});
        say('关联检查已加入队列，完成后刷新工作台查看候选。');
      }));
  }

  function showField(field) {
    if (!field) return;
    const item = tables.get(field.table);
    detail.append(element('h3',field.label),element('p',item.label+' · '+(typeLabels[field.type]||field.type)+' · '+field.name+(field.unit?' · '+field.unit:'')));
    if(field.unit_hint&&!field.unit)detail.append(element('p','名称提示单位可能为 '+field.unit_hint+'，请核实后在逻辑表中设置换算。'));
    if (item.queryable) controls(detail,action('加入逻辑表',()=>{
      if (!draft) beginDraft();
      addColumn(field);
    },{primary:true}));
    if (item.editable) {
      detail.append(element('p',field.definition));
      controls(detail,action('编辑此逻辑表的字段',async()=>{
        if (draftTouched && draft?.id!==item.id && !confirm('切换会替换当前未发布的修改，继续吗？')) return;
        if (draft?.id!==item.id) {
          await refresh(item.id);
          draft = fromDesign(data.design);
          draftTouched = false;
          for (const fid of data.design.view.fields) putTable(fields.get(fid)?.table);
        }
        focus({type:'column',index:draft.columns.findIndex(col=>col.id===field.id)});
      },{primary:true}),action('查看影响',()=>showImpact(field.id)));
      return;
    }
    if (!field.definition_version) return;
    const label = labeled(detail,'显示名称',field.label);
    const definition = labeled(detail,'业务定义',field.definition,null,{multiline:true});
    const aliases = labeled(detail,'别名（逗号分隔）',field.aliases.join('、'));
    const unit = unitPicker(field.unit,field.unit_hint)('单位', field.unit);
    detail.append(element('small','这里只登记原始单位。要换算数值，请在逻辑表输出字段中选择单位处理。'));
    controls(detail,action('保存并确认定义',async()=>{
      if (!label.value.trim() || !definition.value.trim()) throw Error('请填写字段名称和业务定义。');
      const url = '/api/management/field-library/'+field.id;
      const saved = await api(url+'/save',{label:label.value,definition:definition.value,unit:unit.value,
        aliases:aliases.value.split(/[、，,]/),basis:'逻辑表工作台管理员维护',expected_version:field.definition_version});
      if (saved.status!=='confirmed') await api(url+'/confirm',{expected_version:saved.version,confirmation_note:'工作台确认字段定义'});
      await refresh(draft?.id);
      draw();
      say('字段定义已确认。相关关联出现待复核时，可点连线重新核验。');
    }),action('查看影响',()=>showImpact(field.id)));
  }

  async function showImpact(id) {
    const request = ++selectionRequest;
    const impact = await api('/api/management/catalog/'+id+'/impact');
    if (request!==selectionRequest) return;
    const prior=detail.querySelector('.lt-impact');
    prior?.remove();
    const region=element('section','','lt-impact');
    region.append(element('h4','上下游影响'));
    for (const [label, ids] of [['上游',impact.upstream],['下游',impact.downstream]]) {
      const names=ids.map(oid=>tables.get(oid)?.label || (fields.has(oid)?fieldLabel(oid):oid));
      region.append(element('p',label+' · '+(names.join('、') || '无登记对象')));
    }
    detail.append(region);
  }

  function evidenceText(stats) {
    if (!stats) return '当前来源暂无法核对键值重叠。确认关联后仍按查询权限与来源状态执行。';
    return (stats.complete?'本次可读范围':'限定核验范围')+' · 匹配键 '+stats.matched_keys+' 个 · '+stats.cardinality+
      ' · 左侧未匹配 '+(stats.left_rows-stats.left_matched)+' 条 · 右侧未匹配 '+
      (stats.right_rows-stats.right_matched)+' 条 · 预计连接 '+stats.joined_rows+' 条';
  }

  function showEdge(edge) {
    detail.append(element('h3','字段关联'),element('p',fieldLabel(edge.left)+' ↔ '+fieldLabel(edge.right)));
    const active = edge.state==='active';
    const pair = [edge.left,edge.right];
    detail.append(element('p',({active:'已登记等值关联',review:'字段版本变化，待复核',candidate:'候选关联',draft:'待登记等值关联'})[edge.state]));
    if (edge.evidence) detail.append(element('p',evidenceText(edge.evidence)));
    const result = element('div','','lt-evidence');
    const note = active ? null : labeled(detail,'确认依据',edge.basis || '管理员在逻辑表工作台核对并确认等值关联',null,{multiline:true});
    detail.append(result);
    let preview;
    const inputs = new Map();
    const previewLink = async () => {
      preview = await api(review+'/preview',{pairs:[pair]});
      result.replaceChildren(element('p',evidenceText(preview.checks[0])));
      inputs.clear();
      for (const field of preview.pending_fields) {
        inputs.set(field.id,labeled(result,'确认「'+field.label+'」的定义',field.definition,null,{multiline:true}));
      }
    };
    controls(detail,action('核验关联',previewLink));
    if (!active || selected.replace) {
      controls(detail,action('确认并保存关联',async()=>{
        if (!preview) {
          await previewLink();
          if (inputs.size) {say('核对字段定义后，再点「确认并保存关联」。');return;}
        }
        const replacement = selected.replace;
        await api(review+'/save',{pairs:[pair],binding:preview.binding,
          definitions:Object.fromEntries([...inputs].map(([id,input])=>[id,input.value])),
          note:note?.value || '管理员调整等值关联字段',
          ...(edge.candidate?{candidate_id:edge.candidate,candidate_version:edge.version}:{}),
          ...(replacement?{replace:{id:replacement.relation_id,version:replacement.version}}:{})});
        if (draft && replacement) {
          draft.joins = draft.joins.filter(p=>!equalPair(p,[replacement.left,replacement.right]));
          draftTouched = true;
        }
        await refresh(draft?.id);
        const saved=data.edges.find(item=>item.state==='active' && equalPair([item.left,item.right],pair));
        focus({type:'edge',edge:saved||edge});
        say('已保存等值关联。可将此连接加入逻辑表草稿。');
      },{primary:true}));
    }
    if (active && draft) {
      const included=draft.joins.some(p=>equalPair(p,pair));
      controls(detail,action(included?'从当前逻辑表移除此连接':'将此连接用于当前逻辑表',()=>{
        updateDraft('joins',included?draft.joins.filter(p=>!equalPair(p,pair)):[...draft.joins,pair]);
        draw();
      }));
    }
    if (edge.relation_id) controls(detail,
      action('更换关联字段',()=>{
        selected.replace=edge;
        linkedFrom=edge.left;
        say('点击另一张表的字段圆点，或者重新拖出一条线。');
        fillCards();
      }),
      action('解除目录关联',async()=>{
        if (!confirm('解除这条关联？依赖此关联的逻辑表可能需要重新配置。')) return;
        await api(review+'/'+edge.relation_id+'/retire',{expected_version:edge.version});
        if (draft) updateDraft('joins',draft.joins.filter(p=>!equalPair(p,pair)));
        await refresh(draft?.id);
        focus({type:'table',id:fields.get(edge.left)?.table});
        say('目录关联已解除。');
      }));
  }

  function addColumn(field) {
    const labels = new Set(draft.columns.map(item=>item.label));
    let label = field.label;
    for (let suffix=2;labels.has(label);suffix++) label=field.label+' '+suffix;
    draft.columns.push({source:field.id,label,definition:field.definition,operator:'copy', unit:field.unit, aliases:field.aliases});
    draftTouched = true;
    focus({type:'column',index:draft.columns.length-1});
  }

  function sourceOptions() {
    const options = new Map([...positions.keys()].flatMap(id=> {
      const item=tables.get(id);
      return item?.queryable?item.fields.map(f=>[f.id,item.label+' / '+f.label]):[];
    }));
    const referenced = [
      ...(draft?.columns||[]).map(col=>col.source), ...(draft?.joins||[]).flat(),
      ...(draft?.filters||[]).map(rule=>rule.field), ...(draft?.cleaning||[]).map(rule=>rule.field),
    ];
    for (const id of referenced) if (fields.has(id)) options.set(id,fieldLabel(id));
    return [...options];
  }

  function addFromDialog(parent, label='添加输出字段') {
    const options=sourceOptions();
    if (!options.length) {parent.append(element('p','把需要的来源表加入画布，即可从其字段中选择。'));return;}
    const picker = labeled(parent,'来源字段','',null,{options:[['','请选择'],...options]});
    controls(parent,action(label,()=>{
      if (!fields.has(picker.value)) throw Error('请先选择来源字段。');
      addColumn(fields.get(picker.value));
    }));
  }

  function setDraftTitle(value) {
    updateDraft('name',value);
    const title=cardsById.get('draft')?.querySelector('strong');
    if (title) title.textContent=value || '新逻辑表';
  }

  function designBody() {
    const {position, ...body} = draft;
    return body;
  }

  function showDraft() {
    if (!draft) return;
    detail.append(element('h3',draft.id?'编辑逻辑表':'新建逻辑表'));
    labeled(detail,'逻辑表名称',draft.name,setDraftTitle);
    labeled(detail,'表说明',draft.description,value=>updateDraft('description',value),{multiline:true});
    labeled(detail,'输出按整行去重',draft.distinct,value=>updateDraft('distinct',value),{toggle:true});
    detail.append(element('p',draft.columns.length+' 个输出字段 · '+draft.joins.length+' 条连接'));
    addFromDialog(detail);
    showJoinedTables();
    showRules();
    const result=element('section','','lt-preview');
    controls(detail,action('预览',async()=>{
      const preview=await api(endpoint+'/preview',designBody());
      result.replaceChildren(element('h4','预览结果'),element('p',preview.message));
      if (preview.join_coverage?.joins) result.append(element('p',JSON.stringify(preview.join_coverage)));
      if (preview.rows.length) result.append(table(preview.columns,preview.rows));
      else result.append(element('p',preview.columns.join(' · ')));
    }),action('保存并发布',async()=>{
      const published=await api(endpoint+'/publish',designBody());
      await refresh(published.id);
      draft=null;
      draftTouched=false;
      positions.delete(published.id);
      putTable(published.id);
      focus({type:'table',id:published.id});
      await notifyChange();
      say('「'+published.name+'」已发布，可从资源目录和用户查询使用。');
    },{primary:true}));
    detail.append(result);
  }

  function showJoinedTables() {
    const edges=data.edges.filter(edge=>edge.state==='active' &&
      (draft.joins.some(pair=>equalPair(pair,[edge.left,edge.right])) ||
       positions.has(fields.get(edge.left)?.table) && positions.has(fields.get(edge.right)?.table)));
    if (!edges.length && !draft.joins.length) return;
    const box=element('details');
    box.open=Boolean(draft.joins.length);
    box.append(element('summary','选择参与查询的连线'));
    const existing=draft.joins.filter(pair=>!edges.some(edge=>equalPair(pair,[edge.left,edge.right])));
    for (const pair of existing) controls(box,action('移除过期关联 · '+fieldLabel(pair[0])+' ↔ '+fieldLabel(pair[1]),()=>{
      updateDraft('joins',draft.joins.filter(item=>item!==pair)); draw();
    }));
    for (const edge of edges) {
      const pair=[edge.left,edge.right];
      labeled(box,fieldLabel(edge.left)+' ↔ '+fieldLabel(edge.right),draft.joins.some(p=>equalPair(p,pair)),
        checked=>{
          updateDraft('joins',checked?[...draft.joins,pair]:draft.joins.filter(p=>!equalPair(p,pair)));
          paintLines();
        },{toggle:true});
    }
    detail.append(box);
  }

  function showRules(sourceId) {
    const box=element('details');
    box.open=Boolean(sourceId || draft.cleaning.length || draft.filters.length);
    box.append(element('summary','清洗与筛选'));
    const options=sourceOptions().filter(([id])=>sourceId ? id===sourceId
      : draft.columns.some(col=>col.source===id) || draft.joins.some(p=>p.includes(id)));
    if (!options.length) {box.append(element('p','添加输出字段或关联后，可以设置来源筛选和清洗。')); detail.append(box);return;}
    for (const [key,labels] of [['cleaning',cleaningLabels],['filters',filterLabels]]) {
      box.append(element('h4',key==='cleaning'?'字段清洗':'来源筛选'));
      for (const [index,rule] of draft[key].entries()) {
        if (sourceId && rule.field!==sourceId) continue;
        const row=element('div','','lt-rule');
        row.append(element('span',fieldLabel(rule.field)+' · '+labels[rule.op]+
          (rule.value===undefined && rule.factor===undefined?'':' · '+(rule.factor??rule.value))));
        row.append(action('移除',()=>{updateDraft(key,draft[key].filter((_,i)=>i!==index));fillDetail();},{plain:true}));
        box.append(row);
      }
      const field=labeled(box,'字段',options[0][0],null,{options});
      if (sourceId) field.disabled=true;
      const operator=labeled(box,'操作',Object.keys(labels)[0],null,{options:Object.entries(labels)});
      const value=labeled(box,key==='filters'?'比较值':'填充值或换算倍数（选填）','');
      controls(box,action(key==='filters'?'添加筛选条件':'添加清洗规则',()=>{
        const selectedField=fields.get(field.value);
        const rule={field:field.value,op:operator.value};
        const typedValue=()=> {
          if (!value.value.trim()) throw Error('请输入明确的值。');
          if (selectedField.type==='boolean' && key==='cleaning') {
            if (!['true','false'].includes(value.value.toLowerCase())) throw Error('请输入 true 或 false。');
            return value.value.toLowerCase()==='true';
          }
          if (!['integer','number'].includes(selectedField.type)) return value.value;
          const numeric=Number(value.value);
          if (!Number.isFinite(numeric) || selectedField.type==='integer' && !Number.isSafeInteger(numeric)) throw Error('请输入与字段类型一致的数字。');
          return numeric;
        };
        if (key==='filters' || rule.op==='fill_missing') rule.value=typedValue();
        if (rule.op==='scale') rule.factor=Number(value.value);
        updateDraft(key,[...draft[key],rule]); fillDetail();
      }));
    }
    detail.append(box);
  }

  function showColumn(index) {
    const col=draft?.columns[index];
    if (!col) return;
    detail.append(element('h3',col.label),element('p','当前来源 · '+fieldLabel(col.source)));
    labeled(detail,'显示名称',col.label,value=>{
      col.label=value; draftTouched=true;
      const button=cardsById.get('draft')?.querySelectorAll('.lt-field > button')[index];
      if (button) button.textContent=value || '未命名字段';
    });
    labeled(detail,'字段定义',col.definition,value=>{col.definition=value; draftTouched=true;},{multiline:true});
    const origin=fields.get(col.source),rule=col.conversion;

    labeled(detail,'单位处理',rule?.mode||'none',mode=>{
      delete col.conversion;
      col.unit=origin?.unit||'';
      if(mode!=='none'){
        col.conversion={mode};
        if(mode==='fixed')col.conversion.source=col.unit||origin?.unit_hint||'';
        else col.unit='';
        if(mode==='column'){
          const units=[...fields.values()].filter(f=>f.table===origin?.table&&f.id!==col.source&&/(^unit |[_]unit |单位)/i.test(f.name+' '+f.label));
          if(units.length===1)col.conversion.field=units[0].id;
        }
      }
      draftTouched=true;focus({type:'column',index});
    },{options:[['none','保留原值（仅登记单位）'],['fixed','固定单位换算'],['column','逐行读取单位列'],['embedded','拆分数值和单位，如 175cm']]});
    const unitSelect = unitPicker(rule?.source,col.unit,origin?.unit,origin?.unit_hint);
    if(rule?.mode==='fixed') unitSelect('原始单位',rule.source,v=>{
      rule.source=v;
      draftTouched=true;
    });
    if(rule?.mode==='column'){
      const others=[...fields.values()].filter(f=>f.table===origin?.table&&f.id!==col.source&&f.classification!=='identifier');
      labeled(detail,'同一行的单位字段',rule.field,v=>{rule.field=v;draftTouched=true},
        {options:[['','请选择单位字段'],...others.map(f=>[f.id,f.label+' · '+f.name])]});
    }
    unitSelect(rule?'标准单位（筛选与统计使用）':'单位',col.unit,v=>{
      col.unit=v;
      draftTouched=true;
    });
    if(rule)detail.append(element('p','发布前请预览。单位缺失或不可换算时会停止，原数据保持不变。'));

    labeled(detail,'别名（逗号分隔）',(col.aliases||[]).join('、'),value=>{
      col.aliases=value.split(/[、，,]/); draftTouched=true;
    });
    labeled(detail,'来源字段',col.source,value=>{col.source=value;delete col.conversion;col.unit=fields.get(value)?.unit||'';draftTouched=true;focus({type:'column',index})},{options:sourceOptions()});
    labeled(detail,'计算方式',col.operator,value=>{col.operator=value; draftTouched=true;},{options:Object.entries(operations)});
    const move = offset=>{
      moveColumn(index,index+offset);
    };
    controls(detail,action('表设置',()=>focus({type:'draft'})));
    if (index>0) controls(detail,action('上移字段',()=>move(-1)));
    if (index<draft.columns.length-1) controls(detail,action('下移字段',()=>move(1)));
    if (col.id) controls(detail,action('查看删除影响',()=>showImpact(col.id)));
    showRules(col.source);
    controls(detail,action('移除输出字段',async()=>{
      if (col.id) {
        const impact=await api('/api/management/catalog/'+col.id+'/impact');
        if (impact.downstream.length && !confirm('该字段有 '+impact.downstream.length+' 项下游引用。确认从草稿移除？')) return;
      }
      draft.columns.splice(index,1);
      if (!draft.columns.some(item=>item.source===col.source) && !draft.joins.some(pair=>pair.includes(col.source))) {
        draft.cleaning=draft.cleaning.filter(rule=>rule.field!==col.source);
        draft.filters=draft.filters.filter(rule=>rule.field!==col.source);
      }
      draftTouched=true;
      focus({type:'draft'});
      say('字段已从草稿移除，发布后生效。');
    }));
  }

  function moveColumn(from,to) {
    if (!draft.columns[from] || !draft.columns[to] || from===to) return;
    const [column]=draft.columns.splice(from,1);
    draft.columns.splice(to,0,column);
    draftTouched=true;
    focus({type:'column',index:to});
  }

  async function showHistory(id, version) {
    detail.append(element('h3','逻辑表版本'));
    const request=++selectionRequest;
    try {
      const {items}=await api(endpoint+'/'+id+'/history');
      if (request!==selectionRequest) return;
      for (const item of items) {
        const row=element('div','','lt-rule');
        row.append(element('span','第 '+item.version+' 版 · '+item.name+' · '+(item.status==='active'?'已发布':'已下线')));
        if ((item.version!==version || !tables.has(id)) && item.status==='active') row.append(action('恢复',async()=>{
          if (!confirm('将历史配置作为新版本发布？')) return;
          await api(endpoint+'/'+id+'/restore',{expected_version:version,from_version:item.version});
          if (draft?.id===id) {draft=null; draftTouched=false;}
          await refresh(id);
          selectTable(id);
          await notifyChange();
          say('历史配置已恢复为新版本。');
        }));
        detail.append(row);
      }
    } catch(error) { if (request===selectionRequest) say(error.message,true); }
  }

  new ResizeObserver(()=>{if (dialog.open && data) {sizeCanvas();paintLines();}}).observe(scroll);
  return {open};
}
