import test from 'node:test';
import assert from 'node:assert/strict';
import {fixtureIdentity,browserFixture,verifyHealth} from './browser-fixture.mjs';
import {launchOptions} from './browser-launch.mjs';
const base='http://127.0.0.1:4328';
const valid=()=>({api:{url:base,instance:crypto.randomUUID(),mode:'demo'}});
for(const [name,change] of [
 ['missing instance',f=>delete f.api.instance],['null instance',f=>f.api.instance=null],
 ['empty instance',f=>f.api.instance=''],['wrong origin',f=>f.api.url='http://127.0.0.1:4317'],
 ['unknown mode',f=>f.api.mode='live'],
])test('fixture identity refuses '+name,()=>{const f=valid();change(f);assert.throws(()=>fixtureIdentity(f,base,'demo'));});
test('fixture identity requires the expected mode',()=>assert.throws(()=>fixtureIdentity(valid(),base,'secure')));
test('generated identity is accepted',()=>{const f=valid();assert.equal(fixtureIdentity(f,base,'demo'),f.api.instance);});
test('Linux uses locked Playwright Chromium and explicit overrides remain possible',()=>{
 assert.deepEqual(launchOptions('linux',''),{headless:true});
 assert.equal(launchOptions('linux','/owned/chrome').executablePath,'/owned/chrome');
 assert.equal(launchOptions('win32','').executablePath,'C:/Program Files/Google/Chrome/Application/chrome.exe');
});
test('a URL without a fixture fails before any health request or browser action',async()=>{
 const previous={url:process.env.OPENTURN_TEST_URL,file:process.env.OPENTURN_TEST_AUTH_CREDENTIALS};
 process.env.OPENTURN_TEST_URL=base;delete process.env.OPENTURN_TEST_AUTH_CREDENTIALS;
 try{await assert.rejects(browserFixture('demo'),/Explicit fixture manifest required/);}
 finally{
  if(previous.url===undefined)delete process.env.OPENTURN_TEST_URL;else process.env.OPENTURN_TEST_URL=previous.url;
  if(previous.file===undefined)delete process.env.OPENTURN_TEST_AUTH_CREDENTIALS;else process.env.OPENTURN_TEST_AUTH_CREDENTIALS=previous.file;
 }
});

test('health validation requires both the owned nonce and actual API mode',async()=>{
 const instance=crypto.randomUUID();
 const response=(tag,mode)=>async()=>new Response(JSON.stringify({mode}),{headers:{'x-openturn-test-instance':tag}});
 await verifyHealth(base,instance,'secure',response(instance,'secure-local-validation'));
 await assert.rejects(verifyHealth(base,instance,'secure',response('foreign','secure-local-validation')));
 await assert.rejects(verifyHealth(base,instance,'secure',response(instance,'fictional-local-demo')));
});
test('health checks prohibit redirects to another service',async()=>{
 await assert.rejects(verifyHealth(base,crypto.randomUUID(),'demo',async(_url,options)=>{
  assert.equal(options.redirect,'error');throw new Error('Redirect refused');
 }),/Redirect refused/);
});
