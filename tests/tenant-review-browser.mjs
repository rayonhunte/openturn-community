// PR #21: reject slot responses from a changed session/workspace or denied admission.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
const {base,fixture:users}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;assert.ok(evidence);await mkdir(evidence,{recursive:true});
function totp(secret){let bits='';for(const c of secret.replace(/=/g,''))bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];
async function signIn(page,user){await page.goto(base);await page.getByLabel('Email',{exact:true}).fill(user.email);await page.getByLabel('Password',{exact:true}).fill(user.password);await page.getByRole('button',{name:'Sign in',exact:true}).click();}
async function scenario(name,fn){const context=await browser.newContext({viewport:{width:1440,height:1000}});context.setDefaultTimeout(8000);context.on('page',p=>p.on('pageerror',e=>errors.push(e.message.split('\n')[0])));let timeout;try{await Promise.race([fn(context),new Promise((_,reject)=>{timeout=setTimeout(()=>reject(Error('Scenario exceeded 20 seconds')),20000);})]);passed.push(name);}catch(e){failures.push({name,error:e.message.split('\n')[0],location:e.stack?.split('\n').find(l=>l.includes('tenant-review-browser.mjs:'))});}finally{clearTimeout(timeout);await context.close();}}
try{
 await scenario('Slot responses cannot populate a workspace whose session cookie changed silently',async context=>{
  const page=await context.newPage();await signIn(page,users.multi);
  await page.getByRole('button',{name:'River Workshop · admin',exact:true}).click();
  await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();
  const secret=(await page.locator('.setup-secret').innerText()).trim();
  await page.getByLabel('Authenticator code').fill(totp(secret));await page.getByRole('button',{name:'Verify code',exact:true}).click();
  await page.getByRole('button',{name:'Configuration',exact:true}).waitFor();
  await page.getByRole('button',{name:'Harbor Cycle · staff',exact:true}).click();
  await page.getByRole('button',{name:'Issue Safety check ticket',exact:true}).waitFor();
  await page.locator('.slots button').first().waitFor();
  const a=await (await page.request.get(base+'/auth/session')).json();
  await page.route('**/api/state',route=>route.abort('failed'));
  await page.route('**/auth/session',route=>route.fulfill({status:503,json:{error:'Fictional session outage'}}));
  await page.route('**/auth/activity',route=>route.fulfill({status:200,json:a}));
  // APIRequestContext changes the shared cookie without this tab receiving BroadcastChannel.
  const b=users.scopes[1],switchResponse=await page.request.post(base+'/auth/workspace',{
   headers:{Origin:base,'x-openturn-csrf':a.csrf},data:{tenant_id:b.tenant_id,workspace_id:b.workspace_id}});
  assert.equal(switchResponse.status(),200,'Raw selected-workspace request must succeed');
  const bSlots=await (await page.request.get(base+'/api/slots?service=check')).json();
  assert.ok(bSlots.slots.some(s=>s.laneId==='river-private-bay'));
  const response=page.waitForResponse(r=>r.url().includes('/api/slots?service=check'));
  await page.getByLabel('Booking service').selectOption('check');
  const slots=await response;assert.equal(slots.status(),200);
  assert.equal(slots.headers()['x-openturn-tenant'],b.tenant_id);
  assert.notEqual(slots.headers()['x-openturn-session'],a.csrf);
  await page.waitForTimeout(300);
  assert.equal(await page.getByRole('heading',{name:'Staff desk',exact:true}).count(),0,'A changed slot response must clear the old workspace');
  assert.equal(await page.locator('.slots button').count(),0);
 });
 for(const status of [401,403])await scenario('Slot admission '+status+' immediately clears protected workspace data',async context=>{
  const page=await context.newPage();await signIn(page,users.staff);
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  await page.locator('.slots button').first().waitFor();
  const a=await (await page.request.get(base+'/auth/session')).json();
  await page.route('**/api/state',route=>route.abort('failed'));
  await page.route('**/auth/session',route=>route.fulfill({status:503,json:{error:'Fictional session outage'}}));
  await page.route('**/auth/activity',route=>route.fulfill({status:200,json:a}));
  await page.route('**/api/slots?*',route=>route.fulfill({status,json:{error:'Fictional denied admission'}}));
  await page.getByLabel('Booking service').selectOption('check');
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor({state:'hidden',timeout:1500});
  assert.equal(await page.locator('.ticket-row').count(),0);assert.equal(await page.locator('.slots button').count(),0);
 });
 assert.deepEqual(errors,[]);const report={passed,failures,errors,screenshots:0};await writeFile(evidence+'/tenant-review-browser-results.json',JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);
}finally{await browser.close();}
