// Installed into OpenCode's personal plugins folder. No startup daemon.
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { realpathSync } from 'node:fs'
import { isDeepStrictEqual } from 'node:util'
const install = /*BEAVER_BINDING*/null
const tool = 'beaver_team'
const one = xs => { if (xs.length !== 1) throw Error(); return xs[0] }
const body = m => one(m.parts.filter(p => p.type==='text' && !p.synthetic && !p.ignored)).text
export const Beaver = async ({client,directory}) => {
  const project=realpathSync(directory), instance=randomUUID()
  if (!install.projects.includes(project)) return {}
  const invoke = data => new Promise((resolve,reject)=>{
    const child=spawn(install.python,['-IB','-Xutf8',install.core+'/beaver_live.py',install.home],{cwd:install.home,stdio:['pipe','pipe','ignore'],timeout:data.guide ? 30000 : 5900000})
    let result=''
    child.stdout.setEncoding('utf8').on('data', chunk=>result+=chunk)
    child.stdin.on('error',reject)
    child.on('error',reject).on('close',code=>code===0 && result ? resolve(result):reject(Error()))
    child.stdin.end(JSON.stringify({...data,project,instance,grant:install.grant}))
  })
  const turns=new Map(), pending=new Map(), denied=new Set()
  // Only an explicit final receipt for a completed repair in this turn can record a refusal.
  const finish = async sid => {
    const msg=turns.get(sid)
    if(!msg?.repairs?.length || denied.has(sid))return
    const path={id:sid}, s=(await client.session.get({path})).data
    if(s.id!==sid || s.parentID || realpathSync(s.directory)!==project)return
    const ms=(await client.session.messages({path})).data
    const u=ms.filter(x=>x.info.role==='user').at(-1), last=ms.at(-1), a=last.info
    if(u.info.sessionID!==sid || u.info.id!==msg.message.id || body(u)!==body(msg) ||
       a.role!=='assistant' || a.sessionID!==sid || a.parentID!==u.info.id || a.agent!==u.info.agent ||
       a.error || !a.time.completed || a.finish!=='stop' || a.modelID!==u.info.model.modelID ||
       a.providerID!==u.info.model.providerID)return
    const lines=body(last).trimEnd().split(/\r?\n/), decisions=new Map()
    while(lines.at(-1)?.startsWith('返工未通过 #')){
      const match=/^返工未通过 #([a-f0-9]{8})｜(.{5,1600})$/u.exec(lines.pop())
      if(!match || decisions.has(match[1]))return
      decisions.set(match[1],match[2])
    }
    for(const [ref,basis] of decisions){
      const {cid,model,job,digest,answer}=one(msg.repairs.filter(v=>v.job.endsWith(ref)))
      const step=one(ms.filter(x=>x.info.parentID===u.info.id && x.info.sessionID===sid &&
        x.info.role==='assistant' && x.parts.some(p=>p.type==='tool' && p.callID===cid)))
      const part=one(step.parts.filter(p=>p.type==='tool' && p.tool===tool && p.callID===cid))
      if(part.state.status!=='completed' || part.state.metadata?.truncated || part.state.output!==answer ||
         part.state.input.action!=='repair' || model!==a.providerID+'/'+a.modelID ||
         turns.get(sid)!==msg || denied.has(sid))return
      await invoke({sid,rev:msg.rev,turn:u.info.id,cid,model,text:body(u),finalReceipt:true,
                    args:{action:'reject',job,digest,basis}})
    }
  }
  return {
    config: async cfg=>{
      cfg.mcp ??= {}
      if (cfg.mcp.beaver) throw Error('已有同名工坊入口，请核对')
      cfg.mcp.beaver={type:'local',command:[install.python,'-IB','-Xutf8',install.core+'/beaver_mcp.py',install.permission],enabled:true}
      cfg.permission ??= {}
      if (typeof cfg.permission!=='object') throw Error('请先核对现有权限')
      if (cfg.permission[tool]===undefined || (cfg.permission[tool]==='allow' && install.permission==='ask')) cfg.permission[tool]=install.permission
    },
    'chat.message': async (i,o)=>{
      if (o.message?.role==='user' && o.message.sessionID===i.sessionID) {
        turns.set(i.sessionID,structuredClone(o))
        denied.delete(i.sessionID)
      }
    },
    'experimental.chat.system.transform': async (i,o)=>{
      if(!turns.has(i.sessionID) || o.system[0]?.startsWith('You are a title generator.'))return
      try {
        const guide=await invoke({guide:true,sid:i.sessionID,turn:turns.get(i.sessionID).message.id,model:i.model.providerID+'/'+i.model.id,text:body(turns.get(i.sessionID))})
        const policy=JSON.parse(guide)
        const msg=turns.get(i.sessionID)
        if(!policy.guide || !Number.isInteger(policy.rev))throw Error()
        if(msg.rev!==undefined && msg.rev!==policy.rev)throw Error()
        msg.rev=policy.rev
        o.system.push(policy.guide)
      } catch {denied.add(i.sessionID);o.system.push('工坊不可用，不要派活。')}
    },
    event:async ({event:e})=>{
      const p=e.properties
      if(e.type==='permission.asked' && p.permission===tool)pending.set(p.id,p.sessionID)
      if(e.type==='permission.replied' && pending.has(p.requestID)){
        if(p.reply==='reject')denied.add(pending.get(p.requestID))
        pending.delete(p.requestID)
      }
      if(e.type==='session.idle')await finish(p.sessionID).catch(()=>{}) // No evidence, no change.
      if(e.type==='session.deleted') {turns.delete(p.info.id);denied.delete(p.info.id)}
    },
    'tool.execute.after':async(i,o)=>{
      if(i.tool!==tool)return
      const sid=i.sessionID, msg=turns.get(sid)
      try {
        if(!msg || denied.has(sid) || !/^gate-[a-f0-9]{32}$/.test(one(o.content).text))throw Error()
        const path={id:sid}
        const s=(await client.session.get({path})).data
        if(s.id!==sid || realpathSync(s.directory)!==project || s.parentID)throw Error()
        const ms=(await client.session.messages({path})).data
        const match=p=>p.type==='tool' && p.tool===tool && p.callID===i.callID
        const a=one(ms.filter(x=>x.info.sessionID===sid && x.info.role==='assistant' && x.parts.some(match)))
        const p=one(a.parts.filter(match)), u=ms.filter(x=>x.info.role==='user').at(-1)
        const model=a.info.providerID+'/'+a.info.modelID
        if(p.state.status!=='running' || a.info.time.completed || u.info.sessionID!==sid ||
           u.info.id!==a.info.parentID || msg.message.id!==u.info.id || body(msg)!==body(u) ||
           model!==u.info.model.providerID+'/'+u.info.model.modelID || a.info.agent!==u.info.agent ||
           !isDeepStrictEqual(p.state.input,i.args)) throw Error()
        const answer=await invoke({sid,rev:msg.rev,turn:u.info.id,cid:i.callID,model,text:body(u),args:i.args})
        if(turns.get(sid)!==msg)throw Error()
        if(i.args.action==='repair' && install.permission==='allow'){
          const rows=JSON.parse(answer)
          if(Array.isArray(rows) && rows.length===1 && rows[0].status==='received' && rows[0].repairCheck){
            const {id:job,digest}=rows[0]
            msg.repairs??=[]
            msg.repairs.push({cid:i.callID,model,job,digest,answer})
          }
        }
        o.content=[{type:'text',text:answer}]
      } catch { o.content=[{type:'text',text:'工坊未能核实原聊天或权限，先查原单，请勿重派。'}] }
    }
  }
}
