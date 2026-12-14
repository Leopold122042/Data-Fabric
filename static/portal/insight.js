/** Only render server-computed findings. No inference from the on-screen page. */
export function insightHTML(data,esc,label=c=>c){
 if(!data)return '';
 const fmt=v=>v==null?'—':esc(String(v));
 const field=c=>fmt(label(c));
 const section=(name,headers,rows,open=false)=>rows.length?`<details ${open?'open':''}><summary>${name} · ${rows.length}</summary>
 <div class="insight-scroll"><table><thead><tr>${headers.map(h=>'<th>'+h+'</th>').join('')}</tr></thead>
 <tbody>${rows.map(row=>'<tr>'+row.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')}</tbody></table></div></details>`:'';
 const {stats,relations,groups,trends,notes}=data;
 const pair=relations.find(r=>r.metric==='ρ');
 const lead=pair?`样本中，${field(pair.left)}与${field(pair.right)}的秩相关系数为 <b>${fmt(pair.value)}</b>，基于 ${pair.n} 对有效观测。`:'';
 const numeric=section('数值分布',['指标','有效数','均值','中位数','异常候选'],stats.map(s=>[field(s.name),fmt(s.n),fmt(s.mean),fmt(s.median),fmt(s.outliers)]),true);
 const links=section('字段关联',['字段一','字段二','方法','系数','有效数'],relations.map(r=>[field(r.left),field(r.right),fmt(r.metric),fmt(r.value),r.n]),true);
 const categories=section('类别构成',['字段','类别','数量'],groups.flatMap(g=>g.bins.map(([k,n])=>[field(g.name),fmt(k),n])));
 const timeline=section('月度变化',['时间列','指标','月份','均值'],trends.flatMap(t=>t.points.map(([k,v])=>[field(t.time),field(t.name),fmt(k),fmt(v)])));
 return `<section class="insight"><h3>智能综合分析</h3><small>${fmt(data.scope)}</small>
 ${lead?'<p>'+lead+'</p>':''}${numeric}${links}${categories}${timeline}
 <small>${relations.length?'ρ 表示秩相关，V 表示类别关联，η² 表示组间差异占总变异的比例。每种方法最多展示 6 对。 ':''}
 ${stats.length?'异常候选采用 1.5 倍四分位距筛查。— 表示无法计算或不予展示。 ':''}${notes.map(fmt).join(' ')}</small></section>`;
}
