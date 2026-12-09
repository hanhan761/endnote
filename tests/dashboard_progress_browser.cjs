"use strict";
// Run with Playwright on NODE_PATH; all task data and requests stay on loopback.
const assert=require("node:assert/strict"),fs=require("node:fs/promises"),path=require("node:path"),http=require("node:http");
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||"playwright");
async function main(){
 const root=path.resolve(__dirname,".."),assets=process.env.ENDNOTE_ASSET_DIR||path.join(root,"endnote/web"),out=path.resolve(process.argv[2]||path.join(root,"delivery/progress-fill-20261129"));await fs.mkdir(out,{recursive:true});
 const serverSource=await fs.readFile(path.join(root,"endnote/server.py"),"utf8"),csp=serverSource.match(/send_header\("Content-Security-Policy","([^"]+)"\)/)[1];assert.ok(csp.includes("style-src 'self'"));assert.ok(!csp.includes("unsafe-inline"));
 const now=Date.now()/1000,tasks=[
  {id:"failed",name:"清单任务",status:"failed",metrics:{main_archived:37,main_total:52}},
  {id:"trials",name:"重算任务",status:"running",metrics:{trials_reported:11,trials_planned:21}},
  {id:"figures",name:"论文配图任务",status:"running",metrics:{figures_published:6,figures_total:7}},
  {id:"zero",name:"尚未完成的任务",status:"running",metrics:{progress_percent:0}},
  {id:"success",name:"已完成任务",status:"succeeded",metrics:{}},
  {id:"monitor",name:"持续监控任务",status:"running",metrics:{available_mib:98}},
  {id:"cancelled",name:"已停止任务",status:"cancelled",metrics:{}},
  {id:"queued",name:"排队任务",status:"running",metrics:{endnote_queued:1}}
 ].map((task,i)=>({group:task.id,created:now-1000+i,heartbeat:now-5,heartbeat_received:true,heartbeat_timeout:300,notifications:[],outage:false,finished:task.status==="failed"||task.status==="succeeded"||task.status==="cancelled"?now-20:null,...task}));
 for(const task of tasks){const pair=task.id==='failed'?[37,52]:task.id==='trials'?[11,21]:task.id==='figures'?[6,7]:task.id==='zero'?[0,1]:task.id==='success'?[1,1]:null;task.assessment={state:task.status,label:task.id==='success'?'已核验完成':'测试核验',execution:task.status==='running'?'running':'finished',verification:task.id==='success'?'passed':'pending',progress:pair?{current:pair[0],total:pair[1],accepted:0,unit:'数值回执',sampled_at:now}:null};}
 const data={tasks,machines:JSON.parse(process.env.ENDNOTE_PREVIEW_MACHINES||"[]"),summary:{running:4,queued:1,failed:1,succeeded:1,cancelled:1},total:tasks.length,now,has_more:false,archived_count:0};
 const server=http.createServer(async(req,res)=>{try{res.setHeader("Content-Security-Policy",csp);res.setHeader("Cache-Control","no-store");const pathname=new URL(req.url,"http://localhost").pathname;if(pathname.includes("/v1/dashboard/")){res.setHeader("Content-Type","application/json");res.end(JSON.stringify(pathname.endsWith("/machines")?{machines:[]}:data));return;}const file=pathname.includes("/dashboard/")?"dashboard.html":path.basename(pathname);res.setHeader("Content-Type",file.endsWith(".js")?"application/javascript":file.endsWith(".css")?"text/css":file.endsWith(".svg")?"image/svg+xml":"text/html");res.end(await fs.readFile(path.join(assets,file)));}catch(error){res.statusCode=404;res.end("not found");}});
 await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));let browser;const errors=[],externalBeaconBlocks=[],checks=[];
 try{
  browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_BINARY||"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"});const page=await browser.newPage();page.on("pageerror",error=>errors.push(error.message));page.on("console",message=>{if(message.type()==="error"){const text=message.text();if(process.env.ENDNOTE_PUBLIC_BASE&&text.includes("https://static.cloudflareinsights.com/beacon.min.js/")&&text.includes("Content Security Policy"))externalBeaconBlocks.push(text);else errors.push(text);}});
  const base=process.env.ENDNOTE_PUBLIC_BASE||"http://127.0.0.1:"+server.address().port;await page.route("**/*",route=>{const url=route.request().url();if(!url.startsWith(base))return route.abort();if(url.includes("/v1/dashboard/"))return route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(url.endsWith("/machines")?{machines:[]}:data)});return route.continue();});
  for(const width of [1400,768,390]){
   await page.setViewportSize({width,height:980});const response=await page.goto(base+"/endnote/dashboard/"+"x".repeat(43));assert.equal(response.status(),200);assert.equal(response.headers()["content-security-policy"],csp);await page.waitForSelector("#tasks .task-progress");
   assert.equal(await page.locator("#resource-panel").evaluate(n=>n.open),width>620);
   const measured=await page.locator("#tasks tr").evaluateAll(rows=>rows.map(row=>{const track=row.querySelector(".progress-track"),fill=row.querySelector(".progress-fill");return{id:row.dataset.taskId,percent:track?Number(track.getAttribute("aria-valuenow")):null,ratio:track?fill.getBoundingClientRect().width/track.getBoundingClientRect().width:null,inlineStyle:!!row.querySelector("[style]")};}));
   for(const item of measured){if(item.percent===null){assert.ok(["monitor","cancelled","queued"].includes(item.id));assert.equal(item.ratio,null);}else assert.ok(Math.abs(item.ratio-item.percent/100)<.002,JSON.stringify({width,...item}));assert.equal(item.inlineStyle,false);}
   for(const id of ["monitor","cancelled","queued"])assert.equal(await page.locator('[data-task-id="'+id+'"] [role="progressbar"]').count(),0);
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);checks.push({width,measured});await page.screenshot({path:path.join(out,"preview-"+width+".png"),fullPage:true});
  }
  tasks.find(t=>t.id==="trials").metrics.trials_reported=13;tasks.find(t=>t.id==="trials").assessment.progress.current=13;await page.evaluate(()=>refresh(true));const updated=await page.locator('[data-task-id="trials"] .progress-fill').evaluate(fill=>fill.getBoundingClientRect().width/fill.parentElement.getBoundingClientRect().width);assert.ok(Math.abs(updated-13/21)<.002);checks.push({automatic_refresh_ratio:updated,expected:13/21});
  const forged=tasks.find(t=>t.id==='success');forged.assessment={state:'unverified',label:'上报未核验',execution:'unknown',verification:'unverified',progress:null};forged.metrics={progress_percent:100};await page.evaluate(()=>refresh(true));assert.equal(await page.locator('[data-task-id="success"] [role="progressbar"]').count(),0);assert.ok((await page.locator('[data-task-id="success"]').innerText()).includes('上报结束'));checks.push({forged_success_hidden:true});
  assert.deepEqual(errors,[]);await fs.writeFile(path.join(out,"browser-checks.json"),JSON.stringify({fixture:"simulated local tasks",policy:csp,checks,errors,externalBeaconBlocks},null,2));console.log(JSON.stringify({ok:true,widths:[1400,768,390],proportional_fills:true,unknown_tracks:0,updates:true,progress_csp_errors:0,unrelated_beacon_blocks:externalBeaconBlocks.length}));
 }finally{if(browser)await browser.close();await new Promise(resolve=>server.close(resolve));}
}
main().catch(error=>{console.error(error);process.exitCode=1;});
