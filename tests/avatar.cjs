// Static resources and synthetic bookmarks only. No portal credentials or live requests.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');

const root = path.join(__dirname, '../extension/start');
const rail = ['阅读', '写作', '开发', '办公', '音乐'];
const categories = rail.map((name, i) => ({id:i + 3, name}));
const personal = [{id:1, name:'待整理'}, {id:2, name:'我的工具'}];
const bookmarks = [2,3,3,4,5,6,7].map((category_id, i) => ({
  category_id, id:i + 1, title:'示例 ' + i, url:'https://example.invalid/' + i
}));
const settings = {version:1, pins:[1, 2], engine:'google', theme:'ocean', shade:18, blur:0};

(async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.CHROMIUM_PATH ? {executablePath:process.env.CHROMIUM_PATH} : {channel:'chromium'})});
  try {
    for (const [width, height, legacy] of [[1440,900,false],[1024,768,false],[768,420,true],[390,844,false],[320,320,true]]) {
      const ctx = await browser.newContext({viewport:{width,height}, offline:true});
      const page = await ctx.newPage();
      const faults = [];
      page.on('pageerror', error => faults.push(error.message));
      page.setDefaultTimeout(3500);
      const snapshot = legacy
        ? {categories:[...personal, ...categories], bookmarks, settings}
        : {categories, profile_categories:personal, bookmarks, settings};
      const html = fs.readFileSync(path.join(root,'index.html'),'utf8')
        .replace('<link rel="stylesheet" href="start.css">','')
        .replace(/<script defer src=".*?"><\/script>/g,'');
      await page.setContent(html);
      await page.addStyleTag({path:path.join(root,'start.css')});
      await page.evaluate(data => {
        window.portal = {subscribe(fn) {window.update = fn; fn({...data, cached:true, status:'offline'});}};
      }, snapshot);
      await page.addScriptTag({path:path.join(root,'app.js')});
      const mobile = width <= 660;
      assert.equal(await page.locator('#avatar-name').textContent(), 'My Portal');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      const open = async () => {
        if (mobile) await page.locator('#toggle').click();
        await page.locator('#avatar').click();
      };
      assert.deepEqual(await page.locator('#groups span').allTextContents(),['首页','全部', ...rail]);
      assert.deepEqual(await page.locator('#profile-groups span').allTextContents(),['待整理','我的工具']);
      assert.deepEqual(await page.locator('#profile-groups small').allTextContents(),['0','1']);
      assert(await page.locator('#read-only').isVisible());
      await open();
      const menu = await page.locator('#profile').boundingBox();
      assert(menu && menu.x + menu.width <= width && menu.y + menu.height <= height);
      await page.keyboard.press('ArrowDown');
      await page.keyboard.press('Enter');
      assert(await page.locator('#profile').isHidden());
      assert.equal(await page.locator('#shortcuts .label').textContent(),'示例 0');
      assert.equal(await page.locator('#group-name').textContent(),'我的工具');
      assert.equal(await page.evaluate(() => document.activeElement.id), mobile ? 'toggle' : 'avatar');
      await open();
      await page.keyboard.press('Escape');
      assert(await page.locator('#profile').isHidden());
      await page.locator('#avatar').click();
      await page.locator('#profile-groups [data-group="1"]').click();
      assert(await page.locator('#empty').isVisible());
      if (mobile) await page.locator('#toggle').click();
      await page.locator('#groups [data-group="all"]').click();
      assert.equal(await page.locator('.shortcut').count(),bookmarks.length);
      await page.evaluate(data => window.update({...data,status:'ready',bookmarks:[...data.bookmarks,
        {id:17, category_id:1, title:'测试', url:'https://example.invalid/17'}]}),snapshot);
      assert.deepEqual(await page.locator('#profile-groups small').allTextContents(),['1','1']);
      await page.evaluate(() => window.update({status:'auth'}));
      assert.equal(await page.locator('[data-group]').count(),0);
      assert.deepEqual(faults, []);
      console.log(width, height, legacy ? 'legacy' : 'current', 'ok');
      await ctx.close();
    }
  } finally {await browser.close();}
})().catch(e => { console.error(e); process.exitCode = 1; });
