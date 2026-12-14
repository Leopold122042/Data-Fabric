"""Short-lived fixed-recipe process. Not an OS boundary for untrusted code."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from platform_core.storage import DomainError


def compute(kind, paths, params, minimum, service=None):
    request = [kind, [str(p.resolve()) for p in paths], params, minimum, service]
    return dispatch(request)


def dispatch(request):
    env = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'SystemDrive') if k in os.environ}
    try:
        with tempfile.TemporaryDirectory() as work:
            proc = subprocess.run(
                [sys.executable, '-I', '-B', str(Path(__file__).resolve())],
                input=json.dumps(request, allow_nan=False).encode(), stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=45 if request[0]=="analysis" else 12, check=True, cwd=work,
                env={**env, 'OPENBLAS_NUM_THREADS':'1', 'OMP_NUM_THREADS':'1', 'MKL_NUM_THREADS':'1', 'TEMP': work, 'TMP': work, 'TMPDIR': work},
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        reply = json.loads(proc.stdout)
        if 'error' in reply:
            raise DomainError(reply['error'], reply['status'])
        return reply['result']
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError):
        raise DomainError('独立统计任务未完成，请检查来源或缩小计算范围', 503) from None


def run(kind, paths, params, minimum, service):
    if type(minimum) is not int or minimum < 0:
        raise DomainError('统计参数无效')
    if kind == 'sandbox' and not paths:
        from execution.sandbox_products import transform
        return transform(**params)
    if kind == 'analysis' and not paths:
        from execution.analysis_ops import execute
        return execute(**params)
    if kind == 'research' and not paths:
        from execution.research import analyze
        return analyze(**params)
    if kind == 'coverage' and len(paths) == 2:
        from execution.cohort_coverage import compute_coverage, validate_coverage_result
        result = compute_coverage(list(map(Path, paths)), params, minimum)
        if validate_coverage_result(result, minimum):
            return result
    elif kind == 'operations' and len(paths) == 1:
        from execution.operations_statistics import compute_operations
        return compute_operations(Path(paths[0]), service, params, minimum)
    raise DomainError('未通过统计服务输出检查', 409)


if __name__ == '__main__':
    try:
        response = {'result': run(*json.load(sys.stdin.buffer))}
    except DomainError as exc:
        response = {'error': str(exc), 'status': exc.status}
    print(json.dumps(response, allow_nan=False))
