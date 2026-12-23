// PR #20 cache/deadline regressions. Never uses the owner's browser/profile or demo.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
const {base,fixture:users}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;assert.ok(evidence);
await mkdir(evidence,{recursive:true});
const browser=await launchBrowser();
const passed=[],failures=[];
async function signIn(page,role){await page.goto(base);await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();await page.getByLabel('Email',{exact:true}).fill(users[role].email);await page.getByLabel('Password',{exact:true}).fill(users[role].password);await page.getByRole('button',{name:'Sign in',exact:true}).click();}
async function scenario(name,fn){const context=await browser.newContext();try{await fn(context);passed.push(name);}catch(e){failures.push({name,error:e.message.split("\n")[0]});}finally{await context.close();}}
try{
 await scenario('Offline idle expiry clears protected UI despite a skewed device clock',async context=>{
  const page=await context.newPage();await page.clock.install({time:new Date(Date.now()-2*86400000)});
  await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  const firstActivity=page.waitForResponse(r=>r.url()===`${base}/auth/activity`);
  await page.getByRole('button',{name:'Account security',exact:true}).click();assert.equal((await firstActivity).status(),200);
  await page.clock.setSystemTime(new Date(Date.now()-7*86400000));await page.clock.fastForward(61000);
  const nextActivity=page.waitForResponse(r=>r.url()===`${base}/auth/activity`,{timeout:3000});
  await page.getByRole('button',{name:'Staff desk',exact:true}).click();assert.equal((await nextActivity).status(),200);
  await context.setOffline(true);await page.clock.fastForward(31*60000);
  await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor({timeout:1500});
  assert.equal(await page.locator('.ticket-row').count(),0);
 });
 await scenario('Changing accounts in another tab clears prior enrollment and pending command state',async context=>{
  const page=await context.newPage();await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  await page.route('**/api/command',async route=>{await route.fetch();await route.abort('failed');});
  await page.getByRole('button',{name:/^Issue .* ticket$/}).first().click();await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor();
  await page.getByRole('button',{name:'Account security',exact:true}).click();await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();await page.locator('.setup-secret').waitFor();
  await context.clearCookies();const other=await context.newPage();await signIn(other,'admin');await other.getByRole('heading',{name:'Verify your authenticator',exact:true}).waitFor();
  await page.locator('.setup-secret').waitFor({state:'hidden',timeout:1500});
  assert.equal(await page.getByRole('button',{name:'Retry last request',exact:true}).count(),0);
  await page.getByRole('button',{name:'Set up authenticator',exact:true}).waitFor();
 });
 await scenario('Pending MFA expiry clears its setup secret while offline',async context=>{
  const page=await context.newPage();await page.clock.install();await signIn(page,'admin');
  await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();
  await page.locator('.setup-secret').waitFor();await context.setOffline(true);await page.clock.fastForward(6*60000);
  await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor({timeout:1500});
  assert.equal(await page.locator('.setup-secret').count(),0);
 });
 await scenario('Snapshot session tags reject an unannounced cookie/account switch',async context=>{
  const page=await context.newPage();await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  await page.route('**/api/command',async route=>{await route.fetch();await route.abort('failed');});
  await page.getByRole('button',{name:/^Issue .* ticket$/}).first().click();await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor();
  await context.clearCookies();const csrf=(await (await page.request.get(`${base}/auth/csrf`)).json()).csrf;
  const response=await page.request.post(`${base}/auth/login`,{headers:{Origin:base,'x-openturn-csrf':csrf},data:users.staff2});
  assert.equal(response.status(),200);
  await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor({state:'hidden',timeout:7000});
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
 });
 await scenario('A new login for the same account restarts polling after clearing old state',async context=>{
  const page=await context.newPage();await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
  await context.clearCookies();const csrf=(await (await page.request.get(`${base}/auth/csrf`)).json()).csrf;
  const response=await page.request.post(`${base}/auth/login`,{headers:{Origin:base,'x-openturn-csrf':csrf},data:users.staff});
  assert.equal(response.status(),200);const next=(await response.json()).csrf;let snapshots=0;
  page.on('response',r=>{if(r.url()===`${base}/api/state`&&r.headers()['x-openturn-session']===next)snapshots++;});
  const until=Date.now()+8000;while(snapshots<2&&Date.now()<until)await page.waitForTimeout(100);
  assert.ok(snapshots>=2,'The replacement login must start a fresh polling loop');
  await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
 });
 const report={passed,failures};await writeFile(`${evidence}/review-browser-results.json`,JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));assert.deepEqual(failures,[]);
}finally{await browser.close();}
