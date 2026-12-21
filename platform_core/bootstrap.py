import os
from ipaddress import ip_address, ip_network
from pathlib import Path
from urllib.parse import quote
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from management.facade import Management
from platform_core.runtime import Runtime
from platform_core.storage import DomainError
from platform_core.accounts import AccountStore
from execution.evidence import Evidence
from execution.security.identity import LocalDemoIdentity
from execution.validation import validator
from external_api import router as external_router
from execution.control_plane import Execution
from api.execution.routes import create_router as execution_router
from api import platform_routes
from api.management import legacy_routes as management_legacy
from api.execution import legacy_routes as execution_legacy
from api.management.routes import create_router

ROOT=Path(__file__).resolve().parents[1]


def create_app(control_root=None,start_runtime=True,simulate=None,identity=None):
    root=Path(control_root or os.environ.get('MEDFABRIC_CONTROL_DIR',str(ROOT/'runtime')))
    environment=os.environ.get('MEDFABRIC_ENV','demo')
    if environment!='demo' and identity is None:
        raise RuntimeError('Real environments require an injected trusted identity provider; demo identities are not authentication.')
    evidence=Evidence(root/'execution'/'control.db',environment)
    management=Management(root/'management'/'control.db',evidence,environment)
    from management.catalog.sources import SourceRegistry
    from management.catalog.doris import DorisSources
    import medsim
    management.catalog.sources = SourceRegistry(management.store, medsim.DATA_DIR)
    management.catalog.doris = DorisSources(management.store)
    from management.catalog.connectors.service import ConnectedSources
    management.catalog.connected = ConnectedSources(management.catalog, root)
    runtime=Runtime(management,simulate=(os.environ.get('MEDFABRIC_SIMULATE')=='1') if simulate is None else simulate)
    from management.services.discovery import ServiceDiscovery
    runtime.service_discovery=ServiceDiscovery(runtime)
    from management.catalog.join_review import JoinReview
    management.catalog.join_review=JoinReview(runtime)
    from management.catalog.openalex import OpenAlex, SERVICES as OPENALEX_SERVICES
    runtime.openalex=OpenAlex(management.catalog)
    for service_id in OPENALEX_SERVICES:
        runtime.SERVICE_ASSET[service_id]='openalex_metadata'
    runtime.execution=Execution(runtime)
    from execution.external.governance import ExternalGovernance
    runtime.external_governance=ExternalGovernance(runtime)
    from management.catalog.field_changes import FieldChangeMonitor
    runtime.field_changes=FieldChangeMonitor(runtime)
    from management.catalog.semantic_worker import SemanticWorker
    from platform_core import model_queue
    runtime.model_queue=model_queue.ModelQueue(management.store.get("runtime_settings","models"))
    runtime.semantic_worker=SemanticWorker(management.store)
    import threading
    from api.resident import refresh as refresh_products
    stop_products=threading.Event()
    product_worker=threading.Thread(name="product-refresh",target=refresh_products,args=(runtime,stop_products),daemon=True)
    from management.catalog.imaging import ImagingSources
    runtime.imaging=ImagingSources(runtime,root)
    management.services.plan_reader=runtime.execution
    management.reconciliation.controller=runtime.execution.control
    management.services.validator=validator(runtime)
    @asynccontextmanager
    async def lifespan(app):
        try:
            if start_runtime:
                runtime.model_queue=model_queue.start(management.store)
                runtime.startup(start_background=False)
                from platform_core.field_confirmation import confirm_current_demo_fields
                field_migration=confirm_current_demo_fields(runtime,root/'security'/'field-confirmation-v1.json')
                if not field_migration['already_applied']:
                    print('[permissions] confirmed current demo field definitions:', field_migration['changed'], flush=True)
                from management.catalog.cohort_coverage import register_coverage_service, register_hba1c_dataset_service
                register_coverage_service(runtime)
                register_hba1c_dataset_service(runtime)
                if environment=='demo' and os.environ.get('MEDFABRIC_DEMO_SCENARIOS','1')!='0':
                    from platform_core.healthcare_scenarios import seed_healthcare
                    from platform_core.scenario_replacement import replace_legacy_scenarios
                    from platform_core.work_order_scenarios import seed_work_orders
                    runtime.demo_scenarios=seed_healthcare(runtime)
                    runtime.scenario_replacement=replace_legacy_scenarios(runtime)
                    runtime.work_order_scenarios=seed_work_orders(runtime)
                from platform_core.dataset_quality_demo import retire_dataset_quality_demo
                retire_dataset_quality_demo(runtime)
                from management.catalog.operations_statistics import register_operations_services
                register_operations_services(runtime)
                from management.catalog.grading import start as start_grading
                start_grading(runtime)
                runtime.semantic_worker.restore_confirmations()
                runtime.semantic_worker.retire_old_retries()
                from management.services.discovery import DiscoveryCatalog
                DiscoveryCatalog(runtime).migrate_candidates()
                runtime.start_background()
                runtime.execution.start()
                runtime.external_governance.start()
                runtime.openalex.start()
                management.catalog.doris.start(management.catalog)
                management.catalog.connected.start()
                runtime.service_discovery.start()
                management.catalog.join_review.start()
                runtime.field_changes.start()
                runtime.imaging.start()
                runtime.semantic_worker.thread.start()
                product_worker.start()
            yield
        finally:
            stop_products.set()
            runtime.model_queue.close()
            runtime.semantic_worker.close()
            runtime.imaging.close()
            runtime.field_changes.close()
            runtime.service_discovery.close()
            management.catalog.join_review.close()
            management.catalog.connected.close()
            management.catalog.doris.close()
            if runtime.openalex is not None:
                runtime.openalex.close()
            runtime.external_governance.close()
            runtime.execution.close()
            runtime.shutdown()
            if model_queue.queue is runtime.model_queue:model_queue.queue=model_queue.ModelQueue()
    app=FastAPI(title='灵织 · 数据编织平台',lifespan=lifespan)
    app.state.runtime=runtime
    app.state.accounts=AccountStore(root/'security'/'accounts.sqlite3')
    runtime.account_store=app.state.accounts
    runtime.execution.security.accounts=runtime.account_store
    runtime.execution.security.resident_runtime=runtime
    app.state.identity=identity or LocalDemoIdentity()
    from api.result_downloads import create_router as file_router
    from execution.result_downloads import DOWNLOAD_PREFIX, TOKEN_PATTERN

    download_network = os.environ.get('MEDFABRIC_DOWNLOAD_NETWORK')
    download_network = ip_network(download_network) if download_network else None

    @app.middleware('http')
    async def account_gate(request:Request,call_next):
        from platform_core.resource_acl import state
        state.set({'runtime':runtime})
        path=request.url.path
        if path.startswith('/static/'):
            path=path.lower()
        test_client=bool(request.client and request.client.host=='testclient')
        if download_network is not None and not test_client:
            try:
                peer=ip_address(request.client.host if request.client else '')
            except ValueError:
                peer=None
            if not peer or not peer.is_loopback:
                file_request=(request.method=='GET' and path.startswith(DOWNLOAD_PREFIX)
                              and TOKEN_PATTERN.fullmatch(path[len(DOWNLOAD_PREFIX):]))
                if not peer or peer not in download_network or not file_request:
                    return JSONResponse({'error':'此地址仅接收局域网扫码下载'}, status_code=403,
                                        headers={'Cache-Control':'no-store'})
        from platform_core.workspaces import session_user
        if path.startswith('/static/') and ('\\' in path or any(part in ('.','..','') or part.endswith((' ','.')) or ':' in part for part in path[1:].split('/'))):
            return JSONResponse({'error':'无效路径'}, status_code=404)
        public_api=path in ('/api/admin/auth/login','/api/admin/auth/logout','/api/admin/auth/session','/api/admin/auth/password','/api/health','/api/auth/login','/api/auth/register','/api/auth/logout','/api/auth/password','/api/auth/session')
        if not test_client and not public_api:
            user=session_user(request)
            if path.startswith('/api/') and not user:
                return JSONResponse({'error':'请先登录平台'},status_code=401,headers={'Cache-Control':'no-store'})
            is_page=platform_routes.is_workspace_page(path)
            is_login=path.rstrip('/') in platform_routes.WORKSPACE_LOGINS
            if is_page and not is_login and (not user or user.get('must_change_password')):
                target=path+('?' + request.url.query if request.url.query else '')
                login_page=platform_routes.workspace_login(path)
                change='&change=1' if user else ''
                return RedirectResponse(login_page+'?return='+quote(target,safe='')+change,
                                        status_code=303,headers={'Cache-Control':'no-store'})
            if user and user.get('must_change_password') and path.startswith('/api/'):
                return JSONResponse({'error':'首次登录后请先修改临时密码'},status_code=403,headers={'Cache-Control':'no-store'})
        response=await call_next(request)
        # Revalidate the workspace shell and its module graph, including dynamic imports.
        if request.method in ('GET','HEAD') and (
                path.rstrip('/') in platform_routes.WORKSPACE_ENTRIES or
                (path.startswith('/static/') and path.endswith(('.html','.js','.css')))):
            response.headers['Cache-Control']='private, no-cache'
        return response
    from execution.security.legacy_guard import install
    install(app)
    @app.exception_handler(DomainError)
    async def domain_error(request:Request,exc:DomainError):
        from platform_core.resource_acl import Missing
        details={'resources':exc.resources,'operation':exc.action,'operations':getattr(exc,'operations',[exc.action])} if isinstance(exc,Missing) else {}
        from platform_core.feedback import feedback
        return JSONResponse({'error':str(exc),**details,**feedback(exc)},status_code=exc.status)
    from api.auth import create_router as auth_router
    from api.resource_permissions import create_router as resource_router
    app.include_router(resource_router(runtime,app.state.identity))
    app.include_router(file_router(runtime,app.state.identity))
    for router in (auth_router(),platform_routes.create_router(runtime),management_legacy.create_router(runtime,app.state.identity),
                   execution_legacy.create_router(runtime),create_router(runtime,identity or LocalDemoIdentity())):
        app.include_router(router)
    app.include_router(external_router)
    from execution.external.routes import create_router as external_governance_router
    app.include_router(external_governance_router(runtime,app.state.identity))
    app.include_router(execution_router(runtime,app.state.identity))
    from api.source_center import create_router as source_center_router
    app.include_router(source_center_router(runtime,app.state.identity))
    from api.portal import create_router as portal_router
    app.include_router(portal_router(runtime,app.state.identity))
    from api.resident import router as resident_router
    app.include_router(resident_router(runtime,app.state.identity))
    from api.data_access import create_router as data_access_router
    app.include_router(data_access_router(runtime,app.state.identity))
    from api.topic3_routes import create_router as topic3_router
    app.include_router(topic3_router(runtime,app.state.identity))
    app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
    return app
