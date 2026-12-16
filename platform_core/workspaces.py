"""Select the credential from the route, never from caller-supplied role flags."""
from api.platform_routes import workspace_login


def admin_route(path):
    path = path.rstrip('/')
    if not path.startswith('/api/'):
        return workspace_login(path.lower()) == '/admin/login'
    if path.startswith(('/api/portal/maintenance/', '/api/portal/skills/')) or path in {
        '/api/portal/service-discovery/run', '/api/portal/service-discovery/schedule'
    }:
        return True
    if path.startswith('/api/portal/permissions/'):
        return path.split('/')[-1] not in {'mine', 'notice', 'apply', 'withdraw'}
    if path.startswith('/api/portal/data-access/'):
        return path.split('/')[-1] in {'center', 'change', 'review', 'policy', 'withdraw', 'history'}
    return path not in {'/api/access', '/api/health'} and not path.startswith(
        ('/api/auth/', '/api/portal/', '/api/report/'))


def cookie(request):
    return 'mf_admin_session' if admin_route(request.url.path) else 'mf_session'


def session_user(request):
    return request.app.state.accounts.principal(
        request.cookies.get(cookie(request)), admin=admin_route(request.url.path))
