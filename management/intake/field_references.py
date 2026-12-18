"""Resolve proposed field references within the active, permission-scoped catalog."""
import re
import unicodedata

from management.catalog.query_links import shortest_paths
from platform_core.storage import DomainError


class FieldReferenceChoice(DomainError):
    def __init__(self, reference, candidates):
        reason = (f'有多个可用字段对应「{reference}」' if len(candidates)>1 else
                  f'请确认「{reference}」应使用的目录字段')
        super().__init__(reason+'。请选择下方口径。',409)
        self.reference = reference
        self.candidates = candidates


def map_field_references(intent, transform):
    """Transform field references without changing filters, operators or values."""
    updated = dict(intent)
    if intent.get('count_field') and intent.get('selection')!='count_people':
        key=intent['count_field']
        updated['count_field'] = [transform(f) for f in key] if isinstance(key,list) else transform(key)
    if isinstance(updated.get('outputs'),list):
        updated['outputs'] = [transform(ref) for ref in updated['outputs']]
    for key in ('filters','order_by','cleaning'):
        if isinstance(updated.get(key),list):
            updated[key] = [map_field(item,transform) for item in updated[key]]
    if isinstance(updated.get('analysis'),dict):
        analysis = dict(updated['analysis'])
        if isinstance(analysis.get('groups'),list):
            analysis['groups'] = [transform(ref) for ref in analysis['groups']]
        if isinstance(analysis.get('measures'),list):
            analysis['measures'] = [map_field(item,transform) for item in analysis['measures']]
        updated['analysis'] = analysis
    return updated


def map_field(item, transform):
    if isinstance(item,dict) and 'field' in item:
        return {**item,'field':transform(item['field'])}
    return item


def table_name(table):
    return table.get('table') or table['name']


def field_ref(table, field):
    return f"{table_name(table)}.{field['name']}"


_OUTPUT_CLAUSE = re.compile(r'(?:只要|只看|(?:只|仅)?(?:返回|显示|输出|列出|交付))(?:以下)?(?:字段|列)?\s*[：:]?')
_OUTPUT_SEPARATOR = re.compile(r'[、，,]|以及|和|及|与')
_DEDUP_SUFFIX = re.compile(
    r'[，,、；;\s]*(?:请|然后|并|再|直接)*(?:按?整行)?(?:去重(?:后(?:返回|输出|显示)?|即可|就行了?)?|保留重复行)$')


def _field_key(term):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC',term)).strip('「」“”"').casefold()


def person_name_field(table, field):
    return (field['status']=='confirmed' and
            (field['label'] in ('患者姓名', '病人姓名', '人员姓名')
             or (table['name']=='patient' and field['name']=='name')))


def person_name_recommendation(catalog, field_id, value, request):
    """Recommend a same-table name field when the request describes a person by name."""
    if not isinstance(value,str) or not re.fullmatch(r'[\u3400-\u9fff·]{2,8}',value):
        return None
    name = re.escape(value)
    if re.search(rf'(?:ID|编号|患者号|病人号)\s*(?:为|等于|是|[=:：])?\s*[「“"]?{name}',request,re.I):
        return None
    if not re.search(rf'{name}[」”"]?\s*(?:的|有多少|有几|[，,。？?]|$)',request):
        return None
    for table in catalog:
        if any(field['id']==field_id and field['name'] in ('patient_id','person_id') for field in table['fields']):
            names=[field['id'] for field in table['fields'] if person_name_field(table,field)]
            return names[0] if len(names)==1 else None
    return None


def model_person_fields(intent, text, catalog):
    """Validate model-created name lookups against the field dictionary."""
    filters=intent.get('filters')
    if not isinstance(filters,list):
        return intent
    refs={field['id']:field_ref(table,field) for table in catalog for field in table['fields']}
    by_ref={ref.casefold():field_id for field_id,ref in refs.items()}
    entity=str(intent.get('entity','')).casefold()
    def qualified(ref):
        return ref.strip().casefold() if '.' in ref else entity+'.'+ref.strip().casefold()
    updated=[]
    matched=set()
    corrected=False
    for item in filters:
        if isinstance(item,dict) and item.get('op')=='=' and isinstance(item.get('field'),str):
            field_id=by_ref.get(qualified(item['field']))
            choice=person_name_recommendation(catalog,field_id,item.get('value'),text.split('\n',1)[0])
            if choice:
                item={**item,'field':refs[choice]}
                field_id=choice
                corrected=True
            if field_id:
                matched.add(field_id)
        updated.append(item)
    if corrected:
        intent={**intent,'filters':updated,'guidance':''}
    outputs=intent.get('outputs')
    if (intent.get('selection') in ('count','count_people','count_distinct','joined_rows','analysis') or not isinstance(outputs,list)
            or not 1<=len(outputs)<10
            or any(isinstance(ref,str) and ref.rsplit('.',1)[-1].casefold() in ('patient_id','person_id') for ref in outputs)):
        return intent
    owners=[table for table in catalog if any(field['id'] in matched and person_name_field(table,field)
                                             for field in table['fields'])]
    if len(owners)==1:
        identifier=next((field for field in owners[0]['fields'] if field['status']=='confirmed'
                         and field['classification']=='identifier' and field['name']=='patient_id'),None)
        if identifier:
            return {**intent,'outputs':[*outputs,refs[identifier['id']]]}
    return intent


def named_projection(intent, text, catalog):
    """Enforce a fully named output list against confirmed labels and aliases."""
    outputs=intent.get('outputs')
    if (not isinstance(outputs,list) or not outputs or intent.get('analysis')
            or intent.get('selection') in ('count','count_people','count_distinct','joined_rows','analysis')):
        return intent
    request=text.strip().rstrip('。！？?!；;，,').strip()
    request=_DEDUP_SUFFIX.sub('',request).strip()
    clauses=list(_OUTPUT_CLAUSE.finditer(request))
    tail=request[clauses[-1].end():] if clauses else request
    terms=[_field_key(term) for term in _OUTPUT_SEPARATOR.split(tail) if term.strip()]
    if not terms or len(terms)>10 or (not clauses and len(terms)<2):
        return intent

    aliases={}
    fields={}
    for table in catalog:
        for field in table['fields']:
            if field.get('status')!='confirmed':
                continue
            ref=_field_key(field_ref(table,field))
            fields[ref]=(field_ref(table,field),field['name'],field['label'])
            for term in (field['label'],field['name'],ref,*field.get('aliases',[])):
                if key:=_field_key(term):
                    aliases.setdefault(key,set()).add(ref)
    if len(terms)>1 and terms[0] not in aliases:
        suffixes=[key for key in aliases if len(key)>1 and terms[0].endswith(key)]
        if not suffixes:
            return intent
        terms[0]=max(suffixes,key=len)
    if any(term not in aliases for term in terms):
        return intent

    projection={}
    for term in terms:
        candidates=aliases[term]
        names={fields[ref][1].casefold() for ref in candidates}
        selected=[ref for ref in outputs if isinstance(ref,str)
                  and (_field_key(ref) in candidates or _field_key(ref) in names)]
        if len(selected)==1:
            ref=selected[0]
        elif len(candidates)==1:
            ref=fields[next(iter(candidates))][0]
        elif len(names)==1:
            ref=next(iter(names))
        else:
            return intent
        metadata=fields.get(_field_key(ref))
        projection[ref]=metadata[2] if metadata else term
    if list(projection)==outputs:
        return intent
    return {**intent,'outputs':list(projection),'summary':'查询'+'、'.join(projection.values())+'。',
            'guidance':''}


class FieldReferences:
    def __init__(self, intent, tables, fields, confirmed, graph):
        by_parent = {table['id']:table for table in tables}
        self.confirmed = confirmed
        self.qualified = {}
        self.bare = {}
        for field in fields:
            table = by_parent.get(field.get('parent_id'))
            if not table:
                continue
            pair = (table,field)
            self.qualified.setdefault(field_ref(*pair).casefold(),[]).append(pair)
            if field['id'] in confirmed:
                self.bare.setdefault(field['name'].casefold(),[]).append(pair)
        self.context = {table['id'] for table in tables
                        if table_name(table).casefold()==str(intent.get('entity')).casefold()}
        self.base = next(iter(self.context)) if len(self.context)==1 else None
        self.graph = graph

        def mark(ref):
            matches = self.qualified.get(ref.strip().casefold(),[]) if isinstance(ref,str) else []
            if len(matches)==1:
                self.context.add(matches[0][0]['id'])
            return ref

        map_field_references(intent,mark)

    def resolve(self, ref):
        if not isinstance(ref,str) or not ref.strip():
            raise DomainError('请指定目录字段')
        key = ref.strip().casefold()
        exact = self.qualified.get(key,[])
        if len(exact)==1:
            return exact[0]
        bare = '.' not in key
        candidates = [pair for pair in self.bare.get(key.rsplit('.',1)[-1],[])
                      if len(self.qualified[field_ref(*pair).casefold()])==1]
        if self.base and len(candidates)>1:
            _,linked,edges = self.graph()
            candidates = [pair for pair in candidates
                          if shortest_paths(self.base,self.context|{pair[0]['id']},linked,edges)]
            contextual = [pair for pair in candidates if pair[0]['id'] in self.context]
            if bare and len(contextual)==1 and same_registered_key(contextual[0],candidates,edges):
                return contextual[0]
        if len(candidates)==1 and bare:
            return candidates[0]
        if candidates:
            raise FieldReferenceChoice(ref,candidates)
        raise DomainError(f'当前可用目录缺少可匹配的字段「{ref}」。请核对表和字段，或调整查询范围。',409)


def same_registered_key(contextual, candidates, edges):
    """A shared name only identifies one key when confirmed equality connects all candidates."""
    ids = {field['id'] for _,field in candidates}
    reached = {contextual[1]['id']}
    for _ in ids:
        reached.update(right if left in reached else left for left,right in edges
                       if left in ids and right in ids and (left in reached or right in reached))
    return reached==ids


def field_choices(error, intent, catalog):
    tables = {table['id']:table for table in catalog}
    ranked = sorted(error.candidates,key=lambda pair:(
        table_name(pair[0]).casefold()!=str(intent.get('entity')).casefold(),
        not tables.get(pair[0]['id'],{}).get('connected'),
        table_name(pair[0]).casefold()))
    options = []
    key = error.reference.strip().casefold()
    ready = {**intent,'questions':[]}
    # Keep the next step bounded. The user changes exactly one ambiguous reference.
    for table, field in ranked[:8]:
        name = field_ref(table,field)
        metadata = tables.get(table['id'],{})
        description = next((item for item in metadata.get('fields',[]) if item['id']==field['id']),{})
        candidate = map_field_references(ready,lambda ref: name
            if isinstance(ref,str) and ref.strip().casefold()==key else ref)
        options.append({'id':f'field-{len(options)}','recommended':not options,'intent':candidate,
            'label':f"{metadata.get('label') or table_name(table)} · {description.get('label') or field['name']}",
            'detail':name})
    return {**intent,'questions':[str(error)],'guidance':'请选择要使用的字段。已有筛选条件和返回条数会保留。'},options
