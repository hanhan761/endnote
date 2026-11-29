"""Real browser, loopback-only OAuth fixture. No real identity or notifications."""
import json
import sys
import threading
from pathlib import Path
from urllib.parse import urlencode
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from test_oauth_builtin import BuiltinTests
from endnote.server import Server


def main():
    output=Path(sys.argv[1]).resolve();output.mkdir(parents=True,exist_ok=True)
    fixture=BuiltinTests();fixture.setUp();checks=[]
    with fixture.store.db() as c:
        c.execute('UPDATE tasks SET name=? WHERE id=?',('图像分类 · ResNet50 seed42',fixture.runs[0]['id']))
        c.execute('UPDATE tasks SET name=? WHERE id=?',('API 数据准备 · 第 2 批',fixture.runs[1]['id']))
        c.execute('UPDATE registry SET project=?',('本地模拟项目',))
        c.execute('UPDATE project_controls SET project=?',('本地模拟项目',))
    server=Server(('127.0.0.1',0),fixture.store)
    base='http://127.0.0.1:'+str(server.server_address[1])+'/endnote'
    # Only the fixture HTTP Origin check changes; OAuth issuer remains canonical HTTPS.
    fixture.store.settings.public_url=base
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True,channel='msedge');context=browser.new_context(viewport={'width':1440,'height':1080});page=context.new_page();errors=[];callbacks=[];consents=[];logins=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            def route(request):
                url=request.request.url
                if url.startswith(base):
                    if '/oauth/login' in url:logins.append(request.request.post_data_json)
                    if '/oauth/consent' in url:consents.append(request.request.post_data_json)
                    request.continue_()
                elif url.startswith('https://client.example.invalid/callback'):
                    callbacks.append(url);request.fulfill(status=200,content_type='text/html',body='<p>Local synthetic callback received. No ChatGPT connection.</p>')
                else:request.abort()
            page.route('**/*',route)
            page.add_init_script("document.addEventListener('DOMContentLoaded',()=>{const p=document.createElement('p');p.textContent='本地演示 · 模拟账户 · 未连接真实 ChatGPT / dot';p.style.cssText='padding:10px;background:#fff2de;color:#855b31';document.querySelector('nav')?.after(p);});")
            url=base+'/oauth/authorize?'+urlencode(fixture.params)
            page.goto(url);page.wait_for_selector('#login:not([hidden])');checks.append('initial login with existing identity, no external account')
            page.screenshot(path=str(output/'oauth-login-desktop.png'),full_page=True)
            page.fill('#account-key',fixture.key);page.click('#key-form button');page.wait_for_selector('#consent:not([hidden])')
            assert len(logins)==1 and logins[0]['account_key']==fixture.key
            assert page.locator('#account-key').input_value()==''
            assert page.evaluate('localStorage.length===0&&sessionStorage.length===0');checks.append('key sent only to Endnote login, cleared, no browser storage')
            assert page.locator('#runs input').count()==2 and page.locator('#runs input:checked').count()==0;checks.append('runs require explicit selection')
            page.click('#allow');page.wait_for_function("()=>document.querySelector('#notice').textContent.includes('至少选择')");assert not consents;checks.append('no empty consent submission')
            page.locator('#runs input[value="'+fixture.runs[0]['id']+'"]').check();page.screenshot(path=str(output/'oauth-consent-desktop.png'),full_page=True)
            page.set_viewport_size({'width':390,'height':844});page.screenshot(path=str(output/'oauth-consent-mobile.png'),full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth');checks.append('390px mobile no horizontal overflow')
            page.locator('#allow').evaluate('(button)=>{button.click();button.click()}');page.wait_for_url('https://client.example.invalid/callback**')
            assert len(consents)==1 and len(consents[0]['run_ids'])==1;assert len(callbacks)==1 and fixture.key not in callbacks[0];checks.append('double click one consent, callback only code/state/iss')
            page.goto(url);page.wait_for_selector('#consent:not([hidden])');checks.append('refresh/return reuses short-lived authenticated session')
            page.click('#deny');page.wait_for_url('https://client.example.invalid/callback**');assert 'error=access_denied' in callbacks[-1] and 'iss=' in callbacks[-1];checks.append('deny returns standard error with issuer')
            context.clear_cookies();page.goto(url);page.wait_for_selector('#login:not([hidden])');page.locator('summary').click();page.fill('#email','owner@example.invalid');page.click('#email-form button');page.wait_for_function("()=>document.querySelector('#notice').textContent.includes('将收到验证码')")
            with fixture.store.db() as c:code=c.execute("SELECT body FROM notices WHERE kind='oauth-login' ORDER BY created DESC").fetchone()[0].split('\n\n')[1].splitlines()[0]
            page.fill('#code',code);page.click('#code-form button');page.wait_for_selector('#consent:not([hidden])');checks.append('email login with fake queued mail, no account key rotation')
            page.route('**/oauth/view',lambda route:route.fulfill(status=503,content_type='application/json',body='{"error":"local fixture unavailable"}'))
            page.reload();page.wait_for_function("()=>document.querySelector('#notice').textContent.includes('local fixture unavailable')");assert page.locator('#consent').is_hidden();checks.append('failed scope load cannot authorize stale selection')
            page.unroute('**/oauth/view');page.reload();page.wait_for_selector('#consent:not([hidden])');fixture.now+=901;page.reload();page.wait_for_selector('#login:not([hidden])');checks.append('expired session requires reauthentication')
            page.goto(base+'/console');page.fill('#credential',fixture.key);page.click('#connect-button');page.wait_for_selector('.run')
            page.get_by_role('button',name='OAuth 授权 / 撤销').click();page.wait_for_selector('dialog[open] .incident')
            button=page.get_by_role('button',name='撤销此授权').first;button.evaluate('(b)=>{b.click();b.click()}');page.wait_for_function("()=>[...document.querySelectorAll('dialog button')].some(b=>b.textContent==='已撤销')")
            assert not fixture.auth.owner_grants(fixture.key)['grants'][0]['active'];checks.append('account console inspects and revokes authorization')
            assert not errors,errors;checks.append('no browser JavaScript errors')
            browser.close()
    finally:server.shutdown();server.server_close();thread.join();fixture.tearDown()
    result={'browser':'Microsoft Edge headless','passed':len(checks),'checks':checks,'notifications':'none; all mail/callback fixtures','screenshots':['oauth-login-desktop.png','oauth-consent-desktop.png','oauth-consent-mobile.png']}
    (output/'oauth-browser-results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8');print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=='__main__':main()
