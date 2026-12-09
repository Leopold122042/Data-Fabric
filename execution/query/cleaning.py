"""Compile checked cleaning rules to bounded DuckDB expressions."""
from collections import defaultdict

from contracts.execution.cleaning import normalize_cleaning
from execution.security.output_policy import field_type


SQL_TYPES = {'integer':'BIGINT', 'number':'DOUBLE', 'boolean':'BOOLEAN', 'string':'VARCHAR'}


class Cleaning:
    def __init__(self, rules, columns, fields):
        self.rules = defaultdict(list)
        self.fields = {field:fields[field] for field in columns if field in fields}
        for rule in normalize_cleaning(rules, self.fields):
            self.rules[rule['field']].append(rule)

    def missing(self, field, column):
        if field_type(self.fields[field]) == 'string':
            return f"NULLIF(TRIM({column}), '') IS NULL"
        return f'{column} IS NULL'

    def exclusions(self, locations):
        return ['NOT ('+self.missing(field, locations[field])+')'
                for field, rules in self.rules.items()
                if field in locations and any(rule['op']=='drop_missing' for rule in rules)]

    def expression(self, field, sql, values):
        for rule in self.rules.get(field, []):
            operation = rule['op']
            if operation == 'trim':
                sql = f'TRIM({sql})'
            elif operation == 'fill_missing':
                dtype = field_type(self.fields[field])
                if dtype == 'string':
                    # Preserve whitespace on nonempty untrimmed cells.
                    sql = f"CASE WHEN {self.missing(field, sql)} THEN CAST(? AS VARCHAR) ELSE {sql} END"
                else:
                    sql = f'COALESCE({sql}, CAST(? AS {SQL_TYPES[dtype]}))'
                values.append(rule['value'])
            elif operation == 'date_iso':
                # The regex limits conversion to unambiguous year-first dates.
                # Invalid dates and timestamps retain the original text.
                pattern = "'[0-9]{4}[-/.年][0-9]{1,2}[-/.月][0-9]{1,2}日?'"
                cleaned = f"REGEXP_REPLACE(TRIM({sql}), '[/年.月]', '-', 'g')"
                cast = f"TRY_CAST(REPLACE({cleaned}, '日', '') AS DATE)"
                sql = (f"CASE WHEN REGEXP_FULL_MATCH(TRIM({sql}), {pattern}) "
                       f"THEN COALESCE(CAST({cast} AS VARCHAR), {sql}) ELSE {sql} END")
            elif operation == 'scale':
                sql = f'({sql} * CAST(? AS DOUBLE))'
                values.append(rule['factor'])
        return sql
