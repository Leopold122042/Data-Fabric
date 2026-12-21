"""Process-local admission control for the platform's single model worker pool."""
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count

from platform_core.storage import DomainError

MODES = ('eco', 'balanced', 'performance')
ROLE = ContextVar('model_role', default=None)
BACKGROUND = {
    'field-semantics': (2, '字段定义'),
    'catalog-join-review': (3, '关联发现'),
    'catalog-grading': (4, '字段分级'),
    'service-discovery': (4, '服务发现'),
    'product-refresh': (4, '产品刷新'),
}


@contextmanager
def role(priority, name):
    token = ROLE.set((priority, name))
    try:
        yield
    finally:
        ROLE.reset(token)


class Deferred(Exception):
    pass


class ModelQueue:
    def __init__(self, settings=None):
        settings = settings or {}
        self.mode = settings.get('mode', 'balanced')
        self.paused = settings.get('paused', False)
        self.cv = threading.Condition()
        self.pending = {}
        self.active = None
        self.sequence = count()
        self.cooldown = 0
        self.closed = False

    def configure(self, mode, paused):
        with self.cv:
            self.mode, self.paused = mode, paused
            self.cv.notify_all()

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def enabled(self, priority):
        return priority < 2 or (not self.paused and self.mode != 'eco')

    def status(self):
        with self.cv:
            return dict(mode=self.mode, paused=self.paused, active=self.active,
                        waiting=[self.pending[k] for k in sorted(self.pending)],
                        cooldown=max(0, int(self.cooldown-time.monotonic())) if self.mode=='balanced' else 0)

    @contextmanager
    def slot(self, default='用户查询'):
        priority, name = ROLE.get() or BACKGROUND.get(threading.current_thread().name, (0, default))
        paced = priority >= 2 or name in ('手动字段补全','关联发现','服务发现')
        ticket = (priority, next(self.sequence))
        with self.cv:
            self.pending[ticket] = name
            try:
                while True:
                    if self.closed:
                        raise DomainError('模型调度已停止', 503)
                    if (priority == 2 and not self.enabled(priority)) or (name=='手动字段补全' and self.paused):
                        raise Deferred()
                    delay = self.cooldown-time.monotonic() if paced and self.mode=='balanced' else 0
                    if not self.active and self.enabled(priority) and ticket == min(self.pending) and delay <= 0:
                        break
                    self.cv.wait(delay if delay>0 else None)
                self.active = name
                started = time.monotonic()
            finally:
                del self.pending[ticket]
                self.cv.notify_all()
        try:
            yield
        finally:
            with self.cv:
                self.active = None
                now = time.monotonic()
                self.cooldown = max(self.cooldown, now + (max(20, min(120, 2*(now-started))) if paced else 5))
                self.cv.notify_all()


# The desktop server has one runtime per process. Tests without a lifespan do
# not share persisted settings or start background workers.
queue = ModelQueue()


def start(store):
    global queue
    queue = ModelQueue(store.get('runtime_settings','models'))
    return queue


def slot(default='用户查询'):
    return queue.slot(default)
