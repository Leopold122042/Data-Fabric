"""Versioned catalog tables backed by a read-only query design."""
from collections import defaultdict
from contracts.execution.cleaning import normalize_cleaning, REPORTS
from contracts.execution.filters import filter_values
from execution.security.output_policy import field_classification, field_type, view_output_policy
from management.catalog.field_library import FieldLibrary, signature
from management.catalog.query_links import MAX_JOIN_TABLES, executable_links
from platform_core.storage import DomainError, new_id, now


SOURCE = 'logical-workbench'
DESIGN = 'logical_table_design'
OPERATIONS = {
    'lower': ({'string'}, 'VARCHAR'), 'upper': ({'string'}, 'VARCHAR'),
    'abs': ({'number', 'integer'}, 'DOUBLE'),
    'as_text': ({'string', 'number', 'integer', 'boolean'}, 'VARCHAR'),
    'as_number': ({'string', 'number', 'integer'}, 'DOUBLE'),
}


def text(value, label, limit, required=False):
    if not isinstance(value, str) or len(value) > limit or required and not value.strip():
        raise DomainError(f'{label}需为不超过 {limit} 字的文本' + ('，且不能为空' if required else ''))
    return value.strip()


class LogicalTables:
    def __init__(self, runtime):
        self.runtime = runtime
        self.catalog = runtime.management.catalog
        self.store = self.catalog.store

    def source_can_query(self, source_id):
        registration = self.store.get('source', source_id) or {}
        return (source_id in {'his', 'lis', 'pacs', 'iot', 'emr', SOURCE} or source_id.startswith('doris-')
                or registration.get('connector') in {'sqlite', 'managed_sql'})

    def workspace(self, table_id):
        from platform_core.units import unit_hint
        definitions = {item['id']: item for item in FieldLibrary(self.store).items()}
        fields = defaultdict(list)
        for field in self.catalog.objects(kind='field', status='active'):
            definition = definitions.get(field['id']) or {}
            fields[field['parent_id']].append({
                'id': field['id'], 'name': field['name'], 'label': definition.get('label') or field['name'],
                'definition': definition.get('definition') or field.get('meaning') or '',
                'type': field_type(field), 'classification': field_classification(field),
                'aliases': definition.get('aliases', []), 'unit': field['structure'].get('unit') or definition.get('unit', ''),
                'unit_hint': unit_hint(field['name'],field['structure'].get('comment','')),
                'definition_version': definition.get('version'), 'definition_status': definition.get('status'),
            })
        tables = []
        for obj in self.catalog.objects(kind='table', status='active'):
            columns = {column: index for index, column in enumerate(obj['structure'].get('columns', []))}
            tables.append({
                'id': obj['id'], 'name': obj['name'], 'label': obj.get('meaning') or obj['name'],
                'source': obj['source_id'], 'version': obj['version'],
                'fields': sorted(fields[obj['id']], key=lambda f: columns.get(f['name'], len(columns))),
                'editable': obj['source_id'] == SOURCE,
                'queryable': self.source_can_query(obj['source_id']),
            })
        design = self.store.get(DESIGN, table_id) if table_id else None
        review = self.catalog.join_review.dashboard()
        _, _, approved = executable_links(self.store)
        edges = [{'left': left, 'right': right, 'basis': basis, 'state': 'active'}
                 for (left, right), basis in approved.items()]
        current = {tuple(sorted((edge['left'], edge['right']))): edge for edge in edges}
        for relation in review['relations']:
            left, right = relation['left_field'], relation['right_field']
            if not left or not right:
                continue
            pair = tuple(sorted((left['id'], right['id'])))
            edge = current.get(pair)
            if relation['current'] and edge and edge['basis'] != '已确认业务标识关联':
                continue
            if edge is None:
                edge = {'left': left['id'], 'right': right['id'], 'state': 'review'}
                edges.append(edge)
            edge.update(relation_id=relation['id'], version=relation['version'], basis=relation['basis'])
        for candidate in review['candidates']:
            if (candidate['status'] == 'pending' and candidate['current'] and
                    tuple(sorted((candidate['left'], candidate['right']))) not in current):
                edges.append({'left': candidate['left'], 'right': candidate['right'], 'state': 'candidate',
                              'basis': candidate['basis'], 'candidate': candidate['id'],
                              'version': candidate['version'], 'evidence': candidate['evidence']})
        retired = [{'id': row['id'], 'name': row['name'], 'version': row['version']}
                   for row in self.store.list(DESIGN) if row['status']=='retired']
        from platform_core.units import GROUPS, ALIASES
        return {'unit_groups': GROUPS, 'unit_aliases': ALIASES, 'tables': tables, 'edges': edges, 'design': design, 'retired': retired}

    def _compile(self, body, old=None):
        name = text(body.get('name'), '表名称', 120, required=True)
        description = text(body.get('description', ''), '表说明', 500)
        columns = body.get('columns')
        if not isinstance(columns, list) or not 1 <= len(columns) <= 30:
            raise DomainError('请选择 1 至 30 个输出字段')
        if type(body.get('distinct', False)) is not bool:
            raise DomainError('整行去重需要明确选择')
        existing = {col['id'] for col in (old or {}).get('columns', [])}
        objects = {obj['id']: obj for obj in self.catalog.objects(kind='field', status='active')}
        tables = {obj['id']: obj for obj in self.catalog.objects(kind='table', status='active')}
        selected = {}
        def select(oid):
            field = objects.get(oid) if isinstance(oid, str) else None
            if not field or field['parent_id'] not in tables:
                raise DomainError('输入字段已移出目录，请重新选择', 409)
            if not self.source_can_query(field['source_id']):
                raise DomainError('该来源暂不能作为工作台逻辑表的实时输入')
            selected[oid] = field
            return field

        from platform_core.units import symbol, factors, threshold
        unit_rules = {}
        normalized, projections, used_ids, used_names = [], {}, set(), set()
        for index, column in enumerate(columns):
            if not isinstance(column, dict):
                raise DomainError('输出字段设置无效')
            label = text(column.get('label'), '字段名称', 120, required=True)
            if label.casefold() in used_names:
                raise DomainError(f'字段名称重复：{label}')
            used_names.add(label.casefold())
            oid = column.get('id')
            if oid is not None and (not isinstance(oid, str) or oid not in existing or oid in used_ids):
                raise DomainError('字段版本已变化，请重新打开逻辑表', 409)
            oid = oid or new_id('OBJ')
            used_ids.add(oid)
            source = select(column.get('source'))
            dtype = source['structure'].get('type') or 'VARCHAR'
            operation = column.get('operator', 'copy')
            expr = {'field': source['id']}
            if operation != 'copy':
                if not isinstance(operation, str) or operation not in OPERATIONS:
                    raise DomainError('请选择支持的计算方式')
                allowed_types, dtype = OPERATIONS[operation]
                if field_type(source) not in allowed_types or field_classification(source) == 'identifier':
                    raise DomainError('该字段类型不能使用所选计算方式')
                expr = {'operator': operation, 'args': [expr]}
            rule = column.get('conversion')
            unit = text(column.get('unit',''), '单位', 60)
            if rule is not None:
                if not isinstance(rule,dict) or rule.get('mode') not in ('fixed','column','embedded'):
                    raise DomainError('请选择固定、同行字段或数值内嵌单位')
                if operation!='copy' or field_classification(source)=='identifier':
                    raise DomainError('单位换算只适用于直接引用的测量字段，不能用于标识符')
                unit = symbol(unit)
                mode = rule['mode']
                rule = {'mode':mode,'target':unit,**{k:rule.get(k) for k in
                        (['source'] if mode=='fixed' else ['field'] if mode=='column' else [])}}
                if mode=='fixed':
                    rule['source']=symbol(rule['source'])
                    declared=source['structure'].get('unit')
                    if declared and symbol(declared)!=rule['source']:
                        raise DomainError('原始单位与来源声明不一致，请核对最新来源单位')
                    factors(rule['source'],unit)
                if mode=='column':
                    other=select(rule['field'])
                    if other['parent_id']!=source['parent_id'] or other['id']==source['id'] or field_classification(other)=='identifier':
                        raise DomainError('单位列必须选择同表的另一个非标识符字段')
                    expr['unit_dependency']={'field':other['id']}
                if source['id'] in unit_rules:
                    raise DomainError('同一来源字段只能指定一套换算方式')
                unit_rules[source['id']]=rule
                dtype='DOUBLE'
            out = f'c{index + 1}'
            projections[oid] = {'name': out, 'expression': expr}
            if not rule and operation=='copy' and source['structure'].get('unit'):
                original=source['structure']['unit']
                if not unit:unit=original
                if unit!=original and symbol(unit)!=symbol(original):
                    raise DomainError('仅更改单位名称不会换算数值，请使用固定单位换算')
            normalized.append({'id': oid, 'key': out, 'source': source['id'], 'label': label,
                               'definition': text(column.get('definition', ''), '字段定义', 400),
                               'type': dtype, 'operator': operation,
                               'unit': unit, **({'conversion':rule} if rule else {}),
                               'aliases': self._aliases(column.get('aliases', []))})

        for col in normalized:
            if col['source'] in unit_rules and 'conversion' not in col:
                raise DomainError('请将原始值与换算值分别发布到不同的逻辑表')
        joins = body.get('joins', [])
        if not isinstance(joins, list) or len(joins) >= MAX_JOIN_TABLES:
            raise DomainError('跨表逻辑表最多使用四张来源表')
        approved = executable_links(self.store)[2] if joins else {}
        for pair in joins:
            if not isinstance(pair, list) or len(pair) != 2:
                raise DomainError('关联必须选择两个字段')
            for oid in pair:
                select(oid)
            if tuple(sorted(pair)) not in approved:
                raise DomainError('请先在画布上确认关联，再发布跨表逻辑表', 409)
        filters = body.get('filters', [])
        if not isinstance(filters, list) or len(filters) > 20:
            raise DomainError('筛选条件最多 20 项')
        for condition in filters:
            if not isinstance(condition, dict) or set(condition) != {'field', 'op', 'value'}:
                raise DomainError('筛选条件需要字段、比较方式和值')
            select(condition['field'])
            filter_values(condition['op'], condition['value'])
        if any(oid in unit_rules for pair in joins for oid in pair):
            raise DomainError('换算字段不宜作为关联键，请先发布规范化逻辑表再关联')
        filters=[{**c,'value':threshold(c['value'],unit_rules[c['field']]['target'])}
                 if c['field'] in unit_rules else c for c in filters]
        source_tables = {field['parent_id'] for field in selected.values()}
        reached = {next(iter(source_tables))}
        for _ in source_tables:
            for left, right in joins:
                a, b = selected[left]['parent_id'], selected[right]['parent_id']
                if a in reached or b in reached:
                    reached.update((a, b))
        if reached != source_tables or len(joins) != len(source_tables) - 1:
            raise DomainError('请用明确的连线把所选表组成一条关联路径；环路和重复连接需要先移除')
        cleaning = normalize_cleaning(body.get('cleaning', []), selected)
        if any(rule['op'] in REPORTS for rule in cleaning):
            raise DomainError('逻辑表配置只接受会应用到查询的清洗规则')
        if any(rule['field'] in unit_rules and rule['op']=='scale' for rule in cleaning):
            raise DomainError('同一字段已设置标准单位，请移除重复的倍数换算')
        view = {'id': 'workbench-draft', 'version': 0, 'fields': list(selected), 'mapping_versions': {},
                'field_versions': {oid: f['version'] for oid, f in selected.items()},
                'projections': projections, 'output_fields': list(projections), 'joins': joins,
                'join_validation': 'catalog', 'filters': filters, 'group_by': [],
                'output_mode': 'object', 'distinct': body.get('distinct', False),
                'workbench_cleaning': cleaning, 'unit_rules':unit_rules}
        # For a renamed or derived column, the engine preserves its source classification.
        policy = view_output_policy(view, selected)
        scopes_by_key = {}
        dependencies = set(source_tables)
        depth = 1
        for oid in sorted(source_tables):
            table = tables[oid]
            if table['source_id'] == SOURCE:
                nested = self.store.require(DESIGN, oid)
                dependencies.update(nested['dependencies'])
                depth = max(depth, nested.get('depth', 1) + 1)
                candidates = nested['source_scopes']
            else:
                candidates = [{'source_id': table['source_id'], 'table': table['table']}]
            for scope in candidates:
                scopes_by_key[scope['source_id'], scope['table']] = scope
        if body.get('id') in dependencies:
            raise DomainError('逻辑表不能直接或间接引用自己')
        if depth > MAX_JOIN_TABLES:
            raise DomainError('逻辑表引用层次过多，请从底层来源组合')
        self.runtime.execution.queries.sources(view, verify_only=True)
        scopes = list(scopes_by_key.values())
        return {'name': name, 'description': description, 'columns': normalized, 'view': view,
                'source_scopes': scopes, 'policy': policy, 'dependencies': sorted(dependencies), 'depth': depth}

    @staticmethod
    def _aliases(items):
        if not isinstance(items, list) or len(items) > 20:
            raise DomainError('字段别名最多 20 个')
        return list(dict.fromkeys(label for item in items if (label := text(item, '字段别名', 100))))

    def preview(self, body):
        old = self.store.get(DESIGN, text(body.get('id', ''), '表编号', 64))
        compiled = self._compile(body, old)
        view = compiled['view']
        response = {'columns': [item['label']+(f"（{item['unit']}）" if item['unit'] else '') for item in compiled['columns']], 'rows': [],
                    'sources': compiled['source_scopes'], 'join_count': len(view['joins']),
                    'cleaning_count': len(view['workbench_cleaning'])}
        if any(item['classification'] not in ('public', 'internal')
               for item in compiled['policy']['columns'].values()):
            return {**response, 'message': '已校验逻辑结构。此表包含需授权的字段，发布后通过正常查询查看数据。'}
        view['row_limit'] = 8
        result, trace = self.runtime.execution.queries.execute(view, 'object', fresh=True)
        return {**response, 'rows': result['rows'], 'join_coverage': trace.get('join_coverage'),
                'message': ('实时取数，最多展示 8 条。' if result['rows']
                            else '实时查询已完成，当前配置没有匹配的记录。')}

    def publish(self, body, actor):
        with self.store.atomic():
            oid = text(body.get('id', ''), '表编号', 64) or new_id('OBJ')
            old = self.store.get(DESIGN, oid)
            if body.get('id') and not old:
                raise DomainError('请选择工作台创建的逻辑表', 404)
            compiled = self._compile(body, old)
            spec = self.store.save(DESIGN, oid, {**compiled, 'status': 'active'},
                                   body.get('expected_version', 0), actor, '发布逻辑表配置')
            self._register(spec, actor)
            if not old or old['status'] != 'active':
                self.catalog.join_review.published([oid])
            return spec

    def _register(self, spec, actor):
        oid = spec['id']
        previous = self.store.get('object', oid)
        table = 'logical_' + oid.lower().replace('-', '_')
        existing_fields = {item['id']: item for item in self.catalog.objects(kind='field', source_id=SOURCE)
                           if item['parent_id'] == oid}
        active = spec['status'] == 'active'
        if active and self.catalog.source_removed(SOURCE):
            raise DomainError('平台逻辑表目录已移除，暂不能发布或恢复逻辑表', 409)
        if active and not self.store.get('source', SOURCE):
            self.store.save('source', SOURCE, {'name': '平台逻辑表', 'connector': SOURCE},
                            0, actor, '登记逻辑表目录来源')
        self.store.save('object', oid, {
            'kind': 'table', 'status': 'active' if active else 'deleted', 'source_id': SOURCE,
            'name': table, 'table': table, 'meaning': spec['name'], 'description': spec['description'],
            'domain': '逻辑表', 'classification': '待确认', 'source_scopes': spec['source_scopes'],
            'structure': {'columns': [col['key'] for col in spec['columns']], 'foreign_keys': [],
                          'logical_version': spec['version']},
        }, (previous or {}).get('version', 0), actor, '更新逻辑表目录')
        # Keep each output field ID stable across reordering and renaming.
        for col in spec['columns'] if active else []:
            prior = existing_fields.pop(col['id'], None)
            output = spec['policy']['columns'][col['key']]
            source = self.store.require('object', col['source'])
            data = {'kind': 'field', 'status': 'active', 'source_id': SOURCE,
                    'name': col['key'], 'table': table, 'parent_id': oid, 'domain': '逻辑表',
                    'meaning': col['definition'] or source.get('meaning') or col['label'],
                    'classification': output['classification'],
                    'structure': {'name': col['key'], 'type': col['type'], 'logical_version': spec['version'],
                                  'source_field': col['source'], 'unit':col['unit'],
                                  **({'conversion':col['conversion']} if col.get('conversion') else {})}}
            field = self.store.save('object', col['id'], data, (prior or {}).get('version', 0),
                                    actor, '发布逻辑表字段')
            definition = self.store.get('field_definition', field['id'])
            self.store.save('field_definition', field['id'], {
                'field_id': field['id'], 'label': col['label'], 'name': field['name'], 'definition': data['meaning'],
                'aliases': list(dict.fromkeys([col['label'], *col['aliases']])), 'unit': col['unit'],
                'source_id': SOURCE, 'table': table, 'data_type': col['type'],
                'basis': '逻辑表字段的来源映射及管理员发布', 'source_signature': signature(field),
                'status': 'confirmed', 'confirmed_at': now(), 'confirmed_by': actor,
                'definition_origin': 'admin', 'confirmation_note': '在逻辑表工作台确认发布',
            }, (definition or {}).get('version', 0), actor, '发布逻辑表字段定义')
        for field in existing_fields.values():
            if field['status'] == 'active':
                self.store.save('object', field['id'], {**field, 'status': 'deleted'}, field['version'],
                                actor, '字段从逻辑表移除')

    def retire(self, oid, version, actor):
        with self.store.atomic():
            old = self.store.require(DESIGN, oid)
            spec = self.store.save(DESIGN, oid, {**old, 'status': 'retired'}, version, actor, '下线逻辑表')
            self._register(spec, actor)
            return spec

    def restore(self, oid, version, from_version, actor):
        with self.store.atomic():
            old = self.store.require(DESIGN, oid, from_version)
            view = old['view']
            request = {**old, 'joins': view['joins'], 'filters': view['filters'],
                       'cleaning': view['workbench_cleaning'], 'distinct': view['distinct']}
            compiled = self._compile(request, old)
            spec = self.store.save(DESIGN, oid, {**compiled, 'status': 'active'},
                                   version, actor, f'恢复逻辑表第 {from_version} 版配置')
            self._register(spec, actor)
            return spec


def logical_record(queries, columns):
    store = queries.management.store
    table = store.require('object', columns[0]['parent_id'])
    spec = store.require(DESIGN, table['id'])
    if spec['status'] != 'active' or any(col['structure']['logical_version'] != spec['version'] for col in columns):
        raise DomainError('逻辑表版本已变化，请重新确认查询', 409)
    return spec
