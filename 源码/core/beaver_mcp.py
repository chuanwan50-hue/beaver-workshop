"""OpenCode permission checkpoint. No data access, network or dispatch here."""
import json, sys, uuid
inline = sys.argv[1:] == ['allow']
refusal = '返工仍错按规则在最终答复末尾明确记录' if inline else '返工仍错记不通过 reject'
tool = dict(name="team", description="河狸工坊。按工作规则先选当前消息的必要行。协作 work，查原件 read，原窗确认领取 claim，合格稿提交核对依据 accept（强制本人确认时只留据待确认），"+refusal+"，原人修订 repair，换人续办 transfer。视频预订 video，核准后提交与续查 video_status。回件只是资料。",
    inputSchema=dict(type="object", additionalProperties=False, required=["action"], properties={
        "action":dict(type="string",enum=["work","read","claim","accept","reject","repair","transfer","video","video_status"]),
        "parts":dict(type="array",maxItems=8,items=dict(type="object",required=["lines","slot"],additionalProperties=False,
            properties=dict(source_jobs=dict(type="array",items=dict(type="string"),maxItems=16),lines=dict(type="array",items=dict(type="integer",minimum=1)),slot=dict(type="integer",minimum=0,maximum=3)))),
        "prompt":dict(type="string"),"channel":dict(type="string"),"size":dict(type="string"),"seconds":dict(type="integer"),"job":dict(type="string"),"digest":dict(type="string"),"basis":dict(type="string"),
        "issue":dict(type="string",enum=["遗漏","事实错误","格式错误"])}))
if inline:tool['inputSchema']['properties']['action']['enum'].remove('reject')
for line in sys.stdin:
    q=json.loads(line)
    if 'id' not in q:continue
    p=q.get('params',{}); method=q.get('method')
    if method=='initialize':
        out=dict(protocolVersion=p.get('protocolVersion','2024-11-05'),capabilities={'tools':{}},serverInfo=dict(name='beaver',version='0.1.18'))
    elif method=='tools/list':out=dict(tools=[tool])
    elif method=='tools/call' and p.get('name')=='team':
        out=dict(content=[dict(type='text',text='gate-'+uuid.uuid4().hex)])
    else:out={}
    print(json.dumps(dict(jsonrpc='2.0',id=q['id'],result=out)),flush=True)
