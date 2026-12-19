// Topic overlap is a navigation aid, never evidence of key equivalence. Match
// only catalog metadata already visible to the user. No samples or row values.
const topics = [
  ['患者身份', /患者编号|患者姓名|身份证|患者主索引|\bpatient\b/],
  ['人口特征', /出生日期|年龄|性别|周岁|\b(?:age|birth|gender)\b/],
  ['就诊过程', /就诊|接诊|入院|门诊|住院|\b(?:visit|admission|encounter)\b/],
  ['诊疗记录', /诊断|主诉|查体|体格检查|病史|诊疗计划|\bdiagnos(?:is|es)\b/],
  ['医嘱', /医嘱|\bprescription\b/],
  ['医疗机构与科室', /院区|科室|病区|\b(?:ward|department|dept)\b/],
  ['检验流程', /检验申请|检验单|检验报告|标本|检验类别|检验结果|\bspecimen\b/],
  ['检验指标', /检验项目|检验结果|参考区间|检验单位|检验异常/],
  ['影像检查', /影像|检查日期|检查类型|检查部位|检查模态|\b(?:imaging|radiology)\b/],
  ['报告管理', /报告|签发|\breport\b/],
  ['监测与采样', /监测|采样|采集时间|体征|心率|血氧|体温|\b(?:vital|sensor)\b/],
  ['业务日期', /业务发生日期|就诊时间|入院时间|检查日期|报告时间|采集时间|随访日期|入组日期/],
  ['业务进度', /入组|随访|医嘱状态|检验申请状态|报告状态|签发时段/],
  ['研究队列', /临床研究|入组|课题|随访|年龄段|\bcohort\b/],
  ['学科主题', /主题|学科|子领域|\b(?:topic|subfield)\b/],
  ['作者与署名', /作者|署名|研究者|\b(?:author|orcid|affiliation)\b/],
  ['机构归属', /机构|\b(?:institution|affiliation)\b/],
  ['文献描述', /论文标题|论文摘要|文献|论文唯一标识|\bdoi\b/],
  ['论文标识', /论文\s*(?:openalex|唯一标识|id)|\b(?:work id|doi)\b/],
  ['出版信息', /发表|出版|期刊|\b(?:publication|journal)\b/],
  ['文献引用', /被引|引用|\b(?:citation|cited|referenced)\b/],
  ['开放获取', /开放获取|开放论文|原文页面|\boa\b/],
  ['同步更新', /同步时间|记录更新时间|\b(?:synced|updated)\b/]
];

const normalize = s => String(s || '').normalize('NFKC').trim().toLowerCase().replace(/[_\s-]+/g,' ');
const generic = /^(?:id|name|type|date|time|value|status|code|编号|名称|编码|代码|类型|类别|时间|日期|状态|单位|数量|姓名|项目名)$/;
const key = ({table, field}) => JSON.stringify([table.id, field.id]);
const pairKey = (a,b) => JSON.stringify([key(a),key(b)].sort());

export function semanticRelations(tables, catalog) {
  const index = new Map(), existing = new Map(), pairs = new Map();
  for (const relation of catalog) {
    for (const member of relation.members) {
      const id = key(member);
      if (!existing.has(id)) existing.set(id, new Set());
      existing.get(id).add(relation);
    }
  }
  function record(kind, label, member) {
    const basis = kind + '「' + label + '」';
    if (!index.has(basis)) index.set(basis, {label, basis, members:[]});
    index.get(basis).members.push(member);
  }
  for (const table of tables) for (const field of table.fields) {
    const member = {table,field};
    const names = new Set([field.label, field.name, ...(field.aliases || [])].map(normalize));
    for (const name of names) {
      if (name.length >= 2 && !generic.test(name)) record('名称或别名', name, member);
    }
    // Only use the leading clause of a reviewed definition. Caveats often
    // mention unrelated concepts (e.g. "not for diagnosis").
    const definition = field.status === 'confirmed' ? normalize(field.definition).split(/[;,。]/)[0] : '';
    const text = [...names,definition].join(' ');
    for (const [label, pattern] of topics) {
      if (pattern.test(text)) record('主题', label, member);
    }
  }
  for (const {basis,label,members} of index.values()) {
    // Very frequent terms lack specificity. Limit quadratic expansion on
    // large catalogs without arbitrarily sampling pairs from a topic.
    if (members.length > 32) continue;
    members.forEach((a,i) => {
      const memberships = [...(existing.get(key(a)) || [])];
      for (let j = i + 1; j < members.length; j++) {
        const b = members[j], id = pairKey(a,b);
        const other = existing.get(key(b));
        if (other && memberships.some(r => other.has(r))) continue;
        if (!pairs.has(id)) pairs.set(id,{label, members:[a,b], reasons:[]});
        pairs.get(id).reasons.push(basis);
      }
    });
  }
  return [...pairs.values()].map(({members,reasons,label}) => ({
    kind:'semantic', members, label,
    note:'字段元数据匹配' + reasons.join('、') + '。仅表示语义相关，尚未核验关联键。'
  }));
}
