"""Fit optional catalog and service metadata into a bounded model prompt."""

import json
import unicodedata


def prompt_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def prompt_size(value):
    return len(prompt_json(value).encode('utf-8'))


def normalized(value):
    return unicodedata.normalize('NFKC', str(value)).casefold()


def relevance(query, terms):
    best = 0
    for term in terms:
        text = normalized(term).strip()
        if len(text) >= 2 and text in query:
            best = max(best, 8 + min(32, len(text)))
        else:
            pairs = {text[i:i + 2] for i in range(len(text) - 1)
                     if all('\u3400' <= ch <= '\u9fff' for ch in text[i:i + 2])}
            best = max(best, min(7, sum(pair in query for pair in pairs)))
    return best


def fit_catalog(metadata, catalog, query, budget):
    candidates = []
    ranked = []
    for index, (table, source) in enumerate(zip(metadata, catalog, strict=True)):
        originals = {item['name']: item for item in source['fields']}
        header = {key: value for key, value in table.items() if key not in ('fields', 'confirmed_links')}
        if source.get('source_label') and source['source_label'] not in (table['label'], table['table']):
            header['source'] = source['source_label']
        header.update(fields=[], confirmed_links=[])
        candidates.append(header)
        table_score = relevance(query, (table['table'], table['label'], header.get('source') or ''))
        fields = []
        for item in table['fields']:
            row = originals[item['name']]
            aliases = row.get('aliases') or []
            score = relevance(query, (item['name'], item['ref'], item['label'], *aliases))
            description = (item.get('definition') or '').strip()
            field = {key: value for key, value in item.items() if key not in ('name', 'definition')}
            if description and description not in (item['name'], item['label']):
                field['definition'] = description[:72]
            hits = [alias for alias in aliases if len(alias) >= 2 and normalized(alias) in query]
            if hits:
                field['aliases'] = hits[:2]
            fields.append((score, field))
        nearby = max((score for score, _ in fields), default=0)
        ranked.extend((score, table_score, nearby, bool(field.get('role_hint')), index, field)
                      for score, field in fields)

    kept = set()
    pending = budget - 2
    for _, _, _, _, index, field in sorted(ranked, key=lambda row: row[:4], reverse=True):
        header = candidates[index]
        size = prompt_size(field) + 1 + (prompt_size(header) if index not in kept else 0)
        if size <= pending:
            header['fields'].append(field)
            kept.add(index)
            pending -= size

    # The compiler can still search the full registered graph. The prompt only
    # needs the relationships between references it actually includes.
    refs = {field['ref'] for index in kept for field in candidates[index]['fields']}
    seen = set()
    for index in sorted(kept):
        for link in metadata[index]['confirmed_links']:
            key = tuple(sorted(link))
            size = prompt_size(link) + 1
            if key not in seen and all(ref in refs for ref in link) and size <= pending:
                candidates[index]['confirmed_links'].append(link)
                seen.add(key)
                pending -= size
    return [candidates[index] for index in sorted(kept)]


def fit_tools(tools, query, budget):
    result = []
    remaining = budget - 2
    for tool in sorted(tools, key=lambda item: relevance(
            query, (item['id'], item['name'], item['description'][:180])), reverse=True):
        size = prompt_size(tool) + 1
        if size <= remaining:
            result.append(tool)
            remaining -= size
    return result
