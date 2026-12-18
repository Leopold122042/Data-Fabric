"""Isolated synthetic cross-provider exercise. No external hosts or platform grants."""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import sqlite3
import threading
from contextlib import closing

from platform_core.safeguards import check_terms, audit
from platform_core.storage import DomainError, now, new_id

CASE='protection_exercise'


def compute(minimum):
    with closing(sqlite3.connect(':memory:')) as db:
        db.executescript('''
            CREATE TABLE population(person TEXT PRIMARY KEY, district TEXT);
            CREATE TABLE environment(district TEXT PRIMARY KEY, pm REAL);
            CREATE TABLE health(person TEXT PRIMARY KEY, visits INT);
        ''')
        for district,n,pm in [('东区',32,22),('西区',24,38),('北区',3,26)]:
            db.execute('INSERT INTO environment VALUES (?,?)',(district,pm))
            for i in range(n):
                pid=district+str(i)
                db.execute('INSERT INTO population VALUES (?,?)',(pid,district))
                db.execute('INSERT INTO health VALUES (?,?)',(pid,int(i%2==0)))
        rows=db.execute('''SELECT district,pm,count(DISTINCT person),sum(visits)
            FROM population JOIN environment USING(district) JOIN health USING(person)
            GROUP BY district,pm HAVING count(DISTINCT person)>=? AND sum(visits)>=? AND count(*)-sum(visits)>=? ORDER BY district''',(minimum,)*3).fetchall()
        control=db.execute('SELECT round(avg(pm),2) FROM environment').fetchone()[0]
        return rows,control


def authorize(case,actor,token):
    if not isinstance(token,str) or not hmac.compare_digest(case['digest'],hashlib.sha256(token.encode()).hexdigest()):
        raise DomainError('演示凭证无效',403)
    return check_terms(case['terms'],actor,'科研',{'compute','join','token'})


def exercise(rt,actor,body):
    store=rt.execution.store
    op=body.get('op')
    with rt.execution.lock:
        if op=='start':
            oid=new_id('CASE')
            end=datetime.now(timezone.utc)
            terms=[dict(id=s,version=1,edition='v1',state='active',subjects=[actor],
                        expires=(end+timedelta(days=days)).isoformat(),purposes=purposes,
                        actions=['compute','join','sandbox','token']+(['download'] if s!='C' else []),minimum=k)
                   for s,days,purposes,k in [('A',90,['科研','教学'],5),('B',60,['科研','教学'],1),('C',30,['科研'],10)]]
            protection=check_terms(terms,actor,'科研',{'compute','join'})
            rows,control=compute(protection['minimum'])
            token=secrets.token_urlsafe(32)
            case=dict(owner=actor,terms=terms,protection=protection,rows=rows,control=control,
                      digest=hashlib.sha256(token.encode()).hexdigest(),state='ready')
            authorize(case,actor,token)
            store.save(CASE,oid,case,0,actor,'合成案例生成')
            audit(rt,actor,'演示 · 生成并验证凭证',case=oid,sources=['A','B','C'],product='P1',
                  control='P2',minimum=protection['minimum'],purpose='科研')
            return dict(id=oid,token=token,rows=rows,control=control,terms=protection)
        oid=body.get('id')
        if not isinstance(oid,str):
            raise DomainError('请选择演示任务')
        case=store.require(CASE,oid)
        if case['owner']!=actor:
            raise DomainError('仅限本人演示',403)
        if op=='use':
            authorize(case,actor,body.get('token'))
            audit(rt,actor,'演示 · 凭证调用',case=oid,product='P1')
            return dict(rows=case['rows'])
        if op!='revoke' or case['state']!='ready':
            raise DomainError('请重新开始演示',409)
        authorize(case,actor,body.get('token'))
        # Run a second local refresh. Each worker must actually exit before reporting success.
        stop=threading.Event()
        receipts={}
        started=[threading.Event(),threading.Event()]
        def worker(i):
            try:
                compute(case['protection']['minimum'])
                started[i].set()
                while not stop.wait(.2):
                    compute(case['protection']['minimum'])
                receipts[str(i+1)]=now()
            finally:
                started[i].set()
        workers=[threading.Thread(target=worker,args=(i,),daemon=True) for i in range(2)]
        try:
            for w in workers:w.start()
            for event in started:event.wait(2)
            case['terms'][2].update(state='revoked',version=2)
            case['state']='frozen'
            store.save(CASE,oid,case,case['version'],actor,'合成来源 C 撤权')
        finally:
            stop.set()
            for w in workers:
                if w.ident:w.join(2)
        try:authorize(case,actor,body['token'])
        except DomainError:blocked=True
        else:blocked=False
        check_terms([case['terms'][1]],actor,'科研',{'compute'})
        confirmed={str(i+1):receipts.get(str(i+1)) if not w.is_alive() else None for i,w in enumerate(workers)}
        audit(rt,actor,'演示 · C 撤权',case=oid,receipts=confirmed,token_blocked=blocked,unaffected='P2')
        return dict(receipts=confirmed,blocked=blocked,control=case['control'])
