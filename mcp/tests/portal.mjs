import assert from 'node:assert/strict';
import {serve} from '../worker/portal.ts';
const owner='owner@example.invalid',env={PORTAL_ORIGIN:'https://portal.example.invalid',PORTAL_OWNER:owner,PORTAL_ADMIN_TOKEN:'mock-admin-token'};
let log=[],mock=null;
async function send(dest,opt){
  assert.equal(new URL(dest).origin,'https://portal.example.invalid');
  assert.equal(opt.redirect,'manual');
  assert.equal(opt.headers.Authorization,'Bearer '+env.PORTAL_ADMIN_TOKEN);
  const path=new URL(dest).pathname;log.push([path,opt.method,opt.body?JSON.parse(opt.body):null]);
  if(mock)return mock();
  if(path.endsWith('pending')||path.endsWith('state'))return Response.json({bookmarks:[{id:1,title:'abc'}],categories:[{}]});
  if(path.endsWith('/me'))return Response.json({owner:true});
  if(path.endsWith('/events'))return Response.json({result:{active:1}});
  if(path.endsWith('/start')&&opt.method==='GET')return Response.json({settings:{pins:[1]},bookmarks:[{id:1,title:'abc'}]});
  if(path.endsWith('/history'))return Response.json({history:[]});
  return Response.json({ok:true})
}
const rpc=async(method,params={},email=owner)=>{
  const r=await serve(new Request('https://example.invalid/mcp',{method:'POST',headers:{'content-type':'application/json','oai-authenticated-user-email':owner},body:JSON.stringify({id:5,jsonrpc:'2.0',method,params})}),env,email,send);
  const data=await r.json();
  assert(!JSON.stringify(data).includes(env.PORTAL_ADMIN_TOKEN));
  return data;
};
const call=(name,args={},who)=>rpc('tools/call',{name:'portal_'+name,arguments:args},who);
assert.equal((await rpc('server/discover')).result.supportedVersions[0],'2026-07-28');
assert((await rpc('initialize')).result.capabilities.events);
assert.equal((await rpc('events/list')).result.events[0].name,'bookmark.created');
const {tools}=(await rpc('tools/list')).result;
assert(tools.every(t=>t.inputSchema.additionalProperties===false));
for(const name of ['portal_pending','portal_configure_user','portal_categories','portal_manage_categories']){
  assert.equal((await rpc('tools/call',{name},'other@example.invalid')).error.code,-32001);
}
assert((await rpc('events/subscribe',{},'')).error);
assert((await rpc('tools/call',{name:'portal_users'},null)).error);
const origin = env.PORTAL_ORIGIN;
for (const bad of ['', 'http://portal.example.invalid','https://user@other.invalid',origin+'/path']) {
  env.PORTAL_ORIGIN=bad;
  assert((await call('users')).result.isError);
}
env.PORTAL_ORIGIN=origin;
assert((await call('reset_password',{username:'../auth'})).error);
assert((await call('apply',{changes:[]})).error);
assert((await call('pending',{url:'invalid'})).error);
const plan={revision:'a'.repeat(24),actions:[{action:'edit',id:1,location:'profile'},{action:'merge',id:3,target_id:4}]};
assert((await call('manage_categories',{...plan,actions:[]})).error);
assert((await call('manage_categories',{...plan,actions:[{action:'delete',id:3,force:true}]})).error);
assert(tools.find(t=>t.name==='portal_preview_categories').annotations.readOnlyHint);
assert(tools.find(t=>t.name==='portal_manage_categories').annotations.destructiveHint);
assert(!log.length);
const cases={status:{},pending:{},bookmarks:{query:'abc'},history:{},add:{url:'https://example.org/'},create_category:{name:'test'},
  categories:{},preview_categories:plan,manage_categories:plan,
  apply:{changes:[{id:1,version:1}]},edit:{id:1,version:2,status:'pending'},retry:{id:2},restore:{batch_id:'0'.repeat(32)},restore_one:{history_id:3},
  home:{},set_home:{version:1,theme:'ocean'},users:{},create_user:{username:'test',display_name:'Test',tools:[]},configure_user:{username:'test',enabled:false,tools:[]},reset_password:{username:'test'}};
assert.equal(Object.keys(cases).length,tools.length);
for(const [n,a] of Object.entries(cases)){
  const reply=await call(n,a);
  assert.equal(reply.result?.isError,false,n);
}
assert.deepEqual(log.at(-2),['/access-api/v1/users/test','PATCH',{enabled:false,tools:[]}]);
assert.deepEqual(log.filter(e=>e[0].includes('/categories/')),['preview','manage'].map(t=>['/portal-api/v1/categories/'+t,'POST',plan]));
assert((await rpc('events/subscribe',{name:'bookmark.created',arguments:{},delivery:{}})).result);
assert((await rpc('events/unsubscribe',{id:'abc'})).result);
mock=()=>new Response('',{status:409});assert((await call('retry',{id:2})).result.isError);
mock=()=>Response.json({error:'分类已变化'},{status:409});assert.equal((await call('manage_categories',plan)).result.content[0].text,'分类已变化');
mock=()=>Response.json({bad:env.PORTAL_ADMIN_TOKEN});assert((await call('users')).result.isError);
console.log('MCP dispatch, errors, API binding and identity checks OK. Tools:',tools.length);
