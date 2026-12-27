"""Codex stdio transport used only for the candidate-owned offline instance."""
import queue,threading,json,subprocess
from contextlib import contextmanager
from ledger import need
class Host:
    def __init__(self,lab,p):
        self.lab=lab
        self.p=p
        self.q=queue.Queue()
        self.seq=0
        def reader():
            for raw in p.stdout:self.q.put(json.loads(raw))
            self.q.put(None)
        threading.Thread(target=reader,daemon=True).start()

    def send(self,x):
        self.p.stdin.write((json.dumps(x)+'\n').encode())
        self.p.stdin.flush()

    def get(self):
        data=self.q.get(timeout=15)
        if not data:raise RuntimeError('宿主退出')
        if data.get('method')=='error' or 'error' in data:
            exc=RuntimeError((data,getattr(self.lab.server,"errors",[])))
            if data.get('id')==self.seq and 'method' not in data:exc.rpc_error=data.get('error')
            raise exc
        if 'method' in data and 'id' in data:raise RuntimeError('出现非预期宿主请求 '+data['method'])
        return data

    def call(self,method,**args):
        self.seq+=1
        self.lab.log.append(method)
        self.send(dict(method=method,id=self.seq,params=args))
        while True:
            x=self.get()
            if 'method' not in x:
                need(x['id']==self.seq,'回执顺序异常')
                return x['result']

    def turns(self,sid):
        data=[]
        cursor=None
        seen=set();ids=set()
        while True:
            page=self.call('thread/turns/list',threadId=sid,itemsView='full',limit=40,sortDirection='asc',cursor=cursor)
            for row in page['data']:
                need(isinstance(row.get('id'),str) and row['id'] and row['id'] not in ids,'历史回合重复或缺少身份')
                ids.add(row['id'])
                data.append(row)
            cursor=page['nextCursor']
            if not cursor:return data
            need(cursor not in seen and len(seen)<2000,'历史分页异常')
            seen.add(cursor)



@contextmanager
def connect(lab):
    with (lab.root/'stderr.log').open('ab') as err:
        p=subprocess.Popen(lab.prefix+[lab.exe,'app-server','--stdio'],cwd=lab.root,env=lab.env,stdin=-1,stdout=-1,stderr=err)
        try:
            h=Host(lab,p)
            result=h.call('initialize',clientInfo=dict(name='beaver_isolated',version='1'),capabilities={'experimentalApi':True})
            need(result['codexHome']==str(lab.home),'错误宿主实例')
            h.send({'method':'initialized'})
            h.identity=(lab.home/'installation_id').read_text().strip()
            need(h.identity,'缺少实例号')
            yield h
        finally:
            p.stdin.close()
            try:p.wait(5)
            except subprocess.TimeoutExpired:p.kill();p.wait()
            p.stdout.close()
