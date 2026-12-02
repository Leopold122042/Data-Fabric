"""Access and short-lived file links for a single signed query delivery."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from execution.security.control import timestamp
from execution.skill_report import build_skill_report
from execution.security.output_policy import field_classification, policy_for
from management.catalog.cohort_coverage import COVERAGE_SERVICE
from management.catalog.openalex import SERVICES as OPENALEX_SERVICES
from management.catalog.operations_statistics import OPERATIONS_RECIPES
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
    if plan.get('output_mode') != 'aggregate' or policy.get('min_group_size', 0) < 5:
        return False
    return ((origin == 'builtin:cohort_coverage' and services == {COVERAGE_SERVICE})
            or (origin == 'builtin:operations_statistics' and len(services) == 1
                and services <= OPERATIONS_RECIPES.keys()))


def download_permissions(plan, principal):
    permitted = bool(plan and plan.get('circulation_mode') == 'download' and file_output_allowed(plan))
    if permitted:
        try:
            require_action(principal, 'delivery.download')
        except DomainError:
            permitted = False
    return {'can_download': permitted, 'can_share': permitted and _anonymous_allowed(plan)}


def _token_digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def read_download(runtime, flow_id, delivery_id, principal, *, anonymous=False):
    """Called while holding the execution and management locks."""
    external = runtime.execution
    flow = runtime.management.store.require('intake_flow', flow_id)
    demand = runtime.management.store.require('demand', flow['demand_id'])
    if not can_read_management(runtime, 'demand', demand, principal):
        raise DomainError('无权下载这次查询', 403)
    if flow.get('state') != 'query_completed' or flow.get('delivery_id') != delivery_id:
        raise DomainError('这份查询结果已变化或不可用，请重新预览', 410)
    plan = external.get(flow['execution_plan_id'], flow['execution_plan_version'])
    permissions = download_permissions(plan, principal)
    if not permissions['can_share' if anonymous else 'can_download']:
        raise DomainError('当前交付未授权此下载方式', 403)
    external.current(plan)
    require_plan_scope(principal, runtime, plan)
    delivery = external.delivery.read(delivery_id, principal['id'], plan)
    if delivery['plan_id'] != plan['id'] or delivery['plan_version'] != plan['version']:
        raise DomainError('这份查询结果与当前方案不一致', 410)
    grant = external.store.require('grant', delivery['grant_id'])
    result = project_result(delivery['result'], principal, grant['min_group_size'],
                            calculation=plan.get('execution_policy', {}).get('calculation'))
    labels = {column['name']: column.get('label') for step in (flow.get('assistant_plan') or {}).get('steps', [])
              for column in step.get('outputs', [])}
    labels.update({column['name']:column['label']
                   for column in (flow.get('professional_preview') or {}).get('analysis_columns', [])})
    if dataset := flow.get('dataset_service'):
        if anonymous or level_for(principal) < 2:
            raise DomainError('当前账户仅可查看授权范围内的统计，无法下载完整数据集', 403)
        labels.update({column['name']: column['label'] for column in dataset['columns']})
        delivery = {**delivery, 'dataset_metadata': {**dataset, 'issued_at': delivery['receipt']['issued_at']}}
    labels.update((flow.get('candidate_query') or {}).get('column_labels',{}))
    from management.intake.skills import result_summary

    summary = result_summary(flow, result)
    if summary is not None:
        delivery = {**delivery,'skill_summary':summary}
    if not anonymous:
        report = build_skill_report(flow, result, principal)
        if report is not None:
            delivery = {**delivery, 'skill_report': {
                **report, 'flow_id': flow_id,
                'plan_version': plan['version'], 'issued_at': delivery['receipt']['issued_at'],
            }}
    return delivery, result, labels


def new_download_link(runtime, flow_id, delivery_id, principal):
    external = runtime.execution
    issuer = runtime.account_store.account(principal['id'])
    if (not issuer or issuer.get('must_change_password')
            or level_for(issuer) != level_for(principal)):
        raise DomainError('请使用有效的平台账号生成扫码下载链接', 403)
    with external.lock, runtime.management.store.lock:
        delivery, _, _ = read_download(runtime, flow_id, delivery_id, principal, anonymous=True)
        expires_at = min(datetime.now(timezone.utc) + LINK_LIFETIME,
                         timestamp(delivery['receipt']['expires_at']))
        token = secrets.token_urlsafe(32)
        external.store.save('query_file_link', _token_digest(token), {
            'issuer': principal['id'], 'account_level': level_for(principal),
            'flow_id': flow_id, 'delivery_id': delivery_id, 'expires_at': expires_at.isoformat(),
            'receipt_digest': delivery['receipt']['result_digest'],
        }, 0, principal['id'], '创建单份表格的限时扫码下载链接')
    return DOWNLOAD_PREFIX + token, expires_at.isoformat()


def redeem_download_link(runtime, token):
    invalid = DomainError('下载链接已失效，请从原查询重新生成', 404)
    if not TOKEN_PATTERN.fullmatch(token):
        raise invalid
    external = runtime.execution
    with external.lock, runtime.management.store.lock:
        link = external.store.get('query_file_link', _token_digest(token))
        if not link or timestamp(link['expires_at']) <= datetime.now(timezone.utc):
            raise invalid
        principal = runtime.account_store.account(link['issuer'])
        if (not principal or principal.get('must_change_password')
                or level_for(principal) != link['account_level']):
            raise invalid
        try:
            delivery, result, labels = read_download(runtime, link['flow_id'], link['delivery_id'],
                                                     principal, anonymous=True)
        except DomainError:
            raise invalid from None
        if delivery['receipt']['result_digest'] != link['receipt_digest']:
            raise invalid
        return delivery['id'], result, labels
