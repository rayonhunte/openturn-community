// Isolated browser profiles and explicitly guarded disposable APIs only.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
const {base,fixture:users}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;
assert.ok(evidence,'Explicit evidence directory required');
await mkdir(evidence,{recursive:true});
function totp(secret){let bits='';for(const char of secret.replace(/=/g,''))bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(char).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser();
const errors=[],passed=[];
async function signIn(page,role){await page.goto(base);await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();await page.getByLabel('Email',{exact:true}).fill(users[role].email);await page.getByLabel('Password',{exact:true}).fill(users[role].password);await page.getByRole('button',{name:'Sign in',exact:true}).click();}
try{
 const context=await browser.newContext({viewport:{width:1440,height:1060}}),page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
 await page.goto(`${base}/?view=admin`);await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();
 assert.equal((await page.locator('.secure-app > header > p').textContent()).trim(),'Secure workspace');
 assert.equal((await page.request.get(`${base}/api/state`)).status(),401);assert.equal(await page.getByText('Simulated role switcher',{exact:false}).count(),0);passed.push('Anonymous access denied; forged admin view does not grant access');
 await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();assert.equal(await page.getByRole('button',{name:'Configuration',exact:true}).count(),0);
 const before=await (await page.request.get(`${base}/api/state`)).json();
 const retryKeys=[];let lost=0;
 page.on('request',r=>{if(r.url()===`${base}/api/command`)retryKeys.push(r.headers()['idempotency-key']);});
 await page.route('**/api/command',async route=>{await route.fetch();lost++;await route.abort('failed');});
 await page.getByRole('button',{name:/^Issue .* ticket$/}).first().click();
 await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor();assert.equal(lost,2);
 assert.ok(await page.getByRole('button',{name:/^Issue .* ticket$/}).first().isDisabled());
 await page.unroute('**/api/command');await page.getByRole('button',{name:'Retry last request',exact:true}).click();
 await page.getByRole('button',{name:'Retry last request',exact:true}).waitFor({state:'hidden'});
 assert.equal(retryKeys.length,3);assert.equal(new Set(retryKeys).size,1);passed.push('Lost command responses preserve one retry key and one committed effect');
 let updated;for(let i=0;i<30;i++){updated=await (await page.request.get(`${base}/api/state`)).json();if(updated.tickets.length===before.tickets.length+1)break;await page.waitForTimeout(100);}assert.equal(updated.tickets.length,before.tickets.length+1);
 const info=await (await page.request.get(`${base}/auth/session`)).json();
 const denied=await page.request.post(`${base}/api/command`,{headers:{Origin:base,'x-openturn-csrf':info.csrf,'idempotency-key':crypto.randomUUID()},data:{command:{type:'lane',laneId:'bay-2',staffed:false},version:updated.version,session:updated.session}});assert.equal(denied.status(),403);
 assert.deepEqual(await page.evaluate(()=>Object.keys(localStorage)),[]);const cookie=(await context.cookies()).find(x=>x.name==='openturn-dev-session');assert.ok(cookie?.httpOnly);passed.push('Staff desk command succeeds, admin command denied, no browser token storage');
 await page.screenshot({path:`${evidence}/secure-staff-desktop.png`,fullPage:true});
 await page.setViewportSize({width:390,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);await page.screenshot({path:`${evidence}/secure-staff-mobile.png`,fullPage:true});passed.push('390px staff layout has no horizontal overflow');
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();assert.equal(await page.getByRole('heading',{name:'Staff desk',exact:true}).count(),0);
 await signIn(page,'admin');await page.getByRole('heading',{name:'Verify your authenticator',exact:true}).waitFor();assert.equal((await page.request.get(`${base}/api/state`)).status(),403);
 await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();const secret=await page.locator('.setup-secret').innerText();
 // The key can be scanned or copied instead of typed.
 const code=page.getByRole('img',{name:'QR code for your authenticator app',exact:true});await code.waitFor();
 assert.ok(await code.locator('path').evaluate(e=>e.getAttribute('d').split('M').length)>400);
 const box=await code.boundingBox();assert.ok(box.width>=180&&Math.abs(box.width-box.height)<1);
 // A browser that refuses or lacks the clipboard says so, and the key stays there to select.
 const blocked=page.getByText('Copying is blocked here. Select the key and copy it.',{exact:true});
 await page.evaluate(()=>{window.navigator.clipboard.writeText=()=>Promise.reject(new Error('refused'));});
 const copy=page.getByRole('button',{name:'Copy key',exact:true}),done=page.getByText('Key copied.',{exact:true});
 await copy.click();await blocked.waitFor();
 // A copy that works replaces the message, so the next refusal has to put it back by itself.
 await page.evaluate(()=>{window.navigator.clipboard.writeText=text=>{window.copiedKey=text;return Promise.resolve();};});
 await copy.click();await done.waitFor();assert.equal(await blocked.count(),0);
 await page.evaluate(()=>{Object.defineProperty(window.navigator,'clipboard',{value:undefined,configurable:true});});
 await copy.click();await blocked.waitFor();assert.equal(await done.count(),0);
 assert.equal(await page.locator('.setup-secret').innerText(),secret);
 await page.evaluate(()=>{delete window.navigator.clipboard;window.copiedKey='';});
 await page.getByRole('button',{name:'Copy key',exact:true}).click();await page.getByText('Key copied.',{exact:true}).waitFor();
 assert.equal(await page.evaluate(()=>window.copiedKey),secret.trim());
 assert.equal(await page.getByRole('button',{name:'Copy key',exact:true}).evaluate(e=>e===document.activeElement),true);
await page.getByLabel('Authenticator code').fill('000000');await page.getByRole('button',{name:'Verify code',exact:true}).click();await page.getByRole('alert').waitFor();assert.equal(await page.getByRole('heading',{name:'Verify your authenticator',exact:true}).count(),1);
 await page.getByLabel('Authenticator code').fill(totp(secret.trim()));await page.getByRole('button',{name:'Verify code',exact:true}).click();await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
 await page.getByRole('button',{name:'Configuration',exact:true}).click();await page.getByRole('heading',{name:'Services and hours',exact:true}).waitFor();assert.equal(await page.getByRole('button',{name:/Restore sample|Expire &|Advance 15/}).count(),0);await page.screenshot({path:`${evidence}/secure-admin-mobile.png`,fullPage:true});passed.push('Admin requires TOTP; wrong code keeps challenge usable; configuration excludes demo controls');
 await page.getByLabel('New service name').fill('Brake check');await page.getByRole('button',{name:'Add service',exact:true}).click();await page.getByRole('button',{name:'Remove Brake check',exact:true}).waitFor();
 await page.getByLabel('New bay name').fill('Bay 9');await page.getByRole('button',{name:'Add bay',exact:true}).click();await page.getByLabel('Name of Bay 9').fill('Outdoor bay');
 await page.locator('.lane-summary').filter({has:page.getByLabel('Name of Bay 9')}).getByRole('button',{name:'Rename',exact:true}).click();await page.getByRole('button',{name:'Remove Outdoor bay',exact:true}).waitFor();
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);await page.screenshot({path:`${evidence}/secure-admin-mobile.png`,fullPage:true});
 await page.getByRole('button',{name:'Staff desk',exact:true}).click();await page.getByRole('heading',{name:'Outdoor bay',exact:true}).waitFor();await page.getByRole('button',{name:'Issue Brake check ticket',exact:true}).click();
 await page.getByRole('button',{name:'Configuration',exact:true}).click();await page.getByRole('button',{name:'Remove Brake check',exact:true}).click();await page.getByRole('alert').filter({hasText:'Turn it off instead'}).waitFor();
 await page.getByRole('button',{name:'Remove Outdoor bay',exact:true}).click();await page.getByLabel('Name of Outdoor bay').waitFor({state:'detached'});assert.equal(await page.getByRole('button',{name:'Remove Brake check',exact:true}).count(),1);
 passed.push('Admin adds a service and a bay, uses them at the desk, and cannot remove a service that has tickets');
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await page.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();await signIn(page,'staff');await page.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
 const secondContext=await browser.newContext(),second=await secondContext.newPage();await signIn(second,'staff');await second.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();await page.getByRole('button',{name:'Sign out all devices',exact:true}).click();await second.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor({timeout:10000});assert.equal((await second.request.get(`${base}/api/state`)).status(),401);passed.push('Logout clears protected UI and logout-all revokes another browser session');
 await secondContext.close();await context.close();assert.deepEqual(errors,[]);
 const result={passed,errors,screenshots:3};await writeFile(`${evidence}/browser-results.json`,JSON.stringify(result,null,2));console.log(JSON.stringify(result,null,2));
}finally{await browser.close();}
