"""Measure how the executed joins cover the first source's filtered records."""


def sql(relations, predicates, row_id, base_count, cte=''):
    joined = 'SELECT COUNT(*) AS matches FROM ' + ','.join(relations)
    joined += ' WHERE ' + ' AND '.join(predicates) + ' GROUP BY s0.' + row_id
    return (cte + 'SELECT ' + base_count + ', COUNT(*), COALESCE(SUM(matches), 0), '
            'COALESCE(SUM(CASE WHEN matches > 1 THEN 1 ELSE 0 END), 0) FROM (' + joined + ') AS covered')


def report(driver, counts=None):
    base = {'source_id':driver['source_id'], 'table':driver['table']}
    if counts is None:
        return {**base, 'status':'unavailable'}
    incoming, matched, joined, expanded = counts
    return {**base,'status':'complete','input_rows':incoming,'matched_rows':matched,
            'unmatched_rows':incoming-matched,'joined_rows':joined,'expanded_rows':expanded,
            'match_rate':matched/incoming if incoming else None}
