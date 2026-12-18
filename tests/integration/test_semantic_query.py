import sqlite3
from contextlib import closing
from unittest.mock import patch
from tests.integration.test_portal import PortalTest
from management.intake.calculations import DIABETES_COUNTS, DORIS_PEOPLE, SUMMARY_TABLES
from management.intake.semantic_query import compile_intent, diabetes_question
from platform_core.storage import DomainError
from management.catalog.sources import SQLiteSource
from management.catalog.field_library import FieldLibrary


class SemanticQueryTest(PortalTest):
    def intent(self, **changes):
        return dict({'summary':'筛选 A 组、日期早于 2026-01-03 的记录，按数值降序最多返回两条',
            'entity':'observations','outputs':['observations.value'],
            'filters':[{'field':'observations.cohort','op':'=','value':'A'},
                       {'field':'observations.observed_at','op':'<','value':'2026-01-03'}],
            'order_by':[{'field':'observations.value','direction':'desc'}],'limit':2,'questions':[]},**changes)

    def finish(self,f):
        f=self.post('/api/portal/queries/'+f['id']+'/confirm',{'confirmed':True,'expected_version':f['version']})['flow']
        prefix='/api/management/intake/flows/'+f['id']
        f=self.post(prefix+'/confirm-execution-plan',{'confirmed':True,'expected_version':f['version']})['flow']
        f=self.post(prefix+'/execution-authorization',{'direct':True,'decision':'yes','expected_version':f['version']})['flow']
        f=self.post(prefix+'/submit-query',{'confirmed':True,'expected_version':f['version']})['flow']
        job=self.e.run(self.e.store.require('job',f['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get('/api/portal/queries/'+f['id'])
        return self.post(prefix+'/read-delivery',{})['result']['rows']

    def ask(self,intent,text='查询A组、日期早于2026年1月3日的记录，按数值降序取两条'):
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            return self.post('/api/portal/queries',{'text':text})['flow']

    def run_analysis(self, flow):
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        url='/api/portal/queries/'+flow['id']
        running=self.post(url+'/execute',{'expected_version':flow['version'],'confirmed':True})['flow']
        job=self.e.run(self.e.store.require('job',running['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        delivered=self.post(url+'/result',{})
        self.assertTrue(all(delivered['checks'].values()))
        return delivered['result']

    def test_unqualified_reference_uses_the_identified_table_and_delivers_no_matches(self):
        works=[{'id':'https://openalex.org/W2027','display_name':'Test paper',
                'publication_year':2027,'publication_date':'2027-01-01','cited_by_count':0}]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        intent=self.intent(entity='openalex_works',outputs=['title'],
            filters=[{'field':'publication_year','op':'=','value':2025}],
            order_by=[{'field':'work_id','direction':'asc'}],limit=20)
        flow=self.ask(intent,'查2025年发表的20篇文献名，按文献编号排序')
        self.assertEqual([table['table'] for table in flow['professional_preview']['tables']],['openalex_works'])
        result=self.run_analysis(flow)
        self.assertEqual(result['columns'],['title'])
        self.assertEqual(result['rows'],[])
        self.assertFalse(result.get('suppressed'))

    def test_user_can_choose_an_ambiguous_catalog_field_without_another_model_call(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
            CREATE TABLE choice_root(item_id INTEGER PRIMARY KEY, category TEXT);
            CREATE TABLE choice_a(ref INTEGER REFERENCES choice_root(item_id), detail TEXT);
            CREATE TABLE choice_b(ref INTEGER REFERENCES choice_root(item_id), detail TEXT);
            INSERT INTO choice_root VALUES (1,'A'),(2,'B');
            INSERT INTO choice_a VALUES (1,'first');
            INSERT INTO choice_b VALUES (1,'second'),(2,'other');
            """)
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            row=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':row['version'],
                'classification':'public'},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                                            'definition':'测试目录字段','basis':'Fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'已复核'},
                         'demo-platform',confirm=True)
        intent=self.intent(entity='choice_root',outputs=['detail'],order_by=[],limit=1,
                           filters=[{'field':'choice_root.category','op':'=','value':'A'}])
        draft=self.ask(intent,'查询 A 组的资料详情')
        self.assertEqual(draft['state'],'awaiting_chain_confirmation')
        binding=draft['field_bindings'][0]
        self.assertEqual([item['detail'] for item in binding['options']],['choice_a.detail','choice_b.detail'])
        self.assertTrue(binding['options'][0]['recommended'])
        with patch('management.intake.semantic_query.interpret',side_effect=AssertionError('字段已经选定')):
            selected=self.post('/api/portal/queries/'+draft['id']+'/clarify',
                {'expected_version':draft['version'],'answers':[{'intent_id':binding['intent_id'],
                                                                'option_id':binding['options'][1]['id']}]})['flow']
        self.assertEqual(selected['semantic_intent']['filters'],intent['filters'])
        self.assertEqual(selected['semantic_intent']['limit'],1)
        self.assertEqual(self.run_analysis(selected)['rows'],[['second']])

    def test_generic_analysis_uses_filters_groups_and_multiple_measures(self):
        intent=self.intent(selection='analysis', outputs=[], order_by=[], limit=200,
                           filters=[{'field':'observations.observed_at','op':'>=','value':'2026-01-02'}],
                           analysis={'groups':['observations.cohort'],'measures':[
                               {'op':'avg','field':'observations.value'},
                               {'op':'max','field':'observations.value'}]})
        flow=self.ask(intent,'统计 2026-01-02 起各组数值的平均值和最大值')
        result=self.run_analysis(flow)
        self.assertEqual(result['columns'],['cohort','count','metric_1','metric_2'])
        self.assertEqual(result['rows'],[['A',2,2.5,3.0],['B',1,4.0,4.0]])
        no_matches={**intent,'filters':[{'field':'observations.cohort','op':'=','value':'不存在'}],
                    'analysis':{**intent['analysis'],'groups':[]}}
        result=self.run_analysis(self.ask(no_matches,'求不存在的组别的数值平均值和最大值'))
        self.assertEqual(result['rows'],[[0,None,None]])

    def test_tuple_count_excludes_incomplete_keys_without_concatenation(self):
        from execution.query.engine import tuple_count_sql
        fields={k:dict(structure=dict(type='TEXT')) for k in ['a','b']}
        sql=tuple_count_sql(['a','b'],fields,{'a':'a','b':'b'},'pairs',[],0)
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE pairs(a TEXT,b TEXT)')
            db.executemany('INSERT INTO pairs VALUES (?,?)',
                [('a','bc'),('ab','c'),('a','bc'),('a','c'),('a',None),(' ','b')])
            self.assertEqual(db.execute(sql).fetchone(),(3,))

    def test_count_works_once_across_institutions(self):
        works=[dict(id=f'https://openalex.org/W{i}',display_name='Test',publication_year=2026,
                    publication_date='2026-01-01',cited_by_count=0,
                    authorships=[dict(author=dict(id=f'https://openalex.org/A{i}'),
                        institutions=[dict(id=f'https://openalex.org/I{j}',country_code='CN')
                                      for j in (1,2)])]) for i in range(8)]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        intent=self.intent(entity='openalex_works',outputs=[],selection='count_distinct',
            count_field='openalex_works.work_id',summary='按文献编号去重',
            filters=[dict(field='openalex_works.publication_year',op='>',value=2025),
                     dict(field='openalex_institutions.country_code',op='=',value='CN')],
            order_by=[],limit=1)
        flow=self.ask(intent,'机构所在国家或地区代码为中国，发表时间晚于2025年的文献数量')
        self.assertEqual(flow.get('query_error') or '', '')
        self.assertEqual(self.run_analysis(flow)['rows'],[[8]])
        items=self.client.get('/api/portal/lineage-history',headers={'X-Demo-Role':'platform'}).json()['items']
        self.assertIn('openalex_works.work_id',str(items[0]['trace']['grains']))

    def test_distinct_event_count_across_two_links(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
            CREATE TABLE case_events(event_id TEXT PRIMARY KEY, patient_id TEXT, cost REAL);
            CREATE TABLE case_assays(assay_id TEXT PRIMARY KEY,event_key TEXT REFERENCES case_events(event_id));
            CREATE TABLE case_tags(tag_key TEXT PRIMARY KEY,assay_key TEXT REFERENCES case_assays(assay_id), kind TEXT);
            INSERT INTO case_events VALUES ('a','P1',10),('b','P1',30),('c','P2',8),('d','P3',20);
            INSERT INTO case_assays VALUES ('x','a'),('y','a'),('z','b'),('w','c');
            INSERT INTO case_tags VALUES ('t1','x','A'),('t2','y','A'),('t3','z','A'),('t4','w','B');
            """)
            for n in range(4):
                key='extra'+str(n)
                db.execute('INSERT INTO case_events VALUES (?, ?, 1)',(key,key))
                db.execute('INSERT INTO case_assays VALUES (?, ?)',(key,key))
                db.execute("INSERT INTO case_tags VALUES (?, ?, 'A')",(key,key))
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            obj=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':obj['version'],
                'classification':'identifier' if field['name']=='patient_id' else 'public'},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'组合查询测试字段','basis':'Fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'已核对'},'demo-platform',confirm=True)
        intent=self.intent(selection='count_distinct',entity='case_events',outputs=[],
            filters=[dict(field='case_tags.kind',op='=',value='A')],order_by=[],limit=1,
            count_field='case_events.event_id',summary='按事件编号去重')
        flow=self.ask(intent,'标签为A的事件数量')
        self.assertEqual(self.run_analysis(flow)['rows'],[[6]])
        intent['count_field']=['case_events.event_id','case_events.cost']
        self.assertEqual(self.run_analysis(self.ask(intent,'按编号和费用组合去重计数'))['rows'],[[6]])
        intent.pop('count_field')
        intent['selection']='joined_rows'
        self.assertEqual(self.run_analysis(self.ask(intent,'统计标签为A的全部关联行数'))['rows'],[[7]])
        intent['selection']='count'
        flow=self.ask(intent,'标签为A的数量')
        self.assertIn('请选择统计口径',str(flow['semantic_intent']))
        binding=flow['field_bindings'][0]
        option=next(x for x in binding['options'] if 'event_id' in x['label'])
        confirmed=self.post('/api/portal/queries/'+flow['id']+'/clarify',
            {'expected_version':flow['version'],'answers':[{'intent_id':binding['intent_id'],
            'option_id':option['id']}]})['flow']
        self.assertEqual(self.run_analysis(confirmed)['rows'],[[6]])

    def test_composed_join_counts_each_base_row_once_per_group(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
            CREATE TABLE case_events(event_id TEXT PRIMARY KEY, patient_id TEXT, cost REAL);
            CREATE TABLE case_assays(assay_id TEXT PRIMARY KEY,event_key TEXT REFERENCES case_events(event_id));
            CREATE TABLE case_tags(tag_key TEXT PRIMARY KEY,assay_key TEXT REFERENCES case_assays(assay_id), kind TEXT);
            INSERT INTO case_events VALUES ('a','P1',10),('b','P1',30),('c','P2',8),('d','P3',20);
            INSERT INTO case_assays VALUES ('x','a'),('y','a'),('z','b'),('w','c');
            INSERT INTO case_tags VALUES ('t1','x','A'),('t2','y','A'),('t3','z','A'),('t4','w','B');
            """)
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            obj=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':obj['version'],
                'classification':'identifier' if field['name']=='patient_id' else 'public'},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'组合查询测试字段','basis':'Fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'已核对'},'demo-platform',confirm=True)
        intent=self.intent(selection='analysis',entity='case_events',outputs=[],filters=[],order_by=[],limit=200,
            analysis={'groups':['case_tags.kind'],'measures':[{'op':'sum','field':'case_events.cost'},
                      {'op':'count_distinct','field':'case_events.patient_id'}]})
        flow=self.ask(intent,'按检验标签分组统计费用合计和去重人数')
        self.assertEqual(len(flow['professional_preview']['join_path']),2)
        result=self.run_analysis(flow)
        self.assertEqual(result['rows'],[['A',2,40.0,1],['B',1,8.0,1]])
        prohibited={**intent,'analysis':{**intent['analysis'],'groups':['case_events.patient_id']}}
        self.assertRaisesRegex(DomainError,'交付分类不允许',compile_intent,prohibited,self.m.store)

    def test_range_date_and_order_reach_actual_result(self):
        f=self.ask(self.intent())
        self.assertEqual(f['query_mode'],'semantic')
        self.assertEqual(f['field_bindings'],[])
        self.assertTrue(all(r['review_status']=='pending' for r in f['resources']))
        self.assertEqual(self.finish(f),[[2.0],[1.0]])

    def test_cleaning_precedes_complete_delivery_and_compares_every_output_column(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',[
                ('Z',11.0,' 2026/01/01 '), ('Z',11.0,'2026-01-01'),
                ('Z',11.0,'2026-01-02'), ('Z',None,'   '), ('Z',9.0,'2026年2月3日'),
            ])
        request='查询Z组的观测日期和数值，日期去空格并统一日期格式，检查缺失值，整行去重，返回完整结果'
        intent=self.intent(summary=request,selection='records',
            outputs=['observations.observed_at','observations.value'],
            filters=[{'field':'observations.cohort','op':'=','value':'Z'}],
            order_by=[{'field':'observations.observed_at','direction':'asc'}],limit=200,
            cleaning=[
                {'op':'trim','field':'observations.observed_at'},
                {'op':'date_iso','field':'observations.observed_at'},
                {'op':'missing_report','field':'observations.value'},
            ])
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            flow=self.post('/api/portal/queries',{'text':request,'auto_execute':True})['flow']
        self.assertFalse(self.e.store.list('job'))
        self.assertIsNone(flow['dataset_service']['id'])
        self.assertTrue(flow['professional_preview']['distinct'])
        result=self.run_analysis(flow)
        self.assertEqual(result['notice'],'完整数据集')
        self.assertEqual(len(result['rows']),4)
        self.assertCountEqual(result['rows'],[
            ['2026-01-01',11.0],['2026-01-02',11.0],['',None],['2026-02-03',9.0],
        ])
        with closing(sqlite3.connect(self.data/'his.db')) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM observations WHERE cohort='Z'").fetchone()[0],5)

    def test_null_cleaning_keeps_default_check_and_still_rejects_invalid_rules(self):
        from management.intake.semantic_query import with_requested_cleaning

        intent = self.intent(limit=None, cleaning=None)
        self.assertFalse(compile_intent(intent,self.m.store).get('cleaning'))
        checked = with_requested_cleaning(intent,'请清洗查询结果',[])
        self.assertEqual(checked['cleaning'],[{'op':'missing_report','field':'observations.value'}])
        for malformed in ({}, False, [{'op':'trim'}]):
            with self.subTest(malformed=malformed):
                with self.assertRaisesRegex(DomainError,'请为每项清洗规则指定一个目录字段'):
                    compile_intent({**intent,'cleaning':malformed},self.m.store)

    def test_aggregate_uses_cleaned_field_values(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',[
                ('Z',2.0,' 2026/01/01 '),('Z',3.0,'2026-01-01'),('Z',999.0,'  '),
            ])
        request='统计Z组，删除日期为空的行，统一日期格式，按日期分组并将数值乘以2换算后求和'
        intent=self.intent(summary=request,selection='analysis',outputs=[],order_by=[],limit=200,
            filters=[{'field':'observations.cohort','op':'=','value':'Z'}],
            analysis={'groups':['observations.observed_at'],'measures':[{'op':'sum','field':'observations.value'}]},
            cleaning=[{'op':'date_iso','field':'observations.observed_at'},
                      {'op':'drop_missing','field':'observations.observed_at'},
                      {'op':'scale','field':'observations.value','factor':2}])
        result=self.run_analysis(self.ask(intent,request))
        self.assertEqual(result['rows'],[['2026-01-01',2,10.0]])

    def test_complete_query_request_delivers_more_than_the_standard_preview_limit(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO observations VALUES (?,?,?)',
                           [('Z',float(value),'2026-01-01') for value in range(205)])
        request='查询Z组的全部数值，返回完整结果'
        intent=self.intent(summary=request,selection='records',
            filters=[{'field':'observations.cohort','op':'=','value':'Z'}],
            order_by=[{'field':'observations.value','direction':'asc'}],limit=200)
        flow=self.ask(intent,request)
        self.assertIsNone(flow['dataset_service']['id'])
        result=self.run_analysis(flow)
        self.assertEqual(result['notice'],'完整数据集')
        self.assertEqual(result['rows'],[[float(value)] for value in range(205)])

    def test_generic_capabilities_are_available_without_diagnosis_tables(self):
        directory=self.client.get('/api/portal/services',headers={'X-Demo-Role':'platform'}).json()
        cards={card['id']:card for card in directory['capabilities']}
        self.assertEqual(set(cards),{'query','deduplicate','clean','statistics'})
        self.assertNotIn('诊断',cards['statistics']['description'])
        self.assertNotIn('糖尿病',cards['statistics']['query_text'])

    def test_distinct_rows_use_all_delivered_columns_after_joining(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("CREATE TABLE patient (patient_id TEXT PRIMARY KEY, gender TEXT);"
                             "INSERT INTO patient VALUES ('P1','男');")
        self._install_coverage_demo()
        for field in self.m.catalog.objects(kind='field',source_id='his'):
            if field['name'] in ('gender','diagnosis_code'):
                self.m.catalog.annotate(field['id'],{'expected_version':field['version'],
                    'classification':'health'},'demo-platform')
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO visit VALUES (?,?,?,?,?)',[
                (16,'P1','E11.9','2025-06-02 08:00','外科'),
                (17,'P1','I10','2025-06-03 08:00','内科'),
            ])
        with closing(sqlite3.connect(self.data/'lis.db')) as db, db:
            db.executemany('INSERT INTO result (test_no,item_code,value_num,unit) VALUES (?,?,?,?)',[
                ('T1','CREA',75.0,'umol/L'), ('T1-NEW','CREA',82.0,'umol/L'),
            ])
        intent=self.intent(entity='result',outputs=['visit.patient_id','patient.gender','visit.dept','visit.diagnosis_code'],
            filters=[{'field':'result.item_code','op':'=','value':'CREA'}],order_by=[],limit=20,distinct=False)
        question='查做过血肌酐的患者编号、性别、就诊科室和诊断编码'
        flow=self.ask(intent,question)
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation',flow['clarification_questions'])
        self.assertTrue(flow['professional_preview']['distinct'])
        self.assertCountEqual(self.run_analysis(flow)['rows'],[
            ['P1','男','内科','E11.9'], ['P1','男','外科','E11.9'], ['P1','男','内科','I10'],
        ])
        extra={**intent,'outputs':[*intent['outputs'],'result.value_num']}
        scoped=self.ask(extra,'查血肌酐患者 ID，性别，科室，按整行去重')
        scoped_result=self.run_analysis(scoped)
        self.assertEqual(scoped_result['columns'],['patient_id','gender','dept'])
        self.assertCountEqual(scoped_result['rows'],[['P1','男','内科'],['P1','男','外科']])
        requested=self.ask(extra,'查询血肌酐，返回患者编号、性别、科室及检验结果数值')
        requested_result=self.run_analysis(requested)
        self.assertEqual(requested_result['columns'],['patient_id','gender','dept','value_num'])
        self.assertEqual({row[-1] for row in requested_result['rows']},{75.0,82.0})
        repeated=self.ask({**intent,'distinct':True},question+'，保留重复行')
        self.assertFalse(repeated['professional_preview'].get('distinct'))
        self.assertEqual(len(self.run_analysis(repeated)['rows']),6)

    def test_sorted_distinct_rows_keep_first_occurrence_before_limiting(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute("INSERT INTO observations VALUES ('A',1,'2026-01-04')")
        intent=self.intent(outputs=['observations.cohort','observations.value'],distinct=False,
            filters=[{'field':'observations.cohort','op':'=','value':'A'}],
            order_by=[{'field':'observations.observed_at','direction':'desc'}])
        flow=self.ask(intent,'查询 A 组和数值，按记录时间降序，整行去重后取两条')
        self.assertTrue(flow['professional_preview']['distinct'])
        self.assertEqual(self.run_analysis(flow)['rows'],[['A',1.0],['A',3.0]])

    def test_custom_service_replans_with_the_saved_business_meaning(self):
        preview='/api/portal/custom-services/preview'
        meaning='取 A 组的数值，按数值降序，最多返回两条'
        definition={'name':'A 组数值查询','description':meaning,'shared':True}
        with patch('management.intake.semantic_query.interpret',return_value=self.intent()) as model:
            trial=self.post(preview,definition)['flow']
        self.assertEqual(model.call_args.args[0],meaning)
        self.assertEqual(trial['state'],'waiting_manual_spec_confirmation')
        self.assertTrue(trial['custom_service']['trial'])
        self.assertFalse(self.e.store.list('job'))
        headers={'X-Demo-Role':'platform'}
        flow_url='/api/portal/queries/'+trial['id']
        save_url=flow_url+'/custom-service'
        premature=self.client.post(save_url,json={'expected_version':trial['version']},headers=headers)
        self.assertEqual(premature.status_code,409)
        self.assertEqual(self.run_analysis(trial)['rows'],[[2.0],[1.0]])
        complete=self.client.get(flow_url,headers=headers).json()['flow']
        saved=self.post(save_url,{'expected_version':complete['version']})['service']
        self.assertEqual(saved['description'],meaning)
        cards=self.client.get('/api/portal/services',headers=headers).json()['services']
        saved_card=next(card for card in cards if card['id']==saved['id'])
        self.assertTrue(saved_card['owned'] and saved_card['runnable'])
        self.assertEqual(saved_card['shared_label'],'工作台共享')
        self.assertEqual(saved_card['kind'],'query')

        run_url='/api/portal/custom-services/'+saved['id']+'/prepare'
        scoped_intent=self.intent(filters=[{'field':'observations.cohort','op':'=','value':'A'},
                                          {'field':'observations.value','op':'>','value':1}])
        run_payload={'expected_version':saved['version'],'conditions':'只查数值大于 1 的记录'}
        with patch('management.intake.semantic_query.interpret',return_value=scoped_intent) as model:
            run=self.post(run_url,run_payload)['flow']
        self.assertEqual(model.call_args.args[0],meaning)
        self.assertEqual(model.call_args.kwargs['clarifications'][-1]['answer'],run_payload['conditions'])
        self.assertEqual(run['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(run['custom_service']['trial'])
        self.assertEqual(self.run_analysis(run)['rows'],[[3.0],[2.0]])
        denied=self.client.post(run_url,json=run_payload,headers={'X-Demo-Role':'requester'})
        self.assertEqual(denied.status_code,403)

        edited={**definition,'description':'查询 A 组至多两条数值','id':saved['id'],
                'expected_version':saved['version']}
        with patch('management.intake.semantic_query.interpret',return_value=self.intent()):
            trial=self.post(preview,edited)['flow']
        self.run_analysis(trial)
        edit_url='/api/portal/queries/'+trial['id']
        latest=self.client.get(edit_url,headers=headers).json()['flow']
        new=self.post(edit_url+'/custom-service',{'expected_version':latest['version']})['service']
        self.assertEqual(new['id'],saved['id'])
        self.assertEqual(new['version'],saved['version']+1)
        self.assertEqual(new['description'],edited['description'])
        stale=self.client.post(run_url,json=run_payload,headers=headers)
        self.assertEqual(stale.status_code,409)

    def test_scheduled_service_discovery_checks_changed_fields_and_reuses_the_candidate(self):
        from datetime import datetime
        from management.services.discovery import TZ

        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
                CREATE TABLE feature_diagnosis(patient_id TEXT, diagnosis_code TEXT);
                CREATE TABLE feature_person(patient_id TEXT PRIMARY KEY, gender TEXT);
                INSERT INTO feature_diagnosis VALUES ('p1','E11');
                INSERT INTO feature_person VALUES ('p1','女');
            """)
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        fields={}
        for field in library.items():
            if field['table'] not in ('feature_diagnosis','feature_person'):
                continue
            obj=self.m.store.require('object',field['id'])
            if field['name'] in ('gender','diagnosis_code'):
                obj=self.m.catalog.annotate(obj['id'],{'expected_version':obj['version'],
                    'classification':'health'},'demo-platform')
            fields[field['table'],field['name']]=obj
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'合成科研测试字段','basis':'测试目录'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'测试目录已确认'},
                         'demo-platform',confirm=True)
        proposal={'name':'诊断患者性别清单','description':'按登记的诊断编码筛选，返回性别。',
                  'reason':'可以组合诊断条件与患者特征。','tables':['feature_diagnosis','feature_person'],
                  'fields':['feature_diagnosis.diagnosis_code','feature_person.gender'],
                  'operation':'query','steps':[],'gap':'',
                  'intent':self.intent(entity='feature_diagnosis',outputs=['feature_person.gender'],
                      filters=[{'field':'feature_diagnosis.diagnosis_code','op':'=','value':'E11'}],
                      order_by=[],limit=100)}
        worker=self.runtime.service_discovery
        base='/api/portal/service-discovery'
        headers={'X-Demo-Role':'platform'}
        self.assertFalse(worker.run_due(datetime(2026,12,1,1,59,tzinfo=TZ)))
        with patch.object(worker,'_propose',return_value=[proposal]) as model:
            self.assertTrue(worker.run_due(datetime(2026,12,1,2,0,tzinfo=TZ)))
            self.assertFalse(worker.run_due(datetime(2026,12,1,2,1,tzinfo=TZ)))
        self.assertEqual(model.call_count,1)
        cards=self.client.get(base,headers=headers).json()['candidates']
        self.assertEqual(len(cards),1)
        first=cards[0]
        self.assertEqual(first['status'],'needs_context')
        self.assertEqual(first['mode'],'recommendation')
        self.assertFalse(first['plan'])
        blocked=self.client.post(base+'/'+first['id']+'/preview',headers=headers,
                                 json={'expected_version':first['version']})
        self.assertEqual(blocked.status_code,409)
        self.assertFalse(self.e.store.list('job'))

        left=fields['feature_diagnosis','patient_id']
        right=fields['feature_person','patient_id']
        self.m.store.save('relation','fixture-discovery-link',{'status':'confirmed','type':'same_patient_id',
            'source':left['id'],'target':right['id'],'field_versions':{left['id']:left['version'],
            right['id']:right['version']}},0,'demo-platform','核对合成患者编号')
        self.assertEqual(self.client.get(base,headers=headers).json()['candidates'][0]['status'],'needs_review')
        self.post(base+'/run',{})
        with patch.object(worker,'_propose',return_value=[{**proposal,'name':'诊断匹配性别清单'}]) as model:
            self.assertTrue(worker.run_due(datetime(2026,12,1,2,2,tzinfo=TZ)))
        self.assertEqual(model.call_count,1)
        cards=self.client.get(base,headers=headers).json()['candidates']
        self.assertEqual(len(cards),1)
        ready=cards[0]
        self.assertEqual(ready['id'],first['id'])
        self.assertEqual(ready['status'],'ready',ready['gap'])
        self.assertEqual(len(ready['plan']['join_path']),1)
        self.assertFalse(self.e.store.list('job'))
        anonymous_scope={'X-Demo-Role':'requester'}
        self.assertEqual(self.client.get(base,headers=anonymous_scope).json()['candidates'],[])
        self.assertEqual(self.client.post(base+'/run',json={},headers=anonymous_scope).status_code,403)
        flow=self.post(base+'/'+ready['id']+'/run',{'expected_version':ready['version'],'confirmed':True})['flow']
        self.assertEqual(flow['state'],'query_queued')
        self.assertEqual(flow['candidate_query']['id'],ready['id'])
        job=self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        url='/api/portal/queries/'+flow['id']
        self.client.get(url,headers=headers)
        self.assertEqual(self.post(url+'/result',{})['result']['rows'],[['女']])

        self.post(base+'/run',{})
        with patch.object(worker,'_propose',side_effect=AssertionError('目录无变化')) as model:
            self.assertTrue(worker.run_due(datetime(2026,12,1,2,3,tzinfo=TZ)))
        self.assertFalse(model.called)
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute("ALTER TABLE feature_person ADD COLUMN age_band TEXT DEFAULT '成年'")
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        field=next(item for item in library.items() if item['table']=='feature_person' and item['name']=='age_band')
        original=self.m.store.require('object',field['id'])
        self.m.catalog.annotate(original['id'],{'expected_version':original['version'],
            'classification':'internal'},'demo-platform')
        saved=library.save(field['id'],{'expected_version':field['version'],'label':'年龄段',
            'definition':'合成的年龄段字段','basis':'测试目录'},'demo-platform')
        library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'测试目录已确认'},
                     'demo-platform',confirm=True)
        expanded={**proposal,'name':'诊断患者性别与年龄段清单',
                  'fields':[*proposal['fields'],'feature_person.age_band'],
                  'intent':{**proposal['intent'],'outputs':['feature_person.gender','feature_person.age_band']}}
        self.post(base+'/run',{})
        with patch.object(worker,'_propose',return_value=[expanded]) as model:
            self.assertTrue(worker.run_due(datetime(2026,12,1,2,4,tzinfo=TZ)))
        batch,snapshot,_,_,previous=model.call_args.args
        self.assertTrue(any('feature_person.age_band' in change['new_fields']
                            for change in snapshot.changes(batch,previous)))
        cards=self.client.get(base,headers=headers).json()['candidates']
        self.assertIn(('诊断患者性别与年龄段清单','ready'),[(card['name'],card['status']) for card in cards])
        scheduled=self.post(base+'/schedule',{'daily_time':'03:15'})
        self.assertEqual(scheduled['daily_time'],'03:15')

    def test_assistant_uses_previous_work_id_and_delivers_both_steps(self):
        from management.catalog.openalex import SEARCH, DETAIL
        works = [
            {'id': 'https://openalex.org/W101', 'display_name': 'Diabetes study',
             'publication_year': 2026, 'publication_date': '2026-02-01',
             'authorships': [{'author': {'id': 'https://openalex.org/A201', 'display_name': 'Example Author'},
                              'institutions': [{'id': 'https://openalex.org/I301',
                                                'display_name': 'Example University'}]}]},
            {'id': 'https://openalex.org/W102', 'display_name': 'Cardiology study',
             'publication_year': 2025, 'publication_date': '2025-02-01',
             'authorships': [{'author': {'id': 'https://openalex.org/A202', 'display_name': 'Second Author'}}]},
        ]
        with patch.object(self.runtime.openalex, '_request_page', return_value={'results': works}):
            self.runtime.openalex.refresh()

        for keyword, expected_title, expected_author in (
            ('diabetes', 'Diabetes study', 'Example Author'),
            ('cardiology', 'Cardiology study', 'Second Author'),
            ('no matching topic', None, None),
        ):
            with self.subTest(keyword=keyword):
                intent = self.intent(operation='services', entity='', outputs=[], filters=[], order_by=[],
                    selection='records', limit=1, service_steps=[
                        {'id':'s1', 'service_id':SEARCH, 'arguments':[{'name':'keyword','value':keyword},
                         {'name':'limit','value':3}], 'outputs':['title','work_id']},
                        {'id':'s2', 'service_id':DETAIL,
                         'arguments':[{'name':'identifier','from_step':'s1','column':'work_id','row':0}],
                         'outputs':['title','author_name','institution_name']},
                    ])
                with patch('management.intake.semantic_query.interpret', return_value=intent):
                    result = self.post('/api/portal/queries',
                        {'text':f'找 OpenAlex {keyword} 论文和第一篇的作者机构','auto_execute':True})
                flow = result['flow']
                self.assertEqual(flow['state'], 'waiting_manual_spec_confirmation')
                self.assertNotIn('job_id',flow)
                self.assertEqual(flow['query_mode'], 'assistant_service')
                self.assertEqual(flow['assistant_plan']['steps'][1]['depends_on'], ['s1'])
                url = '/api/portal/queries/' + flow['id']
                flow = self.post(url+'/execute',{'expected_version':flow['version'],'confirmed':True})['flow']
                job = self.e.run(self.e.store.require('job', flow['job_id']))
                self.assertEqual(job['state'], 'success', job.get('error'))
                url = '/api/portal/queries/' + flow['id']
                done = self.client.get(url, headers={'X-Demo-Role':'platform'}).json()['flow']
                self.assertEqual(done['state'], 'query_completed')
                result = self.post(url + '/result', {})['result']
                self.assertEqual(result['columns'][0], 'result_section')
                self.assertEqual([entry['step_id'] for entry in done['execution_evidence']], ['s1','s2'])
                rows = [dict(zip(result['columns'], row)) for row in result['rows']]
                if expected_title is None:
                    self.assertEqual(rows, [])
                    self.assertEqual(job['nodes']['s2']['status'], 'skipped')
                else:
                    self.assertEqual([row['title'] for row in rows], [expected_title,expected_title])
                    self.assertEqual(rows[1]['author_name'], expected_author)

        with patch('management.intake.semantic_query.interpret', return_value=intent):
            ready = self.post('/api/portal/queries', {'text':'预览 OpenAlex 论文查询'})['flow']
            tool = self.m.store.require('service', SEARCH)
            adjusted = self.m.store.save('service', SEARCH, {**tool, 'quality_commitment':'更新测试说明'},
                                         tool['version'], 'demo-platform', '测试服务版本变更')
            url = '/api/portal/queries/' + ready['id']
            old = self.client.post(url + '/execute', headers={'X-Demo-Role':'platform'}, json={
                'expected_version':ready['version'], 'confirmed':True,
            })
            self.assertEqual(old.status_code, 409)
            stale = self.client.get(url, headers={'X-Demo-Role':'platform'}).json()['flow']
            self.assertEqual(stale['state'], 'attention')
            retried = self.post(url + '/retry-understanding', {'expected_version':stale['version'],'auto_execute':True})['flow']
            self.assertEqual(retried['state'], 'waiting_manual_spec_confirmation')
            self.assertNotIn('job_id',retried)
            self.assertEqual(retried['service_versions'][SEARCH], adjusted['version'])

    def test_removed_openalex_tables_disable_dependent_services_and_stay_out_of_sync(self):
        from management.catalog.openalex import DETAIL, SEARCH, STATS

        connector = self.runtime.openalex
        headers = {'X-Demo-Role':'platform'}
        base = '/api/management/data-sources'
        table_path = base+'/openalex/tables'
        work = {'id':'https://openalex.org/W101', 'display_name':'First fixture',
                'publication_year':2026, 'publication_date':'2026-02-01', 'cited_by_count':7}
        with patch.object(connector, '_request_page', return_value={'results':[work]}):
            connector.refresh()
        self.assertEqual(connector.invoke(SEARCH, {})['count'], 1)
        self.assertEqual(connector.invoke(STATS, {})['items'][0]['citation_count'], 7)
        listed = self.client.get(table_path,headers=headers)
        self.assertEqual(listed.status_code, 200, listed.text)
        topics = next(table for table in listed.json()['items'] if table['name'] == 'openalex_topics')
        removed = self.client.request('DELETE',table_path+'/'+topics['id'],headers=headers,
                                      json={'expected_version':topics['version']})
        self.assertEqual(removed.status_code, 200, removed.text)
        for service, params in [(SEARCH, {}), (DETAIL, {'identifier':'W101'})]:
            with self.assertRaises(DomainError) as blocked:
                connector.invoke(service, params)
            self.assertEqual(blocked.exception.status, 409)
        services = self.client.get('/api/portal/services',headers=headers)
        self.assertEqual(services.status_code, 200, services.text)
        tools = {tool['id'] for tool in services.json()['query_tools']}
        self.assertNotIn(SEARCH, tools)
        self.assertIn(STATS, tools)

        updated = {**work, 'cited_by_count':12}
        with patch.object(connector, '_request_page', return_value={'results':[updated]}):
            connector.refresh()
        self.assertEqual(connector.invoke(STATS, {})['items'][0]['citation_count'], 12)
        self.assertNotIn('openalex_topics', connector.status()['logical_tables'])
        self.assertNotIn('openalex_topics', {table['name'] for table in self.client.get(table_path,headers=headers).json()['items']})

        source = next(item for item in self.client.get(base,headers=headers).json()['items'] if item['id'] == 'openalex')
        removed = self.client.request('DELETE',base+'/openalex',headers=headers,json={'expected_version':source['version']})
        self.assertEqual(removed.status_code, 200, removed.text)
        with patch.object(connector, '_request_page') as fetch:
            self.assertEqual(connector.refresh(), 0)
            fetch.assert_not_called()
        with self.assertRaises(DomainError) as blocked:
            connector.invoke(STATS, {})
        self.assertEqual(blocked.exception.status, 409)
        self.assertEqual(connector.status()['state'], 'removed')
        with closing(SQLiteSource(connector.path).connection()) as db:
            self.assertEqual(db.execute('SELECT cited_by_count FROM openalex_works').fetchall(), [(12,)])

    def test_openalex_yearly_service_normalizes_model_arguments(self):
        from management.catalog.openalex import SEARCH, STATS

        works=[{'id':f'https://openalex.org/W{year}','display_name':'Test paper',
                'publication_year':year,'publication_date':f'{year}-02-01','cited_by_count':citations}
               for year,citations in ((2025,3),(2026,7))]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        cards={card['id']:card for card in self.client.get('/api/portal/services',
            headers={'X-Demo-Role':'platform'}).json()['services']}
        self.assertEqual(cards[SEARCH]['kind'],'query')
        self.assertEqual(cards[STATS]['kind'],'analysis')
        self.assertTrue(cards[STATS]['runnable'])
        self.assertTrue({'fn.age','fn.date_range','fn.abnormal','model.summary','model.lab','model.risk'}.isdisjoint(cards))

        for wording,value,params,expected in (
            ('统计 OpenAlex 当前同步范围内各发表年份的文献数和引用次数。','',{},
             [[2026,1,7],[2025,1,3]]),
            ('统计 OpenAlex 当前同步范围内各发表年份的文献数和引用次数。',2026,{},
             [[2026,1,7],[2025,1,3]]),
            ('只统计 ２０２５ 年发表的文献数和引用次数。',' ２０２５年 ',{'publication_year':2025},
             [[2025,1,3]]),
        ):
            with self.subTest(wording=wording,value=value):
                intent={'summary':'统计文献数和引用次数','questions':[],
                        'operation':'services','service_steps':[{'id':'stats','service_id':'SVC-OPENAlex-STATS',
                        'arguments':[{'name':'publication_year','value':value}],
                        'outputs':['publication_year','work_count','citation_count']}]}
                with patch('management.intake.semantic_query.interpret',return_value=intent):
                    flow=self.post('/api/portal/queries',{'text':wording,'service_id':STATS})['flow']
                self.assertEqual(flow['state'],'waiting_manual_spec_confirmation',flow.get('query_error'))
                self.assertEqual(flow['assistant_plan']['steps'][0]['parameters'],params)
                self.assertEqual(self.run_analysis(flow)['rows'],expected)
        for bounds, expected in (
            ({'publication_year_start':2024,'publication_year_end':2025}, [[2025,1,3]]),
            ({'publication_year_start':2026}, [[2026,1,7]]),
            ({'publication_year_end':2024}, []),
        ):
            with self.subTest(bounds=bounds):
                with patch('management.intake.semantic_query.interpret',return_value=intent):
                    flow=self.post('/api/portal/queries',{'text':'统计发表年份范围内的文献数',
                        'service_id':STATS,'template_parameters':bounds})['flow']
                self.assertEqual(flow['assistant_plan']['steps'][0]['parameters'], bounds)
                self.assertEqual(self.run_analysis(flow)['rows'], expected)
                searched=self.runtime.openalex.invoke(SEARCH,{**bounds,'limit':20})
                self.assertEqual(len(searched['items']),len(expected))
        intent['service_steps'][0]['arguments'][0]['value']=''
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            stopped=self.post('/api/portal/queries',{'text':'统计 2024 年到 2026 年的文献数','service_id':STATS})['flow']
        self.assertIn('年份区间',stopped['query_error'])
        self.assertIsNone(stopped.get('job_id'))

    def test_service_model_formatting_preserves_zero_false_and_named_constraints(self):
        from execution.service_tools import coverage_descriptor, tool_descriptor
        from management.catalog.openalex import SEARCH
        from management.intake.assistant_services import normalize_service_args

        schema=tool_descriptor(SEARCH)['parameters']
        self.assertEqual(normalize_service_args({'keyword':'COVID 2019-nCoV','limit':'５',
            'open_access':'false','topic':''},{},schema,'查 COVID 2019-nCoV 文献'),{
            'keyword':'COVID 2019-nCoV','limit':5,'open_access':False})
        self.assertEqual(normalize_service_args({'limit':0},{},schema,'检索文献'),{'limit':0})
        with self.assertRaisesRegex(DomainError,'保留需求中指定的发表年份'):
            normalize_service_args({'publication_year':''},{},schema,'检索 2025 年发表的文献')
        with self.assertRaisesRegex(DomainError,'年份区间'):
            normalize_service_args({'publication_year':2026},{},schema,'查 2024-2026 的文献')
        self.assertEqual(normalize_service_args({'start_date':'２０２６年１月２日'},{},
            coverage_descriptor()['parameters'],'统计 2026年1月2日之后的检验'),{'start_date':'2026-01-02'})

    def test_mixed_service_and_query_plan_retries_with_a_single_contract(self):
        from management.catalog.openalex import SEARCH,DETAIL

        works=[{'id':'https://openalex.org/W2027','display_name':'Diabetes study',
                'publication_year':2027,'publication_date':'2027-01-01',
                'authorships':[{'author':{'id':'https://openalex.org/A1','display_name':'Test author'},
                'institutions':[{'id':'https://openalex.org/I1','display_name':'Test institute'}]}]}]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        text='在 OpenAlex 查 5 篇糖尿病论文，再看第一篇的作者和机构'
        service={'summary':text,'operation':'services','questions':[],'service_steps':[
            {'id':'search','service_id':SEARCH,'arguments':[{'name':'keyword','value':'diabetes'},
             {'name':'limit','value':5}],'outputs':['title']},
            {'id':'detail','service_id':DETAIL,'arguments':[{'name':'identifier','from_step':'search',
             'column':'work_id','row':0}],'outputs':['author_name','institution_name']}]}
        mixed={**service,'entity':'openalex_works','outputs':['openalex_works.title']}
        with patch('management.intake.semantic_query.interpret',side_effect=[mixed,service]) as model:
            flow=self.post('/api/portal/queries',{'text':text,'auto_execute':True})['flow']
        self.assertEqual(model.call_args.args[:2],(text,[]))
        self.assertEqual(model.call_args.kwargs['force_route'],'services')
        self.assertEqual(model.call_args.kwargs['previous_proposal']['outputs'],['openalex_works.title'])
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(flow.get('job_id'))
        self.assertEqual(flow['assistant_plan']['steps'][1]['bindings']['identifier'],
                         {'node':'search','column':'work_id','row':0})
        result=self.run_analysis(flow)
        self.assertEqual([row[result['columns'].index('institution_name')] for row in result['rows']],
                         [None,'Test institute'])

        with patch('management.intake.semantic_query.interpret',return_value=mixed):
            ambiguous=self.post('/api/portal/queries',{'text':text,'auto_execute':True})['flow']
        self.assertEqual(ambiguous['state'],'awaiting_chain_confirmation')
        self.assertFalse(ambiguous.get('job_id'))
        binding=ambiguous['field_bindings'][0]
        self.assertEqual([option['id'] for option in binding['options']],['route-mode-services','route-mode-query'])
        with patch('management.intake.semantic_query.interpret',return_value=service) as model:
            chosen=self.post('/api/portal/queries/'+ambiguous['id']+'/clarify',{'expected_version':ambiguous['version'],
                'auto_execute':True,'answers':[{'intent_id':binding['intent_id'],'option_id':'route-mode-services'}]})['flow']
        self.assertEqual(model.call_args.kwargs['force_route'],'services')
        self.assertEqual(chosen['state'],'waiting_manual_spec_confirmation')

        directory=self.intent(operation='query')
        with patch('management.intake.semantic_query.interpret',
                   side_effect=[{**directory,'service_steps':service['service_steps']},directory]) as model:
            directory_flow=self.post('/api/portal/queries',{'text':'查A组数值','auto_execute':True})['flow']
        self.assertEqual(model.call_args.kwargs['force_route'],'query')
        self.assertNotIn('tools',model.call_args.kwargs)
        self.assertEqual(directory_flow['state'],'waiting_manual_spec_confirmation')

    def test_clear_query_waits_for_explicit_confirmation_even_from_an_old_client(self):
        intent = self.intent(operation='query', service_steps=[])
        with patch('management.intake.semantic_query.interpret', return_value=intent):
            reply = self.post('/api/portal/queries', {'text':'查询 A 组数值','auto_execute':True})
        flow = reply['flow']
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        url = '/api/portal/queries/' + flow['id']
        unconfirmed = self.client.post(url+'/execute',json={'expected_version':flow['version']},
                                       headers={'X-Demo-Role':'platform'})
        self.assertEqual(unconfirmed.status_code,422)
        self.assertFalse(self.e.store.list('job'))
        self.assertFalse(self.e.store.list('grant'))
        self.assertEqual(self.run_analysis(flow)['rows'],[[2.0],[1.0]])

    def test_result_workbook_can_be_downloaded_without_login_until_revoked(self):
        from datetime import timedelta
        from io import BytesIO
        from urllib.parse import urlsplit

        from fastapi.testclient import TestClient
        from openpyxl import load_workbook
        from management.catalog.openalex import SEARCH

        works=[{'id':'https://openalex.org/W101','display_name':'=1+1',
                'publication_year':2026,'publication_date':'2026-02-01'}]
        with patch.object(self.runtime.openalex,'_request_page',return_value={'results':works}):
            self.runtime.openalex.refresh()
        accounts=self.app.state.accounts
        username='workbook_test'
        password='Test-Workbook-2026!'
        accounts.register_account(username,password,'Result workbook test')
        accounts.update_account(username,level=2)
        token,_=accounts.authenticate(username,password)
        owner=TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token})
        guest=TestClient(self.app,client=('192.168.1.24',20002))
        self.addCleanup(owner.close)
        self.addCleanup(guest.close)

        intent=self.intent(operation='services',entity='',outputs=[],filters=[],order_by=[],limit=1,
            selection='records',service_steps=[{'id':'search','service_id':SEARCH,
                'arguments':[],'outputs':['title']}])
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            response=owner.post('/api/portal/queries',json={'text':'在 OpenAlex 查标题','auto_execute':True})
        self.assertEqual(response.status_code,200,response.text)
        flow=response.json()['flow']
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        url='/api/portal/queries/'+flow['id']
        confirmed=owner.post(url+'/execute',json={'expected_version':flow['version'],'confirmed':True})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        flow=confirmed.json()['flow']
        job=self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        url='/api/portal/queries/'+flow['id']
        self.assertEqual(owner.get(url).json()['flow']['state'],'query_completed')
        delivery=owner.post(url+'/result',json={}).json()
        self.assertTrue(delivery['can_download'] and delivery['can_share'])
        issued=owner.post('/api/portal/data-access/issue',json={'flow':flow['id'],
            'delivery':delivery['delivery_id'],'mode':'read','calls':1})
        self.assertEqual(issued.status_code,200,issued.text)
        with TestClient(self.app,client=('127.0.0.1',21001)) as caller:
            auth={'Authorization':'Bearer '+issued.json()['token']}
            response=caller.post('/data-access/v1/use',json={},headers=auth)
            self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(response.json()['rows'],delivery['result']['rows'])
            self.assertEqual(caller.post('/data-access/v1/use',json={},headers=auth).status_code,403)
        expected={'delivery_id':delivery['delivery_id']}
        self.assertEqual(guest.get(url+'/download',params=expected).status_code,401)
        attached=owner.get(url+'/download',params=expected)
        self.assertEqual(attached.status_code,200,attached.text if attached.status_code!=200 else '')
        with patch('api.result_downloads._lan_ipv4', return_value='192.168.1.23'):
            link=owner.post(url+'/download-link',json=expected,
                            headers={'host':'127.0.0.1:8321'})
        self.assertEqual(link.status_code,200,link.text)
        self.assertTrue(link.json()['url'].startswith('http://192.168.1.23:8321/downloads/query-results/'))
        path=urlsplit(link.json()['url']).path
        opened=guest.get(path,follow_redirects=False)
        self.assertEqual(opened.status_code,200,opened.text if opened.status_code!=200 else '')
        self.assertIn('attachment;',opened.headers['Content-Disposition'])
        self.assertIn('no-store',opened.headers['Cache-Control'])
        for response in (attached,opened):
            with closing(load_workbook(BytesIO(response.content),read_only=True)) as workbook:
                self.assertEqual(workbook.active['A2'].value,'=1+1')
                self.assertEqual(workbook.active['A2'].data_type,'s')
        with patch('execution.result_downloads.LINK_LIFETIME',timedelta(seconds=-1)):
            expired=owner.post(url+'/download-link',json=expected).json()['url']
        self.assertEqual(guest.get(urlsplit(expired).path).status_code,404)
        self.e.security.revoke(flow['grant_id'],username)
        self.assertEqual(guest.get(path).status_code,404)

    def test_catalog_workbook_qr_requires_login_and_own_delivery(self):
        from io import BytesIO
        from fastapi.testclient import TestClient
        from openpyxl import load_workbook

        accounts=self.app.state.accounts

        def login(username):
            password='Fixture-Workbook-2026!'
            accounts.register_account(username,password,'Workbook permissions test')
            accounts.update_account(username,level=4)
            token,_=accounts.authenticate(username,password)
            session=TestClient(self.app,client=('127.0.0.1',20001),cookies={'mf_session':token})
            self.addCleanup(session.close)
            return session

        owner=login('workbook_owner')
        other=login('workbook_other')
        guest=TestClient(self.app,client=('192.168.1.24',20002))
        self.addCleanup(guest.close)
        self._install_coverage_demo()
        for sql, standard_export in (
            ("SELECT value FROM observations WHERE cohort = 'A'", True),
            ("SELECT patient_id, dept FROM visit WHERE visit_id = 1", False),
        ):
            with self.subTest(standard_export=standard_export):
                preview=owner.post('/api/portal/professional',json={'sql':sql,'confirmed':True})
                self.assertEqual(preview.status_code,200,preview.text)
                flow=preview.json()['flow']
                url='/api/portal/queries/'+flow['id']
                started=owner.post(url+'/execute',json={'confirmed':True,'expected_version':flow['version']})
                self.assertEqual(started.status_code,200,started.text)
                job=self.e.run(self.e.store.require('job',started.json()['job']['id']))
                self.assertEqual(job['state'],'success',job.get('error'))
                self.assertEqual(owner.get(url).json()['flow']['state'],'query_completed')
                delivery=owner.post(url+'/result',json={}).json()
                self.assertEqual(delivery['can_download'],standard_export)
                self.assertTrue(delivery['can_qr_download'])
                self.assertFalse(delivery['can_share'])

                params={'delivery_id':delivery['delivery_id']}
                self.assertEqual(owner.post(url+'/download-link',json=params).status_code,403)
                request={**params,'requires_login':True}
                self.assertEqual(other.post(url+'/download-link',json=request).status_code,403)
                link=owner.post(url+'/download-link',json=request)
                self.assertEqual(link.status_code,200,link.text)
                self.assertTrue(link.json()['requires_login'])
                path=link.json()['url']
                self.assertTrue(path.startswith('/downloads/query-results/'))
                scanned=guest.get(path,follow_redirects=False)
                self.assertEqual(scanned.status_code,303)
                self.assertTrue(scanned.headers['location'].startswith('/user/login?return='))
                self.assertEqual(other.get(path).status_code,403)
                file=owner.get(path)
                self.assertEqual(file.status_code,200)
                self.assertIn('spreadsheetml.sheet',file.headers['content-type'])
                with closing(load_workbook(BytesIO(file.content),read_only=True)) as workbook:
                    rows=list(workbook.active.values)
                    self.assertEqual([list(row) for row in rows[1:]],delivery['result']['rows'])
                self.assertTrue(any(run.get('task_scope')=='qr_workbook_download'
                                    and run.get('delivery_id')==delivery['delivery_id']
                                    for run in self.runtime.management.evidence.list()))
                self.assertEqual(owner.get(url+'/download',params=params).status_code,200 if standard_export else 403)
                self.e.security.revoke(started.json()['flow']['grant_id'],'workbook_owner')
                self.assertEqual(owner.get(path).status_code,404)

    def test_download_origin_uses_lan_for_loopback_and_keeps_configured_origin(self):
        from starlette.requests import Request
        from api.result_downloads import _download_origin, _lan_ipv4

        def request(host):
            return Request({'type':'http','scheme':'http','path':'/','query_string':b'',
                            'headers':[(b'host',host.encode())],'server':('127.0.0.1',8321)})
        with patch('api.result_downloads._lan_ipv4',return_value='10.20.12.21'):
            for host in ('localhost:8321','127.0.0.1:8321','[::1]:8321'):
                self.assertEqual(_download_origin(request(host),''),
                                 'http://10.20.12.21:8321')
            self.assertEqual(_download_origin(request('10.20.12.21:8321'),''),'')
            self.assertEqual(_download_origin(request('localhost:8321'),'https://example.org'),
                             'https://example.org')
        with patch('api.result_downloads.socket.socket',side_effect=OSError), patch(
                'api.result_downloads.socket.gethostbyname_ex',return_value=('pc',[],['127.0.0.1'])):
            with self.assertRaisesRegex(DomainError,'局域网地址'):
                _lan_ipv4()

    def test_assistant_honors_preview_requested_in_clarification(self):
        waiting = self.ask(self.intent(questions=['要查询哪一组？']), text='帮我查这一组的数值')
        intent = self.intent(operation='query', service_steps=[])
        with patch('management.intake.semantic_query.interpret', return_value=intent):
            ready = self.post('/api/portal/queries/' + waiting['id'] + '/clarify', {
                'expected_version': waiting['version'], 'auto_execute': True,
                'answers': [{'intent_id': waiting['field_bindings'][0]['intent_id'], 'answer': 'A 组，先别查'}],
            })['flow']
        self.assertEqual(ready['state'], 'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id', ready)

    def _install_coverage_demo(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.execute('CREATE TABLE visit (visit_id INTEGER PRIMARY KEY, patient_id TEXT, '
                       'diagnosis_code TEXT, admission_time TEXT, dept TEXT)')
            db.executemany('INSERT INTO visit VALUES (?,?,?,?,?)',
                           [(i,f'P{i}','E11.9','2025-06-01 08:00','内科') for i in range(1,13)] +
                           [(13,'P7','E10','2025-06-01 08:00','内科'),
                            (14,'P14','E11','2024-12-31 08:00','内科'),
                            (15,'P15','E11','2025-06-01 08:00','外科')])
        with closing(sqlite3.connect(self.data/'lis.db')) as db, db:
            db.executescript('CREATE TABLE test_order (test_no TEXT PRIMARY KEY, visit_id INTEGER, '
                             'patient_id TEXT, report_time TEXT); CREATE TABLE result (result_id INTEGER PRIMARY KEY, '
                             'test_no TEXT, item_code TEXT, value_num REAL, unit TEXT);')
            orders=[(f'T{i}',i,f'P{i}','2025-06-01 09:00') for i in range(1,7)]
            orders.extend([('T13',13,'P7','2025-06-01 10:00'),('BAD8',8,'P9','2025-06-01 09:00'),
                           ('T1-NEW',1,'P1','2025-06-01 11:00')])
            db.executemany('INSERT INTO test_order VALUES (?,?,?,?)',orders)
            db.executemany('INSERT INTO result (test_no,item_code,value_num,unit) VALUES (?,?,?,?)',
                           [(f'T{i}','HBA1C',float(i+3),'%') for i in range(1,7)] +
                           [('T13','HBA1C',7.2,'%'),('BAD8','HBA1C',8.2,'%'),('T1-NEW','HBA1C',5.0,'%')])
        for source in ('his','lis'):
            self.m.catalog.ingest(source,SQLiteSource(self.data/(source+'.db')).snapshot())
        for field in self.m.catalog.objects(kind='field'):
            if (field['source_id'],field['table'],field['name']) in {
                ('his','visit','admission_time'),('his','visit','dept'),
                ('lis','result','value_num'),('lis','result','unit'),
            }:
                self.m.catalog.annotate(field['id'],{'expected_version':field['version'],
                    'classification':'health'},'demo-platform')
        library=FieldLibrary(self.m.store)
        library.sync()
        for field in library.items():
            if field['status']=='confirmed':
                continue
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'Synthetic research fixture','basis':'Test catalog'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'Fixture reviewed'},
                         'demo-platform',confirm=True)

    def test_isolated_coverage_returns_single_visit_without_identifiers(self):
        from execution.cohort_coverage import run_coverage
        self._install_coverage_demo()
        params = {'diagnosis_prefix':'E11', 'lab_code':'HBA1C', 'department':'外科'}
        result = run_coverage(self.runtime, params, min_group_size=0)
        self.assertEqual(result['rows'][0][1], 1)
        self.assertEqual(result['columns'], ['statistic','value','unit'])
        self.assertNotIn('P15', str(result))
        self.assertIsNone(run_coverage(self.runtime, params, min_group_size=5)['rows'][0][1])

    def test_assistant_coverage_uses_same_visit_and_delivers_aggregate(self):
        from management.catalog.cohort_coverage import COVERAGE_SERVICE, register_coverage_service

        self._install_coverage_demo()
        register_coverage_service(self.runtime)
        reader=self.client.get('/api/portal/services',headers={'X-Demo-Role':'requester'})
        self.assertEqual(reader.status_code,200,reader.text)
        self.assertNotIn(COVERAGE_SERVICE,{service['id'] for service in reader.json()['services']})
        admin={'X-Demo-Role':'platform'}
        options=self.client.get('/api/portal/services',headers=admin).json()['query_tools']
        option=next(tool for tool in options if tool['id']==COVERAGE_SERVICE)
        fields={field['key']:field for field in option['template_fields']}
        for key in ('diagnosis_prefix','department','lab_code'):
            self.assertTrue(fields[key]['allow_custom'])
            self.assertTrue(fields[key]['choices'])
        self.assertEqual(option['required_placeholders'],['【疾病或诊断编码】','【检验项目】'])
        self.assertTrue(all(token in option['template'] for token in option['required_placeholders']))
        self.assertIn('科室',option['input_hint'])
        with patch('management.intake.semantic_query.interpret') as model:
            incomplete=self.client.post('/api/portal/queries',headers=admin,
                json={'text':option['template'].replace('【疾病或诊断编码】','2型糖尿病'),
                      'service_id':COVERAGE_SERVICE,'auto_execute':True})
            self.assertEqual(incomplete.status_code,422)
            self.assertIn('检验项目',incomplete.json()['error'])
            model.assert_not_called()

        arguments=[{'name':key,'value':value} for key,value in {
            'diagnosis_prefix':'E11','lab_code':'HBA1C','start_date':'2025-01-01',
            'end_date':'2025-12-31','department':'内科'}.items()]
        intent=self.intent(operation='services',entity='',outputs=[],filters=[],order_by=[],limit=1,
            selection='records',service_steps=[{'id':'coverage','service_id':COVERAGE_SERVICE,
                'arguments':arguments,'outputs':['statistic','value','unit']}])
        with patch('management.intake.semantic_query.interpret',return_value=intent):
            reply=self.post('/api/portal/queries',{'text':'查2025年内科2型糖尿病就诊的 HbA1c 检验覆盖率',
                'auto_execute':True})
        preview=reply['flow']
        self.assertEqual(preview['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',preview)
        self.assertNotIn('execution_plan_id',preview)
        self.assertEqual(len(preview['assistant_plan']['steps'][0]['method_steps']),4)
        url='/api/portal/queries/'+preview['id']
        invalid=self.client.post(url+'/execute',json={'confirmed':False,'expected_version':preview['version']},
            headers={'X-Demo-Role':'platform'})
        self.assertEqual(invalid.status_code,422)
        flow=self.post(url+'/execute',{'confirmed':True,'expected_version':preview['version']})['flow']
        self.assertEqual(flow['state'],'query_queued')
        plan=self.e.get(flow['execution_plan_id'],flow['execution_plan_version'])
        self.assertEqual(plan['output_mode'],'aggregate')
        self.assertEqual(plan['execution_policy']['min_group_size'],0)
        job=self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        delivered=self.post(url+'/result',{})
        self.assertTrue(all(delivered['checks'].values()))
        result=delivered['result']
        self.assertEqual(result['columns'],['statistic','value','unit'])
        self.assertEqual([row[1] for row in result['rows'][:7]],[12,12,6,6,6,6,50.0])
        self.assertEqual(next(row[1] for row in result['rows'] if '中位数' in row[0]),6.5)

    def test_hba1c_dataset_delivers_complete_authorized_encounters(self):
        from execution.security.output_policy import output_authorization_requirements
        from management.catalog.cohort_coverage import HBA1C_DATASET_SERVICE, register_hba1c_dataset_service

        self._install_coverage_demo()
        register_hba1c_dataset_service(self.runtime)
        validation = self.post('/api/management/services/'+HBA1C_DATASET_SERVICE+'/validate',{})
        self.assertTrue(validation['passed'],validation['checks'])
        self.assertNotIn('rows',validation)
        request = {'text': '生成 2025 年内科就诊的 HbA1c 数据集并绘制分布图', 'service_id': HBA1C_DATASET_SERVICE,
                   'skill': 'auto', 'auto_execute': True,
                   'dataset_parameters': {'start_date':'2025-01-01','end_date':'2025-12-31','department':'内科'}}
        denied = self.client.post('/api/portal/queries',json=request,headers={'X-Demo-Role':'requester'})
        self.assertEqual(denied.status_code,403)
        with patch('management.intake.semantic_query.interpret') as model:
            preview = self.post('/api/portal/queries',request)['flow']
            model.assert_not_called()
        self.assertEqual(preview['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',preview)
        self.assertEqual(preview['requested_service_id'],HBA1C_DATASET_SERVICE)
        self.assertEqual((preview['skill']['id'],preview['skill']['version']),('smart-analysis',1))
        url = '/api/portal/queries/' + preview['id']
        flow = self.post(url+'/execute',{'confirmed':True,'expected_version':preview['version']})['flow']
        plan = self.e.get(flow['execution_plan_id'],flow['execution_plan_version'])
        self.assertEqual(plan['circulation_mode'],'controlled_compute')
        required = output_authorization_requirements(plan)
        self.assertIn('value_num',{item['field_name'] for item in required['health'].values()})
        self.assertFalse(required['identifier'])
        job = self.e.run(self.e.store.require('job',flow['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        delivery = self.post(url+'/result',{})
        result = delivery['result']
        self.assertEqual(result['notice'],'完整数据集')
        self.assertEqual(result['columns'],['admission_time','dept','has_result','value_num','unit'])
        self.assertEqual(len(result['rows']),12)
        self.assertEqual(sum(row[2] for row in result['rows']),6)
        self.assertEqual(result['rows'][0],['2025-06-01','内科',True,5.0,'%'])
        self.assertEqual(result['rows'][7],['2025-06-01','内科',False,None,None])
        chart = next(item for item in delivery['skill_report']['charts'] if item['column']=='value_num')
        self.assertEqual(sum(bucket['count'] for bucket in chart['bins']),6)
        self.assertFalse(delivery['can_download'])
        self.assertFalse(delivery['can_share'])

    def test_hba1c_dataset_refuses_partial_delivery_over_row_budget(self):
        from contracts.execution.constraints import QUERY_MAX_ROWS
        from execution.cohort_coverage import run_hba1c_dataset

        self._install_coverage_demo()
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executemany('INSERT INTO visit VALUES (?,?,?,?,?)',[
                (index,f'X{index}','E11','2025-06-01 08:00','内科')
                for index in range(1000,1000 + QUERY_MAX_ROWS)
            ])
        with self.assertRaisesRegex(DomainError,r'超过 '+str(QUERY_MAX_ROWS)):
            run_hba1c_dataset(self.runtime,{'department':'内科'})

    def test_operations_services_require_review_and_read_the_bound_source(self):
        from management.catalog.operations_statistics import OPERATIONS_RECIPES, register_operations_services
        from platform_core.healthcare_scenarios import SOURCE_FILE, SOURCE_ID, _source

        path = _source(self.data.resolve())
        self.m.catalog.sources.register({'source_id':SOURCE_ID, 'name':'Synthetic operations',
            'connector':'sqlite','path':SOURCE_FILE},'demo-platform')
        self.m.catalog.ingest(SOURCE_ID,SQLiteSource(path).snapshot())
        for item in self.m.catalog.objects(source_id=SOURCE_ID):
            if item['kind']=='field':
                self.m.catalog.annotate(item['id'], {'expected_version':item['version'],
                    'meaning':'Synthetic '+item['name'],'classification':'internal'}, 'demo-platform')
        FieldLibrary(self.m.store).sync()
        register_operations_services(self.runtime)
        from execution.operations_statistics import validate_operations_params, run_operations
        followup = 'SVC-CLINICAL-FOLLOWUP-STATS'
        self.assertEqual(validate_operations_params(followup, {'program':'其他慢病随访'}),
                         {'program':'其他慢病随访'})
        self.assertEqual(run_operations(self.runtime, followup, {'program':'其他慢病随访'},
                                       min_group_size=5)['rows'], [])
        directory=self.client.get('/api/portal/services',headers={'X-Demo-Role':'platform'}).json()
        entries={item['id']:item for item in directory['services']}
        template_options={item['id']:item for item in directory['query_tools']}
        self.assertTrue(OPERATIONS_RECIPES.keys() <= template_options.keys())
        self.assertTrue(all(template_options[sid]['template'] and template_options[sid]['input_hint']
                            and not template_options[sid].get('required_placeholders') for sid in OPERATIONS_RECIPES))
        cohort = 'SVC-CLINICAL-COHORT-STATS'
        fields = {field['key']: field for field in template_options[cohort]['template_fields']}
        self.assertEqual(fields['campus']['enum'], ['中心院区', '东院区', '西院区'])
        self.assertEqual(fields['age_band']['enum'], ['40—49岁', '50—59岁', '60—69岁'])
        # Model output can omit a clicked option. The preview and executed service
        # must both use the selected parameters and count only eligible records.
        intent = self.intent(operation='services', entity='', outputs=[], filters=[], order_by=[],
            service_steps=[{'id':'summary', 'service_id':cohort, 'arguments':[],
                            'outputs':['campus','category','status','count']}])
        for filters, expected in (({}, 342), ({'campus':'东院区'}, 114),
                                  ({'age_band':'50—59岁'}, 114),
                                  ({'campus':'东院区','age_band':'50—59岁'}, 38),
                                  ({'age_min':40,'age_max':59}, 207),
                                  ({'campus':'东院区','age_min':50,'age_max':69}, 83)):
            with self.subTest(filters=filters), patch('management.intake.semantic_query.interpret', return_value=intent):
                preview = self.post('/api/portal/queries', {'text':template_options[cohort]['template'] +
                    ' '.join(map(str, filters.values())), 'service_id':cohort, 'template_parameters':filters})['flow']
                self.assertEqual(preview['assistant_plan']['steps'][0]['parameters'], filters)
                url = '/api/portal/queries/' + preview['id']
                flow = self.post(url+'/execute', {'confirmed':True,'expected_version':preview['version']})['flow']
                job = self.e.run(self.e.store.require('job', flow['job_id']))
                self.assertEqual(job['state'], 'success', job.get('error'))
                self.client.get(url,headers={'X-Demo-Role':'platform'})
                rows = self.post(url+'/result', {})['result']['rows']
                self.assertEqual(sum(row[-1] for row in rows), expected)
                self.assertTrue(all(row[0] == filters.get('campus', row[0]) and
                                    row[1] == filters.get('age_band', row[1]) for row in rows))
        requester={'X-Demo-Role':'requester'}
        selected='SVC-CLINICAL-FOLLOWUP-STATS'
        selector=self.client.get('/api/portal/services',headers=requester).json()['query_tools']
        self.assertNotIn(selected,{item['id'] for item in selector})
        with patch('management.intake.semantic_query.interpret') as model:
            denied=self.client.post('/api/portal/queries',headers=requester,
                json={'text':'统计慢病随访','service_id':selected})
            self.assertEqual(denied.status_code,403)
            model.assert_not_called()
        with patch('management.intake.semantic_query.interpret',return_value=self.intent(operation='query')):
            blocked=self.post('/api/portal/queries',{'text':'统计慢病随访','service_id':selected,
                'auto_execute':True})['flow']
        self.assertEqual(blocked['state'],'attention')
        self.assertEqual(blocked['requested_service_id'],selected)
        self.assertNotIn('job_id',blocked)
        cases=(('SVC-CLINICAL-FOLLOWUP-STATS','program','高血压随访',6,336),
               ('SVC-CLINICAL-COHORT-STATS','project_code','RSP-2026-MET-09',9,270),
               ('SVC-CLINICAL-IMAGING-TIMING','modality','CT',9,252),
               ('SVC-CLINICAL-LAB-QUALITY','lab_category','生化',6,156))
        for sid,key,value,groups,total in cases:
            with self.subTest(service=sid):
                self.assertTrue(entries[sid]['preview_before_execute'])
                params={'start_date':'2026-09-01','end_date':'2026-09-30',key:value}
                intent=self.intent(operation='services',entity='',outputs=[],filters=[],order_by=[],limit=1,
                    selection='records',service_steps=[{'id':'summary','service_id':sid,
                        'arguments':[{'name':k,'value':v} for k,v in params.items()],
                        'outputs':['campus','category','status','count']}])
                if sid==selected:
                    waiting_intent={**intent,'questions':['要统计哪一类随访？'],'service_steps':[]}
                    with patch('management.intake.semantic_query.interpret',return_value=waiting_intent):
                        waiting=self.post('/api/portal/queries',{'text':'统计2026年9月慢病随访进度',
                            'service_id':sid,'auto_execute':True})['flow']
                    self.assertEqual(waiting['requested_service_id'],sid)
                    with patch('management.intake.semantic_query.interpret',return_value=intent) as model:
                        preview=self.post('/api/portal/queries/'+waiting['id']+'/clarify',{
                            'expected_version':waiting['version'],'auto_execute':True,
                            'service_id':'SVC-CLINICAL-LAB-QUALITY',
                            'answers':[{'intent_id':waiting['field_bindings'][0]['intent_id'],'answer':value}],
                        })['flow']
                    self.assertEqual([tool['id'] for tool in model.call_args.kwargs['tools']],[sid])
                    self.assertEqual(preview['requested_service_id'],sid)
                else:
                    with patch('management.intake.semantic_query.interpret',return_value=intent):
                        preview=self.post('/api/portal/queries',{'text':entries[sid]['query_text'],
                            'auto_execute':True})['flow']
                self.assertEqual(preview['state'],'waiting_manual_spec_confirmation')
                self.assertNotIn('job_id',preview)
                self.assertEqual(preview['assistant_plan']['steps'][0]['parameters'],params)
                url='/api/portal/queries/'+preview['id']
                flow=self.post(url+'/execute',{'confirmed':True,'expected_version':preview['version']})['flow']
                job=self.e.run(self.e.store.require('job',flow['job_id']))
                self.assertEqual(job['state'],'success',job.get('error'))
                self.client.get(url,headers={'X-Demo-Role':'platform'})
                delivery=self.post(url+'/result',{})
                self.assertTrue(all(delivery['checks'].values()))
                rows=delivery['result']['rows']
                self.assertEqual(len(rows),groups)
                self.assertEqual(sum(row[-1] for row in rows),total)
                self.assertTrue(all(row[-1]>=5 for row in rows))

    def test_assistant_counts_joined_patients_and_keeps_raw_ids_in_confirmation(self):
        with sqlite3.connect(self.data/'his.db') as db:
            db.executescript("""
            CREATE TABLE patient (patient_id TEXT PRIMARY KEY, gender TEXT);
            CREATE TABLE visit (visit_id INTEGER PRIMARY KEY, patient_id TEXT, dept TEXT);
            INSERT INTO patient VALUES ('P001','女'),('P002','男'),('P003','女');
            INSERT INTO visit VALUES (1,'P001','内科'),(2,'P001','内科'),(3,'P002','内科'),(4,'P003','外科');
            """)
        db.close()
        self.m.catalog.ingest('his', SQLiteSource(self.data/'his.db').snapshot())
        library = FieldLibrary(self.m.store)
        for field in library.items():
            if field['status'] == 'confirmed':
                continue
            obj = self.m.store.require('object', field['id'])
            self.m.catalog.annotate(obj['id'], {
                'expected_version': obj['version'], 'classification': 'health' if obj['name'] == 'dept' else 'public',
            }, 'demo-platform')
            supplied = library.save(field['id'], {'expected_version': field['version'], 'label': field['name'],
                'definition': '自造诊疗测试字段', 'basis': '测试源'}, 'demo-platform')
            library.save(field['id'], {'expected_version': supplied['version'], 'confirmation_note':'测试确认'},
                         'demo-platform', confirm=True)
        intent = self.intent(entity='visit', outputs=[], order_by=[], limit=1, selection='count_people',
            filters=[{'field':'visit.dept','op':'=','value':'内科'},
                     {'field':'patient.gender','op':'=','value':'女'}])
        with patch('management.intake.semantic_query.interpret', return_value=intent):
            result = self.post('/api/portal/queries', {'text':'内科就诊中的女性患者数量，按患者去重','auto_execute':True})
        flow = result['flow']
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',flow)
        self.assertEqual(len(flow['professional_preview']['join_path']), 1)
        url = '/api/portal/queries/' + flow['id']
        flow = self.post(url+'/execute',{'expected_version':flow['version'],'confirmed':True})['flow']
        job = self.e.run(self.e.store.require('job', flow['job_id']))
        self.assertEqual(job['state'], 'success', job.get('error'))
        url = '/api/portal/queries/' + flow['id']
        self.client.get(url, headers={'X-Demo-Role':'platform'})
        self.assertEqual(self.post(url + '/result', {})['result']['rows'], [[1]])
        detail = {**intent, 'selection':'records', 'outputs':['patient.patient_id','visit.dept'], 'limit':20}
        with patch('management.intake.semantic_query.interpret', return_value=detail):
            reply = self.post('/api/portal/queries', {'text':'内科女性患者的原始编号和就诊科室','auto_execute':True})
        self.assertEqual(reply['flow']['state'], 'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id', reply['flow'])

    def test_numeric_comparison_not_lexical(self):
        db=sqlite3.connect(self.data/'his.db')
        db.execute('INSERT INTO observations VALUES (?,?,?)',('A',12,'2026-01-05'));db.commit();db.close()
        intent=self.intent(filters=[{'field':'observations.value','op':'>=','value':3}],limit=10)
        self.assertEqual(self.finish(self.ask(intent)),[[12.0],[4.0],[3.0]])

    def test_collection_range_and_prefix_bind_to_the_source(self):
        intent=self.intent(filters=[
            {'field':'observations.cohort','op':'IN','value':['A','B']},
            {'field':'observations.value','op':'between','value':[2,4]},
            {'field':'observations.observed_at','op':'prefix','value':'2026-01'}],limit=10)
        flow=self.ask(intent)
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertEqual(self.finish(flow),[[4.0],[3.0],[2.0]])

    def test_age_details_use_a_derived_value_and_deduplicate_diagnoses(self):
        db=sqlite3.connect(self.data/'his.db')
        db.executescript("""
        CREATE TABLE patient(patient_id TEXT PRIMARY KEY,birth_date TEXT);
        CREATE TABLE visit(visit_id INTEGER PRIMARY KEY,patient_id TEXT,diagnosis_code TEXT);
        INSERT INTO patient VALUES ('P001','1980-'), ('P002','1984-12-08');
        INSERT INTO visit VALUES (1,'P001','E11.9'),(2,'P001','E11.1'),(3,'P002','I10');
        """)
        db.close()
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            row=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':row['version'],'classification':'internal'},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'模拟医疗字段','basis':'测试源'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'已核对'},'demo-platform',confirm=True)
        flow=self.post('/api/portal/queries',{'text':'得糖尿病的人，他们各自的年龄和编号'})['flow']
        self.assertTrue(flow['field_bindings'][0]['options'][0]['label'].startswith('模拟 HIS'))
        url='/api/portal/queries/'+flow['id']
        flow=self.post(url+'/clarify',{'expected_version':flow['version'],
            'answers':[{'intent_id':'operation-0','option_id':'diabetes_all'}]})['flow']
        self.assertEqual(len(flow['professional_preview']['join_path']),1)
        self.assertTrue(flow['professional_preview']['distinct'])
        running=self.post(url+'/execute',{'expected_version':flow['version'],'confirmed':True})['flow']
        job=self.e.run(self.e.store.require('job',running['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        outputs=self.post(url+'/result',{})['result']['rows']
        self.assertEqual(len(outputs),1)
        patient,age,basis=outputs[0]
        self.assertEqual((patient,basis),('P001','按出生年份估算'))
        self.assertIsInstance(age,int)

    def test_question_preserves_original_request(self):
        f=self.ask(self.intent(questions=['缺少排序时间依据，是否返回全部匹配记录？']))
        self.assertIsNone(f['query_draft'])
        self.assertEqual(f['state'],'awaiting_chain_confirmation')
        with patch('management.intake.semantic_query.interpret',return_value=self.intent()) as model:
            updated=self.post('/api/portal/queries/'+f['id']+'/clarify',{
                'expected_version':f['version'],'answers':[{'intent_id':'operation-0','answer':'保留A组条件，按数值降序'}]})['flow']
        self.assertEqual(updated['id'],f['id'])
        self.assertEqual(updated['demand_id'],f['demand_id'])
        self.assertEqual(f['request_text'],model.call_args.args[0])
        self.assertEqual(model.call_args.kwargs['clarifications'][0]['answer'],'保留A组条件，按数值降序')
        self.assertEqual(self.finish(updated),[[2.0],[1.0]])

    def test_executable_choice_enters_confirmation_without_another_model_call(self):
        candidate=self.intent()
        draft=self.intent(questions=['按哪个时间口径？'],
            choices=[[{'label':'早于 1 月 3 日','intent':candidate}]])
        flow=self.ask(draft)
        option=flow['field_bindings'][0]['options'][0]
        self.assertIn('intent',option)
        with patch('management.intake.semantic_query.interpret',side_effect=AssertionError('口径已确定')):
            ready=self.post('/api/portal/queries/'+flow['id']+'/clarify',{'expected_version':flow['version'],
                'auto_execute':True,
                'answers':[{'intent_id':'operation-0','option_id':option['id']}]})['flow']
        self.assertEqual(ready['state'],'waiting_manual_spec_confirmation')
        self.assertEqual(ready['clarification_answers'][0]['answer'],'早于 1 月 3 日')
        self.assertEqual(ready['semantic_intent']['filters'],candidate['filters'])
        self.assertFalse(self.e.store.list('job'))

    def test_answered_question_is_not_asked_again_even_when_reworded(self):
        flow=self.ask(self.intent(questions=['用哪个口径？'],question_keys=['filter.status']))
        repeated=self.intent(questions=['请确认统计采用哪种状态'],question_keys=['filter.status'])
        with patch('management.intake.semantic_query.interpret',return_value=repeated) as model:
            url='/api/portal/queries/'+flow['id']
            stalled=self.post(url+'/clarify',{'expected_version':flow['version'],
                'answers':[{'intent_id':'operation-0','answer':'已确认的状态'}]})['flow']
        self.assertEqual(model.call_count,2)
        self.assertEqual(stalled['state'],'attention')
        self.assertFalse(stalled['field_bindings'])
        self.assertEqual(stalled['clarification_answers'][0]['answer'],'已确认的状态')
        with patch('management.intake.semantic_query.interpret',return_value=self.intent()) as model:
            ready=self.post(url+'/retry-understanding',{'expected_version':stalled['version'],'auto_execute':True})['flow']
        self.assertEqual(model.call_args.kwargs['clarifications'],stalled['clarification_answers'])
        self.assertEqual(ready['state'],'waiting_manual_spec_confirmation')
        self.assertNotIn('job_id',ready)

    def test_registered_people_counts_can_recover_a_missing_scope(self):
        self.m.catalog.ingest('doris-nju',{'tables':{
            name:{'columns':['cohort','patient_count']} for name in SUMMARY_TABLES}})
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'测试登记人数的筛选范围和汇总字段','basis':'Synthetic test fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'Fixture reviewed'},
                         'demo-platform',confirm=True)
        cases=((DORIS_PEOPLE,[],[]), (DORIS_PEOPLE,['采用哪项登记范围？'],['filter.summary_scope']))
        for table,questions,keys in cases:
            with self.subTest(table=table):
                scopes=SUMMARY_TABLES[table][1]
                intent=self.intent(selection='count_people',entity=table,outputs=[],filters=[],order_by=[],
                    limit=1,questions=questions,question_keys=keys)
                flow=self.ask(intent,'请汇总已登记数据集的去重人员数量')
                self.assertEqual(flow['state'],'awaiting_chain_confirmation')
                binding=flow['field_bindings'][0]
                self.assertEqual([option['id'] for option in binding['options']],[key for key,_ in scopes])
                with patch('management.intake.semantic_query.interpret',side_effect=AssertionError('范围已经选择')):
                    ready=self.post('/api/portal/queries/'+flow['id']+'/clarify',{'expected_version':flow['version'],
                        'answers':[{'intent_id':binding['intent_id'],'option_id':scopes[-1][0]}]})['flow']
                self.assertEqual(ready['state'],'waiting_manual_spec_confirmation')
                self.assertEqual(ready['professional_preview']['filters'][0]['value'],scopes[-1][0])
                unmatched={**intent,'questions':[],'filters':[
                    {'field':table+'.cohort','op':'=','value':'模型未对应的范围'}]}
                recoverable=self.ask(unmatched,'请汇总已登记数据集的去重人员数量')
                self.assertIn('与登记口径未能对应',recoverable['user_guidance'])
                self.assertEqual(recoverable['state'],'awaiting_chain_confirmation')
                self.assertIsNone(recoverable['query_draft'])
                extra={**intent,'questions':[],'filters':[
                    {'field':table+'.cohort','op':'=','value':scopes[0][0]},
                    {'field':'observations.observed_at','op':'>=','value':'2025-01-01'}]}
                blocked=self.ask(extra,'统计 2025 年以来的去重人数')
                self.assertEqual(blocked['state'],'attention')
                self.assertEqual(blocked['field_bindings'],[])
        self.assertFalse(self.e.store.list('job'))

    def test_diagnosis_statistics_share_execution_across_diagnoses_and_metrics(self):
        with closing(sqlite3.connect(self.data/'his.db')) as db, db:
            db.executescript("""
            CREATE TABLE visit (visit_id TEXT PRIMARY KEY, patient_id TEXT, diagnosis_code TEXT, diagnosis_name TEXT);
            INSERT INTO visit VALUES ('1','a','J06.9','急性上呼吸道感染'),
                ('2','a','J06.9','急性上呼吸道感染'), ('3','b','E11.9','2型糖尿病'),
                ('4','c','I10','原发性高血压'), ('5','d','J18.9','肺炎, 未特指');
            """)
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            obj=self.m.store.require('object',field['id'])
            classification='identifier' if field['name']=='patient_id' else 'internal'
            self.m.catalog.annotate(obj['id'],{'expected_version':obj['version'],
                'classification':classification},'demo-platform')
            saved=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'模拟就诊诊断字段','basis':'Synthetic test fixture'},'demo-platform')
            library.save(field['id'],{'expected_version':saved['version'],'confirmation_note':'Fixture reviewed'},
                         'demo-platform',confirm=True)

        services=self.client.get('/api/portal/services',headers={'X-Demo-Role':'platform'}).json()['services']
        self.assertEqual(next(item['name'] for item in services if item['id']=='fn.stats'),'统计服务')
        for question,position,expected in (
            ('感冒的人有多少个',0,0), ('感冒的人有多少个',1,1),
            ('J00–J06 的诊断记录数',0,2), ('糖尿病患者有多少人',0,1),
            ('原发性高血压患者有多少人',0,1), ('ICD-10 J06.9 患者人数',0,1),
            ('诊断名称为“肺炎, 未特指”的去重患者人数',0,1),
        ):
            with self.subTest(question=question,position=position), patch(
                'management.intake.semantic_query.interpret',side_effect=AssertionError('平台已匹配诊断范围')):
                draft=self.post('/api/portal/queries',{'text':question})['flow']
                binding=draft['field_bindings'][0]
                self.assertTrue(binding['options'][0]['recommended'])
                self.assertEqual(binding['decision_key'],'filter.diagnosis_scope')
                selected=self.post('/api/portal/queries/'+draft['id']+'/clarify',{'expected_version':draft['version'],
                    'answers':[{'intent_id':binding['intent_id'],'option_id':binding['options'][position]['id']}]})['flow']
                result=self.run_analysis(selected)
                self.assertEqual(result['rows'],[[expected]])
                self.assertFalse(result.get('suppressed'))

    def test_free_form_planner_cannot_substitute_an_unrelated_diagnosis_summary(self):
        wrong=self.intent(selection='count_people',entity=DIABETES_COUNTS,outputs=[],order_by=[],filters=[],limit=1)
        with patch('management.intake.semantic_query.interpret',return_value=wrong) as model:
            flow=self.post('/api/portal/queries',{'text':'统计去年感冒的去重患者人数'})['flow']
        self.assertEqual(model.call_count,2)
        self.assertEqual(flow['state'],'attention')
        self.assertFalse(flow['field_bindings'])
        self.assertFalse(self.e.store.list('job'))

    def test_diabetes_count_variants_keep_the_scope_and_operation(self):
        catalog=[{'name':DIABETES_COUNTS,'source':'doris-nju',
                  'fields':[{'name':name,'status':'confirmed'} for name in ('cohort','patient_count')]}]
        for text in ('糖尿病的患者有多少人','一共有几个人患有糖尿病？','帮我查一下得糖尿病的病人总人数'):
            with self.subTest(text=text):
                _,options=diabetes_question(text,catalog)
                self.assertEqual([option['id'] for option in options],
                                 ['diabetes_all','diabetes_type2','diabetes_type1'])
        _,options=diabetes_question('Doris 中的２型糖尿病患者有多少位？',catalog)
        self.assertEqual([option['id'] for option in options],['diabetes_type2'])
        for text in ('去年糖尿病的患者有多少人','糖尿病的女性患者有多少人','模拟 HIS 的糖尿病有多少人',
                     '糖尿病患者人数和年龄'):
            with self.subTest(text=text):
                self.assertEqual(diabetes_question(text,catalog),(None,[]))

    def test_follow_up_keeps_distinct_questions_and_prior_choices(self):
        draft=self.intent(questions=['先确认组别。'],question_keys=['filter.group'],choices=[['A 组','B 组']])
        flow=self.ask(draft)
        follow=self.intent(questions=['先确认组别？','再选择日期范围。'],
            question_keys=['filter.group','filter.date'],choices=[['A 组','B 组'],['1 月 3 日之前']])
        url='/api/portal/queries/'+flow['id']
        with patch('management.intake.semantic_query.interpret',return_value=follow):
            revised=self.post(url+'/clarify',{'expected_version':flow['version'],
                'answers':[{'intent_id':'operation-0','option_id':'choice-0'}]})['flow']
        self.assertEqual(revised['clarification_questions'],['再选择日期范围。'])
        self.assertEqual(revised['field_bindings'][0]['options'][0]['label'],'1 月 3 日之前')
        with patch('management.intake.semantic_query.interpret',return_value=self.intent()) as model:
            ready=self.post(url+'/clarify',{'expected_version':revised['version'],
                'answers':[{'intent_id':'operation-0','option_id':'choice-0'}]})['flow']
        self.assertEqual(ready['state'],'waiting_manual_spec_confirmation')
        self.assertEqual([item['answer'] for item in model.call_args.kwargs['clarifications']],['A 组','1 月 3 日之前'])

    def test_finds_intermediate_table_instead_of_asking_for_a_join_key(self):
        db=sqlite3.connect(self.data/'his.db')
        db.executescript("""
        CREATE TABLE example_patient (patient_id TEXT PRIMARY KEY, birth_year INTEGER);
        CREATE TABLE example_visit (encounter_key TEXT PRIMARY KEY, person_key TEXT REFERENCES example_patient(patient_id));
        CREATE TABLE example_diagnosis (code TEXT, encounter_key TEXT REFERENCES example_visit(encounter_key));
        INSERT INTO example_patient VALUES ('known', 1980), ('other', 1990);
        INSERT INTO example_visit VALUES ('first','known'), ('second','other');
        INSERT INTO example_diagnosis VALUES ('E11.9','first'), ('I10','second');
        """)
        db.close()
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        library=FieldLibrary(self.m.store)
        for field in library.items():
            if field['status']=='confirmed':
                continue
            item=self.m.store.require('object',field['id'])
            self.m.catalog.annotate(field['id'],{'expected_version':item['version'],'classification':'internal'},'demo-platform')
            draft=library.save(field['id'],{'expected_version':field['version'],'label':field['name'],
                'definition':'模拟中间表关联','basis':'测试源声明的外键'},'demo-platform')
            library.save(field['id'],{'expected_version':draft['version'],'confirmation_note':'已验证'},'demo-platform',confirm=True)
        intent=self.intent(entity='example_diagnosis',outputs=['example_patient.birth_year'],
            filters=[{'field':'example_diagnosis.code','op':'=','value':'E11.9'}],order_by=[],
            questions=['缺少已确认的患者关联，请提供关联键'])
        flow=self.ask(intent,'查询诊断编码 E11.9 的患者出生年份')
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertFalse(flow['field_bindings'])
        links=flow['professional_preview']['join_path']
        self.assertEqual([(edge['from_table'],edge['to_table']) for edge in links],
            [('example_diagnosis','example_visit'),('example_visit','example_patient')])
        url='/api/portal/queries/'+flow['id']
        submitted=self.post(url+'/execute',{'confirmed':True,'expected_version':flow['version']})['flow']
        job=self.e.run(self.e.store.require('job',submitted['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        self.assertEqual(self.post(url+'/result',{})['result']['rows'],[[1980]])
        db=sqlite3.connect(self.data/'his.db')
        db.execute("INSERT INTO example_diagnosis VALUES ('E11.9','first')")
        db.commit()
        db.close()
        intent={**intent,'selection':'count_people','outputs':[],
                'summary':'统计匹配诊断的去重人数','limit':1}
        flow=self.ask(intent,'诊断编码 E11.9 有多少人？')
        self.assertEqual(flow['state'],'waiting_manual_spec_confirmation')
        self.assertEqual(len(flow['professional_preview']['join_path']),2)
        url='/api/portal/queries/'+flow['id']
        submitted=self.post(url+'/execute',{'confirmed':True,'expected_version':flow['version']})['flow']
        job=self.e.run(self.e.store.require('job',submitted['job_id']))
        self.assertEqual(job['state'],'success',job.get('error'))
        self.client.get(url,headers={'X-Demo-Role':'platform'})
        self.assertEqual(self.post(url+'/result',{})['result']['rows'],[[1]])

    def test_unsupported_operation_never_dropped(self):
        f=self.ask(self.intent(filters=[{'field':'observations.value','op':'OR','value':2}]))
        self.assertIsNone(f['query_draft'])
        self.assertTrue(f['clarification_questions'])
        self.assertFalse(self.e.store.list('job'))

    def test_unknown_fields_are_not_executable(self):
        with self.assertRaises(DomainError):
            compile_intent(self.intent(outputs=['observations.invented']),self.m.store)

    def test_filter_value_cannot_inject_sql(self):
        f=self.ask(self.intent(filters=[{'field':'observations.cohort','op':'=',
                                      'value':"A' OR 1=1 --"}]))
        self.assertEqual(self.finish(f),[])

    def test_latest_cannot_sort_by_value_instead_of_time(self):
        f=self.ask(self.intent(selection='latest',summary='查询最近两条记录'))
        self.assertIsNone(f['query_draft'])
        self.assertIn('时间依据',f['clarification_questions'][0])

    def test_latest_uses_record_time_and_returns_fewer_when_needed(self):
        f=self.ask(self.intent(selection='latest',summary='查询B组最近两条记录',
            filters=[{'field':'observations.cohort','op':'=','value':'B'}],
            order_by=[{'field':'observations.observed_at','direction':'desc'}]))
        self.assertEqual(self.finish(f),[[4.0]])

    def test_old_draft_recent_summary_also_checks_time(self):
        with self.assertRaises(DomainError):
            compile_intent(self.intent(summary='查询最近两条记录'),self.m.store)

    def test_reversed_comparison_sql(self):
        result=self.post('/api/portal/professional/preview',{
            'sql':'SELECT value FROM observations WHERE 2 < value ORDER BY value DESC LIMIT 10'})
        self.assertEqual(result['filters'][0]['op'],'>')

    def test_male_born_before_1995_patient_list(self):
        db=sqlite3.connect(self.data/'his.db')
        db.execute('CREATE TABLE patient (patient_id TEXT, gender TEXT, birth_date TEXT)')
        db.executemany('INSERT INTO patient VALUES (?,?,?)',[
            ('P1','男','1994-12-31'),('P2','男','1995-01-01'),
            ('P3','女','1990-01-01'),('P4','男',None),('P5','男','1980-05-06')])
        db.commit();db.close()
        self.m.catalog.ingest('his',SQLiteSource(self.data/'his.db').snapshot())
        for f in self.m.catalog.objects(kind='field'):
            if f.get('table')=='patient':
                self.m.catalog.annotate(f['id'],{'expected_version':f['version'],
                    'classification':'identifier' if f['name']=='patient_id' else 'public'},'demo-platform')
        library=FieldLibrary(self.m.store);library.sync()
        for f in library.items():
            if f['status']=='confirmed':continue
            saved=library.save(f['id'],{'expected_version':f['version'],'label':f['name'],
                'definition':'Synthetic patient '+f['name'],'basis':'Fixture'},'demo-platform')
            library.save(f['id'],{'expected_version':saved['version'],'confirmation_note':'Reviewed'},'demo-platform',confirm=True)
        intent=self.intent(entity='patient',outputs=['patient.patient_id','patient.gender','patient.birth_date'],
            filters=[{'field':'patient.gender','op':'=','value':'男'},
                     {'field':'patient.birth_date','op':'<','value':'1995-01-01'}],
            order_by=[{'field':'patient.birth_date','direction':'asc'}],limit=200)
        f=self.ask(intent,'查询性别为男，出生日期在1995年之前的人')
        self.assertEqual(self.finish(f),[['P5','男','1980-05-06'],['P1','男','1994-12-31']])
