"""Versioned metadata and impact graph; no raw patient records returned."""
from collections import deque
from management.store import DomainError, new_id


SOURCE_SCOPE = 'source_catalog_scope'


def source_removed(store, source_id):
    return bool((store.get(SOURCE_SCOPE, source_id) or {}).get('removed'))


def hidden_tables(store, source_id):
    scope = store.get(SOURCE_SCOPE, source_id) or {}
    registration = store.get('source', source_id) or {}
    return set(scope.get('hidden_tables') or ()) | set(registration.get('hidden_tables') or ())


def field_rename_compatible(prior, current):
    if not prior or prior['version'] not in current.get('rename_compatible_versions', ()):
        return False
    keys = ('id', 'kind', 'table', 'source_id', 'parent_id', 'status', 'classification', 'constraints')
    return (all(prior.get(key)==current.get(key) for key in keys)
            and {**prior['structure'], 'name':current['name']} == current['structure'])


class Catalog:
    def __init__(self, store):
        self.store = store
        self.sources = None
        self.doris = None
        self.connected = None
        self.join_review = None
        self.field_changes = None
        from management.catalog.source_changes import SourceChanges
        self.source_changes = SourceChanges(self)

    def objects(self, **filters):
        rows = self.store.list('object', filters.get('at'))
        for key in ('source_id','kind','domain','owner','status'):
            if filters.get(key):
                rows = [r for r in rows if r.get(key)==filters[key]]
        q = str(filters.get('q','')).lower()
        return [r for r in rows if not q or q in (r.get('name','')+' '+r.get('meaning','')).lower()]

    def source_removed(self, source_id):
        return source_removed(self.store, source_id)

    def hidden_tables(self, source_id):
        return hidden_tables(self.store, source_id)

    def visible_source_tables(self, source_id, tables):
        if self.source_removed(source_id):
            return {}
        hidden = self.hidden_tables(source_id)
        return {name: info for name, info in tables.items() if name not in hidden}

    def ingest(self, source_id, snapshot, *, field_renames=None, update_labels=False):
        with self.store.atomic():
            if self.source_removed(source_id):
                return []
            registration=self.store.get('source',source_id) or {}
            if source_id in ('his','lis','pacs','iot') or registration.get('connector')=='sqlite':
                from management.catalog.derived_fields import with_derived_age
                snapshot=with_derived_age(snapshot)
            existing = [r for r in self.store.list('object') if r.get('source_id')==source_id]
            index = {(r['kind'],r.get('table'),r['name']): r for r in existing}
            renames = field_renames or {}
            renamed_fields = {}
            seen = set(); changes = []; published_tables=[]
            for table, info in self.visible_source_tables(source_id, snapshot.get('tables', {})).items():
                old_names = {new:old for old,new in renames.get(table, {}).items()}
                table_structure = {'columns': info.get('columns',[]), 'foreign_keys':info.get('foreign_keys',[])}
                for key in ('physical_name', 'remote_binding'):
                    if key in info:
                        table_structure[key] = info[key]
                items = [('table',table, table_structure)]
                details = info.get('column_details') or [{'name':c,'type':'unknown'} for c in info.get('columns',[])]
                items += [('field',c['name'],c) for c in details]
                parent = None
                for kind,name,structure in items:
                    key=(kind,table,name); old=index.get(key)
                    renamed = None
                    if kind == 'field' and name in old_names and (not old or old['status'] != 'active'):
                        prior = index.get(('field', table, old_names[name]))
                        if prior and prior['status'] == 'active':
                            old = renamed = prior
                    oid=old['id'] if old else new_id('OBJ')
                    seen.add(oid)
                    data={**(old or {}),'source_id':source_id,'kind':kind,'table':table,'name':name,
                          'structure':structure,'status':'active','parent_id':parent if kind=='field' else None,
                          'meaning':(old or {}).get('meaning',(info.get('logical_label') if kind=='table' else None)
                                                    or structure.get('comment') or structure.get('physical_name','')),
                          'domain':(old or {}).get('domain',snapshot.get('domain','医疗演示')),
                          'owner':(old or {}).get('owner','待指定'),'constraints':(old or {}).get('constraints',{}),
                          'classification':(old or {}).get('classification','待确认')}
                    if kind == 'table' and update_labels and info.get('logical_label'):
                        data['meaning'] = info['logical_label']
                    # Volatile row counts are scan facts, not immutable structural versions.
                    changed=not old or any(data.get(k)!=old.get(k) for k in ('name','meaning','structure','status','parent_id'))
                    if changed:
                        compatible = bool(renamed and {**renamed['structure'], 'name':name} == structure)
                        if compatible:
                            data['rename_compatible_versions'] = [*renamed.get('rename_compatible_versions', []),
                                                                  renamed['version']]
                        elif kind == 'field':
                            data.pop('rename_compatible_versions', None)
                        obj=self.store.save('object',oid,data,old['version'] if old else 0,
                                            reason='字段改名' if renamed else '结构发现' if not old else '结构变更')
                        if compatible:
                            renamed_fields[oid] = (renamed, obj)
                        old_structure = old.get('structure') if old else None
                        if kind == 'table' and old_structure and old['status'] == 'active':
                            old_structure = {**old_structure,
                                'columns':[renames.get(table, {}).get(column, column)
                                           for column in old_structure.get('columns', [])],
                                'foreign_keys':[{
                                    **fk, 'from':renames.get(table, {}).get(fk['from'], fk['from']),
                                    'to':renames.get(fk['table'], {}).get(fk['to'], fk['to']),
                                } for fk in old_structure.get('foreign_keys', [])]}
                        change_type = ('renamed' if compatible or (kind=='table' and old and old['status']=='active'
                                       and old_structure==structure) else
                                       'created' if not old else 'changed')
                        changes.append({'id':oid,'type':change_type,'version':obj['version']})
                    if kind=='table':
                        parent=oid
                        if not old or old.get('status')!='active':
                            published_tables.append(oid)
            changes.extend(self._retire_objects((obj for obj in existing if obj['id'] not in seen),
                                                'system', '源对象删除'))
            self._review_mappings([change for change in changes if change['type']!='renamed'])
            self._rebind_renamed_fields(renamed_fields)
            from management.catalog.field_library import FieldLibrary
            FieldLibrary(self.store).sync()
            if source_id=='his' and self.store.environment=='demo':
                from management.catalog.derived_fields import confirm_synthetic_ages
                confirm_synthetic_ages(self.store)
            if self.join_review and published_tables:
                self.join_review.published(published_tables)
            return changes

    def _rebind_renamed_fields(self, renamed_fields):
        if not renamed_fields:
            return
        from management.catalog.field_library import signature

        definitions = {}
        for oid, (prior, field) in renamed_fields.items():
            old = self.store.get('field_definition', oid)
            if not old or old['source_signature'] != signature(prior):
                continue
            label = field['name'] if old['label'] == prior['name'] else old['label']
            if old.get('definition_origin')=='semantic_ai' and not old.get('manual_semantics'):
                old={**old,'status':'review_required','semantic_state':'pending','retry_at':0,
                     'confirmed_at':None,'confirmed_by':None,'confirmation_note':None}
            saved = self.store.save('field_definition', oid, {**old, 'name':field['name'], 'label':label,
                'aliases':list(dict.fromkeys([*old.get('aliases', []), prior['name'], field['name']])),
                'source_signature':signature(field)}, old['version'], reason='同步来源字段改名')
            definitions[oid] = (old['version'], saved['version'])

        for relation in self.store.list('relation'):
            if relation.get('status') != 'confirmed':
                continue
            versions = dict(relation.get('field_versions') or {})
            ready = dict(relation.get('definition_versions') or {})
            changed = False
            for oid in {relation.get('source'), relation.get('target')} & renamed_fields.keys():
                prior, field = renamed_fields[oid]
                if versions.get(oid) == prior['version']:
                    versions[oid] = field['version']
                    changed = True
                if oid in definitions and ready.get(oid) == definitions[oid][0]:
                    ready[oid] = definitions[oid][1]
                    changed = True
            if changed:
                self.store.save('relation', relation['id'], {**relation, 'field_versions':versions,
                    **({'definition_versions':ready} if ready else {})}, relation['version'], reason='同步关联字段改名')

    def _retire_objects(self, objects, actor, reason):
        changes = []
        for obj in objects:
            if obj.get('status') != 'deleted':
                self.store.save('object', obj['id'], {**obj, 'status': 'deleted'}, obj['version'], actor, reason)
                changes.append({'id':obj['id'], 'type':'deleted'})
        return changes

    def _review_mappings(self, changes, actor='system'):
        if not changes:
            return
        downstream = {}
        for origin, target, _ in self.edges():
            downstream.setdefault(origin, []).append(target)
        affected = {change['id'] for change in changes}
        queue = deque(affected)
        while queue:
            for target in downstream.get(queue.popleft(), []):
                if target not in affected:
                    affected.add(target)
                    queue.append(target)
        for mapping in self.store.list('mapping'):
            if mapping.get('status') == 'confirmed' and affected.intersection(mapping.get('fields', [])):
                self.store.save('mapping', mapping['id'], {**mapping, 'status':'review_required'},
                                mapping['version'], actor, '源结构变化，需复核')

    def remove_source_table(self, source_id, table_id, expected_version, actor):
        from management.catalog.logical_tables import DESIGN

        with self.store.atomic():
            if self.source_removed(source_id):
                raise DomainError('数据源已移除', 404)
            table = self.store.get('object', table_id)
            if not table or table['source_id'] != source_id or table['kind'] != 'table':
                raise DomainError('该数据源下没有这张表', 404)
            if table['version'] != expected_version or table['status'] != 'active':
                raise DomainError('表登记已变化，请刷新表清单后重试', 409)

            scope = self.store.get(SOURCE_SCOPE, source_id) or {}
            reason = '管理员移除目录表'
            if not self.store.get(DESIGN, table_id):
                hidden = set(scope.get('hidden_tables', ())) | {table['table']}
                self.store.save(SOURCE_SCOPE, source_id, {**scope, 'hidden_tables':sorted(hidden)},
                                scope.get('version', 0), actor, reason)
            objects = self.objects(source_id=source_id, status='active')
            self._retire_source_objects(source_id, [table], [obj for obj in objects if obj['id'] == table_id
                                        or obj.get('parent_id') == table_id], actor, reason)
            return {'id':source_id, 'table_count':len(self.objects(source_id=source_id, kind='table', status='active'))}

    def remove_source(self, source_id, expected_version, actor):
        with self.store.atomic():
            scope = self.store.get(SOURCE_SCOPE, source_id) or {}
            if scope.get('removed'):
                raise DomainError('数据源已移除', 404)
            reason = '管理员移除数据源'
            self.store.save(SOURCE_SCOPE, source_id, {**scope, 'removed':True}, expected_version, actor, reason)
            objects = self.objects(source_id=source_id, status='active')
            tables = [obj for obj in objects if obj['kind'] == 'table']
            self._retire_source_objects(source_id, tables, objects, actor, reason, entire_source=True)
            return {'id':source_id, 'table_count':0}

    def _retire_source_objects(self, source_id, tables, objects, actor, reason, *, entire_source=False):
        from management.catalog.field_library import FieldLibrary
        from management.catalog.logical_tables import DESIGN
        from management.catalog.source_changes import REVIEW, breaking

        for table in tables:
            design = self.store.get(DESIGN, table['id'])
            if design and design['status'] == 'active':
                self.store.save(DESIGN, design['id'], {**design, 'status':'retired'}, design['version'], actor, reason)
        changes = self._retire_objects(objects, actor, reason)
        self._review_mappings(changes, actor)
        FieldLibrary(self.store).sync(actor)

        source = self.store.get('source', source_id) or {}
        scan = self.store.get('scan', source_id) or {}
        scan_tables = scan.get('tables', {})
        names = {table['table'] for table in tables}
        remaining = {name: info for name, info in scan_tables.items() if name not in names}
        if entire_source:
            scan = self.store.save('scan', source_id, {'status':'removed', 'tables':{}},
                                   scan.get('version', 0), actor, reason)
        elif remaining != scan_tables:
            scan = self.store.save('scan', source_id, {**scan, 'tables':remaining}, scan['version'], actor, reason)
        self.source_changes.remove_tables(source_id, {table['table']:{**scan_tables.get(table['table'], {}),
            'logical_label':table.get('meaning') or table['name']} for table in tables}, actor=actor,
            revision=source.get('origin_digest') or source.get('snapshot_digest'), origin=source.get('origin'),
            entire_source=entire_source)
        pending = self.store.get(REVIEW, source_id)
        if pending and pending['status'] == 'pending':
            remaining_changes = [] if entire_source else [change for change in pending['changes'] if change['table'] not in names]
            self.store.save(REVIEW, source_id, {**pending, 'changes':remaining_changes,
                'status':'pending' if breaking(remaining_changes) else 'superseded',
                'baseline_version':scan.get('version')}, pending['version'], actor, reason)

    def scan_engine(self, engine, selected=None):
        changes=[]
        adapters = dict(engine.adapters)
        registered = {}
        if self.sources is not None and (selected is None or selected-set(engine.adapters)):
            registered = self.sources.adapters()
            adapters.update(registered)
        for sid,adapter in adapters.items():
            if selected is not None and sid not in selected:continue
            if self.source_removed(sid):
                continue
            if sid in registered and (self.store.get('source',sid) or {}).get('directory_job'):
                # Directory jobs already commit the file manifest and schema together.
                continue
            try:
                snapshot = (engine.source_snapshot(sid) if sid not in registered and hasattr(engine, 'source_snapshot')
                            else adapter.snapshot())
                changes.extend(self.ingest(sid,snapshot))
                self.record_scan(sid, {'status':'success','tables':snapshot.get('tables',{})})
            except Exception as exc:
                self.record_scan(sid, {'status':'failed','error':str(exc)})
        from management.catalog.external import sync
        if selected is None:changes.extend(sync(self))
        return changes

    def record_scan(self, source_id, data, *, observed=None, revision=None, origin=None, commit=None,
                    field_renames=None, table_renames=None):
        with self.store.atomic():
            if self.source_removed(source_id):
                return None
            if data['status'] == 'success':
                data = {**data, 'tables':self.visible_source_tables(source_id, data['tables'])}
                if observed is not None:
                    observed = self.visible_source_tables(source_id, observed)
            old = self.store.get('scan', source_id)
            if old is None or any(old.get(key) != value for key, value in data.items()):
                reason = '元数据扫描状态或内容变化' if data['status'] == 'success' else '扫描失败'
                self.store.save('scan', source_id, data, old['version'] if old else 0, reason=reason)
            if data['status'] == 'success':
                if self.field_changes is not None:
                    self.field_changes.observe_scan(source_id, (old or {}).get('tables', {}), data['tables'], revision,
                                                    table_renames=table_renames)
                return self.source_changes.observe(source_id, observed if observed is not None else data['tables'],
                                                   revision=revision, origin=origin, commit=commit,
                                                   field_renames=field_renames, table_renames=table_renames)

    def annotate(self, oid, body, actor):
        old=self.store.require('object',oid)
        allowed={'meaning','domain','owner','update_period','classification','constraints','semantic_baseline',
                 'classification_basis'}
        return self.store.save('object',oid,{**old,**{k:v for k,v in body.items() if k in allowed}},body.get('expected_version'),actor,'元数据说明更新')

    def confirm_rename(self, oid, name, expected, actor):
        if not name or not name.strip():raise DomainError('新名称不能为空')
        old=self.store.require('object',oid)
        if old['source_id'].startswith('doris-'):
            raise DomainError('Doris 字段名由源端维护，平台可修改字段库里的业务名称')
        if any(r['id']!=oid and r.get('status')=='active' and r['source_id']==old['source_id'] and
               r['kind']==old['kind'] and r.get('table')==old.get('table') and r['name']==name for r in self.objects()):
            raise DomainError('目标名称已存在，不能覆盖',409)
        if old['kind']!='field':raise DomainError('当前本地改名确认仅支持字段')
        return self.store.save('object',oid,{**old,'name':name,'structure':{**old['structure'],'name':name},
                                            'renamed_from':old['name']},expected,actor,'人工确认源字段改名，保留ID')

    def edges(self):
        edges=[]
        for obj in self.store.list('object'):
            if obj.get('parent_id'):edges.append((obj['parent_id'],obj['id'],'contains'))
        objects=self.store.list('object')
        field_index={(o['source_id'],o.get('table'),o['name']):o['id'] for o in objects if o['kind']=='field'}
        for table in objects:
            if table['kind']=='table':
                for fk in table.get('structure',{}).get('foreign_keys',[]):
                    source=field_index.get((table['source_id'],fk['table'],fk['to']))
                    target=field_index.get((table['source_id'],table['name'],fk['from']))
                    if source and target:edges.append((source,target,'foreign_key'))
        for m in self.store.list('mapping'):
            edges.extend((f,m['id'],'mapping') for f in m.get('fields',[]))
            edges.append((m['id'],m['concept_id'],'concept'))
        for relation in self.store.list('relation'):
            if relation.get('status')!='retired':
                edges.append((relation['source'],relation['target'],relation.get('type','depends_on')))
        from management.catalog.logical_tables import DESIGN

        for logical in self.store.list(DESIGN):
            if logical['status']=='active':
                edges.extend((col['source'],col['id'],'projection') for col in logical['columns'])
                edges.extend((field,logical['id'],'view_input') for field in logical['view']['fields'])
        for s in self.store.list('service'):
            edges.extend((r,s['id'],'service') for r in s.get('source_objects',[]))
        return edges

    def impact(self, oid):
        edges=self.edges()
        def walk(reverse=False):
            found=set(); queue=deque([oid])
            while queue:
                current=queue.popleft()
                for src,dst,_ in edges:
                    a,b=(dst,src) if reverse else (src,dst)
                    if a==current and b!=oid and b not in found:found.add(b);queue.append(b)
            return sorted(found)
        return {'object_id':oid,'upstream':walk(True),'downstream':walk(),
                'edges':[{'source':a,'target':b,'type':t} for a,b,t in edges]}

    def identifier(self, body, actor):
        local,global_id=body.get('local_id'),body.get('global_id')
        if not local or not global_id:raise DomainError('本地和全局标识均必填')
        for x in self.store.list('identifier'):
            if (x['local_id']==local or x['global_id']==global_id) and x['id']!=body.get('id'):
                raise DomainError('标识已映射，不能覆盖历史',409)
        return self.store.save('identifier',body.get('id') or new_id('ID'),{'local_id':local,'global_id':global_id,
                               'schema_version':'local-demo-v1','standard_verified':False},body.get('expected_version',0),actor,'标识映射')

    def profile(self,oid,actor):
        from pathlib import Path
        from management.catalog.sources import SQLiteSource
        import medsim
        obj=self.store.require('object',oid)
        if obj['kind']!='field' or obj['status']!='active':raise DomainError('请选择有效字段')
        adapters=self.sources.adapters() if self.sources else {}
        source=adapters.get(obj['source_id'])
        if source is None and obj['source_id'] in ('his','lis','pacs','iot'):
            source=SQLiteSource(Path(medsim.DATA_DIR)/(obj['source_id']+'.db'))
        if source is None or not hasattr(source,'profile'):raise DomainError('该连接器暂不支持字段剖析')
        profile=source.profile(obj['table'],obj['name'])
        return self.store.save('object',oid,{**obj,'profile':profile},obj['version'],actor,'字段统计剖析（不输出原始值）')

    def link(self,body,actor):
        from management.catalog.query_links import ENTITY_RELATION

        if not body.get('source') or not body.get('target') or body['source']==body['target']:raise DomainError('需指定不同的上游和下游ID')
        if body.get('type')==ENTITY_RELATION:
            raise DomainError('请从目录中的「设置关联」或「关联待办」确认业务关联')
        if body.get('type')=='same_patient_id':
            source=self.store.require('object',body['source'])
            target=self.store.require('object',body['target'])
            if any(item.get('kind')!='field' or item.get('status')!='active'
                    or str(item.get('name','')).casefold()!='patient_id' for item in (source,target)):
                raise DomainError('患者身份关联仅支持两个已登记的 active patient_id 字段',409)
            if (source.get('source_id'),source.get('table'))==(target.get('source_id'),target.get('table')):
                raise DomainError('患者身份关联必须连接不同来源表',409)
            from management.semantic.service import family
            types={family(item.get('structure',{}).get('type','unknown')) for item in (source,target)}-{'unknown'}
            if len(types)>1:raise DomainError('patient_id 字段类型不兼容，不能确认跨来源身份关系',409)
            note=str(body.get('confirmation_note') or '').strip()
            if not note:raise DomainError('登记患者身份关系需要记录人工确认依据')
            existing=next((item for item in self.store.list('relation')
                if item.get('type')=='same_patient_id' and item.get('status')=='confirmed'
                and {item.get('source'),item.get('target')}=={source['id'],target['id']}),None)
            if existing:return existing
            body={**body,'status':'confirmed','confirmed_by':actor,'confirmation_note':note,
                'field_versions':{source['id']:source['version'],target['id']:target['version']},
                'source_systems':[source.get('source_id'),target.get('source_id')]}
        return self.store.save('relation',body.get('id') or new_id('REL'),body,body.get('expected_version',0),actor,'登记跨对象依赖')
