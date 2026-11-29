"""Real Edge browser checks, local fixture server, no external deliveries."""
import base64
import json
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request,urlopen
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from endnote.service import Settings,Store,digest
from endnote.server import Server
from endnote.control import VERSION,EVENT
from scripts.enroll_owner import enroll_owner

def main():
    artifacts=Path(sys.argv[1] if len(sys.argv)>1 else '../evidence').resolve();artifacts.mkdir(parents=True,exist_ok=True)
    checks=[]
    with tempfile.TemporaryDirectory() as tmp:
        store=Store(Settings(str(Path(tmp)/'browser.db'),mail_enabled=True),lambda *args:None)
        key='en_account_browser_fixture';enroll_owner(store,'browser@example.invalid',digest(key));store.deliver_one()
        manifest={'version':VERSION,'code_hash':digest('fixture-code'),'config_hash':digest('fixture-config'),'checkpoint_hash':digest('fixture-checkpoint'),'checkpoint_complete':True,'process_state':'absent'}
        runs=[]
        for name,project,budget in [('图像分类 · ResNet50 seed42','视觉模型',3),('API 数据准备 · 第2轮','数据管线',1),('语言模型评估 · 等待上报','评估项目',0)]:
            task=store.create_task(key,{'name':name,'notify_start':False});store.control.register(key,task['id'],project,manifest,budget);runs.append(task)
        secret='whsec_'+base64.b64encode(b'b'*32).decode()
        def transport(url,body,headers):
            data=json.loads(body);return (200,json.dumps({'challenge':data['challenge']}).encode()) if 'challenge' in data else (202,b'{}')
        store.control.transport=transport
        for task in runs[:2]:
            store.control.subscribe(key,{'name':EVENT,'arguments':{'run_id':task['id']},'delivery':{'mode':'webhook','url':'https://fixture.example.invalid/events','secret':secret}})
            store.event(task['task_key'],task['id'],{'event_id':'fixture-failure','type':'failed','generation':1,'sequence':1})
        store.deliver_one();store.deliver_one();store.control.deliver_one()
        incident=store.control.status(key,runs[0]['id'])['runs'][0]['incidents'][0]['id']
        store.control.plan(key,incident,'scientific_change')
        store.control.append_log(key,runs[0]['id'],1,'fixture: checkpoint verified; token=private-fixture; mailbox@example.invalid')
        server=Server(('127.0.0.1',0),store);port=server.server_address[1];store.settings.public_url=f'http://127.0.0.1:{port}/endnote'
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        base=store.settings.public_url
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(headless=True,channel='msedge');page=browser.new_page(viewport={'width':1440,'height':1080});errors=[]
                page.add_init_script("""document.addEventListener('DOMContentLoaded',()=>{const n=document.createElement('p');n.textContent='本地演示 · 模拟数据 · 未连接真实实验或 dot';n.style.cssText='font-size:12px;color:#855b31;background:#fff2de;padding:10px 14px;border-radius:8px';document.querySelector('nav').after(n);});""")
                page.on('pageerror',lambda exc:errors.append(str(exc)))
                # Assert the browser only requests the loopback fixture.
                page.route('**/*',lambda route:route.continue_() if route.request.url.startswith('http://127.0.0.1:') else route.abort())
                page.goto(base+'/console');page.wait_for_selector('.empty');assert '未连接' in page.locator('#connection').inner_text();checks.append('initial disconnected truthful state')
                page.screenshot(path=str(artifacts/'console-disconnected.png'),full_page=True)
                page.fill('#credential',key);page.click('#connect-button');page.wait_for_selector('.run');assert page.locator('.run').count()==3;checks.append('authenticated project overview')
                page.screenshot(path=str(artifacts/'console-desktop.png'),full_page=True)
                page.locator('.run').filter(has_text='ResNet50').get_by_role('button',name='时间线 / 证据').click();page.wait_for_selector('dialog[open]')
                assert '已接收 · 处理未确认' in page.locator('#detail-body').inner_text();assert '待人工审批' in page.locator('#detail-body').inner_text()
                page.get_by_role('button',name='查看日志（最多 2000 字符）').click();page.wait_for_function("()=>document.querySelector('pre').textContent.includes('[redacted]')")
                assert 'private-fixture' not in page.locator('pre').inner_text();page.screenshot(path=str(artifacts/'console-timeline.png'),full_page=True);checks.append('timeline mail/dot independent states, approval, redacted logs')
                page.click('#close-detail');page.fill('#search','不存在');assert page.locator('.run').count()==0;assert '没有匹配' in page.locator('.empty').inner_text();page.fill('#search','')
                page.select_option('#filter','failed');assert page.locator('.run').count()==2;page.select_option('#filter','all');checks.append('search/filter empty state')
                pause_calls=[]
                def pause_route(route):pause_calls.append(route.request.url);time.sleep(.2);route.continue_()
                page.route('**/pause',pause_route)
                row=page.locator('.run').filter(has_text='ResNet50');pause_button=row.get_by_role('button',name='暂停 run 提交')
                # Synchronous dispatch proves the pending guard rejects the second click.
                pause_button.evaluate('(b)=>{b.click();b.click()}');page.wait_for_function("()=>[...document.querySelectorAll('.run button')].some(b=>b.textContent==='恢复 run 提交')")
                assert len(pause_calls)==1;checks.append('double click sends one pause POST')
                status=store.control.status(key,runs[0]['id'])['runs'][0];assert status['paused']==1 and status['status']=='failed'
                # GET pause has no business state side effects.
                req=Request(base+'/v1/control/'+runs[0]['id']+'/pause',headers={'Authorization':'Bearer '+key})
                before=status['version'];urlopen(req).close();assert store.control.status(key,runs[0]['id'])['runs'][0]['version']==before;checks.append('GET pause read only')
                for bad_headers in [{'Authorization':'Bearer '+key},{'Authorization':'Bearer '+key,'Origin':f'http://127.0.0.1:{port}','X-CSRF-Token':'wrong'}]:
                    bad_headers['Content-Type']='application/json'
                    try:urlopen(Request(base+'/v1/control/'+runs[0]['id']+'/pause',data=json.dumps({'paused':False,'version':before}).encode(),headers=bad_headers));raise AssertionError('unsafe pause allowed')
                    except HTTPError as exc:assert exc.code==403
                checks.append('POST pause rejects missing Origin and invalid CSRF')
                page.get_by_role('button',name='暂停项目提交').first.click();page.wait_for_function("()=>[...document.querySelectorAll('.project button')].some(b=>b.textContent==='恢复项目提交')");checks.append('project pause')
                # Browser history restores filter and returning to the tab refreshes.
                page.evaluate("history.pushState(null,'','#q=API&status=failed');dispatchEvent(new PopStateEvent('popstate'))")
                assert page.locator('.run').count()==1;page.go_back();page.wait_for_function("()=>document.querySelectorAll('.run').length===3");checks.append('browser back restores view')
                page.set_viewport_size({'width':390,'height':844});page.screenshot(path=str(artifacts/'console-mobile.png'),full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth');checks.append('390px no horizontal overflow')
                page.locator('.run').filter(has_text='ResNet50').get_by_role('button',name='时间线 / 证据').click();assert page.evaluate('document.querySelector("dialog").getBoundingClientRect().width<=innerWidth');page.screenshot(path=str(artifacts/'console-mobile-detail.png'),full_page=True);page.click('#close-detail');checks.append('mobile dialog')
                # Failed refresh preserves old snapshot with a stale-data label.
                page.route('**/v1/control',lambda route:route.fulfill(status=503,content_type='application/json',body='{}'))
                page.click('#refresh');page.wait_for_function("()=>document.querySelector('#connection').textContent.includes('数据可能过期')");assert page.locator('.run').count()==3;page.screenshot(path=str(artifacts/'console-failure.png'),full_page=True);checks.append('failure preserves labelled stale snapshot')
                page.unroute('**/v1/control');page.click('#refresh');page.wait_for_function("()=>document.querySelector('#connection').textContent.includes('已连接')")
                page.reload();page.wait_for_selector('.empty');assert '未连接' in page.locator('#connection').inner_text();assert page.locator('#credential').input_value()=='';checks.append('reload clears credential, truthful reconnect required')
                # Empty account and live refresh with a new incident.
                page.fill('#credential',key);page.click('#connect-button');page.wait_for_selector('.run')
                store.event(runs[2]['task_key'],runs[2]['id'],{'event_id':'browser-new','type':'failed','generation':1,'sequence':1})
                page.wait_for_function("()=>[...document.querySelectorAll('.run .badge')].filter(x=>x.textContent==='失败').length===3",timeout=10000);checks.append('5s live refresh')
                assert not errors,errors;checks.append('no browser JavaScript errors');browser.close()
        finally:server.shutdown();server.server_close();thread.join()
    result={'browser':'Microsoft Edge headless','checks':checks,'passed':len(checks),'outbound_notifications':'none; injected fixtures only','screenshots':[x.name for x in artifacts.glob('console-*.png')]}
    (artifacts/'browser-results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':main()
