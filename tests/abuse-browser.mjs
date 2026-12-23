// Owned disposable API only; never print credentials, cookies, tickets or capability material.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
const {base,fixture}=await browserFixture('secure');
const entry=fixture.publicEntries[0],evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;
assert.ok(evidence);await mkdir(evidence,{recursive:true});
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];let screenshots=0;
async function scenario(name,fn){
 const context=await browser.newContext({viewport:{width:390,height:844}});
 context.on('page',p=>p.on('pageerror',()=>errors.push(name)));
 try{
  const p=await context.newPage();p.setDefaultTimeout(10000);await p.goto(base+'/?guest='+entry);
  await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();await p.getByRole('button',{name:'Join now',exact:true}).click();await fn(p);
  passed.push(name);
 }catch(e){failures.push({name,error:e.message.split('\n')[0],location:e.stack?.split('\n').find(l=>l.includes('abuse-browser.mjs:'))});}
 finally{await context.close();}
}
async function join(p,count){await p.getByRole('button',{name:'Join queue',exact:true}).click();await p.locator('.guest-ticket').nth(count-1).waitFor();}
try{
 await scenario('Guest creation cap explains staff assistance and cancellation releases capacity on mobile',async p=>{
  for(let i=1;i<=3;i++)await join(p,i);
  await p.getByRole('button',{name:'Join queue',exact:true}).click();
  await p.getByRole('alert').filter({hasText:'Guest ticket limit'}).waitFor();
  assert.equal(await p.locator('.guest-ticket').count(),3);
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/guest-cap-mobile.png',fullPage:true});screenshots++;
  await p.getByRole('button',{name:'Cancel ticket',exact:true}).first().click();
  await p.locator('.guest-ticket').filter({hasText:'cancelled'}).waitFor();
  await join(p,4);
 });
 await scenario('Two future bookings are allowed and a third asks for staff assistance',async p=>{
  for(let i=0;i<2;i++){
   await p.getByRole('button',{name:'Book a visit',exact:true}).click();await p.locator('.guest-slots button').nth(i).click();await p.getByRole('button',{name:'Book selected time',exact:true}).click();
   await p.locator('.guest-ticket').nth(i).waitFor();
  }
  await p.locator('.guest-slots button').first().click();await p.getByRole('button',{name:'Book selected time',exact:true}).click();
  await p.getByRole('alert').filter({hasText:'Guest ticket limit'}).waitFor();
  assert.equal(await p.locator('.guest-ticket').count(),2);
 });
 await scenario('429 keeps the original command key and body and prevents an immediate retry request',async p=>{
  const requests=[];let deny=true;
  await p.route('**/guest/'+entry+'/command',async route=>{
   requests.push({key:route.request().headers()['idempotency-key'],body:route.request().postData()});
   if(deny){deny=false;await route.fulfill({status:429,headers:{'Content-Type':'application/json','Retry-After':'2'},json:{error:'Please wait before retrying.'}});}
   else await route.continue();
  });
  await p.getByRole('button',{name:'Join queue',exact:true}).click();
  const retry=p.getByRole('button',{name:'Retry last request',exact:true});await retry.waitFor();
  await retry.click();await p.getByRole('alert').filter({hasText:'Please wait'}).waitFor();
  assert.equal(requests.length,1);await p.waitForTimeout(2100);
  await retry.click();await p.locator('.guest-ticket').first().waitFor();
  assert.equal(requests.length,2);
  assert.ok(requests[0].key===requests[1].key&&requests[0].body===requests[1].body,'The original request changed');
  await p.screenshot({path:evidence+'/retry-recovered-mobile.png',fullPage:true});screenshots++;
 });
 await scenario('A slow private poll cannot create overlapping polls',async p=>{
  let release,captured;const gate=new Promise(r=>{release=r;}),seen=new Promise(r=>{captured=r;});let count=0;
  await p.route('**/guest/'+entry+'/tickets',async route=>{
   count++;const response=await route.fetch();captured();await gate;await route.fulfill({response});
  });
  try{await seen;await p.waitForTimeout(6500);assert.equal(count,1);}
  finally{release();}
 });
 await scenario('A confirmed capacity rejection leaves cancellation available instead of an unresolved command',async p=>{
  await join(p,1);
  await p.route('**/guest/'+entry+'/command',async route=>{
   const body=route.request().postDataJSON();
   if(body.command.type==='join')await route.fulfill({status:503,headers:{'Content-Type':'application/json','Retry-After':'1','X-OpenTurn-Outcome':'rejected'},json:{error:'Workspace capacity reached. Contact staff.'}});
   else await route.continue();
  });
  await p.getByRole('button',{name:'Join queue',exact:true}).click();
  await p.getByRole('alert').filter({hasText:'Workspace capacity'}).waitFor();
  assert.equal(await p.getByRole('button',{name:'Retry last request',exact:true}).count(),0);
  await p.waitForTimeout(1100);
  await p.getByRole('button',{name:'Cancel ticket',exact:true}).click();
  await p.locator('.guest-ticket').filter({hasText:'cancelled'}).waitFor();
 });
 const report={passed,failures,errors,screenshots};
 await writeFile(evidence+'/abuse-browser-results.json',JSON.stringify(report,null,2));
 console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);assert.deepEqual(errors,[]);
}finally{await browser.close();}
