"""SQL sources share metadata reflection, scoped reads and native scalar aggregation."""

import json
from contextlib import contextmanager
from datetime import date, datetime, time
from uuid import UUID

from contracts.execution.filters import filter_values
from management.store import DomainError


from management.catalog.sources import SourceUnavailable

DRIVERS = {
    'postgresql': ('postgresql+psycopg', 5432),
    'mysql': ('mysql+pymysql', 3306),
    'sqlserver': ('mssql+pyodbc', 1433),
    'oracle': ('oracle+oracledb', 1521),
}


def scalar(value):
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise DomainError('二进制字段需要专用的文件或影像接入方式', 422)
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


class SQLSource:
    def __init__(self, endpoint, config, physical=None):
        self.endpoint = endpoint
        self.config = config
        self.kind = endpoint['kind']
        self.physical = physical

    def engine(self):
        from sqlalchemy import URL, create_engine
        from sqlalchemy.pool import NullPool

        endpoint, config = self.endpoint, self.config
        driver, port = DRIVERS[self.kind]
        tls = endpoint.get('tls', True)
        ca = endpoint.get('ca_file')
        options = {}
        query = {}
        database = config['database']
        if self.kind == 'postgresql':
            options.update(connect_timeout=5, sslmode='verify-full' if tls else 'disable',
                           options='-c statement_timeout=8000 -c default_transaction_read_only=on')
            if ca:
                options['sslrootcert'] = ca
        elif self.kind == 'mysql':
            options.update(connect_timeout=5, read_timeout=8, write_timeout=8)
            if tls:
                options.update(ssl_verify_cert=True, ssl_verify_identity=True)
                if ca:
                    options['ssl_ca'] = ca
        elif self.kind == 'sqlserver':
            query.update(driver='ODBC Driver 18 for SQL Server', Encrypt='yes' if tls else 'no',
                         TrustServerCertificate='no', ApplicationIntent='ReadOnly')
            options['timeout'] = 5
        else:
            query = {'service_name': database, 'protocol': 'tcps' if tls else 'tcp',
                     'tcp_connect_timeout': '5'}
            if tls:
                query['ssl_server_dn_match'] = 'yes'
            if endpoint.get('wallet_location'):
                query['wallet_location'] = endpoint['wallet_location']
            database = None
        url = URL.create(driver, username=config['username'], password=config.get('secret') or None,
                         host=endpoint['host'], port=endpoint.get('port', port), database=database, query=query)
        return create_engine(url, poolclass=NullPool, connect_args=options, hide_parameters=True)

    @contextmanager
    def connection(self):
        from sqlalchemy.exc import SQLAlchemyError

        engine = None
        try:
            engine = self.engine()
            with engine.connect() as connection:
                native = connection.connection.driver_connection
                if self.kind == 'sqlserver':
                    native.timeout = 8
                elif self.kind == 'oracle':
                    native.call_timeout = 8000
                yield connection
        except ImportError:
            raise DomainError('服务端尚未安装该数据库驱动', 503) from None
        except (TimeoutError, ConnectionError):
            raise SourceUnavailable('数据库连接失败或查询超时') from None
        except (OSError, SQLAlchemyError) as exc:
            cause=getattr(exc,'orig',exc)
            args=getattr(cause,'args',())
            code=args[0] if args else None
            sqlstate=getattr(cause,'sqlstate',None) or getattr(cause,'pgcode',None)
            if code in (1044,1045,1142,'28000') or isinstance(sqlstate,str) and sqlstate.startswith('28'):
                raise DomainError('数据库拒绝读取，请核对只读账号及授权',403) from None
            if (getattr(exc,'connection_invalidated',False)
                    or code in (2002,2003,2006,2013,2055,'08001','08S01','HYT00','HYT01')
                    or isinstance(sqlstate,str) and sqlstate.startswith('08')):
                raise SourceUnavailable('数据库连接失败或查询超时') from None
            raise DomainError('数据库连接或读取失败，请检查只读账号权限、数据库名、网络与 TLS 配置', 503) from None
        finally:
            if engine is not None:
                engine.dispose()

    def discover(self, selected=None):
        from sqlalchemy import inspect

        schema = self.config['scope']
        tables = {}
        with self.connection() as connection:
            inspector = inspect(connection)
            objects = {name: 'table' for name in inspector.get_table_names(schema=schema)}
            objects.update({name: 'view' for name in inspector.get_view_names(schema=schema)})
            if len(objects) > 800:
                raise DomainError('当前数据库范围超过 800 张表和视图，请用专用 schema 或只读账号缩小范围')
            for name in sorted(objects if selected is None else objects.keys() & set(selected)):
                columns = inspector.get_columns(name, schema=schema)
                if len(columns) > 256 or any(len(column['name']) > 200 for column in columns):
                    raise DomainError(f'表 {name} 的字段数量或长度超过目录限制')
                if not columns:
                    continue
                keys = set()
                references = []
                if objects[name] == 'table':
                    keys.update(inspector.get_pk_constraint(name, schema=schema).get('constrained_columns') or [])
                    for fk in inspector.get_foreign_keys(name, schema=schema):
                        left, right = fk.get('constrained_columns'), fk.get('referred_columns')
                        if left and right and len(left) == len(right) == 1 and fk.get('referred_schema') in (None, schema):
                            references.append({'from':left[0], 'table':fk['referred_table'], 'to':right[0]})
                tables[name] = {
                    'logical_label':f'{schema}.{name}', 'physical_name':name,
                    'columns':[column['name'] for column in columns], 'foreign_keys':references,
                    'column_details':[{'name':column['name'], 'type':str(column['type']),
                                       'nullable':bool(column.get('nullable', True)),
                                       'primary_key':column['name'] in keys,
                                       'comment':str(column.get('comment') or '')[:400]}
                                      for column in columns],
                }
        return {'tables': tables}

    def verify_readable(self, names):
        from sqlalchemy import false, select, table

        if not names:
            return
        with self.connection() as connection:
            for name in names:
                relation = table(name, schema=self.config['scope'])
                connection.execute(select(1).select_from(relation).where(false())).close()

    def observe(self, tables, key):
        from sqlalchemy import column, select, table
        from management.catalog.source_changes import row_fingerprints

        observations = {}
        with self.connection() as connection:
            for name, entry in tables.items():
                relation = table(name, *(column(field) for field in entry['columns']), schema=self.config['scope'])
                statement = select(*relation.c).execution_options(stream_results=True)
                with connection.execute(statement) as rows:
                    fingerprints = row_fingerprints(key, (tuple(map(scalar, row)) for row in rows),
                        [i for i, item in enumerate(entry['column_details']) if item.get('primary_key')])
                observations[name] = {**entry, 'content': fingerprints,
                                      'rows': sum(fingerprints['rows'].values())}
        return observations

    def table(self, connection, physical, fields):
        from sqlalchemy import MetaData, Table

        table = Table(physical, MetaData(), schema=self.config['scope'], autoload_with=connection, resolve_fks=False)
        for field in fields:
            name = field['name']
            if name not in table.c or str(table.c[name].type) != field['structure']['type']:
                raise DomainError('源表结构已变化，请在后台重新扫描后查询', 409)
        return table

    def predicate(self, column, operator, value):
        values = filter_values(operator, value)
        if operator == 'prefix':
            return column.startswith(values[0], autoescape=True)
        if operator == 'in':
            return column.in_(values)
        return column.op(operator, is_comparison=True)(values[0])

    def read(self, physical, fields, filters, candidate_sets, time_window, limit):
        from sqlalchemy import select

        with self.connection() as connection:
            table = self.table(connection, physical, fields)
            predicates = [self.predicate(table.c[name], operator, value) for name, operator, value in filters]
            predicates.extend(table.c[name].in_(values) for name, values in candidate_sets)
            if time_window:
                field, start, end = time_window
                column = table.c[field['name']]
                predicates.extend((column >= datetime.fromisoformat(start), column < datetime.fromisoformat(end)))
            statement = select(*(table.c[field['name']] for field in fields)).where(*predicates).limit(limit)
            return [tuple(map(scalar, row)) for row in connection.execute(statement)]

    def count(self, physical, fields, calculation, filters):
        from sqlalchemy import distinct, func, select
        from execution.security.output_policy import field_type

        by_id = {field['id']: field for field in fields}
        with self.connection() as connection:
            table = self.table(connection, physical, fields)
            if calculation['kind'] == 'row_count':
                metric = func.count()
            elif calculation['kind'] in ('person_count','distinct_count'):
                field = by_id[calculation['field']]
                column = table.c[field['name']]
                if field_type(field) == 'string':
                    column = func.nullif(func.trim(column), '')
                metric = func.count(distinct(column))
            else:
                raise DomainError('当前数据源未登记该专用统计口径')
            predicates = [self.predicate(table.c[by_id[item['field']]['name']], item['op'], item['value'])
                          for item in filters]
            return int(connection.scalar(select(metric).select_from(table).where(*predicates)))
