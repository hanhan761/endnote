"use strict";
const $=id=>document.getElementById(id);
const route=location.pathname.match(/^(.*)\/dashboard\/([A-Za-z0-9_-]{43})$/);
const endpoint=route?route[1]+"/v1/dashboard/"+route[2]:null;
const labels={running:"运行中",queued:"排队中",waiting:"待启动",outage:"心跳失联",succeeded:"已成功",failed:"已失败",cancelled:"已取消"};
const reasons={started:"开始",succeeded:"成功",failed:"失败",heartbeat_timeout:"中断",runtime_timeout:"超时"};
const mailStates={pending:"待发",sent:"已发送",dead:"发送失败",blocked:"已屏蔽",cancelled:"已取消"};
let snapshot=null,view="all",offset=0,query="",loading=false,revision=0,controller=null,searchTimer=null,detailId=null,detailLoading=false,lastUpdated=0,clockOffset=0;
let retryTimer=null,failures=0,invalidLink=false,detailController=null;
let machineLoading=false,machineController=null,machineFailures=0,machineRetryAt=0,machineUpdated=0;
const STALE_AFTER=30000;
const archivePending=new Set();
let archiveNotice="",archiveLayout=null,archiveRefreshNeeded=false;
function el(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
// Keep the reader's position when automatic updates replace dashboard content.
function preserveScroll(update){
 const x=window.scrollX,y=window.scrollY,tabs=$("tabs").scrollLeft;
 const positions=new Map();
 for(const card of document.querySelectorAll?.(".hpc-card")||[]){const list=card.querySelector(".hpc-jobs");if(list)positions.set(card.dataset.machineId,list.scrollTop);}
 try{update();}finally{
  $("tabs").scrollLeft=tabs;
  for(const card of document.querySelectorAll?.(".hpc-card")||[]){const list=card.querySelector(".hpc-jobs");if(list&&positions.has(card.dataset.machineId))list.scrollTop=positions.get(card.dataset.machineId);}
  if(Number.isFinite(x)&&Number.isFinite(y)&&(window.scrollX!==x||window.scrollY!==y))window.scrollTo(x,y);
 }
}
function now(){return Date.now()/1000+clockOffset;}
function duration(seconds){seconds=Math.max(0,Math.floor(seconds));if(seconds<60)return seconds+" 秒";if(seconds<3600)return Math.floor(seconds/60)+" 分 "+seconds%60+" 秒";if(seconds<86400)return Math.floor(seconds/3600)+" 时 "+Math.floor(seconds%3600/60)+" 分";return Math.floor(seconds/86400)+" 天 "+Math.floor(seconds%86400/3600)+" 时";}
function date(seconds){return new Date(seconds*1000).toLocaleString();}
function state(task){if(task.display)return task.display.state;if(task.assessment&&task.assessment.state!=='unverified')return task.assessment.state;return task.outage?"outage":task.status==="running"&&task.metrics.endnote_queued===1?"queued":task.status==="running"&&!task.heartbeat_received?"waiting":task.status;}
function statusLabel(task){if(task.display)return task.display.label;if(task.assessment){if(task.assessment.state!=='unverified')return task.assessment.label;return {running:'上报运行',queued:'上报排队',waiting:'等待上报',outage:'上报失联',succeeded:'上报结束',failed:'上报失败',cancelled:'上报取消'}[state(task)]||'状态未知';}return task.status==="running"&&task.observation&&task.observation.state!=="ok"?task.observation.label:labels[state(task)];}
function observationNote(task){if(task.assessment&&task.assessment.state!=='unverified'){const a=task.assessment;return "执行："+({unknown:"未知",running:"运行",queued:"排队",finished:"已结束",failed:"失败",cancelled:"取消"}[a.execution]||a.execution)+"；验收："+({unverified:"未核验",pending:"待核验",passed:"通过",not_met:"未通过",stale:"证据过期",conflict:"存在冲突"}[a.verification]||a.verification);}if(task.status!=="running")return "";const o=task.observation;if(!o)return "";if(o.experiment_state==="unknown")return "计算状态未知";if(o.state==="ok")return "";if(!o.sampled_at)return "尚无采集记录";const seconds=Math.max(0,Math.floor(now()-o.sampled_at));const age=seconds<60?"不到 1 分钟":seconds<3600?Math.floor(seconds/60)+" 分钟":seconds<86400?Math.floor(seconds/3600)+" 小时":Math.floor(seconds/86400)+" 天";return "上次采集 "+age+"前";}
function value(number){if(!Number.isFinite(number))return "—";return Number.isInteger(number)?String(number):Math.abs(number)<.0001&&number!==0?number.toExponential(2):Number(number.toPrecision(5)).toString();}
function connection(online){$("connection").className="live-status"+(online?"":" stale");$("live-text").textContent=online?"实时连接":"连接暂不可用";}
function showNotice(message=""){$("notice").textContent=message;}
function responseError(response){const error=new Error(response.status===404?"链接无效，请使用邮件中的完整链接。":response.status===429?"刷新频率达到限额，正在等待自动重试。":"连接暂不可用，显示的是上次更新结果。");error.status=response.status;error.retryAfter=Math.min(120000,Math.max(0,Number(response.headers?.get("Retry-After"))||0)*1000);return error;}
async function getData(params,signal){const owned=signal?null:new AbortController();const timeout=owned?setTimeout(()=>owned.abort(),8000):null;try{const response=await fetch(endpoint+"?"+new URLSearchParams({...params,display:"1"}),{cache:"no-store",referrerPolicy:"no-referrer",signal:signal||owned.signal});if(!response.ok)throw responseError(response);return await response.json();}finally{if(timeout)clearTimeout(timeout);}}
function cancelMachineRead(){if(machineController)machineController.abort();}
function reconnect(error){
 connection(false);$("live-text").textContent=snapshot?"正在重连":"正在连接";
 if(!snapshot||Date.now()-lastUpdated>=STALE_AFTER)showNotice(snapshot?"数据更新已延迟，正在自动重新连接。":"暂时无法加载，正在自动重新连接。");
 const delay=Math.max(error.status===429?30000:Math.min(30000,1000*2**Math.min(failures-1,5)),error.retryAfter||0);
 retryTimer=setTimeout(()=>{retryTimer=null;if(!document.hidden)refresh();},delay);
}
function capacity(used,total){return Number.isFinite(used)&&Number.isFinite(total)&&total>0?Math.min(100,100*used/total):null;}
function size(bytes){if(!Number.isFinite(bytes))return "—";return bytes>=1024**4?(bytes/1024**4).toFixed(1)+" TB":(bytes/1024**3).toFixed(1)+" GB";}
function capacityText(used,total){if(!Number.isFinite(used)||!Number.isFinite(total))return "容量暂无数据";const unit=total>=1024**4?1024**4:1024**3;return (used/unit).toFixed(1)+" / "+(total/unit).toFixed(1)+(unit===1024**4?"\u00a0TB":"\u00a0GB");}
function gauge(label,percent,note){const box=el("div",undefined,"machine-gauge"),svg=document.createElementNS("http://www.w3.org/2000/svg","svg");svg.setAttribute("viewBox","0 0 48 48");svg.setAttribute("role","img");svg.setAttribute("aria-label",label+" "+(Number.isFinite(percent)?Math.round(percent)+"%":"暂无数据"));svg.setAttribute("class","resource-dial"+(percent>=95?" high":percent>=80?" busy":""));const length=2*Math.PI*19;for(const active of [false,true]){const circle=document.createElementNS(svg.namespaceURI,"circle");circle.setAttribute("cx","24");circle.setAttribute("cy","24");circle.setAttribute("r","19");circle.setAttribute("class",active?"dial-value":"dial-track");if(active){circle.setAttribute("stroke-dasharray",String(length));circle.setAttribute("stroke-dashoffset",String(length*(1-(Number.isFinite(percent)?Math.max(0,Math.min(100,percent)):0)/100)));circle.setAttribute("transform","rotate(-90 24 24)");}svg.append(circle);}const number=document.createElementNS(svg.namespaceURI,"text");number.setAttribute("x","24");number.setAttribute("y","27");number.setAttribute("text-anchor","middle");number.textContent=Number.isFinite(percent)?Math.round(percent)+"%":"—";svg.append(number);box.append(svg,el("span",label,"gauge-label"),el("small",note||"","gauge-note"));return box;}
function machineLayout(machines){
 const counts=new Map();for(const machine of machines){const kind=machine.kind||"machine";counts.set(kind,(counts.get(kind)||0)+1);}
 if(machines.length<3||machines.length%2===0||counts.size<2)return {ordered:machines,featuredId:null};
 const least=Math.min(...counts.values()),featured=machines.filter(machine=>counts.get(machine.kind||"machine")===least).at(-1);
 return {ordered:[...machines.filter(machine=>machine!==featured),featured],featuredId:featured.id};
}
function renderSummary(){
 const machines=snapshot.machines||[];
 $("summary").replaceChildren();$("machine-empty").hidden=machines.length>0;
 $("machine-count").textContent=machines.length?machines.length+" 台":"";
 $("machine-count").title=machines.some(m=>m.kind==="hpc")?"超算按需查询；工作站每 1 秒采集":"工作站每 1 秒采集";
 const {ordered,featuredId}=machineLayout(machines);
 $("summary").className="machine-grid"+(featuredId?" machine-grid-featured":"");
 for(const machine of ordered){
  if(machine.kind==="hpc"){const card=renderHpc(machine);if(machine.id===featuredId)card.className+=" machine-featured";$("summary").append(card);continue;}
  const metric=machine.metrics||{},gpus=metric.gpus||[],state=machine.state;
  const card=el("article",undefined,"machine-card "+(state!=="online"?"machine-stale":""));card.dataset.machineId=machine.id;
  if(machine.id===featuredId)card.className+=" machine-featured";
  const header=el("div",undefined,"machine-card-head"),title=el("div",undefined,"machine-card-title");
  const status=el("span",undefined,"machine-state "+state),statusText={online:"在线",waiting:"等待采集",offline:"离线 · 数据已过期",disabled:"已停用"}[state]||"状态未知";
  status.append(el("span",statusText,state==="online"?"sr-only":""));
  status.title=statusText+(machine.received?" · 最后上报 "+date(machine.received):"");
  title.append(el("strong",machine.name),status);
  const button=el("button",state==="disabled"?"启用":"停用","machine-control");button.type="button";
  button.title=state==="disabled"?"允许这台机器恢复上报":"停用本机专用凭据的上报权限，不影响实验提醒";
  button.onclick=()=>setMachineEnabled(machine,button,state==="disabled");header.append(title,button);
  const dials=el("div",undefined,"machine-dials"),gpu=gpus[0];
  dials.append(gauge("CPU",metric.cpu_percent,Number.isFinite(metric.cpu_temperature)?Math.round(metric.cpu_temperature)+" °C":"温度 —"),gauge(gpus.length>1?"GPU "+gpu.index:"GPU",gpu?.percent,Number.isFinite(gpu?.temperature)?Math.round(gpu.temperature)+" °C":"温度 —"),gauge("内存",capacity(metric.memory_used,metric.memory_total),capacityText(metric.memory_used,metric.memory_total)),gauge("磁盘",capacity(metric.disk_used,metric.disk_total),capacityText(metric.disk_used,metric.disk_total)));
  const devices=el("div",undefined,"machine-devices");
  for(const [index,device] of gpus.entries()){
   const row=el("div",undefined,"machine-device");
   // The primary GPU's utilization and temperature already appear in its gauge.
   const readings=[];
   if(index>0){readings.push(Number.isFinite(device.percent)?Math.round(device.percent)+"%":"利用率 —",Number.isFinite(device.temperature)?Math.round(device.temperature)+" °C":"温度 —");}
   readings.push("显存 "+capacityText(device.memory_used,device.memory_total));
   if(Number.isFinite(device.power))readings.push(Math.round(device.power)+" W");
   row.append(el("span",(gpus.length>1?"GPU "+device.index+" · ":"")+device.name,"machine-device-name"),el("span",readings.join(" · "),"machine-device-data"));devices.append(row);
  }
  if(!gpus.length)devices.append(el("span","未上报 GPU 数据","machine-device-data"));
  card.append(header,dials,devices);
  // Healthy reports have a status dot and an exact timestamp on hover. Stale data stays explicit.
  if(state!=="online")card.append(el("div",machine.received?"最后上报 "+duration(now()-machine.received)+"前":"尚无上报","machine-card-footer"));
  $("summary").append(card);
 }
}
async function machineRequest(path,data){const abort=new AbortController(),timeout=setTimeout(()=>abort.abort(),8000);try{const response=await fetch(endpoint+"/machines"+path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data),referrerPolicy:"no-referrer",signal:abort.signal});let result=await response.json();if(!response.ok)throw new Error(result.error||"操作失败，请稍后重试。");return result;}finally{clearTimeout(timeout);}}
async function setMachineEnabled(machine,button,enabled){button.disabled=true;try{await machineRequest("/"+machine.id,{enabled});await refresh(true);}catch(error){showNotice(error.message);}finally{button.disabled=false;}}
function setupMachines(){$("add-machine").onclick=()=>{$("machine-setup-notice").textContent="";$("machine-setup").showModal();};$("close-machine-setup").onclick=()=>$("machine-setup").close();$("create-machine").onclick=async()=>{const name=$("machine-name").value.trim(),button=$("create-machine");if(!name){$("machine-setup-notice").textContent="请填写机器名称。";return;}button.disabled=true;try{const result=await machineRequest("",{name,kind:$("machine-kind").value});const blob=new Blob([result.script],{type:"text/x-python;charset=utf-8"}),link=el("a");link.href=URL.createObjectURL(blob);link.download=result.kind==="hpc"?"endnote-tianhe.py":"endnote-machine.py";document.body.append(link);link.click();link.remove();setTimeout(()=>URL.revokeObjectURL(link.href),30000);$("machine-setup-notice").textContent=result.kind==="hpc"?"脚本已下载。在已登录aTrust的本机运行 python endnote-tianhe.py；点击查询才连接超算。":"脚本已下载。在目标机器运行 python endnote-machine.py，即可开始采集。";$("machine-name").value="";await refresh(true);}catch(error){$("machine-setup-notice").textContent=error.message;}finally{button.disabled=false;}};}
function renderTabs(){const hint=$("verification-note");if(hint)hint.hidden=!(snapshot?.assessment_summary?.unverified||snapshot?.tasks?.some(t=>t.assessment?.state==="unverified"));const counts=snapshot?.display_summary||snapshot?.summary||{},total=Object.values(counts).reduce((a,b)=>a+b,0);$("tabs").replaceChildren();for(const [key,label,count] of [["all","全部",total],["active","进行中",(counts.running||0)+(counts.waiting||0)+(counts.queued||0)+(counts.awaiting_verification||0)],["queued","排队中",counts.queued||0],["outage","需关注",(counts.outage||0)+(counts.unknown||0)+(counts.conflict||0)+(counts.failed||0)],["ended","已结束",(counts.succeeded||0)+(counts.failed||0)+(counts.cancelled||0)],["archived","已归档",snapshot?.archived_count||0]]){const button=el("button",undefined,"tab"+(view===key?" active":""));button.type="button";button.setAttribute("aria-pressed",String(view===key));button.append(el("span",label),el("span",String(count),"count"));button.onclick=()=>{view=key;offset=0;closeDetail();renderTabs();refresh(true);};$("tabs").append(button);}}
const groupOrder=new Intl.Collator("zh-CN",{numeric:true,sensitivity:"base"});
function groupPriority(group){const states=group.tasks.map(state);return states.some(key=>["outage","failed","unknown","conflict"].includes(key))?0:states.some(key=>["succeeded","cancelled"].includes(key))?1:2;}
function taskGroups(tasks){const groups=new Map();for(const task of tasks){const title=typeof task.group==="string"&&task.group.trim()?task.group.trim():task.name.trim().split(/[\s·|｜:：]+/u)[0]||"未命名任务",key=title.normalize("NFKC").toLocaleLowerCase();if(!groups.has(key))groups.set(key,{key,title,tasks:[]});groups.get(key).tasks.push(task);}return [...groups.values()].sort((a,b)=>groupPriority(a)-groupPriority(b)||groupOrder.compare(a.title,b.title)).map(group=>({...group,tasks:group.tasks.sort((a,b)=>a.created-b.created||a.id.localeCompare(b.id))}));}
function clusterTone(key){let hash=0;for(const char of key)hash=(Math.imul(hash,31)+char.codePointAt(0))>>>0;return hash%6;}
// Progress is evidence-based: never treat uptime, resource usage or a loss as completion.
function taskProgress(task){
 if(task.assessment?.progress){const a=task.assessment,p=a.progress;return {percent:100*p.current/p.total,note:p.current+" / "+p.total+" "+p.unit,source:"独立证据采集："+date(p.sampled_at)+"；验收 "+p.accepted+" / "+p.total+(p.historical?"；历史值，证据已过期":"")};}
 const m=task.metrics||{};
 for(const [current,total,label] of [['completed_archives','total_archives','归档上报'],['current','total','计数上报'],['finished','total','结束上报']]){
  if(Number.isSafeInteger(m[current])&&Number.isSafeInteger(m[total])&&m[current]>=0&&m[total]>0&&m[current]<=m[total])return {percent:null,note:label+' '+m[current]+' / '+m[total],source:current+' / '+total+'；仅为上报计数，不是独立验收。最后上报：'+date(task.heartbeat)+'；字段采样时间未提供。'};
 }
 return {percent:null,note:'—',source:'没有独立进度证据；详情中保留全部原始指标'};
}
function renderProgress(task){
 const progress=taskProgress(task),key=state(task),known=progress.percent!==null;
 const box=el("div",undefined,"task-progress "+key+(!known?" unknown":""));
 const caption=el("div",undefined,"progress-caption");
 const note=known?(progress.note==="已完成"?"":progress.note):(progress.note||"—");
 caption.append(el("span",note,"progress-note"));
 if(known)caption.append(el("b",(progress.percent>0&&progress.percent<1?"<1":progress.percent<100&&progress.percent>99?"99":String(Math.round(progress.percent)))+"%","progress-percent"));
 box.append(caption);
 if(known){
  // SVG geometry attributes work under style-src 'self'; inline styles are blocked.
  const ns="http://www.w3.org/2000/svg",track=document.createElementNS(ns,"svg"),fill=document.createElementNS(ns,"rect");
  track.setAttribute("class","progress-track");track.setAttribute("viewBox","0 0 100 6");track.setAttribute("preserveAspectRatio","none");
  track.setAttribute("role","progressbar");track.setAttribute("aria-label","任务进度");track.setAttribute("aria-valuemin","0");track.setAttribute("aria-valuemax","100");track.setAttribute("aria-valuenow",String(progress.percent));
  track.setAttribute("aria-valuetext",progress.percent.toFixed(1)+"%，"+note+(key==="outage"?"；最后已知进度，心跳失联":""));
  fill.setAttribute("class","progress-fill");fill.setAttribute("width",String(progress.percent));fill.setAttribute("height","6");fill.setAttribute("rx","3");
  track.append(fill);box.append(track);
 }
 box.title=progress.source+(key==="outage"?"；最后已知进度，心跳失联":"")+(!known?"；未核验，不显示验收进度条":"");
 return box;
}
function renderTable(){const tasks=snapshot.tasks;$("tasks").replaceChildren();$("empty").hidden=tasks.length>0;if(!tasks.length)$("empty").textContent=query?"没有匹配的实验。":"archived"===view?"还没有归档任务。结束后点击“归档”，它会收进这里。":"这个视图暂时没有任务。状态会自动更新，无需刷新。";
if(archiveLayout&&tasks.some(t=>!archiveLayout.states.has(t.id)||archiveLayout.states.get(t.id)!==state(t)))archiveLayout=null;
const groups=taskGroups(tasks);let previousTone=-1;for(const group of groups){let tone=clusterTone(group.key);if(tone===previousTone)tone=(tone+1)%6;if(archiveLayout&&archiveLayout.tones.has(group.key))tone=archiveLayout.tones.get(group.key);previousTone=tone;const names=new Map(),positions=new Map();for(const task of group.tasks)names.set(task.name,(names.get(task.name)||0)+1);
for(const [index,task] of group.tasks.entries()){const key=state(task),row=el("tr",undefined,"cluster-row cluster-tone-"+tone+(index===0?" group-start":"")+(key==="outage"?" outage-row":""));row.dataset.taskId=task.id;row.dataset.groupKey=group.key;
const title=el("td"),nameButton=el("button",undefined,"task-name");nameButton.type="button";nameButton.title=task.name+" · #"+task.id;if(index===0)nameButton.append(el("small",group.title+" · "+group.tasks.length+" 项","task-group-label"));const displayName=task.group===group.title&&task.name.startsWith(group.title+" ")?task.name.slice(group.title.length+1):task.name;nameButton.append(el("span",displayName,"name"),el("span","#"+task.id.slice(0,8),"short-id"));if(names.get(task.name)>1){const position=(positions.get(task.name)||0)+1;positions.set(task.name,position);nameButton.append(el("span","记录 "+position+"/"+names.get(task.name),"record-number"));}nameButton.onclick=()=>openDetail(task);title.append(nameButton);
const statusCell=el("td");statusCell.append(el("span",statusLabel(task),"badge "+(task.status==="running"&&task.observation&&task.observation.state!=="ok"?"outage":key)+(task.assessment?.state==="unverified"?" reported":"")));const heartbeat=el("td"),heartbeatText=task.heartbeat_received?duration(now()-task.heartbeat)+"前":"等待首次上报";heartbeat.title=task.heartbeat_received?"最后上报："+date(task.heartbeat)+"；失联阈值："+duration(task.heartbeat_timeout):"任务已创建，尚未收到第一个事件";heartbeat.append(el("span",heartbeatText,"heartbeat "+(task.outage?"lost":task.status==="running"?"fresh":"")));
if(task.observation||task.assessment){const note=observationNote(task);if(note)statusCell.append(el("small",note,"observation-note"));if(task.observation)heartbeat.title+="；最后成功采集："+(task.observation.sampled_at?date(task.observation.sampled_at):"尚无")+"；监控器上报："+date(task.observation.received_at);}
const elapsed=el("td",duration((task.finished||now())-task.created),"duration-col runtime"),metrics=el("td",undefined,"metrics-col");let entries=Object.entries(task.metrics).filter(([name])=>name!=="endnote_queued");entries.sort(([a],[b])=>a===task.trend_metric?-1:b===task.trend_metric?1:0);metrics.title=entries.map(([key,val])=>key+" = "+val).join(" · ");metrics.append(renderProgress(task));
const mail=el("td",undefined,"mail-col"),notice=task.notifications[0];const mailText=notice?(reasons[notice.kind]||"指标")+" · "+(mailStates[notice.state]||notice.state):"—";mail.title=notice?date(notice.created)+"；已发送表示 SMTP 已接受，不保证进入收件箱":"暂无通知";mail.append(el("span",mailText,"mail-inline"+(notice?.state==="dead"?" error":"")));
const action=el("td");if(view==="archived"||task.outage||["succeeded","failed","cancelled"].includes(task.status)){const button=el("button",view==="archived"?"恢复":"归档","archive-button");button.title=view==="archived"?"恢复到总览":"移至已归档，可恢复；不删除数据或停止实验";button.type="button";const targetArchived=view!=="archived";button.onclick=()=>archive(task,button,targetArchived);action.append(button);}row.append(title,statusCell,heartbeat,elapsed,metrics,mail,action);$("tasks").append(row);}}
$("result-count").textContent=tasks.length?(offset===0&&!snapshot.has_more?snapshot.total+" 个任务":(offset+1)+"–"+(offset+tasks.length)+" / "+snapshot.total+" 个任务"):"0 个任务";$("previous").disabled=offset===0;$("next").disabled=!snapshot.has_more;$("page").textContent=(Math.floor(offset/200)+1)+" / "+Math.max(1,Math.ceil(snapshot.total/200));$("pagination").hidden=offset===0&&!snapshot.has_more;$("updated").textContent=new Date(lastUpdated).toLocaleTimeString()+" 更新";}
async function refresh(force=false){
 if(!endpoint){showNotice("请打开邮件里的完整状态链接。");return;}
 if(archivePending.size){if(force)archiveRefreshNeeded=true;return;}
 if(force)archiveLayout=null;
 if(invalidLink||(loading&&!force)||(!force&&retryTimer!==null))return;
 clearTimeout(retryTimer);retryTimer=null;
 if(controller)controller.abort();cancelMachineRead();if(detailController)detailController.abort();
 controller=new AbortController();const current=++revision,abort=controller;loading=true;
 const timer=setTimeout(()=>abort.abort(),8000);let succeeded=false;
 try{
  const data=await getData({offset,status:view==="archived"?"all":view,archived:view==="archived"?"1":"0",q:query,trends:"0"},abort.signal);
  if(current!==revision)return;
  snapshot=data;clockOffset=data.now-Date.now()/1000;lastUpdated=Date.now();machineUpdated=lastUpdated;
  failures=0;machineFailures=0;machineRetryAt=0;
  if(offset>0&&!data.tasks.length){offset=Math.max(0,offset-200);loading=false;return refresh(true);}
  connection(true);showNotice(archiveNotice|| (data.blocked?"此邮箱已屏蔽后续邮件，任务记录仍可查看和归档。":""));
  preserveScroll(()=>{renderSummary();renderTabs();renderTable();});succeeded=true;
 }catch(error){
  if(current!==revision)return;
  if([400,401,403,404].includes(error.status)){invalidLink=true;connection(false);showNotice(error.message);}
  else{failures++;reconnect(error);}
 }finally{
  clearTimeout(timer);if(current===revision){loading=false;if(succeeded&&detailId)refreshDetail();}
 }
}
function updateArchiveCounts(){
 const counts=snapshot.display_summary||snapshot.summary,total=Object.values(counts).reduce((a,b)=>a+b,0);
 const values=[total,(counts.running||0)+(counts.waiting||0)+(counts.queued||0),counts.queued||0,(counts.outage||0)+(counts.unknown||0)+(counts.conflict||0)+(counts.failed||0),(counts.succeeded||0)+(counts.failed||0)+(counts.cancelled||0),snapshot.archived_count||0];
 Array.from($("tabs").children).forEach((button,i)=>{button.children[1].textContent=String(values[i]);});
 const tasks=snapshot.tasks,groups=new Set(Array.from($("tasks").children).map(row=>row.dataset.groupKey));
 $("result-count").textContent=tasks.length?(offset===0&&!snapshot.has_more?snapshot.total+" 个任务":(offset+1)+"–"+(offset+tasks.length)+" / "+snapshot.total+" 个任务"):"0 个任务";
 $("empty").hidden=tasks.length>0;if(!tasks.length)$("empty").textContent="当前视图已整理完。";
}
function adjustArchive(task,archived,direction){
 const delta=(archived?1:-1)*direction;
 snapshot.archived_count=Math.max(0,(snapshot.archived_count||0)+delta);
 const key=state(task);if(snapshot.display_summary)snapshot.display_summary={...snapshot.display_summary,[key]:Math.max(0,(snapshot.display_summary[key]||0)-delta)};snapshot.summary={...snapshot.summary,[key]:Math.max(0,(snapshot.summary[key]||0)-delta)};
}
async function archive(task,button,archived){
 if(archivePending.has(task.id))return;
 archivePending.add(task.id);archiveNotice="";showNotice();button.disabled=true;
 // Superseded reads must never reinsert a row while its write is pending.
 ++revision;if(controller)controller.abort();loading=false;cancelMachineRead();
 clearTimeout(retryTimer);retryTimer=null;
 if(detailId===task.id)closeDetail();
 const existing=Array.from($("tasks").children),row=existing.find(item=>item.dataset.taskId===task.id);
 const index=existing.indexOf(row);
 if(!archiveLayout)archiveLayout={tones:new Map(existing.map(item=>[item.dataset.groupKey,Number(item.className.match(/cluster-tone-(\d)/)[1])])),states:new Map(snapshot.tasks.map(item=>[item.id,state(item)]))};
 snapshot.tasks=snapshot.tasks.filter(item=>item.id!==task.id);snapshot.total=Math.max(0,snapshot.total-1);
 row?.remove();adjustArchive(task,archived,1);updateArchiveCounts();
 const abort=new AbortController(),timeout=setTimeout(()=>abort.abort(),8000);
 try{
  const response=await fetch(endpoint+"/archive",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({task_id:task.id,archived}),referrerPolicy:"no-referrer",signal:abort.signal});
  if(!response.ok){let message="整理失败，请稍后重试。";try{message=(await response.json()).error||message;}catch{}throw new Error(message);}
 }catch(error){
  snapshot.tasks.push(task);snapshot.total++;adjustArchive(task,archived,-1);
  if(row){const next=existing.slice(index+1).find(item=>Array.from($("tasks").children).includes(item));$("tasks").insertBefore(row,next||null);}
  updateArchiveCounts();archiveRefreshNeeded=true;
  archiveNotice=error.name==="AbortError"?"整理结果暂未确认，已恢复显示，正在同步实际状态。": "整理未完成，已恢复显示。"+error.message;
  showNotice(archiveNotice);
 }finally{
  clearTimeout(timeout);archivePending.delete(task.id);button.disabled=false;
  // Successful writes need no full refresh. Only reconcile failures or deferred navigation.
  if(!archivePending.size&&archiveRefreshNeeded){archiveRefreshNeeded=false;void refresh(true);}
 }
}

function detailField(label,text){const field=el("div",undefined,"detail-field");field.append(el("span",label),el("strong",text));return field;}
function chart(task){if(task.trend_metric==="endnote_queued")task={...task,trend_metric:null,trend:[]};const box=el("section",undefined,"chart");box.append(el("div",task.trend_metric?task.trend_metric+" · 指标趋势":"指标趋势","section-label"));if(task.trend.length<2){box.append(el("p","历史数据不足，至少需要两个采样点。","chart-caption"));return box;}const values=task.trend.map(p=>p.value),lo=Math.min(...values),hi=Math.max(...values),start=task.trend[0].time,end=task.trend.at(-1).time,svg=document.createElementNS("http://www.w3.org/2000/svg","svg");svg.setAttribute("viewBox","0 0 420 120");svg.setAttribute("role","img");svg.setAttribute("aria-label",task.trend_metric+" 趋势");for(const y of [20,60,100]){const line=document.createElementNS(svg.namespaceURI,"line");line.setAttribute("x1","0");line.setAttribute("x2","420");line.setAttribute("y1",String(y));line.setAttribute("y2",String(y));line.setAttribute("stroke","#edf1e7");svg.append(line);}const graph=document.createElementNS(svg.namespaceURI,"polyline");graph.setAttribute("points",task.trend.map(p=>[4+412*(p.time-start)/(end-start||1),hi===lo?60:108-96*(p.value-lo)/(hi-lo)].join(",")).join(" "));graph.setAttribute("fill","none");graph.setAttribute("stroke","#668656");graph.setAttribute("stroke-width","2");svg.append(graph);box.append(svg,el("div",date(start)+" → "+date(end)+" · "+task.trend.length+" 个采样点","chart-caption"));return box;}
function renderDetail(task){$("detail-name").textContent=task.name;const content=$("detail-content");content.replaceChildren(el("div","#"+task.id,"detail-id"));content.append(el("span",statusLabel(task),"badge "+state(task)+(task.assessment?.state==="unverified"?" reported":"")));const meta=el("div",undefined,"detail-meta");meta.append(detailField("创建时间",date(task.created)),detailField("记录时长",duration((task.finished||now())-task.created)),detailField("最后上报",task.heartbeat_received?date(task.heartbeat):"等待首次上报"),detailField("失联阈值",task.heartbeat_enabled?duration(task.heartbeat_timeout):"未启用"));if(task.observation){const o=task.observation;if(task.status==="running")meta.append(detailField("采集通道",o.label),detailField("监控器最后上报",date(o.received_at)),detailField("最后成功采集",o.sampled_at?date(o.sampled_at):"尚无"),detailField("当前计算状态",o.experiment_state==="unknown"?"计算状态未知":o.experiment_state));else meta.append(detailField("采集通道","任务已结束"),detailField("最后成功采集",o.sampled_at?date(o.sampled_at):"尚无"));if(o.last_scheduler_state)meta.append(detailField("最后采集的调度状态",o.last_scheduler_state+"（以采集时间为准）"));}if(task.runtime_timeout)meta.append(detailField("运行时长上限",duration(task.runtime_timeout)));if(task.finished)meta.append(detailField("结束时间",date(task.finished)));if(task.assessment){const a=task.assessment;meta.append(detailField("原上报状态",labels[task.status]||task.status),detailField("独立核验",a.label),detailField("证据采集时间",a.checked_at?date(a.checked_at):"尚无"),detailField("执行／验收",observationNote(task)),detailField("证据摘要",a.evidence_sha256||"未核验"));}content.append(meta);const metrics=el("div",undefined,"detail-metrics");for(const [key,val] of Object.entries(task.metrics).filter(([name])=>name!=="endnote_queued")){const item=el("div",undefined,"detail-metric");item.append(el("span",key+" "),el("b",value(val)));metrics.append(item);}if(metrics.childElementCount)content.append(metrics);content.append(chart(task));const notices=el("section",undefined,"detail-notices");notices.append(el("div","通知记录","section-label"));for(const notice of task.notifications){const item=el("div",undefined,"notification");item.append(el("span",(reasons[notice.kind]||"指标达标")+" · "+(mailStates[notice.state]||notice.state)),el("span",date(notice.created)));notices.append(item);}content.append(notices);}
function openDetail(task){detailId=task.id;renderDetail({...task,trend:[]});if(!$("detail").open)$("detail").showModal();refreshDetail();}
function closeDetail(){if(detailController)detailController.abort();detailId=null;if($("detail").open)$("detail").close();}
async function refreshDetail(){if(!detailId||detailLoading||loading||invalidLink)return;cancelMachineRead();const selected=detailId,abort=new AbortController();detailController=abort;detailLoading=true;const timer=setTimeout(()=>abort.abort(),8000);try{const data=await getData({task:selected,archived:view==="archived"?"1":"0",trends:"1"},abort.signal);if(detailId!==selected||abort.signal.aborted)return;if(data.tasks[0])renderDetail(data.tasks[0]);else closeDetail();}catch{}finally{clearTimeout(timer);if(detailController===abort)detailController=null;detailLoading=false;}}
$("search").oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{query=$("search").value.trim();offset=0;refresh(true);},250);};
$("previous").onclick=()=>{offset=Math.max(0,offset-200);refresh(true);};$("next").onclick=()=>{offset+=200;refresh(true);};$("close-detail").onclick=closeDetail;$("detail").onclose=()=>{detailId=null;};
document.addEventListener("visibilitychange",()=>{if(!document.hidden)refresh(true);});window.addEventListener("online",()=>refresh(true));window.addEventListener("offline",()=>{connection(false);showNotice("网络已断开，显示的是上次更新结果。恢复后自动重新连接。");});
if(window.matchMedia?.("(max-width:620px)")?.matches&&$("resource-panel"))$("resource-panel").open=false;
setupMachines();renderTabs();refresh();setInterval(()=>{if(!document.hidden)refresh();},5000);

async function refreshMachines(){
 if(!endpoint||!snapshot||invalidLink||machineLoading||loading||detailLoading||retryTimer!==null||document.hidden||Date.now()<machineRetryAt)return;
 machineLoading=true;const generation=revision,abort=new AbortController();machineController=abort;
 let timedOut=false;const timer=setTimeout(()=>{timedOut=true;abort.abort();},8000);
 try{
  const response=await fetch(endpoint+"/machines",{cache:"no-store",referrerPolicy:"no-referrer",signal:abort.signal});
  if(!response.ok)throw responseError(response);
  const data=await response.json();if(generation!==revision||abort.signal.aborted)return;
  snapshot={...snapshot,machines:data.machines};machineUpdated=Date.now();machineFailures=0;machineRetryAt=0;preserveScroll(renderSummary);
 }catch(error){
  // A task/filter/detail read supersedes this sample; cancellation is not an outage.
  if(generation!==revision||(abort.signal.aborted&&!timedOut))return;
  machineFailures++;machineRetryAt=Date.now()+Math.max(error.status===429?30000:Math.min(30000,1000*2**Math.min(machineFailures-1,5)),error.retryAfter||0);
  if(Date.now()-machineUpdated>=STALE_AFTER)$("machine-count").textContent="资源数据更新延迟 · 正在重连";
 }finally{clearTimeout(timer);if(machineController===abort)machineController=null;machineLoading=false;}
}
setInterval(refreshMachines,1000);

const hpcErrors={connection_timeout:"连接超时，请检查本机aTrust登录。",authentication_failed:"认证未完成，请检查aTrust和当前凭据。",host_identity_changed:"主机身份不匹配，已停止连接。",controller_unavailable:"本机查询器暂不可用。",query_failed:"查询未完成，可检查本机连接后再点击。"};
function renderHpc(machine){
 const card=el("article",undefined,"machine-card hpc-card");card.dataset.machineId=machine.id;
 const header=el("div",undefined,"machine-card-head"),title=el("div",undefined,"machine-card-title");
 title.append(el("strong",machine.name),el("span",machine.metrics?.hpc?("快照 · "+Math.max(0,Math.floor((now()-machine.metrics.hpc.collected_at)/86400))+"天前"):"未查询","machine-state snapshot"));
 const query=machine.query,waiting=query&&["pending","querying"].includes(query.state),disabled=machine.state==="disabled";
 const button=el("button",disabled?"启用":waiting?"查询中…":"查询一次","machine-control hpc-query");button.type="button";button.disabled=Boolean(waiting&&!disabled);
 button.onclick=async()=>{if(disabled)return setMachineEnabled(machine,button,true);button.disabled=true;try{await machineRequest("/"+machine.id+"/query",{});await refresh(true);}catch(error){showNotice(error.message);}finally{if(button.isConnected)button.disabled=false;}};
 header.append(title,button);card.append(header);
 const snapshot=machine.metrics?.hpc;
 if(snapshot){
  const stats=el("div",undefined,"hpc-stats");
  for(const [label,text,scope] of [["分区空闲",value(snapshot.partition.idle),"快照中的分区空闲节点"],["运行节点",value(snapshot.account.running_nodes)+" / "+value(snapshot.account.node_limit),"账号运行节点 / 节点上限"],["运行 CPU",value(snapshot.account.running_cpus),"账号运行 CPU"],["排队作业",value(snapshot.account.pending_jobs),"账号排队作业"]]){const item=el("div");item.title=scope;item.setAttribute("aria-label",scope+"："+text);item.append(el("small",label),el("strong",text));stats.append(item);}card.append(stats);
  const jobs=el("div",undefined,"hpc-jobs");for(const job of snapshot.jobs){const line=el("div",undefined,"hpc-job");line.append(el("strong","#"+job.id),el("span",job.name,"hpc-job-name"),el("span",({RUNNING:"运行",PENDING:"排队",COMPLETING:"结束中"}[job.state]||job.state)+" · "+job.nodes+" 节点"));line.title=job.name+(job.reason&&job.reason!=="None"?" · "+job.reason:"");jobs.append(line);}if(!snapshot.jobs.length)jobs.append(el("span","本次查询没有账号作业。"));if(snapshot.truncated)jobs.append(el("small","仅列出前40个作业，统计包括全部账号作业。"));const details=el("details",undefined,"hpc-job-details"),toggle=el("summary","作业明细 · "+snapshot.jobs.length+" 条");details.append(toggle,jobs);card.append(details);
 }
 let status=disabled?"已停用":waiting?(machine.bridge_online?"正在从本机查询超算…":"等待本机查询器；请保持本机运行并登录aTrust。"):(query?.state==="timeout"?"查询超时，请检查本机查询器后再点一次。":query?.state==="failed"?(hpcErrors[query.result?.error_code]||"查询失败，显示上次成功快照。"):"");
 if(status)card.append(el("p",status,"hpc-status"));
 if(snapshot)card.append(el("div","最后查询 "+date(snapshot.collected_at)+(query?.state==="failed"?" · 保留上次成功结果":""),"machine-card-footer"));return card;
}
