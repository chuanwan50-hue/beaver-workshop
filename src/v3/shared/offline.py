import json, secrets, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ledger import need
from local_tasks import HELP

HERE=Path(__file__).resolve().parent
def event(name,**args):
    return ('event: '+name+'\ndata: '+json.dumps(dict(type=name,**args))+'\n\n').encode()

class LocalResponses(BaseHTTPRequestHandler):
    """Loopback-only Responses adapter. The native client owns all turns and tool calls."""
    def log_message(self,*args):pass
    def do_POST(self):
        try:
            need(self.path=='/v1/responses' and self.headers['Host']==f'127.0.0.1:{self.server.server_port}',
                 '只接收本机离线回合')
            length=int(self.headers['Content-Length'])
            need(0<length<=2_000_000,'请求超长')
            data=json.loads(self.rfile.read(length))
            items=data['input']
            last=items[-1]
            token=secrets.token_hex(9)
            rid='resp_'+token
            if last['type']=='function_call_output':
                out=last['output']
                text=out[-1]['text'] if isinstance(out,list) else str(out)
            else:
                need(last['role']=='user','未知输入')
                ask=last['content'][-1]['text'].strip()
                if 'User prompt:\n' in ask and 'Locate foo_bar' in ask:
                    title=ask.split('User prompt:\n')[-1][:30].strip()
                    fmt=data.get('text',{}).get('format',{})
                    text=json.dumps({k:title for k in fmt.get('schema',{}).get('required',[]) or ['title']},ensure_ascii=False) if fmt.get('type')=='json_schema' else title
                elif ask in ('帮助','怎么用'):text=None
                else:text=None
            body=event('response.created',response=dict(id=rid,status='in_progress'))
            if text is None:
                message=dict(id='fc_'+token,type='function_call',namespace='mcp__beaver',name='team',
                             arguments='{}',call_id='call_'+token,status='completed')
            else:
                message=dict(id='msg_'+token,type='message',role='assistant',phase='final_answer',status='completed',
                             content=[dict(type='output_text',text=text,annotations=[])])
                body+=event('response.output_item.added',output_index=0,item=dict(message,status='in_progress',content=[]))
                body+=event('response.output_text.delta',output_index=0,content_index=0,item_id=message['id'],delta=text)
            body+=event('response.output_item.done',output_index=0,item=message)
            body+=event('response.completed',response=dict(id=rid,status='completed',output=[message]))
            self.send_response(200)
            self.send_header('Content-Type','text/event-stream')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            self.server.errors.append(str(e))
            self.send_error(400)



def serve():
    srv=ThreadingHTTPServer(('127.0.0.1',0),LocalResponses)
    srv.errors=[]
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    return srv

def config(root,data,port,python,bridge):
    def q(v):return json.dumps(str(v),ensure_ascii=False)
    cfg=f'''model_provider = "localtest"
model = "beaver-local"
model_reasoning_effort = "xhigh"
check_for_update_on_startup = false
cli_auth_credentials_store = "file"
[model_providers.localtest]
name = "河狸工坊 · 仅本机"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
[analytics]
enabled = false
[mcp_servers.beaver]
command = {q(python)}
args = ["-I", "-B", "-X", "utf8", {q(bridge)}, {q(root)}, {q(data)}]
required = true
startup_timeout_sec = 10
'''
    for d in ('甲','乙'):cfg+=f'[projects.{q(root/d)}]\ntrust_level = "trusted"\n'
    return cfg
