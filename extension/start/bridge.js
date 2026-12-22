'use strict';
(() => {
  const extension = location.protocol === 'chrome-extension:';
  const host = 'https://portal.example.invalid';
  const endpoint = host + '/portal-api/v1/start';
  const cacheKey = 'ownerStartV2';
  const storage = extension ? chrome.storage.local : null;
  const defaults = {version:0,pins:[],engine:'google',theme:'blush',blur:0,shade:18,wallpaper_id:null};
  const listeners = new Set();
  let snap, enabled = extension, stage = 'loading', pending, saving = false, generation = 0;
  let loaded = false;
  const maxAge = 7*24*3600000;
  function publish(status = stage) {
    stage = status;
    const state = {bookmarks:[],categories:[],settings:defaults,wallpaper:null,updatedAt:0,...snap,
      status, cacheEnabled: enabled, cached: Boolean(snap && enabled)};
    for(const notify of listeners) notify(state);
  }
  function readUrl(blob) {
    return new Promise((resolve,reject)=>{
      const reader = new FileReader();
      reader.onload = ()=>resolve(reader.result);
      reader.onerror = ()=>reject(new Error('无法读取图片'));
      reader.readAsDataURL(blob);
    });
  }
  async function pack(file) {
    if (!['image/jpeg','image/png','image/webp'].includes(file.type) || file.size>32*1024*1024)
      throw new Error('请选择不超过 32 MB 的 JPG、PNG 或 WebP 图片。');
    let bmp;
    try { bmp=await createImageBitmap(file,{imageOrientation:'from-image'}); }
    catch { throw new Error('这张图片无法打开，请换一张。'); }
    try {
      const canvas=document.createElement('canvas');
      for (const [edge,quality] of [[2560,.87],[2200,.8],[1920,.77],[1600,.72]]) {
        const scale=Math.min(1,edge/Math.max(bmp.width,bmp.height));
        canvas.width=Math.max(1,Math.round(bmp.width*scale));
        canvas.height=Math.max(1,Math.round(bmp.height*scale));
        const ctx=canvas.getContext('2d',{alpha:false});
        ctx.imageSmoothingQuality='high';
        ctx.drawImage(bmp,0,0,canvas.width,canvas.height);
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/webp',quality));
        if (blob && blob.size<=2*1024*1024) return await readUrl(blob);
      }
      throw new Error('压缩后仍超过 2 MB，请换一张小一点的图片。');
    } finally { bmp.close(); }
  }
  async function invalidate(status) {
    generation++;
    snap=null;
    publish(status);
    if(storage) await storage.remove(cacheKey);
  }
  async function request(url,options={}) {
    const response=await fetch(url,{credentials:'include',cache:'no-store',redirect:'manual',
      referrerPolicy:'no-referrer',signal:AbortSignal.timeout(60000),...options});
    if(response.status===403 || response.status===401 || response.type==='opaqueredirect') {
      await invalidate(response.status===403?'guest':'auth');
      throw new Error('请重新登录门户。');
    }
    if(response.status===304)return response;
    if(!response.ok){
      const obj=await response.json().catch(()=>null);
      const err=new Error(obj?.error || '暂时无法同步，请稍后重试。');
      err.status=response.status;
      throw err;
    }
    return response;
  }
  async function remember(value,epoch) {
    if (epoch!==generation) return;
    snap=value;
    publish('ready');
    if (enabled && storage) {
      try {
        await navigator.locks.request('writeSnapshot',async()=>{
          if(!enabled || epoch!==generation)return;
          const other=await storage.get(['offlineDisabled',cacheKey]);
          if(other.offlineDisabled || (other[cacheKey]?.updatedAt||0)>value.updatedAt)return;
          await storage.set({[cacheKey]:value});
        });
      } catch {
        enabled=false;
        await storage.remove(cacheKey).catch(()=>{});
        publish();
      }
    }
  }
  async function load() {
    const epoch=generation;
    try {
      if(snap && snap.updatedAt<=Date.now()-maxAge) {
        await invalidate('auth');
        return;
      }
      if(!navigator.onLine && snap){ publish('offline');return; }
      if(!snap && extension){
        const preview=await (await request(endpoint+'?preview=1')).json();
        if(epoch!==generation)return;
        await remember({...preview,updatedAt:Date.now(),preview:true},epoch);
      }
      const first=snap;
      const headers=first?.etag?{'If-None-Match':first.etag}:{};
      const r=await request(endpoint,{headers});
      if(epoch!==generation)return;
      if(r.status===304 && first){
        if(Date.now()-first.updatedAt>3600000) await remember({...first,updatedAt:Date.now()},epoch);
        else {snap={...first,updatedAt:Date.now()};publish('ready');}
        return;
      }
      const data=await r.json();
      if(!Array.isArray(data.bookmarks)||!data.settings?.version)throw new Error('同步数据不完整');
      const tag=data.settings.wallpaper_id;
      let wallpaper=null;
      if(tag && /^[a-f0-9]{64}$/.test(tag)){
        if(first?.settings.wallpaper_id===tag && first.wallpaper) wallpaper=first.wallpaper;
        else {
          const w=await request(endpoint+'/wallpaper/'+tag);
          if(!w.headers.get('content-type')?.startsWith('image/webp'))throw new Error('壁纸格式错误');
          wallpaper=await readUrl(await w.blob());
        }
      }
      await remember({...data,wallpaper,updatedAt:Date.now(),etag:r.headers.get('ETag')},epoch);
    } catch {
      if(epoch===generation) publish(snap?'offline':(navigator.onLine?'error':'offline'));
    }
  }
  function refresh(){
    if (pending) return pending;
    pending=load().finally(()=>{pending=null;});
    return pending;
  }
  // Detailed records are only requested while editing. Keep notes and history out of the new-tab cache.
  async function api(path,body,method=body===undefined?'GET':'POST'){
    if(!snap || stage!=='ready' || !navigator.onLine)throw new Error('请联网并登录后再整理。');
    if(!/^(?:state|editor(?:\/\d+)?|history|categories(?:\/(?:preview|manage))?|bookmarks(?:\/\d+(?:\/retry)?)?|history\/\d+\/restore|batches\/[0-9a-f]{32}\/restore)$/.test(path))
      throw new Error('未知的书签操作。');
    const epoch=generation;
    try{
      const response=await request(host+'/portal-api/v1/'+path,{
        method,headers:body===undefined?{}:{'X-Portal':'1','Content-Type':'application/json'},
        body:body===undefined?undefined:JSON.stringify(body)
      });
      const data=await response.json();
      if(epoch!==generation)throw new Error('登录状态已改变，请重新加载。');
      return data;
    }catch(e){
      if(['TypeError','TimeoutError','SyntaxError'].includes(e.name))
        throw new Error('未收到门户确认，请同步后核对结果。');
      throw e;
    }
  }
  async function afterWrite(){
    // A refresh started before the mutation may still contain the previous values.
    if(pending)await pending;
    if(snap)await refresh();
  }
  async function boot(){
    try {
      const seed=document.getElementById('seed');
      if(!extension && seed){
        const data=JSON.parse(seed.content.textContent);
        seed.remove();
        snap={...data,updatedAt:Date.now(),preview:true};
        publish('ready');
      }
      if(storage) {
        const saved=await storage.get(['offlineDisabled',cacheKey]);
        enabled=!saved.offlineDisabled;
        const current=saved[cacheKey];
        if(enabled && current && current.updatedAt>Date.now()-maxAge) {
          snap=current;
          publish(navigator.onLine?'ready':'offline');
        } else if(current) await storage.remove(cacheKey);
      }
    } catch {enabled=false;}
    loaded=true;
    await refresh();
  }
  async function save(patch){
    if(!snap || stage!=='ready' || !navigator.onLine)throw new Error('请联网并登录后再修改。');
    if(saving)throw new Error('正在保存，请稍后重试。');
    const previous=snap;
    const epoch=generation;
    saving=true;
    try {
      const payload={...patch,version:previous.settings.version};
      if(payload.wall instanceof File) payload.wall=await pack(payload.wall);
      if(pending)await pending;
      if(epoch!==generation) throw new Error('登录状态已改变，请重新加载。');
      const r=await request(endpoint,{method:'PATCH',headers:{'Content-Type':'application/json','X-Portal':'1'},body:JSON.stringify(payload)});
      const result=await r.json();
      if(epoch!==generation)return;
      // Store only the server's normalized image. Do not leave the source file or EXIF in storage.
      if(Object.hasOwn(payload,'wall')) {
        await refresh();
        if(snap?.settings.version!==result.settings.version)throw new Error('外观已提交，请重新同步确认。');
      } else {
        await remember({...snap,settings:result.settings,etag:null,updatedAt:Date.now()},epoch);
      }
    } catch(e) {
      if(e.status===409)await refresh();
      if(e.name==='TypeError'||e.name==='TimeoutError')throw new Error('没有收到确认，请先同步查看结果。');
      throw e;
    } finally {saving=false;}
  }
  async function clear(){
    enabled=false;
    if (storage) {
      await storage.set({offlineDisabled:true});
      await storage.remove(cacheKey);
    }
    publish();
  }
  async function enable(){
    if(!storage)return;
    enabled=true;
    await storage.remove('offlineDisabled');
    if(snap && stage==='ready')await remember(snap,generation);
    else await refresh();
  }
  async function open(path){
    const u=new URL(path,host);
    if(u.origin!==host || u.username || u.password)return;
    if(u.pathname==='/logout')await invalidate('auth');
    location.assign(u.href);
  }
  if(storage)chrome.storage.onChanged.addListener((changes,area)=>{
    if(area!=='local')return;
    if(changes.offlineDisabled){enabled=!changes.offlineDisabled.newValue;publish();}
    if(changes[cacheKey] && enabled){
      const next=changes[cacheKey].newValue;
      if(!next && snap){generation++;snap=null;publish('auth');}
      if(next && next.updatedAt>(snap?.updatedAt||0)){snap=next;publish(navigator.onLine?'ready':'offline');}
    }
    if(changes.invalidateStart){generation++;snap=null;publish('auth');}
    if(changes.newBookmark && !document.hidden)refresh();
  });
  const resume=()=>{if(loaded && !document.hidden && !saving)refresh();};
  window.addEventListener('online',resume);
  window.addEventListener('offline',()=>{if(snap)publish('offline');});
  document.addEventListener('visibilitychange',resume);
  window.addEventListener('pageshow',e=>{if(e.persisted)resume();});
  setInterval(resume,60000);
  window.portal={subscribe(fn){listeners.add(fn);publish();if(listeners.size===1)boot();return ()=>listeners.delete(fn);},
    open,save,refresh,clear,enable,api,afterWrite};
})();
