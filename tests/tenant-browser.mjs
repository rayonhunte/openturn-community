// Workspace selection/privacy with real local Auth and a restricted PostgreSQL API role.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
const {base,fixture:users}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;assert.ok(evidence);await mkdir(evidence,{recursive:true});
function totp(secret){let bits='';for(const c of secret.replace(/=/g,''))bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(c).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];let multiSecret;
async function signIn(page){await page.goto(base);await page.getByLabel('Email',{exact:true}).fill(users.multi.email);await page.getByLabel('Password',{exact:true}).fill(users.multi.password);await page.getByRole('button',{name:'Sign in',exact:true}).click();await page.getByRole('heading',{name:'Choose a workspace',exact:true}).waitFor();}
async function scenario(name,fn){const context=await browser.newContext({viewport:{width:1440,height:1000}});context.on('page',p=>p.on('pageerror',e=>errors.push(e.message.split('\n')[0])));try{await fn(context);passed.push(name);}catch(e){failures.push({name,error:e.message.split('\n')[0]});}finally{await context.close();}}
try{
 await scenario('Multiple memberships require selection, work on mobile and enforce per-workspace roles',async context=>{
  const page=await context.newPage();let reads=0;page.on('request',r=>{if(r.url()===base+'/api/state')reads++;});
  await signIn(page);assert.equal(reads,0);assert.equal((await page.request.get(base+'/api/state')).status(),403);
  await page.screenshot({path:evidence+'/workspace-selection-desktop.png',fullPage:true});
  await page.setViewportSize({width:390,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await page.screenshot({path:evidence+'/workspace-selection-mobile.png',fullPage:true});
  await page.getByRole('button',{name:'Harbor Cycle · staff',exact:true}).click();await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  const before=await (await page.request.get(base+'/auth/session')).json();
  assert.equal(await page.getByRole('button',{name:'Configuration',exact:true}).count(),0);
  await page.route('**/api/command',async route=>{await route.fetch();await route.abort('failed');});
  await page.getByRole('button',{name:/^Issue .* ticket$/}).first().click();await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor();
  const other=await context.newPage();await other.goto(base);await other.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  await page.getByRole('button',{name:'River Workshop · admin',exact:true}).click();
  await page.getByRole('heading',{name:'Verify your authenticator',exact:true}).waitFor();
  await other.getByRole('heading',{name:'Verify your authenticator',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Retry last request',exact:true}).count(),0);
  assert.equal(await other.getByRole('heading',{name:'Staff desk',exact:true}).count(),0);
  const pending=await (await page.request.get(base+'/auth/session')).json();
  assert.equal(pending.expiresAt,before.expiresAt);assert.notEqual(pending.csrf,before.csrf);
  await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();await page.locator('.setup-secret').waitFor();
  await page.getByRole('button',{name:'Harbor Cycle · staff',exact:true}).click();
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();assert.equal(await page.locator('.setup-secret').count(),0);
  await page.getByRole('button',{name:'River Workshop · admin',exact:true}).click();await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();
  const secret=(await page.locator('.setup-secret').innerText()).trim();multiSecret=secret;
  await page.getByLabel('Authenticator code').fill(totp(secret));await page.getByRole('button',{name:'Verify code',exact:true}).click();
  await page.getByRole('button',{name:'Configuration',exact:true}).waitFor();
  await page.getByRole('button',{name:'Configuration',exact:true}).click();await page.getByRole('heading',{name:'Services and hours',exact:true}).waitFor();
  await page.screenshot({path:evidence+'/workspace-admin-mobile.png',fullPage:true});
  await page.getByRole('button',{name:'Harbor Cycle · staff',exact:true}).click();await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  assert.equal(await page.getByRole('button',{name:'Configuration',exact:true}).count(),0);
 });
 await scenario('Offline workspace selection expires without exposing protected state',async context=>{
  const page=await context.newPage();await page.clock.install();await signIn(page);await context.setOffline(true);await page.clock.fastForward(6*60000);
  await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor({timeout:1500});
  assert.equal(await page.locator('.ticket-row').count(),0);assert.equal(await page.locator('.setup-secret').count(),0);
 });
 await scenario('An old in-flight workspace response cannot repopulate a switched tab',async context=>{
  const page=await context.newPage();await signIn(page);
  await page.getByRole('button',{name:'Harbor Cycle · staff',exact:true}).click();
  await page.getByLabel('Authenticator code').fill(totp(multiSecret));await page.getByRole('button',{name:'Verify code',exact:true}).click();
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  let release;const gate=new Promise(r=>{release=r;});let captured,held=false;
  const seen=new Promise(r=>{captured=r;});
  await page.route('**/api/state',async route=>{if(held){await route.continue();return;}held=true;const response=await route.fetch();captured();await gate;await route.fulfill({response});});
  await seen;
  await page.getByRole('button',{name:'River Workshop · admin',exact:true}).click();
  await page.getByRole('button',{name:'Issue River safety check ticket',exact:true}).waitFor();
  release();await page.waitForTimeout(300);
  assert.equal(await page.getByRole('button',{name:'Issue Safety check ticket',exact:true}).count(),0);
  assert.equal(await page.getByRole('button',{name:'Issue River safety check ticket',exact:true}).count(),1);
 });
 assert.deepEqual(errors,[]);const report={passed,failures,errors,screenshots:3};await writeFile(evidence+'/tenant-browser-results.json',JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);
}finally{await browser.close();}
