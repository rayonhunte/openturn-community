// Review regressions: guarded disposable API, isolated profiles, no secret output.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
const {base,fixture:users}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;
assert.ok(evidence);await mkdir(evidence,{recursive:true});
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];
async function scenario(name,fn){
 if(process.env.OPENTURN_TEST_SCENARIO&&!new RegExp(process.env.OPENTURN_TEST_SCENARIO).test(name))return;
 const context=await browser.newContext({viewport:{width:1280,height:1000}});
 const page=await context.newPage();page.setDefaultTimeout(7000);
 page.on('pageerror',()=>errors.push(name));
 try{await fn(page);passed.push(name);}
 catch(e){failures.push({name,error:e.message.split('\n')[0],location:e.stack?.split('\n').find(l=>l.includes('abuse-review-browser.mjs:'))});}
 finally{await context.close();}
}
async function staff(p){
 await p.goto(base);await p.getByLabel('Email',{exact:true}).fill(users.staff.email);
 await p.getByLabel('Password',{exact:true}).fill(users.staff.password);
 await p.getByRole('button',{name:'Sign in',exact:true}).click();
 await p.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
}
async function guest(p){
 await p.goto(base+'/?guest='+users.publicEntries[0]);
 await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();
 await p.getByRole('button',{name:'Join now',exact:true}).click();
}
try{
 await scenario('Staff can book an appointment using the desk UI',async p=>{
  await staff(p);
  const slot=p.locator('.slots button').first();await slot.waitFor();
  const response=p.waitForResponse(r=>r.url()===base+'/api/command');
  await slot.click();
  assert.equal((await response).status(),200);
  await p.locator('.ticket-row').filter({hasText:'booked'}).first().waitFor();
  assert.equal(await p.getByRole('alert').filter({hasText:'Invalid request fields'}).count(),0);
 });
 await scenario('Staff slots recover automatically after a throttled response without a state change',async p=>{
  let requests=0;
  await p.route('**/api/slots?*',async route=>{
   requests++;
   if(requests===1)await route.fulfill({status:429,headers:{'Retry-After':'1'},json:{error:'Please wait.'}});
   else await route.continue();
  });
  await staff(p);
  await p.getByRole('alert').filter({hasText:'Could not load appointment slots'}).waitFor();
  await p.locator('.slots button').first().waitFor({timeout:20000});
  assert.ok(requests>=2);
  assert.equal(await p.getByRole('alert').filter({hasText:'Could not load appointment slots'}).count(),0);
 });
 for(const role of ['staff','guest'])for(const status of [500,502,504]){
  await scenario(role+' preserves one committed command and its original retry after HTTP '+status,async p=>{
   if(role==='staff')await staff(p);else await guest(p);
   const path=role==='staff'?'/api/command':'/guest/'+users.publicEntries[0]+'/command';
   const requests=[];let fail=true,committed;
   await p.route('**'+path,async route=>{
    requests.push({body:route.request().postData(),key:route.request().headers()['idempotency-key']});
    const response=await route.fetch();
    assert.equal(response.status(),200);
    const body=await response.json();
    if(committed)assert.deepEqual(body,committed);else committed=body;
    if(fail){fail=false;await route.fulfill({status,json:{error:'Request could not be completed.'}});}
    else await route.fulfill({response});
   });
   const issue=role==='staff'?p.getByRole('button',{name:/^Issue .* ticket$/}).first():p.getByRole('button',{name:'Join queue',exact:true});
   await issue.click();
   const retry=p.getByRole('button',{name:'Retry last request',exact:true});await retry.waitFor();
   assert.ok(await issue.isDisabled());
   await retry.click();await retry.waitFor({state:'hidden'});
   assert.equal(requests.length,2);assert.deepEqual(requests[1],requests[0]);
   if(role==='staff'){
    const s=await (await p.request.get(base+'/api/state')).json();
    assert.equal(s.tickets.filter(t=>t.id===committed.ticketId).length,1);
   }else {await p.locator('.guest-ticket').first().waitFor();assert.equal(await p.locator('.guest-ticket').count(),1);}
  });
 }

 for(const role of ['staff','guest']){
  await scenario(role+' keeps a lost acknowledgement pending through a later confirmed capacity rejection',async p=>{
   if(role==='staff')await staff(p);else await guest(p);
   const path=role==='staff'?'/api/command':'/guest/'+users.publicEntries[0]+'/command';
   const requests=[];let committed;
   await p.route('**'+path,async route=>{
    requests.push({body:route.request().postData(),key:route.request().headers()['idempotency-key']});
    if(requests.length===2){
     await route.fulfill({status:503,headers:{'Retry-After':'1','X-OpenTurn-Outcome':'rejected'},json:{error:'Request capacity unavailable.'}});
     return;
    }
    const response=await route.fetch();assert.equal(response.status(),200);
    const body=await response.json();
    if(committed)assert.deepEqual(body,committed);else committed=body;
    if(requests.length===1)await route.abort('failed');else await route.fulfill({response});
   });
   const issue=role==='staff'?p.getByRole('button',{name:/^Issue .* ticket$/}).first():p.getByRole('button',{name:'Join queue',exact:true});
   await issue.click();
   const retry=p.getByRole('button',{name:'Retry last request',exact:true});await retry.waitFor();
   assert.ok(await issue.isDisabled());
   await p.waitForTimeout(1100);await retry.click();await retry.waitFor({state:'hidden'});
   assert.equal(requests.length,3);assert.deepEqual(requests[1],requests[0]);assert.deepEqual(requests[2],requests[0]);
   if(role==='staff'){
    const s=await (await p.request.get(base+'/api/state')).json();
    assert.equal(s.tickets.filter(t=>t.id===committed.ticketId).length,1);
   }else {await p.locator('.guest-ticket').first().waitFor();assert.equal(await p.locator('.guest-ticket').count(),1);}
  });
 }
 const report={passed,failures,errors};
 await writeFile(evidence+'/abuse-review-browser-results.json',JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);assert.deepEqual(errors,[]);
}finally{await browser.close();}
