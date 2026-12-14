"""Prevent request-body identity spoofing on compatibility endpoints."""
from fastapi.responses import JSONResponse
from platform_core.storage import DomainError
from platform_core.access import require_resource,require_action


def install(app):
    @app.middleware('http')
    async def guard(request,call_next):
        path=request.url.path
        if path.startswith('/api/') and not path.startswith(('/api/external/','/api/management/','/api/execution/')):
            # Authentication entry points must reach their own handlers before
            # an authenticated principal exists. The account gate and auth
            # router enforce the correct public/session rules for each route.
            if path in {'/api/admin/auth/login', '/api/admin/auth/logout', '/api/auth/login', '/api/auth/register', '/api/auth/logout', '/api/health'}:
                return await call_next(request)
            try:
                user=app.state.identity.principal(request);request.state.principal=user
                if path in ('/api/overview', '/api/cockpit') and user['role'] not in ('platform', 'auditor'):
                    raise DomainError('全平台统计仅对平台方及审计方开放',403)
                # Auditing metadata is distinct from patient/query access and
                # from operations that mutate rules or risk dispositions.
                read_resource = ({'/api/security/overview':'risk','/api/security/audit':'risk',
                                  '/api/security/risks':'risk','/api/orchestrator':'rule',
                                  '/api/events':'event','/api/stream':'event'}.get(path) if request.method=='GET' else None)
                if read_resource:
                    require_resource(user,read_resource)
                    return await call_next(request)
                if path=='/api/orchestrator/patrol':require_action(user,'rule.patrol')
                elif path.startswith('/api/rules/') and path.endswith('/toggle'):require_action(user,'rule.toggle')
                elif path.startswith('/api/security/risks/') and path.endswith('/resolve'):require_action(user,'risk.resolve')
                # These handlers check ownership and current resource ACLs themselves.
                import re
                controlled_run=request.method=='POST' and re.fullmatch(
                    r'/api/portal/(?:sandbox|research|federation|queries/[^/]+/analysis|service-discovery/[^/]+)/run',path)
                restricted=path.startswith(('/api/patients','/api/search','/api/query/','/api/graph','/api/tasks','/api/security/')) or '/invoke' in path or (path.endswith('/run') and not controlled_run) or '/toggle' in path or path.endswith('/patrol')
                if restricted and app.state.runtime.management.store.environment!='demo':raise DomainError('真实执行授权尚未接入，旧演示入口关闭',503)
                if restricted and user['role']!='platform':raise DomainError('旧演示入口仅供本机平台方；请通过B方案授权执行',403)
            except DomainError as exc:return JSONResponse({'error':str(exc)},status_code=exc.status)
        return await call_next(request)
