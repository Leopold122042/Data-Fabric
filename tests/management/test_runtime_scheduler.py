import tempfile
import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from platform_core.bootstrap import create_app
from platform_core.model_queue import ModelQueue, role, Deferred
from platform_core.storage import Store


class Scheduling(unittest.TestCase):
    def test_query_overtakes_waiting_background(self):
        q=ModelQueue({'mode':'performance'})
        output=[]
        def call(priority):
            with role(priority,str(priority)),q.slot():
                output.append(priority)
        with q.slot():
            threads=[threading.Thread(target=call,args=(p,)) for p in (4,3,2,1,0)]
            for t in threads:t.start()
            for _ in range(100):
                if len(q.status()['waiting'])==len(threads):break
                time.sleep(.01)
            self.assertEqual(len(q.status()['waiting']),5)
        for t in threads:t.join(2)
        self.assertEqual(output,[0,1,2,3,4])

    def test_modes(self):
        q=ModelQueue()
        with role(2,'字段定义'),q.slot():pass
        self.assertGreater(q.status()['cooldown'],0)
        with q.slot():self.assertEqual(q.status()['active'],'用户查询')
        for mode,paused in [('eco',False),('balanced',True)]:
            q.configure(mode,paused)
            with self.assertRaises(Deferred),role(2,'字段定义'),q.slot():pass
            with q.slot():pass
        self.assertEqual(q.status()['waiting'],[])

    def test_history(self):
        with tempfile.TemporaryDirectory() as d:
            store=Store(Path(d)/'test.db')
            first=store.save('test','a',{'value':1})
            store.save('test','a',{'value':2},first['version'])
            self.assertEqual(store.list('test',first['updated_at']),[first])
            self.assertEqual([v['value'] for v in store.list('test')],[2])

    def test_admin_settings(self):
        with tempfile.TemporaryDirectory() as d:
            path='/api/management/field-library/runtime'
            with TestClient(create_app(d,start_runtime=False),headers={'X-Demo-Role':'platform'}) as c:
                self.assertEqual(c.get(path).json()['mode'],'balanced')
                self.assertEqual(c.post(path,json={'mode':'eco'},headers={'X-Demo-Role':'requester'}).status_code,403)
                self.assertEqual(c.post(path,json={'mode':'invalid'}).status_code,422)
                self.assertEqual(c.post(path,json={'mode':'eco','paused':True}).status_code,200)
            with TestClient(create_app(d,start_runtime=False),headers={'X-Demo-Role':'platform'}) as c:
                self.assertTrue(c.get(path).json()['paused'])
                self.assertEqual(c.post(path,json={'paused':False}).json()['mode'],'eco')
