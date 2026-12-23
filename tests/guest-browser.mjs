// Owned disposable API only. Never print credentials, capability links, cookies or MFA material.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
const {base,fixture}=await browserFixture('secure');
assert.equal(fixture.publicEntries.length,2);
const [a,b]=fixture.publicEntries,evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;
assert.ok(evidence);await mkdir(evidence,{recursive:true});
function totp(secret){let bits='';for(const c of secret.replace(/=/g,''))bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];let screenshots=0;
let adminTotp='';
async function scenario(name,fn){
 if(process.env.OPENTURN_TEST_SCENARIO&&!new RegExp(process.env.OPENTURN_TEST_SCENARIO).test(name))return;
 const contexts=[];const context=async()=>{const c=await browser.newContext({viewport:{width:1440,height:1000}});c.setDefaultTimeout(10000);c.on('page',p=>p.on('pageerror',()=>errors.push(name)));contexts.push(c);return c;};
 try{await fn(context);passed.push(name);}catch(e){failures.push({name,error:e.message.split('\n')[0],location:e.stack?.split('\n').find(l=>l.includes('guest-browser.mjs:'))});}finally{for(const c of contexts)await c.close();}
}
async function open(c,entry=a){const p=await c.newPage();await p.goto(base+'/?guest='+entry);await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();assert.equal(await p.getByText('OpenTurn by HunteInvest').count(),1);assert.equal(await p.getByRole('link',{name:'AGPL-3.0, no warranty',exact:true}).getAttribute('href'),'/license');await p.getByRole('button',{name:'Join now',exact:true}).click();return p;}
async function join(p){await p.getByRole('button',{name:'Join now',exact:true}).click();await p.getByRole('button',{name:'Join queue',exact:true}).click();await p.locator('.guest-ticket').first().waitFor();}
async function book(p){await p.getByRole('button',{name:'Book a visit',exact:true}).click();await p.locator('.guest-slots button').first().click();await p.getByRole('button',{name:'Book selected time',exact:true}).click();}
async function forget(p){await p.getByText('Ticket access & privacy',{exact:true}).click();await p.getByRole('button',{name:'Forget tickets on this device',exact:true}).click();}
async function recover(p){await p.getByRole('button',{name:'Create recovery link',exact:true}).first().click();const input=p.getByLabel('Ticket recovery link');await input.waitFor();return input.inputValue();}
async function claim(c,url){const p=await c.newPage();await p.goto(url);await p.getByRole('heading',{name:'Open ticket link',exact:true}).waitFor();assert.equal(p.url().includes('#'),false);await p.getByRole('button',{name:'Open my ticket',exact:true}).click();return p;}
async function signIn(p,role){await p.goto(base);await p.getByLabel('Email',{exact:true}).fill(fixture[role].email);await p.getByLabel('Password',{exact:true}).fill(fixture[role].password);await p.getByRole('button',{name:'Sign in',exact:true}).click();}
async function admin(p){await signIn(p,'admin');if(!adminTotp){await p.getByRole('button',{name:'Set up authenticator',exact:true}).click();adminTotp=(await p.locator('.setup-secret').innerText()).trim();}await p.getByLabel('Authenticator code').fill(totp(adminTotp));await p.getByRole('button',{name:'Verify code',exact:true}).click();await p.getByRole('button',{name:'Configuration',exact:true}).click();}
try{
 await scenario('Guest joins, books, rejects early check-in and cancels; private desktop/mobile projections',async make=>{
  const c=await make(),p=await open(c);
  await p.getByRole('button',{name:'Book a visit',exact:true}).click();await p.locator('.guest-slots button').first().waitFor();
  await p.screenshot({path:evidence+'/customer-workspace-desktop.png',fullPage:true});screenshots++;
  await p.setViewportSize({width:320,height:900});assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/customer-workspace-mobile.png',fullPage:true});screenshots++;
  await p.setViewportSize({width:1440,height:1000});await join(p);
  await p.getByRole('button',{name:'Book a visit',exact:true}).click();
  assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isDisabled(),true);
  await p.locator('.guest-slots button').first().click();
  assert.equal(await p.locator('.guest-ticket').count(),1,'Selecting a time must not create a booking');
  await p.getByRole('button',{name:'Book selected time',exact:true}).click();
  await p.locator('.guest-ticket').nth(1).waitFor();
  await p.getByRole('button',{name:'Check in',exact:true}).click();
  await p.getByRole('alert').filter({hasText:'Check-in opens 15 minutes'}).waitFor();
  await p.screenshot({path:evidence+'/guest-desktop.png',fullPage:true});screenshots++;
  await p.setViewportSize({width:390,height:844});assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/guest-mobile.png',fullPage:true});screenshots++;
  await p.reload();await p.locator('.guest-ticket').nth(1).waitFor();
  await p.getByRole('button',{name:'Cancel ticket',exact:true}).first().click();
  await p.getByRole('button',{name:'Cancel ticket',exact:true}).nth(0).waitFor();
  assert.equal((await p.request.get(base+'/api/state')).status(),401);
  assert.deepEqual(await p.evaluate(()=>[Object.keys(localStorage),Object.keys(sessionStorage)]),[[],[]]);
  assert.ok((await c.cookies()).find(v=>v.name==='openturn-dev-guest')?.httpOnly);
 });
 await scenario('Saved recovery links work in another browser; copied links grant exactly one ticket and never enter request URLs',async make=>{
  const original=await open(await make());await join(original);
  const link=await recover(original),secret=new URL(link).hash.slice(8);
  await original.getByRole('button',{name:'Hide recovery link',exact:true}).click();
  for(let i=0;i<2;i++){
   const c=await make(),requests=[];c.on('request',r=>requests.push(r.url()));
   const p=await claim(c,link);await p.locator('.guest-ticket').first().waitFor();
   assert.equal(await p.locator('.guest-ticket').count(),1);
   assert.equal(requests.some(u=>u.includes(secret)),false);
   assert.deepEqual(await p.evaluate(()=>[Object.keys(localStorage),Object.keys(sessionStorage)]),[[],[]]);
  }
 });
 await scenario('Desk claim is single use and staff revocation removes customer access',async make=>{
  const p=await (await make()).newPage();await signIn(p,'staff');
  await p.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  const row=p.locator('section').filter({has:p.getByRole('heading',{name:'Customer ticket access',exact:true})}).first();
  await row.getByLabel('Customer ticket',{exact:false}).selectOption({label:'OT-102 · waiting'});
  await row.getByRole('button',{name:'Replace customer access',exact:true}).click();
  const input=row.getByLabel('Customer claim link');await input.waitFor();const link=await input.inputValue();
  await row.getByRole('button',{name:'Hide claim link',exact:true}).click();
  const guest=await claim(await make(),link);await guest.locator('.guest-ticket').first().waitFor();
  const copied=await claim(await make(),link);await copied.getByRole('alert').waitFor();assert.equal(await copied.locator('.guest-ticket').count(),0);
  const recovery=await recover(guest);await guest.getByRole('button',{name:'Hide recovery link',exact:true}).click();
  await row.getByRole('button',{name:'Revoke customer access',exact:true}).click();
  await guest.locator('.guest-ticket').waitFor({state:'hidden'});
  const revoked=await claim(await make(),recovery);await revoked.getByRole('alert').waitFor();assert.equal(await revoked.locator('.guest-ticket').count(),0);
 });
 await scenario('Changing customer workspace clears the previous ticket and public board uses neutral fields',async make=>{
  const c=await make(),p=await open(c);await join(p);
  await p.goto(base+'/?guest='+b);await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();
  assert.equal(await p.locator('.guest-ticket').count(),0);
  await p.goto(base+'/?board='+a);await p.getByRole('heading',{name:'Called and in service',exact:true}).waitFor();
  assert.equal(await p.getByText('Morgan',{exact:false}).count(),0);
  const response=await p.request.get(base+'/public/'+a+'/board');const data=await response.json();
  assert.deepEqual(Object.keys(data).sort(),['brand','serving','waitingCount']);assert.deepEqual(Object.keys(data.brand).sort(),['color','name']);for(const t of data.serving)assert.deepEqual(Object.keys(t).sort(),['bay','number','status']);
  assert.equal(await p.getByRole('button',{name:'Join queue',exact:true}).count(),0);
  await p.setViewportSize({width:390,height:844});assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/public-board-mobile.png',fullPage:true});screenshots++;
 });
 await scenario('Lost command replies retain one retry key and one committed guest ticket',async make=>{
  const p=await open(await make()),keys=[];
  p.on('request',r=>{if(r.url().endsWith('/command'))keys.push(r.headers()['idempotency-key']);});
  await p.route('**/guest/*/command',async route=>{await route.fetch();await route.abort('failed');});
  await p.getByRole('button',{name:'Join queue',exact:true}).click();await p.getByRole('button',{name:'Retry last request',exact:true}).waitFor();
  await p.unroute('**/guest/*/command');await p.getByRole('button',{name:'Retry last request',exact:true}).click();
  await p.locator('.guest-ticket').first().waitFor();
  assert.equal(await p.locator('.guest-ticket').count(),1);assert.equal(keys.length,3);assert.equal(new Set(keys).size,1);
 });
 await scenario('Offline expiry clears customer tickets and visible recovery secret despite device-clock skew',async make=>{
  const c=await make(),p=await c.newPage();await p.clock.install();await p.goto(base+'/?guest='+a);await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();await join(p);await recover(p);
  await c.setOffline(true);await p.clock.setSystemTime(new Date('2020-01-01T00:00:00Z'));await p.clock.fastForward(49*60*60*1000);
  await p.getByRole('alert').waitFor();assert.equal(await p.locator('.guest-ticket').count(),0);assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
 });
 await scenario('Logout in another tab clears recovery material and fences a delayed private response',async make=>{
  const c=await make(),p=await open(c);await join(p);await recover(p);
  let release,captured;const gate=new Promise(r=>{release=r;}),seen=new Promise(r=>{captured=r;});let held=false;
  await p.route('**/guest/'+a+'/tickets',async route=>{if(held){await route.continue();return;}held=true;const response=await route.fetch();captured();await gate;await route.fulfill({response});});
  await seen;
  const other=await open(c);await forget(other);
  await p.locator('.guest-ticket').waitFor({state:'hidden'});assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
  release();await p.waitForTimeout(300);
  assert.equal(await p.locator('.guest-ticket').count(),0);assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
 });
 await scenario('A private response tagged for another entry cannot populate the current workspace',async make=>{
  const c=await make(),p=await open(c);await join(p);
  const other=await open(c,b);await join(other);
  await p.route('**/guest/'+a+'/tickets',async route=>{const response=await route.fetch({url:base+'/guest/'+b+'/tickets'});await route.fulfill({response});});
  await p.locator('.guest-ticket').waitFor({state:'hidden'});
  await p.getByRole('alert').filter({hasText:'entry changed'}).waitFor();
  assert.equal(await p.locator('.guest-ticket').count(),0);
 });
 await scenario('Review: discarding a claim returns to a usable sign-in page',async make=>{
  const p=await (await make()).newPage();await p.goto(base+'/?claim=1#ticket='+'A'.repeat(43));
  await p.getByRole('heading',{name:'Open ticket link',exact:true}).waitFor();
  await p.getByRole('button',{name:'Discard link',exact:true}).click();
  await p.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();
  assert.equal(new URL(p.url()).hash,'');
 });
 await scenario('Review: forgetting tickets immediately permits a fresh guest visit without restoring old rights',async make=>{
  const c=await make(),p=await open(c);await join(p);await recover(p);
  const before=(await (await p.request.get(base+'/guest/session')).json()).tag;
  await forget(p);
  await p.locator('.guest-ticket').waitFor({state:'hidden'});
  await p.getByRole('button',{name:'Join now',exact:true}).click();await p.getByRole('button',{name:'Join queue',exact:true}).waitFor();
  await p.waitForFunction(()=>!document.querySelector('[role="status"]'));
  const after=(await (await p.request.get(base+'/guest/session')).json()).tag;
  assert.equal(before!==after,true,'Forgetting must establish a new guest identity');
  assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
  await join(p);assert.equal(await p.locator('.guest-ticket').count(),1);
 });
 await scenario('Review: a catalog without the demo default selects an enabled service and handles an empty catalog',async make=>{
  const c=await make(),p=await c.newPage();let empty=false;
  await p.route('**/public/'+a+'/catalog',async route=>{
   const response=await route.fetch(),body=await response.json();
   body.services=empty?[]:body.services.filter(s=>s.id==='tune');
   await route.fulfill({response,json:body});
  });
  await p.goto(base+'/?guest='+a);await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();
  assert.equal(await p.getByRole('button',{name:/Cycle tune-up/}).getAttribute('aria-pressed'),'true');
  await join(p);assert.equal(await p.locator('.guest-ticket').count(),1);
  assert.equal((await p.locator('.guest-ticket h3').innerText()).includes('Cycle tune-up'),true);
  empty=true;await p.locator('.guest-service').waitFor({state:'hidden'});
  assert.equal(await p.getByRole('button',{name:'Join queue',exact:true}).isDisabled(),true);
  assert.equal(await p.locator('.guest-slots button').count(),0);
 });
 await scenario('Review: changing service hides offers from the previous selection while availability loads',async make=>{
  const c=await make(),p=await open(c);
  await p.getByRole('button',{name:'Book a visit',exact:true}).click();
  await p.locator('.guest-slots button').first().click();
  assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isEnabled(),true);
  let release;const gate=new Promise(r=>{release=r;});
  await p.route('**/public/'+a+'/slots?service=fit',async route=>{await gate;await route.continue();});
  const seen=p.waitForRequest(r=>r.url()===base+'/public/'+a+'/slots?service=fit');
  try{
   await p.getByRole('button',{name:/Bike fitting/}).click();await seen;
   assert.equal(await p.locator('.guest-slots button').count(),0,'Previous service offers must be hidden');
   assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isDisabled(),true,'Previous selection must not authorize a different service');
  }finally{release();}
  await book(p);await p.locator('.guest-ticket').first().waitFor();
  assert.equal((await p.locator('.guest-ticket h3').innerText()).includes('Bike fitting'),true);
 });
 await scenario('Retention: a newer revoked-ticket projection fences an older held response',async make=>{
  const p=await open(await make());await join(p);await recover(p);
  const number=(await p.locator('.guest-ticket h3').innerText()).split(' · ')[0];
  let release,captured;const gate=new Promise(r=>{release=r;}),seen=new Promise(r=>{captured=r;});let held=false;
  await p.route('**/guest/'+a+'/tickets',async route=>{
   if(held){await route.continue();return;}held=true;
   const response=await route.fetch();captured();await gate;await route.fulfill({response});
  });
  try{
   await Promise.race([seen,new Promise((_,reject)=>setTimeout(()=>reject(Error('Private response was not captured')),10000))]);
   const staff=await (await make()).newPage();await signIn(staff,'staff2');
   await staff.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
   const row=staff.locator('section').filter({has:staff.getByRole('heading',{name:'Customer ticket access',exact:true})}).first();
   await row.getByLabel('Customer ticket',{exact:false}).selectOption({label:number+' · waiting'});
   await row.getByRole('button',{name:'Revoke customer access',exact:true}).click();
   // Polls no longer overlap. A user command can still reconcile while an older poll is held.
   await p.getByRole('button',{name:'Cancel ticket',exact:true}).click();
   await p.locator('.guest-ticket').waitFor({state:'hidden'});
   release();await p.waitForTimeout(300);
   assert.equal(await p.locator('.guest-ticket').count(),0);
   assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
  }finally{release();}
 });
 await scenario('Retention: customer notice links to the public policy without staff authentication',async make=>{
  const p=await open(await make());
  const link=p.getByRole('link',{name:'Retention policy',exact:true});await link.waitFor();
  const response=await p.request.get(base+'/retention-policy');assert.equal(response.status(),200);
  const text=await response.text();assert.ok(text.includes('seven days')&&text.includes('backups')&&text.includes('five minutes'));
 });
 await scenario('Customers of a workspace with an end date are told when its data goes',async make=>{
  const p=await open(await make());
  await p.getByText('How ticket data is handled',{exact:true}).click();
  await p.getByText('If the booking page shows an end date, the data is deleted then.').waitFor();
 });
 await scenario('Customers of a real business never read that it is a demo',async make=>{
  const c=await make();
  await c.route('**/public/'+a+'/catalog',async route=>{const r=await route.fetch();await route.fulfill({response:r,json:{...await r.json(),workspaceExpiresAt:null}});});
  const p=await open(c);await join(p);await p.getByText('How ticket data is handled',{exact:true}).click();
  await p.getByText('This business decides how long ticket data is kept.').waitFor();
  const words=()=>p.evaluate(()=>document.body.innerText);
  assert.doesNotMatch(await words(),/demo|hosted service/i);
  const link=await recover(p);
  for(const [url,heading] of [[base+'/?board='+a,'Called and in service'],[link,'Open ticket link']]){
   await p.goto('about:blank');await p.goto(url);await p.getByRole('heading',{name:heading,exact:true}).waitFor();
   await p.getByText('This business decides how long ticket data is kept.').waitFor();
   assert.doesNotMatch(await words(),/demo|hosted service/i);
  }
 });
 await scenario('Retention: a generation change clears an already displayed staff handoff link',async make=>{
  const p=await (await make()).newPage();await signIn(p,'staff2');
  await p.getByRole('heading',{name:'Customer ticket access',exact:true}).waitFor();
  await p.getByRole('button',{name:'Replace customer access',exact:true}).click();
  const link=p.getByLabel('Customer claim link');await link.waitFor();
  let release,captured;const gate=new Promise(r=>{release=r;}),seen=new Promise(r=>{captured=r;});let held=false;
  await p.route('**/api/state',async route=>{
   const response=await route.fetch();
   if(!held){held=true;captured();await gate;await route.fulfill({response});return;}
   const body=await response.json();body.session='00000000-0000-4000-8000-000000000006';body.tickets=[];body.events=[];
   await route.fulfill({response,json:body});
  });
  try{
   await seen;
   await p.getByRole('button',{name:'Issue Safety check ticket',exact:true}).click();
   await link.waitFor({state:'hidden'});
   await p.getByText('No tickets in this workspace.',{exact:true}).waitFor();
   release();await p.waitForTimeout(300);
   assert.equal(await p.getByText('No tickets in this workspace.',{exact:true}).count(),1);
  }finally{release();}
 });
 await scenario('Retention: a delayed recovery response cannot display a link after observed revocation',async make=>{
  const p=await open(await make());await join(p);
  const number=(await p.locator('.guest-ticket h3').innerText()).split(' · ')[0];
  let release,captured;const gate=new Promise(r=>{release=r;}),seen=new Promise(r=>{captured=r;});
  await p.route('**/guest/'+a+'/tickets/*/recovery',async route=>{
   const response=await route.fetch();captured();await gate;await route.fulfill({response});
  });
  try{
   await p.getByRole('button',{name:'Create recovery link',exact:true}).click();
   await Promise.race([seen,new Promise((_,reject)=>setTimeout(()=>reject(Error('Recovery response was not captured')),10000))]);
   const staff=await (await make()).newPage();await signIn(staff,'staff2');
   await staff.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
   const row=staff.locator('section').filter({has:staff.getByRole('heading',{name:'Customer ticket access',exact:true})}).first();
   await row.getByLabel('Customer ticket',{exact:false}).selectOption({label:number+' · waiting'});
   await row.getByRole('button',{name:'Revoke customer access',exact:true}).click();
   await p.locator('.guest-ticket').waitFor({state:'hidden'});
   release();await p.getByRole('alert').filter({hasText:'Ticket access changed'}).waitFor();
   assert.equal(await p.getByLabel('Ticket recovery link').count(),0);
  }finally{release();}
 });
 await scenario('Review: calendar month and year navigation flags Guyana holidays and fences unavailable dates',async make=>{
  const p=await open(await make());await p.getByRole('button',{name:'Book a visit',exact:true}).click();
  const catalog=await (await p.request.get(base+'/public/'+a+'/catalog')).json();
  const future=new Date(catalog.now+20*86400000);while([0,6].includes(future.getUTCDay()))future.setUTCDate(future.getUTCDate()+1);
  await p.getByLabel('Booking year',{exact:true}).selectOption(String(future.getUTCFullYear()));
  await p.getByLabel('Booking month',{exact:true}).selectOption(String(future.getUTCMonth()+1));
  const futureLabel=future.toLocaleDateString('en-GB',{timeZone:'UTC',weekday:'long',day:'numeric',month:'long',year:'numeric'});
  await p.getByRole('button',{name:new RegExp(futureLabel)}).click();
  await p.locator('.guest-slots button').first().click();
  await p.getByRole('button',{name:'Book selected time',exact:true}).click();
  await p.locator('.guest-ticket').waitFor();
  assert.ok(future.getTime()>catalog.workspaceExpiresAt,'Demo should allow example appointments after its 48-hour cutoff');
  await p.locator('.guest-slots button').first().click();assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isEnabled(),true);
  await p.getByLabel('Booking year',{exact:true}).selectOption('2027');await p.getByLabel('Booking month',{exact:true}).selectOption('1');
  assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isDisabled(),true,'Browsing to a different month must clear the old appointment selection');
  await p.getByRole('button',{name:/Friday, 1 January 2027 · New Year's Day/}).waitFor();
  const closed=p.getByRole('button',{name:/Saturday, 2 January 2027.*Weekend closed/});await closed.click();
  await p.getByText('Outside this workspace’s booking window.',{exact:true}).waitFor({state:'hidden'});
  await p.getByText('Weekend closed',{exact:true}).waitFor();
  await p.locator('.guest-slots button').waitFor({state:'hidden'});
  assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isDisabled(),true);
  await p.getByRole('button',{name:'Next month',exact:true}).click();assert.equal(await p.getByLabel('Booking month',{exact:true}).inputValue(),'2');
  await p.getByLabel('Booking month',{exact:true}).selectOption('5');
  await p.getByRole('button',{name:/Sunday, 16 May 2027 · Eid-ul-Adha \(tentative\)/}).waitFor();
  await p.setViewportSize({width:320,height:900});assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/customer-calendar-mobile.png',fullPage:true});screenshots++;
 });
 await scenario('Review: administrator opens a weekend and saves a full-day closure with durable scoped rules',async make=>{
  const p=await (await make()).newPage();await admin(p);
  await p.getByRole('heading',{name:'Business calendar',exact:true}).waitFor();
  assert.equal(await p.getByLabel('Saturday',{exact:true}).isChecked(),false);
  await p.getByLabel('Override date',{exact:true}).fill('2027-01-02');
  await p.getByLabel('Date opening rule',{exact:true}).selectOption('open');
  await p.getByLabel('Special opening time',{exact:true}).fill('10:00');await p.getByLabel('Special closing time',{exact:true}).fill('12:00');
  await p.getByLabel('Customer-facing closure note (optional)',{exact:true}).fill('Special Saturday opening');
  await p.getByRole('button',{name:'Save date override',exact:true}).click();
  await p.getByRole('button',{name:'Remove override for 2027-01-02',exact:true}).waitFor();
  const calendar=await (await p.request.get(base+'/public/'+a+'/calendar?year=2027&month=1')).json();
  const saturday=calendar.days.find(day=>day.date==='2027-01-02');assert.equal(saturday.closed,false);assert.equal(saturday.opening,600);assert.equal(saturday.closing,720);
  await p.getByRole('button',{name:'Remove override for 2027-01-02',exact:true}).click();await p.getByRole('button',{name:'Remove override for 2027-01-02',exact:true}).waitFor({state:'hidden'});
  const state=await (await p.request.get(base+'/api/state')).json(),tomorrow=new Date(state.now+86400000).toISOString().slice(0,10);
  await p.getByLabel('Override date',{exact:true}).fill(tomorrow);await p.getByLabel('Date opening rule',{exact:true}).selectOption('closed');
  await p.getByRole('button',{name:'Save date override',exact:true}).click();await p.getByRole('button',{name:'Remove override for '+tomorrow,exact:true}).waitFor();
  await p.reload();await p.getByRole('button',{name:'Configuration',exact:true}).click();await p.getByRole('button',{name:'Remove override for '+tomorrow,exact:true}).waitFor();
  await p.screenshot({path:evidence+'/admin-calendar-desktop.png',fullPage:true});screenshots++;
  await p.getByRole('button',{name:'Remove override for '+tomorrow,exact:true}).click();await p.getByRole('button',{name:'Remove override for '+tomorrow,exact:true}).waitFor({state:'hidden'});
 });
 await scenario('Admin controls customer entry and board independently; existing ownership remains valid',async make=>{
  const guest=await open(await make());await join(guest);
  const p=await (await make()).newPage();await admin(p);
  await p.getByRole('heading',{name:'Customer and board access',exact:true}).waitFor();
  await p.getByRole('link',{name:'Open public board',exact:true}).waitFor();
  await p.getByLabel('Enable anonymous public board').uncheck();
  const saved=p.waitForResponse(r=>r.url().endsWith('/api/access')&&r.request().method()==='POST');
  await p.getByRole('button',{name:'Save public access',exact:true}).click();
  const result=await saved;assert.equal(result.status(),200);assert.equal((await result.json()).boardEnabled,false);
  await p.getByRole('link',{name:'Open public board',exact:true}).waitFor({state:'hidden'});
  assert.equal((await p.request.get(base+'/public/'+a+'/board')).status(),404);
  assert.equal((await p.request.get(base+'/public/'+a+'/catalog')).status(),200);
  await p.getByLabel('Enable customer join and booking').uncheck();await p.getByRole('button',{name:'Save public access',exact:true}).click();
  await p.getByRole('link',{name:'Open customer entry',exact:true}).waitFor({state:'hidden'});
  await guest.getByRole('heading',{name:'Join or book',exact:true}).waitFor({state:'hidden'});
  assert.equal(await guest.locator('.guest-ticket').count(),1);
  await p.setViewportSize({width:390,height:844});assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await p.screenshot({path:evidence+'/public-access-admin-mobile.png',fullPage:true});screenshots++;
 });
 assert.deepEqual(errors,[]);const report={passed,failures,errors,screenshots};await writeFile(evidence+'/guest-browser-results.json',JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);
}finally{await browser.close();}
