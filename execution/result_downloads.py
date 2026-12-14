"""Access and short-lived file links for a single signed query delivery."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from execution.security.control import timestamp
from execution.skill_report import CHART_SKILLS, PROFILE_SKILLS, build_skill_report
from execution.skillhub_report import require_html_report
from execution.security.output_policy import field_classification, policy_for
from management.catalog.openalex import SERVICES as OPENALEX_SERVICES
from platform_core.access import (can_read_management, level_for, project_result,
                                  require_action, require_plan_scope)
from platform_core.storage import DomainError


DOWNLOAD_PREFIX = '/downloads/query-results/'
TOKEN_PATTERN = re.compile(r'[A-Za-z0-9_-]{43}')
LINK_LIFETIME = timedelta(minutes=15)


def file_output_allowed(plan):
    rules = (policy_for(plan) or {}).get('columns') or {}
    return bool(rules) and all(field_classification(rule) in ('public', 'internal', 'aggregate')
                               for rule in rules.values())


def _anonymous_allowed(plan):
    policy = plan.get('execution_policy') or {}
    if (policy.get('scope', {}).get('kind') != 'service_chain'
            or plan.get('circulation_mode') != 'download' or not file_output_allowed(plan)):
        return False
    services = set(plan.get('service_versions', {}))
    origin = (policy_for(plan) or {}).get('origin')
    if origin == 'builtin:metadata':
        return bool(services) and services <= OPENALEX_SERVICES.keys()
    # Clinical results always require an authenticated viewer, including historic links.
    return False


def download_permissions(plan, principal):
    permitted = bool(plan and plan.get('circulation_mode') == 'download' and file_output_allowed(plan))
    if permitted:
        try:
            require_action(principal, 'delivery.download')
        except DomainError:
            permitted = False
    return {'can_download': permitted, 'can_share': permitted and _anonymous_allowed(plan)}


def has_skill_workbook(flow):
    return bool(flow.get('skill_summary') or (flow.get('skill') or {}).get('id') in PROFILE_SKILLS | CHART_SKILLS)


def account_qr_download_allowed(runtime, plan, grant, principal):
    """Allow a private snapshot of a demo result under its original account grant."""
    if (runtime.execution.store.environment != 'demo' or plan.get('circulation_mode') != 'controlled_compute'
            or grant.get('scope') != 'local-demo' or grant.get('contract_id')
            or grant.get('authorization_basis') != 'account_level'
            or grant.get('subject') != principal['id'] or grant.get('account_level') != level_for(principal)):
        return False
    try:
        require_action(principal, 'delivery.download')
    except DomainError:
        return False

    from medsim import SOURCE_DEFS

    demo_sources = {source['id'] for source in SOURCE_DEFS}
    store = runtime.management.store
    fields = set()
    for node in plan.get('nodes', []):
        if node.get('operation') == 'view':
            view_id = node['view_id']
            view = runtime.execution.store.require('view', view_id, plan['view_versions'][view_id])
            fields.update(view['field_versions'])
        elif node.get('operation') == 'service':
            sid = node['service_id']
            service = store.require('service', sid, plan['service_versions'][sid])
            if not service.get('source_objects'):
                return False
            fields.update(service['source_objects'])
        else:
            return False
    return bool(fields) and all(store.require('object', oid)['source_id'] in demo_sources for oid in fields)


def private_name_download(runtime, plan, grant, principal):
    """Reuse the private demo export scope, without enabling sharing or token access."""
    from platform_core.resource_acl import verified_admin
    from execution.security.output_policy import output_authorization_requirements
    required = output_authorization_requirements(plan)
    if not required or not any(f['output_name'] == 'name' for f in required['identifier'].values()):
        return False
    return (verified_admin(runtime, principal)
            and account_qr_download_allowed(runtime, plan, grant, principal))


def _token_digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def read_active_delivery(runtime, flow, delivery_id, principal, plan=None, *, controlled=False):
    """Resolve the exact signed delivery under the caller's current plan and scope."""
    external = runtime.execution
    if flow.get('state') != 'query_completed' or not delivery_id or flow.get('delivery_id') != delivery_id:
        raise DomainError('这份查询结果已变化或不可用，请重新预览', 410)
    plan = plan or external.get(flow['execution_plan_id'], flow['execution_plan_version'])
    external.current(plan)
    if not controlled:
        from management.catalog.grading import direct
        from platform_core.resource_acl import plan_rights
        plan_rights(runtime,principal,plan,'compute' if plan.get('output_mode')=='aggregate' else 'view')
        direct(runtime,plan,principal)
    require_plan_scope(principal, runtime, plan)
    delivery = external.delivery.read(delivery_id, principal['id'], plan)
    if delivery['plan_id'] != plan['id'] or delivery['plan_version'] != plan['version']:
        raise DomainError('这份查询结果与当前方案不一致', 410)
    if (delivery['receipt'].get('data_read') or {}).get('mode')=='metadata_only':
        from management.catalog.grading import decide
        if decide(runtime,plan)['level']!=5:
            raise DomainError('之前仅生成资源说明，请按最新权限重新查询',409)
    return plan, delivery, external.store.require('grant', delivery['grant_id'])


def read_download(runtime, flow_id, delivery_id, principal, *, anonymous=False, account_qr=False):
    """Called while holding the execution and management locks."""
    external = runtime.execution
    flow = runtime.management.store.require('intake_flow', flow_id)
    demand = runtime.management.store.require('demand', flow['demand_id'])
    if not can_read_management(runtime, 'demand', demand, principal):
        raise DomainError('无权下载这次查询', 403)
    if flow.get('state') != 'query_completed' or flow.get('delivery_id') != delivery_id:
        raise DomainError('这份查询结果已变化或不可用，请重新预览', 410)
    plan = external.get(flow['execution_plan_id'], flow['execution_plan_version'])
    from management.catalog.grading import permit
    from platform_core.resource_acl import plan_rights
    plan_rights(runtime,principal,plan,'download')
    if anonymous or account_qr:plan_rights(runtime,principal,plan,'qr')
    grade=permit(runtime,plan,'download',principal)
    if anonymous or account_qr:
        permit(runtime,plan,'qr',principal)
    if anonymous and grade['level']!=1:
        raise DomainError('仅公开交付可匿名访问',403)
    permissions = download_permissions(plan, principal)
    if anonymous and grade['level']==1 and (policy_for(plan) or {}).get('origin')=='catalog':
        permissions['can_share']=permissions['can_download'] and not flow.get('dataset_service')
    permitted = permissions['can_share' if anonymous else 'can_download']
    if not permitted and not anonymous and not account_qr:
        permitted = private_name_download(runtime, plan, external.store.require('grant', flow['grant_id']), principal)
    if not permitted and account_qr:
        grant = external.store.require('grant', flow['grant_id'])
        permitted = account_qr_download_allowed(runtime, plan, grant, principal)
    if not permitted:
        raise DomainError('当前交付未授权此下载方式', 403)
    plan, delivery, grant = read_active_delivery(runtime, flow, delivery_id, principal, plan)
    if account_qr and delivery['grant_id'] != flow['grant_id']:
        raise DomainError('这份查询结果与当前授权不一致', 410)
    result = project_result(delivery['result'], principal, grant['min_group_size'],authorized=True,
                            calculation=plan.get('execution_policy', {}).get('calculation'))
    labels = {column['name']: column.get('label') for step in (flow.get('assistant_plan') or {}).get('steps', [])
              for column in step.get('outputs', [])}
    labels.update({column['name']:column['label']
                   for column in (flow.get('professional_preview') or {}).get('analysis_columns', [])})
    if dataset := flow.get('dataset_service'):
        if anonymous:
            raise DomainError('当前账户仅可查看授权范围内的统计，无法下载完整数据集', 403)
        labels.update({column['name']: column['label'] for column in dataset['columns']})
        delivery = {**delivery, 'dataset_metadata': {**dataset, 'issued_at': delivery['receipt']['issued_at']}}
    labels.update((flow.get('candidate_query') or {}).get('column_labels',{}))
    if not anonymous:
        from management.intake.skills import result_summary

        summary = result_summary(flow, result)
        if summary is not None:
            delivery = {**delivery,'skill_summary':summary}
        report = build_skill_report(flow, result, principal)
        if report is not None:
            delivery = {**delivery, 'skill_report': {
                **report, 'flow_id': flow_id,
                'plan_version': plan['version'], 'issued_at': delivery['receipt']['issued_at'],
            }}
    return delivery, result, labels


def cleaned_download(runtime, flow_id, delivery, labels, principal, cleaning_id):
    from execution.cleaning_product import cleaning_input, read_product

    context = cleaning_input(runtime, flow_id, delivery['id'], principal)
    product, result, report = read_product(context, cleaning_id)
    return {**delivery,'cleaning_report':{**report,'id':product['id'],
        'original_delivery':delivery['id'],'source_digest':product['source_digest'],'version':product['cleaning_version'],
        'created_at':product['updated_at'], 'options':product['options']},
        'skill_summary':None,'skill_report':None}, result, labels


def quality_download(runtime, flow_id, delivery, labels, principal, quality_id):
    from execution.dataset_quality_product import context_for, read_product

    context=context_for(runtime,flow_id,delivery['id'],principal)
    product,result,report=read_product(context,quality_id)
    return {**delivery,'dataset_quality':product,'dataset_quality_report':report},result,labels


def new_download_link(runtime, flow_id, delivery_id, principal, *, requires_login=False, cleaning_id=None,
                      file_format='xlsx', quality_id=None, analysis_id=None):
    external = runtime.execution
    issuer = runtime.account_store.account(principal['id'])
    if (not issuer or issuer.get('must_change_password')
            or level_for(issuer) != level_for(principal)):
        raise DomainError('请使用有效的平台账号生成扫码下载链接', 403)
    with external.lock, runtime.management.store.lock:
        flow = runtime.management.store.require('intake_flow', flow_id)
        requires_login = bool(requires_login or analysis_id or cleaning_id or quality_id or file_format == 'html' or has_skill_workbook(flow))
        delivery, _, labels = read_download(runtime, flow_id, delivery_id, principal,
                                       anonymous=not requires_login, account_qr=requires_login)
        if cleaning_id:
            cleaned_download(runtime, flow_id, delivery, labels, principal, cleaning_id)
        if quality_id:
            quality_download(runtime,flow_id,delivery,labels,principal,quality_id)
        if file_format == 'html':
            require_html_report(delivery)
        if analysis_id:
            run=external.store.require('analysis_run',analysis_id)
            if run['owner']!=principal['id'] or run['delivery']!=delivery_id:
                raise DomainError('分析版本不属于本次查询',403)
            read_download(runtime,flow_id,delivery_id,principal)
        delivery_expiry = delivery['receipt']['expires_at']
        expires_at = min(datetime.now(timezone.utc) + LINK_LIFETIME,
                         timestamp(delivery_expiry))
        token = secrets.token_urlsafe(32)
        external.store.save('query_file_link', _token_digest(token), {
            'issuer': principal['id'], 'account_level': level_for(principal),
            'flow_id': flow_id, 'delivery_id': delivery_id, 'expires_at': expires_at.isoformat(),
            'receipt_digest': delivery['receipt']['result_digest'], 'requires_login':requires_login,
            **({'cleaning_id':cleaning_id} if cleaning_id else {}),
            **({'quality_id':quality_id} if quality_id else {}),
            **({'analysis_id':analysis_id} if analysis_id else {}),
            'file_format':file_format,
        }, 0, principal['id'], '创建单份结果的限时扫码下载链接')
    return DOWNLOAD_PREFIX + token, expires_at.isoformat(), requires_login


def redeem_download_link(runtime, token, viewer=None):
    invalid = DomainError('下载链接已失效，请从原查询重新生成', 404)
    if not TOKEN_PATTERN.fullmatch(token):
        raise invalid
    external = runtime.execution
    with external.lock, runtime.management.store.lock:
        link = external.store.get('query_file_link', _token_digest(token))
        if not link or timestamp(link['expires_at']) <= datetime.now(timezone.utc):
            raise invalid
        flow = runtime.management.store.get('intake_flow', link['flow_id'])
        if not flow:
            raise invalid
        requires_login = link.get('requires_login', False) or link.get('cleaning_id') or link.get('quality_id') or has_skill_workbook(flow)
        if requires_login:
            if not viewer or viewer.get('must_change_password'):
                raise DomainError('请用发起查询的账号登录后下载', 401)
            if viewer['id'] != link['issuer']:
                raise DomainError('请用发起查询的账号下载', 403)
        principal = runtime.account_store.account(link['issuer'])
        if (not principal or principal.get('must_change_password')
                or level_for(principal) != link['account_level']):
            raise invalid
        try:
            delivery, result, labels = read_download(runtime, link['flow_id'], link['delivery_id'],
                                                     principal, anonymous=not requires_login,
                                                     account_qr=requires_login)
        except DomainError:
            raise invalid from None
        if delivery['receipt']['result_digest'] != link['receipt_digest']:
            raise invalid
        if analysis_id := link.get('analysis_id'):
            run=external.store.require('analysis_run',analysis_id)
            if run['owner']!=principal['id'] or run['delivery']!=delivery['id']:raise invalid
            return {**delivery,'analysis_export':dict(run_id=analysis_id,delivery_id=delivery['id'],
                product=run.get('product',''),revision=run['revision'],format='last',confirmed=True),
                'analysis_flow':link['flow_id']},None,None
        if cleaning_id := link.get('cleaning_id'):
            return cleaned_download(runtime, link['flow_id'], delivery, labels, principal, cleaning_id)
        if quality_id := link.get('quality_id'):
            return quality_download(runtime,link['flow_id'],delivery,labels,principal,quality_id)
        if link.get('file_format') == 'html':
            require_html_report(delivery)
            delivery = {**delivery, 'file_format':'html'}
        return delivery, result, labels
