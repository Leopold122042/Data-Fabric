from execution.comprehensive import explore

def test_mixed_roles_and_minimum():
    table=dict(columns=['patient_id','a','b','kind','day','constant'],
        rows=[[i,i,2*i,'a' if i<12 else 'b','2025-01-01' if i<12 else '2025-02-01',2] for i in range(24)])
    r=explore(table)
    assert [c['name'] for c in r['stats']]==['a','b','constant']
    assert r['relations'][0]['value']==1
    assert r['trends'][0]['points'][0]==['2025-01',5.5]
    assert r['groups'][0]['bins']==[['a',12],['b',12]]
    assert r['suggestions'][0]['op']=='cluster'
    r=explore(table,controlled=True,allowed={'a','b'})
    assert not (r['groups'] or r['trends'] or r['suggestions'])
    assert all(s['median'] is None for s in r['stats'])
    assert not explore(table,aggregate=True)['relations']
    assert not explore(table,minimum=25)['stats']

def test_no_small_categories_or_unmatched_pairs():
    table=dict(columns=['c','x','y'],rows=[['private' if i==0 else 'other',i,None if i<2 else i] for i in range(12)])
    result=explore(table)
    assert result['groups']==[] and result['relations']==[]
    assert 'private' not in str(result)

def test_smart_workbook():
    from execution.skill_report import build_skill_report
    from management.intake.skills import built_in
    from execution.result_workbook import add_skill_sheets
    from openpyxl import Workbook
    report = build_skill_report({'skill': built_in('smart-analysis')},
        {'columns':['patientID','lipid','temp'], 'rows':[[i,i,2*i] for i in range(24)]}, {'level':4})
    report.update(flow_id='test',plan_version=1,issued_at='2026-12-14')
    workbook = Workbook()
    add_skill_sheets(workbook,report,str)
    assert [c['name'] for c in report['insight']['stats']] == ['lipid','temp']
    assert ('lipid','temp','ρ',1,24) in list(workbook['智能综合分析'].values)
