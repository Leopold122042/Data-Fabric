"""Read-only SSH imaging sources, durable scan jobs, and catalog publication."""
import base64
from collections import Counter, OrderedDict
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import sqlite3
import subprocess
from threading import Event, Lock, Thread
from zoneinfo import ZoneInfo

from management.catalog.field_library import FieldLibrary
from management.catalog.imaging_index import (
    FIELDS, TABLES, format_statistics, index_tables, manifest_connection, record_inventory, record_metadata,
)
from management.catalog.imaging_reader import READER_REVISION
from platform_core.storage import DomainError, new_id, now

TZ=ZoneInfo('Asia/Shanghai')
IMAGING_JOB='imaging_scan'
ACTOR='imaging-scanner'
ADMIN_MESSAGES={
    'queued':'等待全量盘点',
    'running':'正在扫描已登记目录',
    'ready':'全量范围扫描完成',
    'partial':'已盘点全部文件，详情中有仅登记清单或待重试的条目',
    'failed':'扫描未完成，可从已保存进度重试',
}


def profiles():
    base=[{'id':'pulmonary-hospital','name':'肺科医院影像服务器','host':'114.212.173.201','port':22,
           'user':'newuser','root':'/media/fuwuqi/sd16t/肺科医院','directory':'10.12data',
           'fingerprint':'SHA256:d1MT4yrvN+kr4eJ61rB7GHUlZ46334opFeH0p2WecXs'}]
    supplied=os.environ.get('MEDFABRIC_IMAGING_PROFILES')
    if supplied:
        try:
            extra=json.loads(supplied)
            if not isinstance(extra,list):
                raise ValueError
            base.extend(extra)
        except ValueError:
            raise DomainError('影像连接配置格式无效') from None
    available={}
    for item in base:
        try:
            address=str(ipaddress.ip_address(item['host']))
            port=item.get('port',22)
            if (not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,47}',item['id'])
                    or not re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_-]{0,31}',item['user'])
                    or not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}',item['fingerprint'])
                    or not PurePosixPath(item['root']).is_absolute()
                    or type(port) is not int or not 1<=port<=65535
                    or item['id'] in available):
                raise ValueError
            available[item['id']]={**item,'host':address,'port':port}
        except (TypeError,KeyError,ValueError):
            raise DomainError('影像连接配置含无效服务器、目录或 SSH 指纹') from None
    return available


def directory_for(profile, requested):
    if not isinstance(requested,str) or not requested.strip() or len(requested)>1000 or any(ord(c)<32 for c in requested):
        raise DomainError('请填写要扫描的目录')
    relative=PurePosixPath(requested.strip())
    if relative.is_absolute():
        try:
            relative=relative.relative_to(PurePosixPath(profile['root']))
        except ValueError:
            raise DomainError('目录需要位于此连接已登记的扫描范围内') from None
    if '..' in relative.parts:
        raise DomainError('目录需要位于此连接已登记的扫描范围内')
    return relative.as_posix()


def daily_time(value):
    if not isinstance(value,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',value):
        raise DomainError('请选择有效的每日扫描时间')
    return value


class Session:
    def __init__(self,process):
        self.process=process
        self.features=set()

    def send(self,request):
        try:
            self.process.stdin.write(json.dumps(request,ensure_ascii=False)+'\n')
            self.process.stdin.flush()
        except OSError:
            raise DomainError('远端读取中断，请核对只读 SSH 公钥和扫描目录',503) from None

    def responses(self,request):
        self.send(request)
        for line in self.process.stdout:
            try:
                message=json.loads(line)
            except ValueError:
                raise DomainError('远端影像扫描返回了无法识别的数据',503) from None
            if message.get('done') is True:
                if request['action']=='test':
                    if message.get('reader_revision')!=READER_REVISION:
                        raise DomainError('源端影像读取程序版本需要同步更新',503)
                    self.features=set(message.get('features') or ())
                return
            yield message
        raise DomainError('远端读取中断，请核对只读 SSH 公钥、目录访问权限和 Python 3',503)


class ImagingSources:
    def __init__(self,runtime,root):
        self.runtime=runtime
        self.catalog=runtime.management.catalog
        self.store=self.catalog.store
        self.root=Path(root)/'imaging'
        self.security=Path(root)/'security'
        self.key=self.security/'imaging-ed25519'
        self.stop=Event()
        self.wake=Event()
        self.frame_orders=OrderedDict()
        self.lock=Lock()
        self.thread=None
        self.process=None

    def profile(self,profile_id):
        if not isinstance(profile_id,str) or profile_id not in (available:=profiles()):
            raise DomainError('请选择管理员已配置的影像服务器')
        return available[profile_id]

    def public_key(self):
        with self.lock:
            self.security.mkdir(mode=0o700,parents=True,exist_ok=True)
            try:
                if not self.key.is_file():
                    # Never leave a private key outside the platform control directory.
                    subprocess.run(['ssh-keygen','-q','-t','ed25519','-N','','-C','medfabric-imaging','-f',str(self.key)],
                                   check=True,capture_output=True,timeout=12)
                line=subprocess.run(['ssh-keygen','-y','-f',str(self.key)],check=True,
                                    capture_output=True,text=True,timeout=12).stdout.strip()
            except (OSError,subprocess.SubprocessError):
                raise DomainError('平台无法准备 SSH 公钥，请检查服务端 OpenSSH 客户端',503) from None
        # ssh-keygen -y derives and returns the public half only.
        return line

    def known_host(self,profile):
        path=self.security/('imaging-host-'+profile['id'])
        if path.exists() and self.fingerprint(path.read_text())==profile['fingerprint']:
            return path
        try:
            output=subprocess.run(['ssh-keyscan','-T','5','-p',str(profile['port']),'-t','ed25519',profile['host']],
                                  capture_output=True,text=True,check=True,timeout=8).stdout
        except (OSError,subprocess.SubprocessError):
            raise DomainError('无法连通影像服务器的 SSH 端口',503) from None
        lines=[line for line in output.splitlines() if not line.startswith('#') and self.fingerprint(line)==profile['fingerprint']]
        if not lines:
            raise DomainError('影像服务器指纹与已登记值不一致，请核对服务器身份',409)
        path.write_text(lines[0]+'\n')
        path.chmod(0o600)
        return path

    @staticmethod
    def fingerprint(line):
        parts=line.split()
        if len(parts)!=3 or parts[1]!='ssh-ed25519':
            return ''
        try:
            raw=base64.b64decode(parts[2],validate=True)
        except ValueError:
            return ''
        return 'SHA256:'+base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')

    @contextmanager
    def connect(self,profile,relative,salt,*,tracked=False):
        self.public_key()
        pin=self.known_host(profile)
        code=base64.b64encode(Path(__file__).with_name('imaging_reader.py').read_bytes()).decode()
        command=['ssh','-F',os.devnull,'-T','-C','-p',str(profile['port']),'-i',str(self.key),
                 '-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=yes',
                 '-o','ClearAllForwardings=yes','-o','ConnectTimeout=8','-o','ServerAliveInterval=15',
                 '-o','ServerAliveCountMax=3','-o','UserKnownHostsFile='+str(pin),'-o','GlobalKnownHostsFile='+os.devnull,
                 profile['user']+'@'+profile['host'],
                 'python3 -u -c "import base64;exec(base64.b64decode(\''+code+'\'))"']
        try:
            proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL,text=True,encoding='utf-8')
        except OSError:
            raise DomainError('平台无法启动 SSH 客户端',503) from None
        if tracked:
            with self.lock:
                self.process=proc
        try:
            session=Session(proc)
            session.send({'base':profile['root'],'directory':relative,'salt':salt.hex()})
            yield session
        finally:
            if tracked:
                with self.lock:
                    self.process=None
            try:
                proc.stdin.close()
            except OSError:
                pass
            proc.stdout.close()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    def test(self,body):
        profile=self.profile(body.get('profile_id'))
        directory=directory_for(profile,body.get('directory'))
        with self.connect(profile,directory,secrets.token_bytes(32)) as session:
            list(session.responses({'action':'test'}))
        return {'directory':directory}

    def register(self,body,actor):
        source_id,name=body.get('source_id'),body.get('name')
        if (not isinstance(source_id,str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,47}',source_id)
                or source_id.casefold() in {'his','lis','pacs','iot','emr','openalex','connected-cloud'}
                or source_id.casefold().startswith(('doris-','cloud-'))):
            raise DomainError('请用英文字母开头的来源编号，且与现有来源区分')
        if not isinstance(name,str) or not 1<=len(name.strip())<=100:
            raise DomainError('请填写数据源名称')
        name=name.strip()
        profile=self.profile(body.get('profile_id'))
        directory=directory_for(profile,body.get('directory'))
        schedule=daily_time(body.get('daily_time','02:00'))
        self.test(body)
        with self.store.atomic():
            if any(source_id.casefold()==row['id'].casefold() for row in self.store.list('source')):
                raise DomainError('该数据源编号已经存在',409)
            if any(row.get('imaging_profile')==profile['id'] and row.get('imaging_directory')==directory
                   for row in self.store.list('source')):
                raise DomainError('此影像目录已经登记，请在原数据源上重新扫描',409)
            self.store.save('source',source_id,{'source_id':source_id,'name':name,'connector':'sqlite',
                'imaging_profile':profile['id'],'imaging_directory':directory,'imaging_daily_time':schedule,
                'only_use_selected_tables':True},0,actor,'登记远端影像目录')
            state=self._save(source_id,{'phase':'queued','message':ADMIN_MESSAGES['queued']},actor)
        self.wake.set()
        return self.view(source_id,state)

    def _source(self,source_id):
        source=self.store.get('source',source_id)
        if not source or not source.get('imaging_profile') or self.catalog.source_removed(source_id):
            raise DomainError('影像数据源不存在',404)
        return source

    def _save(self,source_id,body,actor=ACTOR):
        current=self.store.get(IMAGING_JOB,source_id) or {}
        return self.store.save(IMAGING_JOB,source_id,{**current,**body},current.get('version',0),actor,'影像目录扫描进度')

    def request_scan(self,source_id,actor,schedule=None,*,rescan=False):
        with self.store.atomic():
            source=self._source(source_id)
            if schedule is not None:
                source=self.store.save('source',source_id,{**source,'imaging_daily_time':daily_time(schedule)},
                                       source['version'],actor,'调整影像目录扫描时间')
            state=self.store.get(IMAGING_JOB,source_id) or {}
            if rescan and state.get('phase') not in {'queued','running'}:
                state=self._save(source_id,{'phase':'queued','message':ADMIN_MESSAGES['queued']},actor)
        self.wake.set()
        return self.view(source_id,state,source)

    def view(self,source_id,state=None,source=None):
        source=source or self._source(source_id)
        state=state or self.store.get(IMAGING_JOB,source_id) or {}
        return {key:state.get(key) for key in ('phase','stage','message','discovered','processed','failed',
                 'inventory_only','auxiliary','last_success_at','last_attempt_at','issue_count','last_scan_time')} | {
                 'source_id':source_id,'daily_time':source['imaging_daily_time'],
                 'last_success_at': source.get('imaging_last_success_at',state.get('last_success_at')),
                 'has_index':bool(source.get('path'))}

    def workdir(self,source_id):
        path=self.root/source_id
        path.mkdir(mode=0o700,parents=True,exist_ok=True)
        return path

    def issues(self,source_id,offset):
        self._source(source_id)
        state=self.store.get(IMAGING_JOB,source_id) or {}
        path=self.root/source_id/'manifest.sqlite'
        if not path.exists() or not state.get('scan'):
            return []
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
            rows=db.execute("""SELECT path,issue FROM directory_issues WHERE scan=?
                UNION ALL SELECT path,COALESCE(error,json_extract(metadata,'$.note'),'已登记清单，内容未解析') FROM files
                WHERE scan=? AND kind IN ('error','inventory') ORDER BY path LIMIT 50 OFFSET ?""",
                (state['scan'],state['scan'],offset)).fetchall()
        return [{'path':path,'reason':reason} for path,reason in rows]

    def formats(self,source_id):
        self._source(source_id)
        state=self.store.get(IMAGING_JOB,source_id) or {}
        path=self.root/source_id/'manifest.sqlite'
        rows, archives=[], []
        if path.is_file() and state.get('scan'):
            with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                db.execute('BEGIN')
                rows, archives=format_statistics(db,state['scan'])
        return {'items':rows,'archives':archives}

    def start(self):
        if self.thread:
            return
        self.thread=Thread(target=self._loop,daemon=True,name='imaging-sources')
        self.thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        with self.lock:
            if self.process and self.process.poll() is None:
                self.process.terminate()
        if self.thread:
            self.thread.join(timeout=3)

    def _loop(self):
        while not self.stop.is_set():
            try:
                self.run_due()
            except Exception:
                # A job failure is exposed on its own source and can be retried.
                pass
            self.wake.wait(30)
            self.wake.clear()

    def run_due(self, stamp=None):
        clock=stamp or datetime.now(timezone.utc)
        local=clock.astimezone(TZ)
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)
        # A separate lock DB keeps multiple web workers from sharing a manifest.
        with closing(sqlite3.connect(self.root/'worker.sqlite',timeout=0)) as lease:
            try:
                lease.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError:
                return
            for source in self.store.list('source'):
                if self.stop.is_set():
                    return
                if not source.get('imaging_profile'):
                    continue
                oid=source['id']
                with self.store.atomic():
                    if self.catalog.source_removed(oid):
                        continue
                    current=self.store.get(IMAGING_JOB,oid) or {}
                    today=local.date().isoformat()
                    due=local.strftime('%H:%M')>=source['imaging_daily_time'] and current.get('scheduled_day')!=today
                    upgrade=(source.get('imaging_index_revision')!=2 and current.get('phase') in {'ready','partial'}
                             and current.get('scan') and current.get('discovered')==current.get('processed'))
                    if current.get('phase') not in {'queued','running'} and not due and not upgrade:
                        continue
                    token=current['scan'] if upgrade else new_id('IMAGE')
                    counters={} if upgrade else {'discovered':0,'processed':0,'failed':0,'inventory_only':0,
                                                    'auxiliary':0,'issue_count':0}
                    self._save(oid,{'phase':'running','scan':token,'stage':'catalog' if upgrade else 'inventory',
                        **counters,'last_attempt_at':now(),'message':ADMIN_MESSAGES['running'],'scheduled_day':today})
                try:
                    self.scan(source,token,reuse_inventory=bool(upgrade))
                except Exception as error:
                    message=str(error) if isinstance(error,DomainError) else '扫描中断，已保存处理进度，可重新扫描'
                    self._save(oid,{'phase':'queued' if self.stop.is_set() else 'failed','message':message})

    def scan(self,source,token,*,reuse_inventory=False):
        oid=source['id']
        if self.catalog.source_removed(oid):
            return
        profile=self.profile(source['imaging_profile'])
        path=self.workdir(oid)
        salt_path=path/'scope.key'
        if not salt_path.exists():
            with os.fdopen(os.open(salt_path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'wb') as stream:
                stream.write(secrets.token_bytes(32))
        salt=salt_path.read_bytes()
        with closing(manifest_connection(path/'manifest.sqlite')) as db:
            with self.connect(profile,source['imaging_directory'],salt,tracked=True) as session:
                list(session.responses({'action':'test'}))
                discovered=directory_errors=last_update=0
                if reuse_inventory:
                    discovered=db.execute('SELECT COUNT(*) FROM files WHERE scan=?',(token,)).fetchone()[0]
                    if discovered!=self.view(oid).get('discovered') or db.execute(
                            'SELECT 1 FROM files WHERE scan=? AND kind IS NULL LIMIT 1',(token,)).fetchone():
                        raise DomainError('无法使用上次扫描清单，请重新扫描',409)
                else:
                    for response in session.responses({'action':'inventory'}):
                        if self.stop.is_set():
                            raise InterruptedError()
                        if records:=response.get('files'):
                            record_inventory(db,token,records)
                            discovered+=len(records)
                        if errors:=response.get('errors'):
                            with db:
                                db.executemany('INSERT OR IGNORE INTO directory_issues VALUES(?,?,?)',
                                               ((token,relative,'目录或文件无法访问') for relative in errors))
                            directory_errors+=len(errors)
                        if discovered-last_update>=10000:
                            self._save(oid,{'discovered':discovered,'issue_count':directory_errors})
                            last_update=discovered
                if directory_errors:
                    self._save(oid,{'discovered':discovered,'issue_count':directory_errors,'failed':directory_errors})
                    raise DomainError('部分目录无法完整盘点，上次可用索引继续使用',503)
                status=Counter(dict(db.execute('SELECT kind,COUNT(*) FROM files WHERE scan=? GROUP BY kind',(token,))))
                pending=status.pop(None,0)
                self._save(oid,{'stage':'metadata','discovered':discovered,'processed':discovered-pending,
                                'failed':status['error'],'inventory_only':status['inventory'],'auxiliary':status['auxiliary']})
                last_update=0
                while not self.stop.is_set():
                    batch=db.execute('SELECT path,size,modified FROM files WHERE scan=? AND kind IS NULL ORDER BY path LIMIT 600',
                                     (token,)).fetchall()
                    if not batch:
                        break
                    remaining={row[0] for row in batch}
                    buffer=[]
                    for result in session.responses({'action':'inspect','items':batch}):
                        expected=result.get('path')
                        if expected not in remaining:
                            raise DomainError('远端返回的文件与扫描清单不一致',503)
                        remaining.remove(expected)
                        status[result.get('kind') or 'error']+=1
                        buffer.append(result)
                        if len(buffer)>=200 or result.get('kind')=='table':
                            record_metadata(db,token,buffer)
                            buffer=[]
                    if buffer:
                        record_metadata(db,token,buffer)
                    if remaining:
                        raise DomainError('部分文件读取未返回状态，可从已有进度重试',503)
                    pending-=len(batch)
                    if last_update>=1200 or not pending:
                        self._save(oid,{'processed':discovered-pending,'failed':status['error'],
                                        'inventory_only':status['inventory'],'auxiliary':status['auxiliary'],
                                        'issue_count':status['error']+status['inventory']})
                        last_update=0
                    last_update+=len(batch)
                if self.stop.is_set():
                    raise InterruptedError()
                self._save(oid,{'stage':'catalog','processed':discovered,'message':'正在更新逻辑表与字段库'})
                volumes=[]
                if 'dataset_layout' in session.features:
                    for item in session.responses({'action':'layout'}):
                        if item.get('asset_error'):
                            raise DomainError('影像数据集清单读取中断：'+item['asset_error'],503)
                        volumes.append(item['case'])

                def match(items):
                    return [item['matches'] for item in session.responses({'action':'alignment','items':items})]

                self.publish(source,db,token,salt,volumes=volumes,
                             match_geometry=match if 'alignment' in session.features else None)
            # Delete only absent entries after a complete successful inventory and index publication.
            with db:
                db.execute('DELETE FROM files WHERE scan<>?',(token,))
                db.execute('DELETE FROM directory_issues WHERE scan<>?',(token,))
            phase='partial' if status['error'] or status['inventory'] else 'ready'
            self._save(oid,{'phase':phase,'stage':'complete','discovered':discovered,'processed':discovered,
                'failed':status['error'],'inventory_only':status['inventory'],'auxiliary':status['auxiliary'],
                'last_success_at':now(),
                'last_scan_time':now(),'message':ADMIN_MESSAGES[phase],'issue_count':status['error']+status['inventory']})

    def publish(self,source,db,token,salt,**options):
        oid=source['id']
        target_dir=self.catalog.sources.root/'managed-imaging'
        target_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
        path,tables,snapshot=index_tables(db,token,oid,salt,target_dir,cancelled=self.stop.is_set,**options)
        try:
            definitions=generate_definitions(self.store,oid,{**snapshot,
                'tables':self.catalog.visible_source_tables(oid, snapshot['tables'])})
            with self.store.atomic():
                current=self._source(oid)
                tables = list(self.catalog.visible_source_tables(oid, snapshot['tables']))
                conflicts={row['table'].casefold() for row in self.catalog.objects(kind='table',status='active')
                           if row['source_id']!=oid}
                if conflicts & {table.casefold() for table in tables}:
                    raise DomainError('影像逻辑表与现有目录表同名，请修改数据源编号',409)
                self.store.save('source',oid,{**current,'path':str(path.relative_to(self.catalog.sources.root)),
                    'imaging_last_success_at':now(),'selected_tables':tables,'imaging_index_revision':2},current['version'],ACTOR,'发布平台管理的影像索引')
                self.catalog.ingest(oid,snapshot)
                enable_definitions(self.catalog,oid,definitions)
                self.catalog.record_scan(oid,{'status':'success','tables':snapshot['tables']})
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        # Retain the current and recent snapshots for in-flight read-only queries.
        for old in target_dir.glob(oid.lower().replace('-','_')+'-*.sqlite'):
            if old!=path and old.stat().st_mtime<(datetime.now(timezone.utc)-timedelta(days=2)).timestamp():
                old.unlink(missing_ok=True)


def generate_definitions(store,source_id,snapshot):
    # The model receives only the platform's fixed schema and definition facts.
    fields={column['name'] for table in snapshot['tables'].values() for column in table['column_details']}
    existing={row['name'] for row in FieldLibrary(store).items()
              if row['source_id']==source_id and row.get('definition_origin') in ('model','admin')}
    facts=[{'field':field,'label':FIELDS[field][0],'definition':FIELDS[field][1],'unit':FIELDS[field][2]}
           for field in sorted(fields-existing)]
    if not facts:
        return {}
    try:
        from management.intake.ollama import IntakeLLM
        llm=IntakeLLM(timeout=12)
        if not llm.configured:
            return {}
        proposal=llm.complete_json([
            {'role':'system','content':'只根据已给字段事实生成中文名称、定义、查询别名。不得添加不存在的来源、医学结论或单位。返回 JSON 对象 items，数组每项字段 field、label、definition、aliases。'},
            {'role':'user','content':json.dumps(facts,ensure_ascii=False)},
        ],options={'temperature':0,'num_predict':2400})
        by_name={}
        for item in proposal.get('items',[]) if isinstance(proposal,dict) and isinstance(proposal.get('items'),list) else []:
            if not isinstance(item,dict) or not isinstance(item.get('field'),str) or item['field'] not in fields-existing:
                continue
            label,definition,aliases=(item.get(key) for key in ('label','definition','aliases'))
            if (not isinstance(label,str) or not 1<=len(label.strip())<=60 or not isinstance(definition,str)
                    or not 1<=len(definition.strip())<=400 or not isinstance(aliases,list)):
                continue
            by_name[item['field']]={'label':label.strip(),'definition':definition.strip(),
                                    'aliases':[v.strip() for v in aliases[:10] if isinstance(v,str) and 1<=len(v.strip())<=50]}
        return by_name
    except (DomainError,OSError,ValueError,TypeError):
        return {}


def enable_definitions(catalog,source_id,proposed):
    for field in catalog.objects(source_id=source_id,kind='field',status='active'):
        fid=field['id']
        row=catalog.store.require('field_definition',fid)
        if row.get('definition_origin') in ('admin','model','standard') and row.get('status')=='confirmed':
            if row['name'] not in proposed or row['definition_origin']=='admin':
                continue
        if field.get('classification') in (None,'待确认'):
            classification='identifier' if row['name']=='patient_key' else 'internal'
            catalog.annotate(fid,{'expected_version':field['version'],'classification':classification},ACTOR)
        label,meaning,unit=FIELDS[row['name']]
        model=proposed.get(row['name'])
        if row.get('definition_origin')=='admin':
            definition={key:row[key] for key in ('label','definition','aliases','unit','basis','definition_origin')}
        else:
            definition={'label':model['label'] if model else label,
                        'definition':model['definition'] if model else meaning,
                        'aliases':list(dict.fromkeys([label,row['name'],*(model['aliases'] if model else [])])),
                        'unit':unit,'basis':'平台影像索引字段口径 · '+meaning,
                        'definition_origin':'model' if model else 'standard'}
        catalog.store.save('field_definition',fid,{**row,**definition,'status':'confirmed','confirmed_by':ACTOR,
                           'confirmed_at':now(),'confirmation_note':'按平台影像索引结构自动发布'},
                           row['version'],ACTOR,'自动发布影像字段定义')
