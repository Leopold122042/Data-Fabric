"""Machine-readable delivery, quality evidence and transformation provenance."""
from io import BytesIO
import json
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


def _entry(name):
    entry=ZipInfo(name)
    entry.compress_type=ZIP_DEFLATED
    return entry


def build_bundle(product, result, report):
    metadata=product['manifest']
    manifest={**metadata,'dataset_id':product['id'],'dataset_version':product['version'],
              'created_at':product['updated_at'],'engine_version':product['engine_version'],
              'source_delivery':product['delivery_id'],'source_digest':product['input_digest'],
              'result_digest':product['output_digest'],'requirements':product['options']['spec'],
              'repair_plan':product['options']['repair'],'rows':len(result['rows']),
              'columns':result['columns'],'status':product['status'],
              **({'automatic_actions':product['automatic_actions']} if 'automatic_actions' in product else {})}
    fields=manifest.pop('fields')
    # Exports contain the final dataset; the audit records changed row positions.
    repair=report.get('repair')
    if repair:
        report={**report,'repair':{key:value for key,value in repair.items() if key!='samples'}}
    files={'manifest.json':manifest,'field-dictionary.json':fields,'quality-report.json':report}
    buffer=BytesIO()
    with ZipFile(buffer,'w',compression=ZIP_DEFLATED) as archive:
        for name,content in files.items():
            archive.writestr(_entry(name),json.dumps(content,ensure_ascii=True,allow_nan=False,indent=2))
        with archive.open(_entry('data.jsonl'),'w') as data:
            for row in result['rows']:
                document=dict(zip(result['columns'],row))
                data.write((json.dumps(document,ensure_ascii=True,allow_nan=False)+'\n').encode())
        archive.writestr(_entry('README.txt'),
                         'data.jsonl：UTF-8 JSON Lines，一行一条交付记录。\n'
                         'manifest.json：用途、粒度、输入及规则版本。\n'
                         'quality-report.json：处理前后指标、检查分母和未验证项。\n'
                         'field-dictionary.json：交付列定义及来源。\n')
    return buffer.getvalue()
