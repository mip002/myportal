// Both surfaces run the same code. No real requests or owner credentials.
const {chromium} = require('playwright');
const {spawn}=require('node:child_process'), path=require('node:path'), readline=require('node:readline');
const assert=require('node:assert/strict'), fs=require('node:fs');
const root=path.resolve(__dirname,'..'), dir=path.join(root,'build/extension');
const release=require('../maintenance/install/package/release.json');
const host=release.origin, ext='chrome-extension://'+release.extension_id;
assert.equal(host,'https://portal.example.invalid', 'Use the offline test build');
const shots=path.join(root,'tmp/browser');
fs.mkdirSync(shots,{recursive:true});
async function check(extension) {
  const child=spawn(process.env.PYTHON || (process.platform==='win32'?'python':'python3'),['-X','utf8','tests/home_fixture.py'],{cwd:root,env:{...process.env,TEST_EXTENSION_ORIGIN:ext},stdio:['pipe','pipe','inherit']});
  const queue=[];
  readline.createInterface({input:child.stdout}).on('line',s=>queue.shift()(JSON.parse(s)));
  const context=await chromium.launchPersistentContext('',{headless:true,...(process.env.CHROMIUM_PATH ? {executablePath:process.env.CHROMIUM_PATH} : {channel:'chromium'}),locale:'zh-CN',viewport:{width:1440,height:900},
    args:extension?['--disable-extensions-except='+dir,'--load-extension='+dir]:[]});
  try {
    const errors=[], writes=[];
    context.setDefaultTimeout(8000);
    await context.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if(url.protocol==='chrome-extension:')return route.continue();
      if(url.origin!==host)return route.abort();
      const headers=await req.allHeaders();
      const input={path:url.pathname+url.search,method:req.method(),body:req.postData(),
        headers:Object.fromEntries(['content-type','x-portal','origin'].filter(k=>headers[k]).map(k=>[k,headers[k]]))};
      if(req.method()!=='GET')writes.push([req.method(),url.pathname,headers.origin]);
      const res=await new Promise(resolve=>{ queue.push(resolve);child.stdin.write(JSON.stringify(input)+'\n'); });
      if(res.status>=400 && url.pathname!=='/favicon.ico')console.log('http',res.status,url.pathname,headers.origin);
      await route.fulfill({...res,body:Buffer.from(res.body,'base64')});
    });
    const p=await context.newPage();
    p.on('pageerror',e=>{errors.push(e.message);console.log(e.message)});
    await p.goto(extension?ext+'/start/index.html':host+'/');
    const initial=p.url();
    const l=s=>p.locator(s), select=(s,v)=>l(s).selectOption(v);
    const save=async()=>{await l('#bookmark-editor button[type=submit]').click();await l('#bookmark-editor').waitFor({state:'hidden'});};
    const until=async text=>p.getByText(text,{exact:true}).first().waitFor();
    await l('#shortcuts .shortcut').first().click({button:'right'});
    await l('#edit').click();
    await l('#bookmark-title').waitFor();
    assert.equal(await l('#bookmark-title').inputValue(),'示例文档');
    await l('#bookmark-url').fill('https://example.org/updated?x=1#site');
    await l('#bookmark-title').fill('研究站点');
    await l('#bookmark-note').fill('临时备注');
    await l('#bookmark-note').press('/');
    assert.equal(await l('#bookmark-note').inputValue(),'临时备注/');
    await select('#bookmark-category_id','3');
    assert(await l('#bookmark-editor [value="category_id"]').isChecked());
    if (!extension)await p.screenshot({path:path.join(shots,'editor-sample.png')});
    await save();
    await until('研究站点');
    assert.equal(await l('#shortcuts .shortcut').first().getAttribute('href'),'https://example.org/updated?x=1#site');
    await l('#add-link').click();
    await l('#bookmark-url').fill('https://example.org/new');
    await l('#bookmark-title').fill('新增站点');
    await select('#bookmark-category_id','3');
    await save();
    await l('#rail [data-library]').click();
    await until('新增站点');
    await l('#library-search').fill('临时备注');
    assert.equal(await l('.lib-entry').count(),1);
    await l('.lib-entry button').click();
    await l('#bookmark-note').waitFor();
    assert.equal(await l('#bookmark-note').inputValue(),'临时备注/');
    await p.keyboard.press('Escape');
    await l('#library-search').fill('');
    await select('#library-status','done');
    assert.equal(await l('.lib-entry').count(),8);
    if(!extension)await p.screenshot({path:path.join(shots,'library-sample.png')});
    await l('[data-pane=log]').click();
    await l('.lib-event summary').first().click();
    await p.getByRole('button',{name:'恢复该条'}).click();
    await l('#library-accept').click();
    await l('#library-confirm').waitFor({state:'hidden'});
    await p.waitForFunction(()=>document.querySelector('.shortcut .label').textContent==='示例文档');
    await l('[data-pane=folders]').click();
    await l('#library-create input').fill('临时分类');
    await l('#library-create button').click();
    const folder=l('.lib-folder').filter({has:l('summary').filter({hasText:'临时分类'})});
    await folder.locator('summary').click();
    await folder.locator('input').first().fill('临时分组');
    await folder.locator('.lib-action').click();
    await l('.lib-folder summary').filter({hasText:'临时分组'}).waitFor();
    await l('[data-pane=links]').click();
    await until('新增站点');
    for (const width of [390,320]) {
      await p.setViewportSize({width,height:760});
      assert(await l('#library').evaluate(x=>x.scrollWidth<=x.clientWidth));
      assert(await l('#library-items').evaluate(x=>x.scrollWidth<=x.clientWidth));
      await l('.lib-entry button').first().click();
      await l('#bookmark-url').waitFor();
      assert(await l('#bookmark-editor').evaluate(x=>x.scrollWidth<=x.clientWidth));
      if(!extension && width===390)await p.screenshot({path:path.join(shots,'phone-editor-sample.png')});
      await p.keyboard.press('Escape');
    }
    await l('#library-close').click();
    assert.equal(p.url(),initial);
    assert.equal(context.pages().filter(x=>x.url().startsWith(host)).length,extension?0:1);
    assert.equal(writes.length,5);
    assert(writes.every(w=>w[2]===(extension?ext:host)));
    assert.deepEqual(errors,[]);
    if(!extension){
      await p.goto(host+'/?edit=2');
      await l('#bookmark-title').waitFor();
      assert.equal(p.url(),host+'/');
      assert.equal(await l('#bookmark-title').inputValue(),'示例文档');
    }
    console.log(extension?'Extension':'Web','ok', writes.length, 'writes, edit, add, restore, filter, categories, mobile');
  } finally {child.stdin.end();await context.close();}
}
(async()=>{await check(false);await check(true)})().catch(e=>{console.error(e);process.exitCode=1});
