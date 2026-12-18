"""Workbook export and QR links for authorized query deliveries."""
import os
import socket
from ipaddress import IPv4Address, ip_address, ip_network
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from execution.result_downloads import (DOWNLOAD_PREFIX, cleaned_download, new_download_link, quality_download,
                                        read_download, redeem_download_link)
from execution.result_workbook import result_workbook
from execution.skillhub_report import REPORT_CSP, build_html, require_html_report
from management.intake.skills import control_root
from platform_core.storage import DomainError


_FILE_HEADERS = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
                 'X-Content-Type-Options': 'nosniff'}
_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
_LAN_NETWORKS = tuple(ip_network(value) for value in ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))


def _lan_ipv4():
    candidates = []
    try:
        # UDP connect selects the outbound interface without sending a packet.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1', 9))
            candidates.append(probe.getsockname()[0])
    except OSError:
        pass
    try:
        candidates.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    for candidate in candidates:
        try:
            address = IPv4Address(candidate)
        except ValueError:
            continue
        if any(address in network for network in _LAN_NETWORKS):
            return str(address)
    raise DomainError('未找到可供手机访问的局域网地址，请将电脑连接到 Wi-Fi 后重新生成二维码', 503)


def _download_origin(request, configured):
    if configured:
        return configured
    host = request.url.hostname or ''
    try:
        local = ip_address(host).is_loopback or host == '0.0.0.0'
    except ValueError:
        local = host.lower() == 'localhost'
    if not local:
        return ''
    address = _lan_ipv4()
    port = request.url.port
    suffix = f':{port}' if port is not None else ''
    return f'{request.url.scheme}://{address}{suffix}'


def _response(delivery, result, labels, root):
    if product := delivery.get('dataset_quality'):
        from execution.dataset_quality_bundle import build_bundle

        bundle=build_bundle(product,result,delivery['dataset_quality_report'])
        return Response(bundle,media_type='application/zip',headers={
            **_FILE_HEADERS,'Content-Disposition':f'attachment; filename="dataset-{product["id"]}.zip"',
        })
    filename = ''.join(c for c in delivery['id'] if c.isascii() and (c.isalnum() or c in '-_'))
    if delivery.get('file_format') == 'html':
        html = build_html(root, require_html_report(delivery), labels)
        return Response(html, media_type='text/html', headers={
            **_FILE_HEADERS, 'Content-Security-Policy': f'sandbox allow-scripts; {REPORT_CSP}',
            'Content-Disposition': f'attachment; filename="skill-report-{filename}.html"',
        })
    cleaning = delivery.get('cleaning_report')
    workbook = result_workbook(result, labels=labels, dataset=delivery.get('dataset_metadata'),
                               summary=delivery.get('skill_summary'), report=delivery.get('skill_report'),
                               cleaning=cleaning,data_read=(delivery.get('receipt') or {}).get('data_read'))
    if cleaning:
        filename = cleaning['id']
    return Response(workbook, media_type=_XLSX, headers={
        **_FILE_HEADERS, 'Content-Disposition': f'attachment; filename="query-result-{filename}.xlsx"',
    })


def create_router(runtime, identity):
    router = APIRouter(tags=['查询结果表格'])
    root = control_root(runtime.management.store)
    configured = os.environ.get('MEDFABRIC_DOWNLOAD_ORIGIN', '').rstrip('/')
    origin = urlsplit(configured)
    if configured and (origin.scheme not in ('http', 'https') or not origin.hostname
                       or origin.username or origin.password or origin.path or origin.query or origin.fragment):
        raise RuntimeError('MEDFABRIC_DOWNLOAD_ORIGIN must be an HTTP(S) origin without credentials or a path')

    @router.get('/api/portal/queries/{flow_id}/download')
    def download(flow_id: str, delivery_id: str, request: Request, cleaning_id: str | None = None,
                 file_format: Literal['xlsx', 'html'] = 'xlsx', quality_id: str | None = None):
        principal = identity.principal(request)
        if (file_format=='html' and (cleaning_id or quality_id)) or (quality_id and cleaning_id):
            raise DomainError('请一次选择一种结果文件类型')
        with runtime.execution.lock, runtime.management.store.lock:
            delivery, result, labels = read_download(runtime, flow_id, delivery_id, principal)
            if cleaning_id:
                delivery, result, labels = cleaned_download(runtime, flow_id, delivery, labels, principal, cleaning_id)
            if quality_id:
                delivery,result,labels=quality_download(runtime,flow_id,delivery,labels,principal,quality_id)
            response=_response({**delivery, 'file_format':file_format}, result, labels, root)
            if runtime.execution.store.require('grant',delivery['grant_id']).get('protection'):
                from platform_core.safeguards import audit
                audit(runtime,principal['id'],'文件交付',delivery=delivery_id,flow=flow_id,format=file_format)
            return response

    @router.post('/api/portal/queries/{flow_id}/download-link')
    async def create_link(flow_id: str, request: Request):
        principal = identity.principal(request)
        body = await request.json()
        delivery_id = body.get('delivery_id') if isinstance(body, dict) else None
        if not isinstance(delivery_id, str) or not delivery_id:
            raise DomainError('请先预览需要下载的查询结果')
        cleaning_id = body.get('cleaning_id')
        if cleaning_id is not None and (not isinstance(cleaning_id, str) or not cleaning_id or len(cleaning_id)>80):
            raise DomainError('清洗结果编号无效')
        quality_id=body.get('quality_id')
        if quality_id is not None and (not isinstance(quality_id,str) or not quality_id or len(quality_id)>80):
            raise DomainError('数据集质量版本编号无效')
        requires_login = body.get('requires_login', False)
        if type(requires_login) is not bool:
            raise DomainError('下载链接类型无效')
        file_format = body.get('file_format', 'xlsx')
        if (file_format not in ('xlsx','html') or (file_format=='html' and (cleaning_id or quality_id))
                or (cleaning_id and quality_id)):
            raise DomainError('此结果不支持所选的下载文件类型')
        analysis_id=body.get('analysis_id')
        if analysis_id is not None and (not isinstance(analysis_id,str) or not 0<len(analysis_id)<100
                or quality_id or cleaning_id or file_format!='xlsx'):
            raise DomainError('请选择单个分析版本')
        path, expires_at, requires_login = await run_in_threadpool(
            new_download_link, runtime, flow_id, delivery_id, principal, requires_login=requires_login,
            cleaning_id=cleaning_id, file_format=file_format, quality_id=quality_id,analysis_id=analysis_id)
        link_origin = await run_in_threadpool(_download_origin, request, '' if requires_login else configured)
        return JSONResponse({'url':link_origin + path,'expires_at':expires_at,'requires_login':requires_login},
                            headers=_FILE_HEADERS)

    @router.get(DOWNLOAD_PREFIX + '{token}', include_in_schema=False)
    def redeem_link(token: str, request: Request):
        try:
            viewer = runtime.account_store.principal(request.cookies.get('mf_session'))
            delivery, result, labels = redeem_download_link(runtime, token, viewer)
            if delivery.get('analysis_export'):
                import base64
                from execution.analysis_flow import handle
                file=handle(runtime,viewer,delivery['analysis_flow'],'export',delivery['analysis_export'])
                response=Response(base64.b64decode(file['xlsx']),media_type=_XLSX,headers={
                    **_FILE_HEADERS,'Content-Disposition':'attachment; filename="analysis.xlsx"'})
            else:
                response = _response(delivery, result, labels, root)
        except DomainError as exc:
            if exc.status == 401:
                login = '/user/login?' + urlencode({'return':request.url.path})
                return RedirectResponse(login, status_code=303, headers=_FILE_HEADERS)
            return JSONResponse({'error': str(exc)}, status_code=exc.status, headers=_FILE_HEADERS)
        runtime.management.evidence.record({
            'object_kind':'delivery','object_id':delivery['id'],'object_version':delivery['version'],
            'environment':delivery['environment'],'status':'success',
            'task_scope':('qr_quality_dataset_download' if delivery.get('dataset_quality') else
                          'qr_html_report_download' if delivery.get('file_format')=='html' else 'qr_workbook_download'),
            'actor':delivery['actor'],'delivery_id':delivery['id'],
        })
        return response

    return router
