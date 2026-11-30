"""Authenticated workbook export and one-file anonymous download links."""
import os
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from execution.result_downloads import (DOWNLOAD_PREFIX, new_download_link,
                                        read_download, redeem_download_link)
from execution.result_workbook import result_workbook
from platform_core.storage import DomainError


_FILE_HEADERS = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
                 'X-Content-Type-Options': 'nosniff'}
_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


def _response(delivery_id, result, labels, *, dataset=None):
    filename = ''.join(c for c in delivery_id if c.isascii() and (c.isalnum() or c in '-_'))
    return Response(result_workbook(result, labels=labels, dataset=dataset), media_type=_XLSX, headers={
        **_FILE_HEADERS, 'Content-Disposition': f'attachment; filename="query-result-{filename}.xlsx"',
    })


def create_router(runtime, identity):
    router = APIRouter(tags=['查询结果表格'])
    configured = os.environ.get('MEDFABRIC_DOWNLOAD_ORIGIN', '').rstrip('/')
    origin = urlsplit(configured)
    if configured and (origin.scheme not in ('http', 'https') or not origin.hostname
                       or origin.username or origin.password or origin.path or origin.query or origin.fragment):
        raise RuntimeError('MEDFABRIC_DOWNLOAD_ORIGIN must be an HTTP(S) origin without credentials or a path')

    @router.get('/api/portal/queries/{flow_id}/download')
    def download(flow_id: str, delivery_id: str, request: Request):
        principal = identity.principal(request)
        with runtime.execution.lock, runtime.management.store.lock:
            delivery, result, labels = read_download(runtime, flow_id, delivery_id, principal)
        return _response(delivery['id'], result, labels, dataset=delivery.get('dataset_metadata'))

    @router.post('/api/portal/queries/{flow_id}/download-link')
    async def create_link(flow_id: str, request: Request):
        principal = identity.principal(request)
        body = await request.json()
        delivery_id = body.get('delivery_id') if isinstance(body, dict) else None
        if not isinstance(delivery_id, str) or not delivery_id:
            raise DomainError('请先预览需要下载的查询结果')
        path, expires_at = await run_in_threadpool(new_download_link, runtime, flow_id, delivery_id, principal)
        return JSONResponse({'url': configured + path, 'expires_at': expires_at}, headers=_FILE_HEADERS)

    @router.get(DOWNLOAD_PREFIX + '{token}', include_in_schema=False)
    def anonymous_download(token: str):
        try:
            return _response(*redeem_download_link(runtime, token))
        except DomainError as exc:
            return JSONResponse({'error': str(exc)}, status_code=exc.status, headers=_FILE_HEADERS)

    return router
