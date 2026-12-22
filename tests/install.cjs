const {chromium}=require('playwright'),fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const root=path.resolve(__dirname,'..');
const host='https://portal.example.invalid',dir=path.join(root,'maintenance/install'),out=path.join(root,'tmp/browser');
const release=JSON.parse(fs.readFileSync(path.join(dir,'package/release.json')));
assert.equal(release.origin, host, 'Use the offline test build');
fs.mkdirSync(out,{recursive:true});
(async()=>{
 const browser=await chromium.launch({...(process.env.CHROMIUM_PATH ? {executablePath:process.env.CHROMIUM_PATH} : {channel:'chromium'}),headless:true});
 const context=await browser.newContext({acceptDownloads:true,locale:'zh-CN'});
 const p=await context.newPage();p.setDefaultTimeout(30000);
 const errors=[];
 p.on('pageerror',e=>errors.push(e.name));
 try {
    await p.route(host+'/**',async route=>{
      const n=path.basename(new URL(route.request().url()).pathname);
      if(n==='extension'){
        const html=fs.readFileSync(path.join(dir,'index.html'),'utf8').replace(/@(VERSION|SIZE|SHA256)@/g,(_,k)=>release[k.toLowerCase()]);
        return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
      }
      if(['install.js','install.css'].includes(n))return route.fulfill({path:path.join(dir,n)});
      return route.fulfill({status:404})
    });
    await p.goto(host+'/extension/');
  const expectedBrowser=await p.evaluate(()=>navigator.userAgent.includes('Edg/')?'edge':'chrome');
  await p.waitForSelector('[data-choice="'+expectedBrowser+'"][aria-pressed="true"]');
  for(const width of [1280,760,390,320]){
    await p.setViewportSize({width,height:900});
    await p.locator('[data-choice="edge"]').click();
    assert.equal(await p.locator('#address').textContent(),'edge://extensions');
    assert(!await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),String(width));
    if([1280,390].includes(width))await p.screenshot({path:path.join(out,'install'+width+'.png')});
    await p.locator('[data-choice="chrome"]').click();
    assert.equal(await p.locator('#address').textContent(),'chrome://extensions');
  }
  await p.locator('summary').last().click();
  assert.equal(await p.locator('.hash').textContent(),release.sha256);
  const zip=fs.readFileSync(path.join(dir,'package/download.zip'));
  assert.equal(crypto.createHash('sha256').update(zip).digest('hex'),release.sha256);
  assert.deepEqual(errors,[]);
  console.log('Install page verified',release.version);
 } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
