(()=>{
'use strict';
const quick=__QUICK__, initial=__ART__, skin=__SKIN__, symbols=__SYMBOLS__;
let host,shadow,root,advanced=false,pinned=true,query='',only=false,model=null,err='',busy=false,stampTime=0,lastWrite='',polling=false;
const drafts=new Map(), copy=v=>JSON.parse(JSON.stringify(v)), scoped=sel=>shadow?.querySelector(sel);
const names={low:'低',medium:'中',high:'高',xhigh:'极高',max:'最高',default:'服务商默认',daily:'跟随日常'};
const stable=x=>x&&typeof x==='object'?Array.isArray(x)?x.map(stable):Object.fromEntries(Object.keys(x).sort().map(k=>[k,stable(x[k])])):x;
const same=(a,b)=>JSON.stringify(stable(a))===JSON.stringify(stable(b));
const expandedModels=new Set();
const roleNames={demand:'按需',named:'点名',all:'全员'};
const colors=[['#e6f2eb','#17624c'],['#eaf1ff','#3266df'],['#f1effe','#785fdf'],['#fbede4','#b35b2c']];
const by=id=>model.members.find(x=>x.id===id)||model.catalogue?.find(x=>x.id===id);
const modelKey=m=>(m.model||m.id).toLowerCase();
const distinct=rows=>{const seen=new Set();return rows.filter(m=>{const k=modelKey(m);if(seen.has(k))return false;seen.add(k);return true})};
const liveModels=()=>distinct(model.members.filter(m=>m.cloud&&m.enabled));
const commandHint='在已接入的原聊天直接说要求。';
const itemTitle=id=>by(id)?.name||'已移除';
const targetName=()=>model.rooms.find(r=>r.code===model.code)?.title||'默认名单';
const template=()=>model.code==='default';
// A previous selection is not proof of the chat now under the pointer.
let quickRoom='';
const needsOrigin=()=>quick&&!template()&&(!quickRoom||quickRoom!==model.code||!model.hostLead||!model.synced);
const levelName=v=>Object.hasOwn(names,v)?names[v]:v||'未知';
const tags=()=>drafts.get(model?.code);
const draft=()=>tags()?.value||model.choice;
const dirty=()=>tags()&&!same(draft(),model.choice);
const conflict=()=>tags()&&tags().stamp!==model.stamp;
const pending=()=>!!tags()?.pending;
const cloneChoice=()=>copy(draft());
const daily=id=>levelName(by(id)?.daily);
const resolved=(id,mode)=>mode==='daily'?daily(id):levelName(mode);
const dailyLabel=()=>{
 const ids=draft().members.filter(k=>!draft().exceptions[k]);
 const set=new Set((ids.length?ids:draft().members).map(daily));
 return '跟随日常（'+(set.size===1?[...set][0]:set.size?'各自档位':'未选择')+'）'
};
function warning(){
 const c=draft();
 if(!c.members.length)return !template()?'请至少选择一位搭档。':'';
 const cloud=c.members.filter(k=>by(k)?.cloud);

 if(cloud.length===1&&c.mode==='all')return '全员讨论请至少选两位模型，单人请用点名。';
 if(c.mode==='named'&&!c.members.includes(c.target))return '请选择要点名的搭档。';
 for(const k of c.members){
  const m=by(k),r=c.exceptions[k]||c.common;
  if(!m)return itemTitle(k)+' 无法核对身份。';
  if(!m.enabled&&!model.native)continue;
  if(!m.supports.includes(r==='daily'?m.daily:r))return m.name+' 不支持该档位，请重选。';
 }
 return ''
}
__PAPER__
const client=operationId(), seen=new Set();
let edit=0, echo=0, lastEcho=0, editSync=null, changing=false, resultSeq=0;
const bound=()=>model?.binding;
function edited(){
 const b=bound();
 if(!b)return;
 const prior=editSync, before=copy(b);
 model={...model,binding:{...b,edit:++edit}};
 const run=()=>rpc('v3',{cmd:'selection-edit',code:before.code,binding:before});
 const write=prior?prior.then(run):run();
 editSync=write;
 write.catch(()=>{if(editSync===write){err='原选择已变化，请核对原窗草稿。';redraw()}})
      .finally(()=>{if(editSync===write)editSync=null});
}
function post(action,value){
 const route=window.webkit?.messageHandlers?.botQuick||window.chrome?.webview;
 if(!route)return;
 const msg=value===undefined?{action}:{action,value:String(value)};
 if(bound())msg.context=JSON.stringify({binding:bound(),operation:operationId()});
 route.postMessage(JSON.stringify(msg))
}
function packet(){
 return {enabled:model.enabled,model,edit:tags()||null,busy,err,echo:++echo}
}
function redraw(push=true){
 if(!model)return;
 if(!quick&&push){const v=packet();v.model={...model,tasks:[]};send({op:'native',action:'botState',state:v})}
 const next=document.getElementById('v3-mount');
 if(!next)return;
 let fresh=host!==next;
 if(fresh){
  host=next;shadow=host.attachShadow({mode:'open'});
  shadow.innerHTML='<style>'+skin+`
  :host,.panel,.cols,.card,.grow,.qbody,.membergrid,.levelRow>*{min-width:0}
  .grow>strong,.grow>b,.grow>small,.who small,.qhead small,.levelRow>span,.leadline b{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  #v3body .membergrid .sourceGroup{display:flex;flex-direction:column;gap:5px;min-width:0;align-items:stretch}
  #v3body .membergrid button[data-act^="toggle:"]{display:flex;width:100%;max-width:100%;min-width:0;align-items:center}
  #v3body .membergrid .sourceGroup button.link{align-self:flex-start;width:auto;padding:3px 8px;font-size:12px;border:none;background:transparent}
  #v3body .membergrid button .grow,#v3body .quick .who .grow{display:flex;flex-direction:column;align-items:stretch;overflow:hidden;gap:1px}
  #v3body .quick .who .grow strong,#v3body .quick .who .grow small,#v3body .membergrid button .grow small{display:block;white-space:nowrap;overflow:hidden;width:100%;max-width:100%;text-overflow:ellipsis}
  #v3body .quick .who{height:auto;min-height:49px;padding:5px 3px}
  .qhead>.flex:last-child,.qfoot button,.boxcheck{flex:none}
  .qtitle,.boxfoot,.toolbar,.pageTitle,.pageTitle>.flex,.qfoot>.between{flex-wrap:wrap;gap:6px}
  .quick .qhead{display:grid;grid-template-columns:minmax(0,1fr) auto}
  .quick .qhead .square{width:27px;flex:none}
  .quick .qbody{overflow:auto;min-height:0}.quick .qfoot{flex:none}
  .paper span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.paperMenu button span{white-space:normal;overflow-wrap:anywhere}
  .levelRow .paper{max-width:62%}.levelRow>span{flex:1}.quick .leadline .leadEffort{font-size:11px;flex:none}
  @media(max-width:700px){.panel .cols{grid-template-columns:minmax(0,1fr)}.toolbar .search{width:100%;flex-basis:100%}.membergrid{grid-template-columns:minmax(0,1fr)}.panel .card{padding:12px}}
  @media(max-width:370px){.quick{padding:0 10px}.quick .qhead{padding:9px 0}.quick .qfoot{padding:8px 0}.qhead img{width:30px;height:30px}.quick .qhead .flex{gap:4px}.quick .tag{font-size:10px}.panel .card{padding:10px}.pageTitle .paper{max-width:72vw}.quick .effort{font-size:12px}}
  </style>`+symbols+'<div id="v3body"></div>';
  root=scoped('#v3body');
  shadow.addEventListener('click',click);
  shadow.addEventListener('keydown',e=>{
   if(e.key==='Escape'&&activeMenu){e.preventDefault();e.stopPropagation();closePaper(true);return}
   const a=e.target.closest('.paper');if(a&&['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();openPaper(a)}
  },true);
  shadow.addEventListener('input',e=>{if(e.target.id==='search'){query=e.target.value;redraw(false)}});
  shadow.addEventListener('pointerdown',e=>{if(activeMenu&&!e.target.closest('.paper,.paperMenu'))closePaper()},true);
  shadow.addEventListener('scroll',e=>{if(activeMenu&&e.target!==activeMenu.el)closePaper()},true);
 }
 let old=shadow.activeElement,focus=old?.dataset?.act,field=old?.dataset?.field,typing=old?.id==='search',pos=old?.selectionStart;
 let scroll=scoped('.qbody')?.scrollTop||0,offset=scoped('.membergrid')?.scrollTop||0;
 closePaper();root.innerHTML=quick?quickPage():mainPage();
 if(scoped('.qbody'))scoped('.qbody').scrollTop=scroll;
 if(scoped('.membergrid'))scoped('.membergrid').scrollTop=offset;
 if(typing&&scoped('#search')){const f=scoped('#search');f.focus({preventScroll:true});f.setSelectionRange(pos,pos)}
 else if(field||focus)[...shadow.querySelectorAll('button')].find(n=>field?n.dataset.field===field:n.dataset.act===focus)?.focus({preventScroll:true});
 if(quick){
    const section=scoped('.quick');
    const wanted=needsOrigin()?220:section.querySelector('.qbody').scrollHeight+section.querySelector('.qfoot').offsetHeight+section.querySelector('.qhead').offsetHeight+3;
    post('resize',Math.ceil(Math.min(540,Math.max(220,wanted))));
 }
}
let openSource=null, focusTicket=0, focusing=false;
function checkSource(v){
 if(!openSource||!openSource.node.isConnected||!openSource.dialog.open)return;
 const {code,task,stamp,seal}=openSource;
 if(v&&v.code===code&&v.rooms.some(r=>r.code===code)&&(!task||v.tasks.some(t=>t.id===task&&t.code===code&&(!seal||seal===t.seal)))&&
    (!stamp||v.stamp===stamp))return;
 openSource.dialog.replaceChildren();openSource=null;closePop();
 toast('原件、聊天或权限已变化，请重新查收。')
}
function applyView(v,force=false){
 const previous=model;
 if(!v.code)return;
 if(!quick)checkSource(v);
 model=v;stampTime=Date.now();
 if(previous?.code!==v.code){query='';only=false;advanced=false;expandedModels.clear()}
 if(!previous||force||!same(previous,v))redraw();
 if(!quick&&(!previous||!same(previous.tasks,v.tasks)||previous.enabled!==v.enabled||previous.paused!==v.paused||previous.synced!==v.synced||previous.leadName!==v.leadName||previous.returnThread!==v.returnThread||previous.code!==v.code||!same(previous.members,v.members)||!same(previous.choice,v.choice)||!same(previous.permission,v.permission)||!same(previous.ruleTrace,v.ruleTrace)||!same(previous.rooms,v.rooms))){
    if(s&&[0,1,2,3,4].includes(s.page)&&!document.querySelector('#pop')?.open&&!document.activeElement?.matches('input,textarea,[contenteditable]'))render();
    if(s)notify();
 }
}
function operationId(){return Array.from(crypto.getRandomValues(new Uint8Array(16)),v=>v.toString(16).padStart(2,'0')).join('')}
let seq=0;
async function refresh(opts={}){
 if(quick||busy||focusing&&!opts.focus||polling&&!opts.force)return;
 let nonce=++seq;polling=true;
 const code=opts.code??model?.code??'default';
 try{
  if(code!==model?.code)changing=true;
  if(editSync)await editSync;
  if(nonce!==seq||busy)return;
  const at=edit;
  const v=await rpc('v3',{cmd:'view',code,client,seq:nonce,edit:at});
  if(nonce!==seq||busy||at!==edit)return;
  if(!v.binding||v.binding.client!==client||v.binding.code!==v.code)throw Error('未能核对原聊天，请刷新。');
  if(v.code!==code||opts.focus&&code!=='default'&&(!v.hostLead||!v.synced||!v.rooms.some(r=>r.code===code)))throw Error('未核对到发起聊天，请从原聊天唤起。');
  const retry=err==='未同步，请刷新后再保存。';
  if(retry)err='';
  applyView(v,!!opts.force||retry);return true
 }catch(e){if(nonce===seq){if(/无权|撤销|聊天已变更/.test(e.message))checkSource(null);err=e.message;redraw()}}
 finally{if(nonce===seq){polling=false;changing=false}}
}
async function persist(off=false,operation=operationId()){
 if(busy||!bound()||changing)return;
 if(!pending()&&(warning()&&!off||conflict())){err=conflict()?'名单已变化，请对照后重选。':warning();redraw();return}
 const code=model.code,request=tags()?.pending||{cmd:off?'off':'save',operation,binding:copy(bound()),stamp:model.stamp,code,choice:off?null:cloneChoice()};
 const checking=pending();
 if(editSync){
  try{await editSync}catch{return}
  if(busy||changing||!checking&&!same(request.binding,bound()))return;
 }
 if(!checking&&Date.now()-stampTime>2000){await refresh({force:true});if(busy||changing||!same(request.binding,bound())||Date.now()-stampTime>2000){err='未同步，请刷新后再保存。';redraw();return}}
 drafts.set(code,{stamp:request.stamp,value:cloneChoice(),pending:request});
 busy=true;polling=false;seq++;err='';redraw();
 try{
  let v=await rpc('v3',checking?{cmd:'receipt',operation:request.operation,code}:request);
  if(v.closed&&v.receipt===request.operation){
   drafts.delete(code);
   applyView(await rpc('v3',{cmd:'view',client,seq:++seq,edit}),true);
   return
  }
  if(!checking)v=await rpc('v3',{cmd:'receipt',operation:request.operation,code});
  if(!v.receipt)throw Error('原操作尚无回执，请查原号。');
  if(v.receipt!==v.stamp||request.cmd==='save'&&!same(request.choice,v.choice)||request.cmd==='off'&&v.enabled){
   delete tags().pending;err='原操作已有更新，请对照后重选。';
  }else{drafts.delete(code);lastWrite=request.operation}
  const actual=await rpc('v3',{cmd:'view',code,client,seq:++seq,edit});
  if(actual.code===code)applyView(actual,true)
 }catch(e){
  err=e.message;
  if(!/回执|超时|timeout|bridge|尚无|连接|未收到/.test(err)&&drafts.get(code)?.pending===request)delete drafts.get(code).pending
 }finally{busy=false;redraw()}
}
function changeField(k,v){
 if(k==='room'){if(quick)post('chat',v);else refresh({code:v,force:true});return}
 if(k==='effort'){act('effort',v);return}
 if(k==='target'){act('target',v);return}
 if(k.startsWith('single:'))act('person',JSON.stringify([k.slice(7),v]))
}
function act(action,value,operation){
 if(quick){
  if(action==='fold'){post('close');return}
  if(action==='pin'){pinned=!pinned;post('pin',pinned?'1':'0');redraw();return}
  if(needsOrigin()&&action!=='panel'&&action!=='sync')return;
  if(action==='expand'){advanced=!advanced;redraw();if(advanced)scoped('.extra')?.scrollIntoView({block:'nearest'});return}
  if(action==='panel'||action==='save'||action==='off'||action==='sync'){post(action);return}
  if(['undo','clearSingle','cloudAll'].includes(action))post('person',JSON.stringify([action,'']));
  else post(action,value);
  return
 }
 if(action==='sync'){redraw();return refresh({force:true})}
 if(!model||busy||changing||focusing)return;
 if(action==='chat'){if(model.rooms.some(r=>r.code===value))return refresh({code:value,force:true});return}
 if(action==='save'||action==='off')return persist(action==='off',operation);
 if(pending())return;
 err='';
 if(action==='person'){
  try{const a=JSON.parse(value);if(!Array.isArray(a)||a.length!==2)return;if(['undo','clearSingle','cloudAll'].includes(a[0]))return act(a[0]);if(!by(a[0])||!draft().members.includes(a[0])||a[1]&&a[1]!=='daily'&&!by(a[0]).supports.includes(a[1]))return;value=a}catch{return}
 }
 if(action==='undo'){drafts.delete(model.code);edited();redraw();return}
 if(action==='sources'){const key=modelKey(by(value));if(expandedModels.has(key))expandedModels.delete(key);else expandedModels.add(key);redraw(false);return}
 if(action==='only'){only=!only;redraw(false);return}
 if(action==='clearFilter'){only=false;query='';redraw(false);return}
 if(action==='defaultRoom'){return refresh({code:'default',force:true})}
 if(action==='open')return notify('hide');
 if(action==='discuss'&&model.hostLead&&model.enabled&&!dirty()&&!conflict())return window.v3Discuss();
 if(action==='results'){go(3);return}
 if(action==='originals')return window.v3Originals();
 if(action==='manage'){go(2);return}
 if(conflict())return;
 let c=cloneChoice();
 if(action==='toggle'&&(by(value)?.enabled||c.members.includes(value))){c.members=c.members.includes(value)?c.members.filter(i=>i!==value):[...c.members.filter(i=>!by(i)||modelKey(by(i))!==modelKey(by(value))),value]}
 else if(action==='mode'&&roleNames[value])c.mode=value;
 else if(action==='target'&&c.members.includes(value))c.target=value;
 else if(action==='effort'&&(value==='daily'||model.members.some(m=>m.supports.includes(value))))c.common=value;
 else if(action==='person'){if(value[1])c.exceptions[value[0]]=value[1];else delete c.exceptions[value[0]]}
 else if(action==='clearSingle')c.exceptions={};
 else if(action==='cloudAll'&&liveModels().length)c.members=distinct([...c.members.map(by).filter(m=>m?.enabled&&m.cloud),...liveModels()]).map(m=>m.id);
 else if(action==='allFiltered'){
  const list=filtered().filter(m=>m.enabled),cloud=list.some(m=>m.cloud);
  if(!list.length)return;
  c.members=distinct([...c.members.map(by).filter(m=>m?.enabled&&!!m.cloud===cloud),...list.filter(m=>!!m.cloud===cloud)]).map(m=>m.id)
 }
 else if(action==='clear')c.members=[];
 else if(action==='defaults')c=copy(model.defaults);
 else return;
 if(!c.members.length){c.mode='demand';c.common='daily'}
 if(!c.members.includes(c.target)||c.mode!=='named')c.target=null;
 c.exceptions=Object.fromEntries(Object.entries(c.exceptions).filter(([k])=>c.members.includes(k)));
 // An empty selection coerced back to the same settings is a no-op. Echo it without invalidating the next save.
 if(!c.members.length&&same(c,draft())){redraw();return}
 if(same(c,model.choice))drafts.delete(model.code);else drafts.set(model.code,{stamp:model.stamp,value:c});
 edited();redraw()
}
function click(e){
 const paper=e.target.closest('.paper');
 if(paper){openPaper(paper);return}
 const b=e.target.closest('[data-act]');if(!b||b.disabled)return;
 const [key,v]=b.dataset.act.split(':');act(key,v)
}
function lead(){
 if(template())return `<div class="leadline flex">${pic('lead','boxImg')}<div class="grow"><b>等待原聊天</b><small>主导和档位沿用发起聊天</small></div></div>`;
 return `<div class="leadline flex">${pic('lead','boxImg')}<div class="grow"><b>${esc(model.leadName||"原聊天主导")}</b><small>分工、验收和交付</small></div><span class="leadEffort">沿用原聊天 · <b>${esc(model.lead)}</b>${ic('LockKeyhole')}</span></div>`
}
function avatar(m){
 const families={gemini:['#f1effe','#785fdf','G'],deepseek:['#eaf1ff','#3266df','D'],kimi:['#edf0f4','#252a34','K'],minimax:['#fbede4','#b35b2c','M'],claude:['#fbede4','#b35b2c','C'],glm:['#e6f2eb','#17624c','智'],gpt:['#e6f2eb','#17624c','G']};
 const [bg,fg,initial]=(Object.hasOwn(families,m.family)?families[m.family]:null)||colors[model.members.indexOf(m)%colors.length];
 return `<span aria-hidden="true" class="avatar" style="--bg:${bg};--fg:${fg}">${esc(initial||m.name[0])}</span>`
}
function pick(m,big=false){
 const on=draft().members.includes(m.id),detail=big?m.source+' · '+m.model:m.cloud?m.source:m.role;
 return btn('toggle:'+esc(m.id),avatar(m)+`<span class="grow"><strong>${esc(m.name)}</strong><small>${esc(m.enabled?detail:m.role)}</small></span><span class="boxcheck ${on?'checked':''}">${on?ic('Check'):''}</span>`,(big?'':'who ')+(on?'sel':''),`aria-pressed="${on}" ${m.enabled||on?'':'disabled'}`)
}
function modes(){
 const c=draft(), cloud=c.members.filter(k=>by(k)?.cloud);
 const hint=warning()||(cloud.length?({
  demand:'主导按题目选人，可单人完成，也可分工、验收和返工。',
  all:'每位各答一次，原聊天主导另行汇总。',
  named:'仅请'+itemTitle(c.target)+' 回答。可从任务记录引用原答，追问或指定执行。'
 })[c.mode]:({demand:'主导按需邀请，也可以独自完成。',all:'每位搭档各答一次，主导负责汇总。',named:'仅请点名的搭档回答。'})[c.mode]);
 return `<b class="cap">谁来回答</b>${choices('mode',Object.entries(roleNames),c.mode,'回答方式')}${c.mode==='named'?`<div class="between shortrow">点名对象${select('target',[['','请选择'],...c.members.map(id=>[id,itemTitle(id)])],c.target||'','点名对象')}</div>`:''}<div class="hint">${esc(hint)}${quick&&cloud.length?'<br>'+esc(commandHint)+'材料和费用按本单权限核对。':''}</div>`
}
const options=ids=>[...new Set(ids.flatMap(k=>by(k)?.supports||[]))].map(v=>[v,levelName(v)]);
function levels(){
 const c=draft(),n=Object.keys(c.exceptions).length;
 const common=options(c.members).filter(([v])=>c.members.every(k=>c.exceptions[k]||by(k)?.supports.includes(v)));
 const group=select('effort',[['daily',dailyLabel()],...common],c.common,'统一思考档位');
 return `<div class="shortrow between levelRow"><b>统一档位</b>${group}</div><div class="dailyExplain">${c.common==='daily'?'沿用搭档在普通协作中的档位。':'只改变本窗，保留每个人的例外。'}</div>`+c.members.map(k=>{
    const list=[['','跟随全员（'+resolved(k,c.common)+'）'],['daily','跟随日常（'+daily(k)+'）'],...options([k])];
    return `<div class="shortrow between levelRow"><span>${esc(itemTitle(k))}</span>${select('single:'+k,list,c.exceptions[k]||'',esc(itemTitle(k))+'单人档位')}</div>`
 }).join('')+(n?btn('clearSingle','取消单独设置 · '+n+' 人','link'):'')+'<div class="hint">'+(model.native?'发送前核对档位，渠道采用情况以回执为准。':'真实模型按所选档位请求，实际采用以渠道证据为准。')+'</div>'
}
function actions(){
 const safe=err||(conflict()?'名单已更新，旧草稿已保留，请放弃更改后重选。':dirty()?(model.enabled?'更改尚未生效，仍按已保存名单协作。':template()?'更改尚未保存。':'更改尚未生效，仍按普通协作处理。'):'');
 const done=!dirty()&&(model.enabled||template()&&model.savedDefault);
 const label=busy?'正在核对…':pending()?'核对原操作':template()?(done?'已保存默认名单':'保存默认名单'):model.enabled?'保存更改':'开启 Bot 模式';
 const right=done&&!pending()&&!template()?btn(quick?'fold':model.hostLead?'discuss':'open',quick?'收起小窗':model.hostLead?'发起讨论':'收起主窗','primary',model.hostLead&&!quick&&(model.paused||!model.synced||!liveModels().length)?'disabled':''):btn('save',label,'primary',busy||!pending()&&(warning()||conflict()||done)?'disabled':'');
 const left=model.enabled&&!dirty()?btn('off','关闭 Bot','plain red',busy?'disabled':''):btn('undo',dirty()?'放弃更改':quick?'撤销选择':'恢复当前选择','plain',busy||pending()||!dirty()?'disabled':'');
 return `<div class="qfoot">${safe?'<div class="safe" role="status">'+esc(safe)+'</div>':''}<div class="between">${left}${right}</div>${model.enabled&&dirty()?btn('off','关闭 Bot','link red'):''}</div>`
}
function quickPage(){
 if(needsOrigin())return `<section class="quick" aria-label="Bot 快选小窗">
   <div class="between qhead"><div class="flex grow">${pic('bot','medal')}<h2>Bot 模式</h2></div>
   <div class="flex">${iconbtn('pin',pinned?'PinOff':'Pin',pinned?'取消固定':'固定小窗',pinned?'on':'')}${iconbtn('fold','X','收起小窗')}</div></div>
   <div class="qbody"><div class="leadline"><b>请从目标聊天唤起</b><small>在那条聊天里说「打开 Bot 模式」。原有选择和草稿会保留。</small></div></div>
   <div class="qfoot"><div class="between">${btn('fold','收起小窗','plain')}${btn('panel','查看完整名单','button')}</div></div></section>`;
 const c=draft(),live=liveModels();
 const first=distinct([...c.members.map(by).filter(Boolean),...model.members.filter(m=>m.enabled)]);
 const rest=c.members.filter(i=>!first.some(m=>m.id===i));
 const n=Object.keys(c.exceptions).length;
 return `<section class="quick" aria-label="Bot 快选小窗">
 <div class="between qhead"><div class="flex grow">${pic('bot','medal')}<div class="grow"><div class="flex"><h2>Bot 模式</h2>${tag(model.enabled?'已开启':template()?'默认名单':'未开启',model.enabled?'':'grey')}</div><small>${template()?'请在目标聊天唤起，本页仅保存默认名单':esc(targetName())}</small></div></div><div class="flex">${iconbtn('pin',pinned?'PinOff':'Pin',pinned?'取消固定':'固定小窗',pinned?'on':'')}${iconbtn('fold','X','收起小窗')}</div></div>
 <div class="qbody">${lead()}<div class="between qtitle"><b class="cap">${template()?'常用搭档':'本窗搭档'} · ${c.members.length}</b>${live.length?btn('cloudAll','选全部模型 · '+live.length,'link'):''}${btn('panel',(model.hostLead&&model.enabled?'讨论与原话 ':'全部成员 ')+ic('ChevronRight'),'link')}</div>
 ${first.map(m=>pick(m)).join('')||'<p class="hint">暂无可用搭档，原聊天可以独做。</p>'}${rest.length?btn('panel','另选 '+esc(rest.map(itemTitle).join('、'))+' ›','link'):''}
 <div class="qsection">${modes()}${btn('expand',`<span class="flex">${ic('SlidersHorizontal')}思考档位</span><em class="flex">${c.common==='daily'?dailyLabel():esc(levelName(c.common))}${n?' · '+n+' 人例外':''}${ic(advanced?'ChevronUp':'ChevronDown')}</em>`,'effort',`aria-expanded="${advanced}"`)}
 ${advanced?'<div class="extra">'+levels()+'</div>':''}</div></div>${actions()}</section>`
}
function filtered(){return model.members.filter(m=>(!only||draft().members.includes(m.id))&&[m.name,m.model,m.role,m.source].join(' ').toLowerCase().includes(query.trim().toLowerCase()))}
function modelRows(list){
 const c=draft(),groups=new Map();
 for(const m of list){const k=modelKey(m);if(!groups.has(k))groups.set(k,[]);groups.get(k).push(m)}
 return [...groups].map(([key,items])=>{
   if(items.length===1)return pick(items[0],true);
   const chosen=items.find(m=>c.members.includes(m.id))||items.find(m=>m.enabled)||items[0];
   const more=expandedModels.has(key);
   return '<div class="sourceGroup">'+pick(chosen,true)+btn('sources:'+esc(chosen.id),more?'收起账号':'切换账号 · '+items.length,'link')+
      (more?items.filter(m=>m!==chosen).map(m=>pick(m,true)).join(''):'')+'</div>';
 }).join('')
}
function mainPage(){
 const c=draft(),list=filtered(),source=window.v3Current().source;
 return `<section class="panel"><div class="between pageTitle"><div><h1>Bot 模式</h1><small>${template()?'默认名单仅作预选。请从目标聊天唤起，再为这条聊天保存。':'和悬浮小窗同步。选人和调档只影响这条聊天。'}</small></div>
 <div class="flex">${select('room',[['default','默认名单'],...model.rooms.map(r=>[r.code,r.title])],model.code,'选择原聊天')}${source?btn('originals','查看原话','button'):''}${btn('results','任务记录','button')}</div></div>
 <div class="cols"><div class="card"><div class="between heading"><h2>选择搭档</h2>${btn('defaults',ic('RotateCcw')+'恢复默认名单','link')}</div>${lead()}
 <div class="toolbar flex"><label class="search">${ic('Search')}<input id="search" type="search" aria-label="搜索搭档" value="${esc(query)}" placeholder="搜索名称、型号或专长"></label>${btn('only','只看已选','button '+(only?'sel':''),`aria-pressed="${only}"`)}${btn('allFiltered',list.some(m=>m.cloud&&m.enabled)?'全选模型':'全选结果','button')}${btn('clear','清空','plain')}</div>
 <div class="membergrid">${list.length?modelRows(list):model.members.length?btn('clearFilter','暂无匹配，清除筛选','link'):'<p class="hint">当前可用模型为零。接入后可重新检测，原聊天可以独做。</p>'}</div>
 <div class="boxfoot"><small>已选 ${c.members.length} 位搭档 · 含主导共 ${c.members.length+1} 人</small>${btn('manage','成员管理 '+ic('ChevronRight'),'link')}</div>
 <div class="hint">${model.native?'仅显示该聊天已核对的接入。选人不会增加权限。':commandHint+'仅按本单获准的材料、账号和套餐办理。引用前核对原文与接收方。'}</div></div>
 <div class="card config"><div class="heading between"><h2>${template()?'默认设置':'本窗设置'}</h2>${tag(dirty()?'待保存':model.enabled?'已生效':template()&&model.savedDefault?'已保存':'待开启',dirty()?'gold':model.enabled?'':'grey')}</div>${modes()}<div class="divider"></div><b class="cap">思考档位</b>${levels()}${actions()}</div></div></section>`
}

const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function until(fn){for(let i=0;i<100;i++){if(fn())return;await delay(70)}throw Error('等待界面超时')}
window.v3Check=async stage=>{
 await until(()=>model);
 if(stage==='main'){go(5);await until(()=>scoped('.membergrid'));await refresh({force:true})}
 if(stage==='quick'){await until(()=>scoped('.quick'));await delay(200)}
 if(stage==='menu'){if(!advanced)scoped('[data-act=expand]').click();await delay(250);scoped('[data-field=effort]').click()}
 if(stage==='edit'){
  if(!advanced)scoped('[data-act=expand]').click();await delay(250);
  const choose=async(k,v)=>{
   closePaper();const a=scoped('[data-field="'+k+'"]');a.click();
   const i=JSON.parse(a.dataset.entries).findIndex(t=>t[0]===v);scoped('.paperMenu').children[i].click();await delay(250)
  };
  if(!model.members.length){
   const save=scoped('[data-act="save"]');
   if(draft().members.length||!save||save.disabled||model.enabled||!scoped('.quick')?.textContent.includes('暂无可用搭档'))throw Error('空名单小窗状态不符');
   const waitEcho=async previous=>until(()=>{
    if(err)throw Error(err);
    return lastEcho>previous&&!busy
   });
   const firstEcho=lastEcho, initialEdit=bound().edit;
   await choose('effort','daily');await waitEcho(firstEcho);
   const secondEcho=lastEcho;
   scoped('[data-act="mode:all"]').click();await waitEcho(secondEcho);
   if(bound().edit!==initialEdit||draft().members.length||draft().mode!=='demand'||model.enabled||dirty()||err)throw Error('空名单不应启用全员模式');
   scoped('[data-act="save"]').click();await until(()=>{
    if(err)throw Error(err);
    return model.savedDefault&&model.version>0&&!busy&&!dirty()
   });await delay(300);
   if(model.enabled||model.choice.members.length||model.choice.mode!=='demand'||err)throw Error('保存默认空名单不应启用 Bot');
  }else{
  await choose('effort','high');await until(()=>draft().common==='high');
  const k=draft().members[0];await choose('single:'+k,'daily');await until(()=>draft().exceptions[k]==='daily');
  scoped('[data-act="mode:all"]').click();await until(()=>draft().mode==='all');
  scoped('[data-act="save"]').click();await until(()=>model.version>0&&!busy&&!dirty());await delay(300)
 }
 }
 if(stage==='saved'){
  await refresh({force:true});
  if(!model.members.length){
   if(model.choice.members.length||model.choice.mode!=='demand'||model.enabled||!model.savedDefault||model.version!==1||!scoped('[data-act="save"]')?.disabled||!scoped('.membergrid')?.textContent.includes('当前可用模型为零')||err)throw Error('主窗重开后空态有误');
  }else await until(()=>model.choice.common==='high'&&model.choice.mode==='all'&&model.choice.exceptions[model.choice.members[0]]==='daily')
 }
 const pages={roles:1,members:2,tasks:3,rules:4,home:0};
 if(!quick&&stage in pages){go(pages[stage]);await delay(180)}
 const rect=scoped('.qfoot')?.getBoundingClientRect();
 return {stage,checkCase:model.members.length?"members":"empty",width:innerWidth,height:innerHeight,visible:!!document.getElementById('v3-mount'),menu:!!activeMenu,buttons:root?.querySelectorAll('button').length||0,
  bottom:rect?.bottom??null,version:model.version,choice:model.choice,err,enabled:model.enabled,overflow:document.body.scrollWidth>innerWidth+1}
};
if(quick){
 window.botSync=p=>{
  if(!p?.model?.binding||!Number.isSafeInteger(p.echo))return;
  const next=p.model.binding, old=bound();
  if(old&&(next.selection<old.selection||next.selection===old.selection&&
      (next.client!==old.client||next.edit<old.edit||p.echo<=lastEcho)))return;
  lastEcho=p.echo;
  if(model?.code!==p.model.code)advanced=false;
  const changed=!model||!same(p.model,model)||!same(p.edit,tags()||null)||err!==p.err||busy!==p.busy;
  if(p.edit)drafts.set(p.model.code,p.edit);else drafts.delete(p.model.code);
  err=p.err;busy=p.busy;model=p.model;if(changed)redraw()
 };
 window.botSetPinned=(v,room='')=>{
   const next=typeof room==='string'?room:'';
   if(v!==pinned||quickRoom!==next){if(quickRoom!==next)advanced=false;pinned=v;quickRoom=next;redraw()}
 };
 post('sync');
}else{
 window.botPage=()=>'<div id="v3-mount"></div>';
 window.botCommand=p=>{
  if(p?.action==='sync')return act('sync');
  let ctx;
  try{ctx=JSON.parse(p?.context)}catch{}
  if(seen.has(ctx?.operation))return;
  if(!bound()||changing||focusing||busy||!same(ctx?.binding,bound())||typeof ctx?.operation!=='string'||!/^[a-f0-9]{32}$/.test(ctx.operation)){
   err='原窗口或编辑已变化，已保留草稿。';redraw();return
  }
  seen.add(ctx.operation);
  return act(p.action,p.value,ctx.operation)
 };
 window.botRefresh=refresh;
 // The host supplies the verified room code. Neither recent activity nor list order selects a room.
 window.v3FocusRoom=async code=>{
   if(typeof code!=='string'||!/^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{6}$/.test(code))return false;
   const ticket=++focusTicket;focusing=true;resultSeq++;
   if(area()?.open&&openSource?.node?.isConnected){area().replaceChildren();openSource=null;closePop()}
   try{
     await window.ready;
     while(busy&&ticket===focusTicket)await delay(30);
     if(ticket!==focusTicket)return false;
     err='';
     const ok=await refresh({code,force:true,focus:true});
     if(ticket!==focusTicket)return false;
     if(ok&&model?.code===code&&model.hostLead&&model.synced&&bound()?.code===code)return true;
     await refresh({code:'default',force:true,focus:true});
     if(ticket===focusTicket){err='未核对到发起聊天，未开启 Bot。';redraw()}
     return false
   }finally{if(ticket===focusTicket)focusing=false}
 };
 window.v3ReturnChat=async()=>{
   if(!model?.returnThread||!model.hostLead||changing||focusing||!bound())return;
   const binding=copy(bound());
   try{await rpc('v3',{cmd:'return-chat',code:model.code,binding})}
   catch(e){if(same(binding,bound()))toast(e.message)}
 };
 const currentRows=()=>model?.hostLead?model.tasks.filter(t=>t.code===model.code&&t.hostLead):[];
 const latestSource=()=>currentRows().find(t=>!t.botReceipt&&(t.state==='ready'||t.progress));
 window.v3Originals=()=>{
   const row=latestSource();
   if(row&&!focusing)return window.v3Result(row.id,row.code,true)
 };
 window.v3Current=()=>{
   const host=model?.hostLead,choice=host&&model.enabled?model.choice:null;
   const names=choice?(choice.mode==='named'?[choice.target]:choice.members).map(itemTitle):[];
   return {lead:host?model.leadName:'等待原聊天',room:host?targetName():'',synced:host&&model.synced,
     canReturn:!!(host&&model.returnThread),source:!!latestSource(),mode:choice?roleNames[choice.mode]:'按需',
     partners:names.join('、')||(host?'按任务选择搭档':'尚未选定'),paused:model?.paused,loaded:!!model}
 };
 window.v3Render=()=>redraw(false);
 window.v3HostSeen=()=>Boolean(model?.hostLead);
 window.v3Active=()=>model?.enabled?model.choice.members.length:0;
 window.v3TaskCount=()=>model?.tasks.filter(t=>['waiting','possible'].includes(t.state)&&!t.botReceipt).length||0;
 window.v3Count=()=>model?distinct(model.catalogue||model.members).length:0;
 window.v3Pending=()=>model?.tasks?.filter(t=>['waiting','blocked','possible'].includes(t.state)).length||0;
 window.v3Plan=()=>{
   if(!model)return '';
   const chosen=model.enabled?model.choice:null;
   const permitted=model.permission?.members||[];
   const ids=chosen?(chosen.mode==='named'?[chosen.target]:chosen.members):liveModels().map(m=>m.id);
   const rows=ids.map(id=>{
     const m=by(id),level=chosen?.exceptions[id]||chosen?.common||'daily';
     const status=!m?.enabled?'暂不可用':!permitted.includes(id)?'本单许可待核':model.paused?'已暂停':model.permission?.left===0?'次数已用尽':'发送前复核';
     return `<div class="line spread"><b>${esc(itemTitle(id))}</b><small>${esc(m?.source||'原接入')} · ${esc(levelName(level))}${level==='daily'?'（'+esc(daily(id))+'）':''} · ${status}</small></div>`
   }).join('');
   return `<section class="card v3summary"><div class="spread"><h2>${chosen?'本窗 Bot · '+roleNames[chosen.mode]:'普通协作 · 按需分工'}</h2><button onclick="go(5)">调整本窗 ›</button></div>
   <p>${esc(model.leadName||'原聊天主导')} · ${esc(model.lead)}。本人本次指示优先，按本单权限核对收件人和材料。</p>
   ${rows||'<p>尚未选择可用搭档，原聊天可以独做。</p>'}
   <small>下方为其他本机入口的分工预设，不改变原聊天主导或本窗名单。</small></section>`
 };
 window.v3Rules=()=>{
   const trace=model?.ruleTrace;
   if(!trace)return '<p class="strip">尚无本窗规则核对记录。保存后由原聊天在下一轮核对。</p>';
   const names={rewrite:'不改原文',forward:'限制转交',network:'限制联网',execute:'仅讨论',followup:'限制追问',summary:'不汇总',publish:'不发布',numbers:'不改数字'};
   const flags=(trace.restrictions||[]).map(k=>names[k]||k);
   const groups=(trace.groups||[]).map(k=>cache?.groups?.find(g=>g.id===k)?.title||k);
   const stale=trace.sha&&cache?.digest&&trace.sha!==cache.digest;
   return `<div class="strip ${stale||trace.reason?'warn':'ok'}"><b>${esc(targetName())} · 最近一轮</b>
    <div>${esc(trace.reason||'已核对已保存的规则')} ${esc(flags.join('、'))}</div>
    <small>${esc(groups.length?'自定义组 · '+groups.join('、'):trace.sha?'沿用默认规则':'采用状态待核')}${stale?'。保存内容已有更新，待原聊天重新核对。':''}</small></div>`
 };
 window.v3Jobs=(limit=Infinity,here=false)=>(here?currentRows():model?.tasks||[]).slice(0,limit).map(t=>{
  const label=t.code!==model.code?'切到原窗':t.botReceipt?'查回执':t.progress?'查看进展':({ready:t.hostLead?'查看原话':'看成品',waiting:'核对中',blocked:'查看原因',stopped:'已停止',possible:'查原单'})[t.state]||'查看记录';
  return `<button class="row v3job" data-task="${esc(t.id)}" data-room="${esc(t.code||'')}" onclick="v3OpenRow(this)"><span><b>${t.legacy?'旧入口 · ':''}${esc(t.title)}</b><small>${esc(t.project)} · ${esc(t.code||'本机')} · ${esc(t.detail)}</small></span><span>${label} ›</span></button>`
 }).join('');
 window.v3OpenRow=async button=>{
   const {task,room}=button.dataset;
   if(!room){toast('缺少原聊天归属，已保留历史记录。');return}
   if(room!==model.code){
      await refresh({code:room,force:true});
      if(model.code===room)toast('已切到原聊天 '+room+'，请核对后打开原单。');
      return
   }
   return window.v3Result(task,room)
 };
 window.v3Text=async(task,code)=>{
   const binding=copy(bound()), ticket=++resultSeq;
   const current=()=>ticket===resultSeq&&!changing&&same(binding,bound())&&code===model.code;
   const req=(cmd,extra={})=>{
    if(!current())throw Error('原窗口或设置已变化，请返回原单。');
    return rpc('v3',{cmd,task,code,binding,...extra})
   };
   try{
    const view=await req('text-view');
    if(!current())return;
    const pre=`<div class="spread"><h2>旧入口文字委托 · ${esc(code)}</h2><button onclick="closePop()">关闭</button></div><small>本次原文</small><div class="soft plain" style="overflow-wrap:anywhere;max-height:25vh;overflow:auto">${esc(view.question)}</div>`;
    const stopButton='<button id="v3stop">停止本单</button>';
    const stopAction=()=>{const b=document.querySelector('#v3stop');if(b)b.onclick=async()=>{b.disabled=true;try{await req('text-stop');closePop();await refresh({force:true})}catch(e){toast(e.message)}}};
    if(view.state==='preview'){
      modal(pre+'<p>旧入口尚未交出。已保留这份文字和原单，需继续请回对应的原聊天核对。</p><footer>'+stopButton+'<button onclick="closePop()">关闭</button></footer>');
      stopAction();return
    }
    if(view.state==='review'){
       modal(pre+`<details><summary>${esc(view.model)} · 展开原答</summary><div class="plain soft">${esc(view.raw)}</div></details><label>核准稿<textarea id="v3final" style="width:100%;min-height:180px">${esc(view.raw)}</textarea></label><label>核验依据<textarea id="v3basis" style="width:100%;min-height:65px" placeholder="已核对哪些内容，改了什么"></textarea></label><p>核准后写入原聊天的成品文件，系统不会再次请求模型。</p><footer>${stopButton}<button id="v3accept" class="primary">确认核准并交付</button></footer>`);
       stopAction();
       const a=document.querySelector('#v3accept');a.onclick=async()=>{
        a.disabled=true;try{await req('text-accept',{stamp:view.stamp,confirmed:true,final:document.querySelector('#v3final').value,basis:document.querySelector('#v3basis').value});closePop();await refresh({force:true});toast('成品已写回原链接。')}catch(e){toast(e.message);a.disabled=false}
       };return
    }
    const recovery=view.state==='approved';
    modal(pre+'<div class="strip warn">原单 '+esc(view.op||'')+' · '+(recovery?'已核准，等待按原文件恢复。':view.state==='possible'?'提交后等待回执，状态未明确，不能重发。':'当前回件尚不能放行，已保留原件。')+'</div><div id="queryStatus"></div><footer>'+stopButton+'<button id="v3query">'+(recovery?'恢复原文件':'核对原单')+'</button><button onclick="closePop()">返回</button></footer>');stopAction();
    const query=document.querySelector('#v3query'),box=document.querySelector('#queryStatus');
    query.onclick=async()=>{query.disabled=true;try{
      const r=await req(recovery?'text-recover':'text-query');
      if(r.state==='ready'||r.state==='review'){closePop();await refresh({force:true});return window.v3Result(task,code)}
      box.textContent='原号回执 · '+r.model+' · 状态 '+r.status+'。用量回执不含原文，已保留原单，不重复发送。'
    }catch(e){box.textContent=e.message}finally{query.disabled=false}};
   }catch(e){toast(e.message)}
 };

 const actionNames={discuss:'讨论',followup:'追问',revise:'定向退改',execute:'指定执行',handoff:'按需转办',
   verify:'核实观点',evaluate:'请其他人评价',keep:'保留观点',redirect:'改变方向',stop_item:'停止该项',supplement:'补充要求',queue:'排在下一项'};
 const area=()=>document.querySelector('#pop');
 const element=id=>area().querySelector('#'+id);
 const plain='white-space:pre-wrap;overflow-wrap:anywhere;max-height:32vh;overflow:auto;user-select:text';
 const taskText=(data,index)=>index?data.originals[index-1].text:data.body;
 const receiptMessage={
   waiting:'待原聊天接续。原聊天主导会在本轮或下次正常交谈时取件，当前尚未发给搭档。',
   claimed:'原聊天主导已接收。请回原聊天查看进展，勿重复提交。',
   done:'原聊天主导已办结。可在任务记录查看结果。',cancelled:'已撤销，未交办。'
 };
 async function showReceipt(code,operation,receipt){
   const binding=copy(bound());
   const query=cmd=>rpc('v3',{cmd,code,operation,binding});
   const renderReceipt=r=>{
     const label=r?.stopped&&r.state==='claimed'?'已停止新发，已交出的部分请按原单查收。':receiptMessage[r?.state];
     modal(`<h2>本次操作 · ${esc(code)}</h2><p role="status">${esc(label||'回执待核，请查原号，勿重新提交。')}</p>
       <small style="overflow-wrap:anywhere">操作号 ${esc(operation)}</small>
       <footer>${r?.state==='waiting'?'<button class="danger" id="v3withdraw">撤销待办</button>':''}
       <button id="v3receipt">核对原号</button><button class="primary" onclick="closePop()">知道了</button></footer>`);
     const check=async cmd=>{
       if(changing||!same(binding,bound())){closePop();return}
       const button=element('v3receipt'),withdraw=element('v3withdraw');
       button.disabled=true;if(withdraw)withdraw.disabled=true;
       try{
         const next=await query(cmd);
         if(button.isConnected&&area().open&&!changing&&same(binding,bound()))renderReceipt(next);
         await refresh({force:true})
       }catch(e){if(button.isConnected){toast(e.message);button.disabled=false}}
     };
     element('v3receipt').onclick=()=>check('bot-receipt');
     if(element('v3withdraw'))element('v3withdraw').onclick=()=>check('bot-withdraw')
   };
   if(receipt===undefined)receipt=await query('bot-receipt');
   if(same(binding,bound())&&code===model.code)renderReceipt(receipt)
 }
 // DOM selection offsets use UTF-16 and fold CRLF. Return indices into the unchanged original.
 function selectedRange(field,raw){
   let boundary=0,start,end,i=0;
   const chars=Array.from(raw);
   for(;i<=chars.length;i++){
     if(boundary===field.selectionStart)start=i;
     if(boundary===field.selectionEnd){end=i;break}
     if(chars[i]==='\r'&&chars[i+1]==='\n')i++;
     boundary+=chars[i]?.length||0
   }
   if(start==null||end==null||end<=start)return null;
   const quote=chars.slice(start,end).join('');
   return quote.trim()?{start,end,quote}:null
 }
 async function compose(code,ref=null){
   const binding=copy(bound());
   const view=await rpc('v3',{cmd:'view',code});
   if(!same(binding,bound())||code!==model.code||view.stamp!==bound().stamp)return;
   if(ref&&(!ref.anchor.isConnected||!area().open))return;
   if(!view.hostLead||view.code!==code)throw Error('这条原聊天尚未接入，未交办。');
   if(!view.enabled||view.paused||!view.synced){
     modal(`<h2>${esc(code)} · 暂不能交办</h2><p>${view.paused?'请先在工坊恢复协作。':'请在本聊天开启 Bot 并保存搭档。'}</p><footer><button onclick="closePop()">返回</button><button id="v3chooseMode" class="primary">选择搭档</button></footer>`);
     element('v3chooseMode').onclick=()=>{go(5);refresh({code,force:true})};return
   }
   const author=ref?.index?ref.data.originals[ref.index-1]:null;
   const version=ref?.data.live?author?.version:ref?.data.version;
   const canNote=!!(author&&version&&(author.canLocal??ref.data.canLocal));
   const canSend=!ref||(author?.canQuote??ref.data.canQuote);
   if(!canSend&&!canNote)throw Error('本单只可查收。');
   const c=view.choice,people=view.members.filter(m=>c.members.includes(m.id)||m.enabled&&view.permission?.members.includes(m.id));
   const title=k=>people.find(m=>m?.id===k)?.name||'已移除';
   const source=ref?(author?'原答 '+ref.index+' · '+author.name+(author.version?' · 第 '+author.version+' 版':''):'核准成品'):'';
   const raw=ref?taskText(ref.data,ref.index):'';
   const preset=c.mode==='named'?[c.target]:c.mode==='all'?c.members:c.members.filter(k=>people.some(m=>m.id===k&&m.enabled));
   const defaults=author?author.member:c.target;
   let temporary=false,action=ref?(canSend?'followup':'keep'):'discuss',who=people.find(m=>m?.enabled&&m.id===defaults)?.id,selected=[],range=null;
   const actions=ref?[
     ...(canSend?['followup',...(author?['evaluate','verify']:[]),'execute']:[]),
     ...(canNote?['keep']:[]),
     ...(canSend?['revise','handoff',...(author&&ref.data.live?['supplement','queue','redirect']:[])]:[]),
     ...(canNote&&ref.data.live?['stop_item']:[])]:[];
   const buttons=list=>list.map(k=>`<button data-use="${k}"${k==='stop_item'?' class="danger"':''}>${actionNames[k]}</button>`).join('');
   modal(`<div id="v3edit" class="stack">
    <div class="spread"><h2>${ref?'引用原文':'发起讨论'} · ${esc(code)}</h2>${ref?'<button id="v3back">返回结果</button>':'<b>'+roleNames[c.mode]+'</b>'}</div>
    ${ref?`<div><b>${esc(source)}</b><textarea id="v3original" aria-label="在原文中选取一段" readonly style="display:block;width:100%;height:clamp(72px,16vh,155px);margin:6px 0;user-select:text;resize:vertical"></textarea>
     <div class="spread"><small id="v3range" aria-live="polite">拖选要引用的文字，或明确选择全文。</small><button id="v3whole">引用全文</button></div></div>
     <div class="actions">${buttons(actions.slice(0,4))}</div>${actions.length>4?'<details id="v3more"><summary>更多操作</summary><div class="actions">'+buttons(actions.slice(4))+'</div></details>':''}`:''}
    ${!ref?'<label><input type="checkbox" id="v3temporary"> 本次单独点名，不改已保存名单</label>':''}
    <div><div id="v3targets" class="actions"></div><small id="v3hint"></small></div>
    <label style="display:grid;gap:6px">本次要求<textarea id="v3ask" style="width:100%;min-height:75px" placeholder="${ref?'写下要追问的问题或要交付的内容':'直接写要讨论的问题'}"></textarea></label>
    <footer><button onclick="closePop()">取消</button><button class="primary" id="v3preview" disabled>预览本次内容</button></footer></div>
    <div id="v3confirmBox" hidden></div>`);
   const ask=element('v3ask'),preview=element('v3preview'),field=element('v3original'),targets=element('v3targets');
   openSource={dialog:area(),node:ask,code,task:ref?.task,stamp:view.stamp,seal:view.tasks.find(t=>t.id===ref?.task)?.seal};
   const note=()=>action==='keep'||action==='stop_item';
   const toAuthor=()=>author&&['followup','revise','supplement'].includes(action);
   const ids=()=>note()?[]:!ref&&!temporary?preset:action==='handoff'?c.members.filter(k=>selected.includes(k)):who?[who]:[];
   const ready=()=>{preview.disabled=!!ref&&!range||!note()&&(!ask.value.trim()||!ids().length||ids().some(k=>!people.find(m=>m?.id===k&&m.enabled))||
      action==='evaluate'&&who===author?.member)};
   function updateTargets(){
     const multi=action==='handoff';
     if(toAuthor())who=people.find(m=>m.id===author.member&&m.enabled)?.id;
     preview.textContent=note()?'预览本地操作':'预览本次内容';
     ask.placeholder=note()?(action==='keep'?'可选，说明最后汇总时保留哪一点':'可选，说明停止原因'):(ref?'写下要追问的问题或要交付的内容':'直接写要讨论的问题');
     element('v3hint').textContent=note()?(action==='keep'?'只在此聊天保留所选观点，不发送给搭档。':'仅停止该项后续工作。已交出的内容可能无法撤回。'):toAuthor()?(who?'交给原发言者。要听另一位的意见，请选「请其他人评价」。':'原发言者暂不可用，未更换搭档。'):action==='evaluate'?'请另选一位搭档来评价这段原话。':ref||temporary?(multi?'只在勾选的搭档中按需分工。':'本次只交给一位搭档，不改变已保存的名单。'):
       ({all:'每位各答一次，原聊天主导另行汇总。',named:'本次只请点名的搭档回答。',demand:'原聊天主导按需选择，也可以独自完成。'})[c.mode];
     targets.innerHTML=note()?'':ref||temporary?people.filter(m=>!multi||c.members.includes(m.id)).map(m=>`<button data-recipient="${esc(m.id)}" aria-pressed="${ids().includes(m.id)}" class="${ids().includes(m.id)?'primary':''}" ${m.enabled&&!(action==='evaluate'&&m.id===author?.member)&&(!toAuthor()||m.id===author.member)?'':'disabled'}>${esc(m.name)} · ${esc(m.source)}${m.enabled?'':' · 不可用'}</button>`).join(''):
       '<b>'+esc(preset.map(title).join('、')||'尚未选择搭档。可勾选本次单独点名。')+'</b>'+
       (c.members.some(k=>!people.some(m=>m.id===k&&m.enabled))?'<small>名单中有搭档暂不可用。按需任务可选其余搭档，点名或全员请先核对。</small>':'');
     targets.querySelectorAll('button').forEach(b=>b.onclick=()=>{
       const k=b.dataset.recipient;
       if(multi)selected=selected.includes(k)?selected.filter(x=>x!==k):[...selected,k];else who=k;
       updateTargets();targets.querySelector('[data-recipient="'+k+'"]').focus({preventScroll:true})
     });
     area().querySelectorAll('[data-use]').forEach(b=>{
       const on=b.dataset.use===action;b.classList.toggle('primary',on);b.setAttribute('aria-pressed',String(on));
       b.onclick=()=>{action=b.dataset.use;if(action==='evaluate'&&who===author?.member)who=null;updateTargets()}
     });
     ready()
   }
   if(ref){
     element('v3back').onclick=()=>window.v3Result(ref.task,code);
     field.value=raw;
     const pick=()=>{
       range=selectedRange(field,raw);
       element('v3range').textContent=range?'已选 '+(range.end-range.start)+' 字，预览时请核对原文。':'拖选要引用的文字，或明确选择全文。';
       ready()
     };
     field.onselect=field.onkeyup=field.onmouseup=field.ontouchend=pick;
     element('v3whole').onclick=()=>{field.focus();field.select();pick()}
   }
   if(!ref)element('v3temporary').onchange=e=>{temporary=e.target.checked;who=null;updateTargets()};
   ask.oninput=ready;updateTargets();
   if(!ref)ask.focus();else field.focus({preventScroll:true});
   let token=null,loading=false;
   const cancel=()=>{
     if(!token)return;
     const old=token;token=null;
     return rpc('v3',{cmd:'bot-cancel',code,token:old,binding}).catch(()=>{})
   };
   area().addEventListener('close',()=>{cancel();if(openSource?.node===ask)openSource=null},{once:true});
   preview.onclick=async()=>{
     if(loading||preview.disabled||changing||focusing||!same(binding,bound()))return;
     const request={cmd:'bot-preview',code,binding,stamp:view.stamp,action,recipients:ids(),question:ask.value.trim()||(note()?actionNames[action]:'')};
     if(!note()&&(temporary||ref&&action!=='handoff'&&!c.members.includes(who)))request.temporary=true;
     if(ref)Object.assign(request,{task:ref.task,index:ref.index,version,...range});
     loading=true;preview.disabled=true;element('v3edit').inert=true;
     try{
       const p=await rpc('v3',request);
       token=p.token;
       if(changing||!same(binding,bound())||!preview.isConnected||!area().open){cancel();return}
       const box=element('v3confirmBox'),edit=element('v3edit');
       edit.hidden=true;edit.style.display='none';box.hidden=false;
       const local=note()&&p.action===action&&p.targets.length===0;
       const receivers=local?'仅本聊天，不外发':p.targets.map(k=>title(k)+' · '+levelName(p.levels[k])+'档').join('、');
       box.innerHTML=`<div class="stack"><h2>确认${actionNames[p.action]} · ${esc(code)}</h2>
        <div><small>${p.mode==='demand'?'按需选择，范围仅限':'接收方'}</small><p><b>${esc(receivers)}</b></p></div>
        ${ref?'<small>'+esc(source)+' · 第 '+(p.source.start+1)+' 至 '+p.source.end+' 字 · 版本 '+p.source.version+'</small>':''}
        ${p.skippedMembers?.length?'<div class="strip warn" id="v3skipped">本次未邀请 · '+p.skippedMembers.map(m=>esc(m.name)+'（'+esc(m.reason)+'）').join('、')+'</div>':''}
        <div id="v3outgoing" class="soft plain" style="${plain}"></div>
        <small>${local?(action==='keep'?'保留给本聊天的主导参考。':'只停止该项后续工作，已经交出的部分可能无法撤回。'):'只交给原聊天主导接续。搭档只会收到上方正文，不附带其他聊天、附件或工具权限。'}</small>
        <footer><button id="v3cancel">取消</button><button id="v3change">返回修改</button><button class="primary" id="v3confirm">${local?(action==='keep'?'确认保留':'确认停止'):'确认交办'}</button></footer></div>`;
       element('v3outgoing').textContent=local?request.quote+'\n'+request.question:p.task||p.targets.map(k=>title(k)+'\n'+p.tasks[k]).join('\n\n');
       if(p.pending){
         element('v3outgoing').textContent+='\n'+p.pending;
         if(!p.targets.length)element('v3confirm').disabled=true
       }
       area().scrollTop=0;
       element('v3cancel').onclick=()=>{cancel();closePop()};
       element('v3change').onclick=()=>{cancel();box.hidden=true;box.innerHTML='';edit.hidden=false;edit.style.display='';edit.inert=false;ready();ask.focus()};
       element('v3confirm').onclick=async()=>{
         if(!token||changing||focusing||!same(binding,bound())||!p.targets.length&&!local)return;
         const confirm=token,operation=operationId();token=null;
         box.querySelectorAll('button').forEach(b=>b.disabled=true);
         const expected=element('v3confirm');
         const stillHere=()=>expected.isConnected&&area().open&&!changing&&same(binding,bound());
         try{
           const receipt=await rpc('v3',{cmd:'bot-confirm',code,operation,token:confirm,binding});
           if(stillHere()&&local&&receipt.state==='done'){
             closePop();toast(action==='keep'?'已在本聊天保留观点。':'已停止该项后续工作。')
           }else if(stillHere())await showReceipt(code,operation,receipt)
         }catch(e){
           if(stillHere()&&/回执|超时|timeout|连接|bridge|未收到/i.test(e.message))await showReceipt(code,operation,null);
           else if(stillHere()){box.hidden=true;box.innerHTML='';edit.hidden=false;edit.style.display='';edit.inert=false;ready();toast(e.message)}
         }finally{refresh({force:true})}
       };
       element('v3change').focus({preventScroll:true})
     }catch(e){if(preview.isConnected){element('v3edit').inert=false;toast(e.message)}}
     finally{loading=false;if(preview.isConnected)ready()}
   }
 }
 window.v3Discuss=()=>compose(model.code).catch(e=>toast(e.message));
 window.v3Result=async(task,code,expand=false)=>{
  const row=model.tasks.find(t=>t.id===task&&t.code===code);
  if(!row||!bound()||code!==model.code||changing||focusing){toast('请先选择任务所属的原聊天再查收。');return}
  const request=++resultSeq,binding=copy(bound());
  if(row.writing)return window.v3Text(task,code);
  if(!row.botReceipt&&!row.progress&&row.state!=='ready'){
    modal(`<h2>核对原单 · ${esc(code)}</h2><p>${esc(row.detail)}</p><small>单号 ${esc(task)}</small><footer><button onclick="closePop();botRefresh({force:true})">刷新记录</button><button onclick="closePop()">返回</button></footer>`);return
  }
  try{
   if(row?.botReceipt)return await showReceipt(code,task);
   const data=await rpc('v3',{cmd:'read',task,code,binding});
   if(request!==resultSeq||changing||!same(binding,bound())||!model.tasks.some(t=>t.id===task&&t.code===code))return;
   const use=i=>{
     const original=data.originals[i-1];
     if(!(data.hostLead||data.live)||data.live&&(!original?.sha||!original.version))return '';
     const send=original?.canQuote??data.canQuote,local=original&&(original.canLocal??data.canLocal);
     if(!send&&!local)return '';
     return `<button data-reference="${i}">${send?(i?'选段追问或交给搭档':'引用成品并转办'):'选段留给主导'}</button>`
   };
   modal(`<div class="spread"><h2>${data.progress?'讨论进展':data.hostLead?'搭档原话与结果':'查收结果'} · ${esc(code)}</h2><button onclick="closePop()">关闭</button></div><div class="soft plain" style="${plain}">${esc(data.body)}</div>${use(0)}${data.version&&!data.live?'<small>第 '+esc(data.version)+' 版</small>':''}${data.source?'<p>由原稿第 '+esc(data.source.version)+' 版的选段接续 · '+esc(data.source.task.slice(-10))+'</p>':''}${data.basis?'<p>'+esc(data.basis)+'</p>':''}
    ${data.hostLead&&!data.canQuote?'<small>本单没有转交权限。</small>':''}
    ${data.originals.map((o,i)=>`<details class="soft" ${expand?'open':''}><summary>${i+1} · ${esc(o.name)} · 请求${esc(levelName(o.effort.requested))} · 采用${esc(levelName(o.effort.adopted))} · ${data.live?(o.sha?'已收原答，待主导核验':'待收齐'):o.checked?'原件已核对':'待核对'}${o.credits!=null?' · 用量 '+esc(o.credits):''}</summary><div class="plain" style="${plain}">${esc(o.text)}</div>${use(i+1)}</details>`).join('')}
    ${(data.previous||[]).map(o=>`<details class="soft"><summary>历史原答 · ${esc(o.name)} · 第 ${esc(o.version)} 版</summary><div class="plain" style="${plain}">${esc(o.text)}</div></details>`).join('')}
    <footer><button class="primary" onclick="closePop()">返回任务记录</button></footer>`);
   openSource={dialog:area(),node:area().firstElementChild,code,task,stamp:binding.stamp,seal:row.seal};
   area().querySelectorAll('[data-reference]').forEach(b=>b.onclick=async()=>{
    b.disabled=true;
    try{await compose(code,{task,index:Number(b.dataset.reference),data,anchor:b})}catch(e){toast(e.message)}finally{b.disabled=false}
   })
  }catch(e){toast(e.message)}
 };
 window.v3Daily=()=>{
   if(!model)return '<p>正在读取接入记录…</p>';
   if(model.native)return '<div class="strip">这是旧入口的聊天。请回原入口修改，或在 Bot 模式选择当前原聊天。</div>';
   const sources=(model.catalogue||model.members).filter(m=>m.cloud);
   const row=m=>
     `<button class="v3member" ${m.enabled?'':'disabled'} data-id="${esc(m.id)}" onclick="v3SetDay(this.dataset.id)"><span title="${esc(m.name+' · '+m.source+' · '+m.model)}"><b>${esc(m.name)}</b>
      <small>${esc(m.source)} · ${esc(m.model)}</small>
      <small>${esc(m.enabled?(model.permission?.members.includes(m.id)?'已启用 · 本轮许可覆盖':'已启用 · 逐单核权'):m.role)}</small></span><span>${esc(daily(m.id))} ›</span></button>`;
   const cards=distinct(sources).map(m=>{
     const group=sources.filter(x=>modelKey(m)===modelKey(x));
     if(group.length===1)return row(m);
     const permitted=group.filter(x=>model.permission?.members.includes(x.id)).length;
     return `<details><summary style="padding:12px;cursor:pointer"><b>${esc(m.name)}</b> · ${group.length} 个账号${model.hostLead?' · 本轮获准 '+permitted:''}</summary>${group.map(row).join('')}</details>`
   }).join('');
   return `<section class="card v3summary"><div class="spread"><h2>已发现 ${distinct(sources).length} 个型号 · ${sources.length} 个来源</h2><div class="actions"><button onclick="botRefresh({force:true})">重新检测</button><button class="primary" onclick="go(5)">选择搭档 ›</button></div></div>
     <p>同一型号可有多个账号。快选中每个型号只计一位搭档，点开型号可查看账号，在搭档名单中可切换已授权来源。</p>
     <div class="v3cards">${cards||'<small>尚未发现可用模型。请先接入账号或接口，再重新检测。原聊天可以独做。</small>'}</div></section>`
 };
 let dailyBinding;
 window.v3SetDay=k=>{
   const m=by(k);if(!m?.enabled)return;
   dailyBinding=copy(bound());
   modal(`<h2>${esc(itemTitle(k))} · 日常档位</h2><p>跟随日常的聊天会一起更新，固定档位保持不变。</p><div class="actions">${m.supports.map(v=>`<button data-level="${esc(v)}" class="${m.daily===v?'primary':''}">${esc(levelName(v))}</button>`).join('')}</div><footer><button onclick="closePop()">取消</button></footer>`);
   area().querySelectorAll('[data-level]').forEach(b=>b.onclick=()=>window.v3Day(k,b.dataset.level))
 };
 window.v3Day=async(member,value)=>{
  const binding=dailyBinding;
  if(!binding||changing||!same(binding,bound())){toast('设置已变化，请重新选择。');return}
  dailyBinding=null;
  try{
   await rpc('v3',{cmd:'daily',member,value,stamp:binding.stamp,code:binding.code,binding});
   if(!changing&&same(binding,bound())){closePop();await refresh({force:true});render()}
  }catch(e){toast(e.message)}
 };
 // A request can open the picker, never save a roster or submit a job.
 let fetchingFocus=false,queuedFocus=null;
 const shownFocus=new Set();
 async function refreshDesktop(){
   if(!window.ready||!model||busy||changing||focusing||fetchingFocus||leaving)return;
   fetchingFocus=true;
   try{
     if(!area()?.open&&!activeMenu&&!pending()){
       if(!queuedFocus){
         try{queuedFocus=(await rpc('v3',{cmd:'focus'}))?.event}
         catch{ /* A disconnected adapter must not disable normal panel refresh. */ }
       }
       if(queuedFocus&&!area()?.open&&!activeMenu&&!busy&&!pending()&&!changing&&!leaving){
         const {code,id}=queuedFocus;queuedFocus=null;
         if(typeof id==='string'&&id&&!shownFocus.has(id)){
           shownFocus.add(id);
           if(await window.v3FocusRoom(code)){
             if(!leaving&&model.code===code&&bound()?.code===code&&!changing&&!focusing)send({op:'native',action:'botQuick',room:code})
           }else toast('未核对到发起聊天，请从目标聊天重新唤起。');
           return
         }
       }
     }
     if(Date.now()-stampTime>2000&&err!=='未同步，请刷新后再保存。'){err='未同步，请刷新后再保存。';redraw()}
     await refresh()
   }finally{fetchingFocus=false}
 }
 window.addEventListener('focus',()=>refreshDesktop());
 setInterval(refreshDesktop,1250)
}
})();
