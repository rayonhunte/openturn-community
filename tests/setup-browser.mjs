// The self-hosted owner's first visit, against the disposable stack that tests/selfhost_smoke.py owns.
import {launchBrowser} from './browser-launch.mjs';
import assert from 'node:assert/strict';
import {createHmac} from 'node:crypto';
const link=process.env.OPENTURN_TEST_SETUP_LINK,evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;
assert.match(link??'',/^https:\/\/localhost:4343\/setup#code=[a-f0-9]{40}$/,'Only the disposable stack');assert.ok(evidence);
const origin=new URL(link).origin,code=link.split('=')[1],email='owner@example.test',password='quiet harbour lantern 42';
function totp(secret){let bits='';for(const char of secret)bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(char).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser(),errors=[],urls=[];
let page;
try{
 page=await (await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:1280,height:900}})).newPage();
 page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>urls.push(r.url()));
 await page.goto(link);await page.getByRole('heading',{name:'Set up OpenTurn',exact:true}).waitFor();assert.equal(await page.getByText('OpenTurn by HunteInvest').count(),1);assert.equal(await page.getByRole('link',{name:'AGPL-3.0, no warranty',exact:true}).getAttribute('href'),'/license');
 assert.equal(page.url(),origin+'/setup');
 await page.getByLabel('Organization name').fill('Fictional workshop');
 await page.getByLabel('Service 1 name').fill('Review');
 // Open every hour of every day, so the rest of this check does not depend on when it runs.
 for(const day of ['Saturday','Sunday'])await page.getByLabel(day,{exact:true}).check();
 await page.getByLabel('Opens').selectOption('9');await page.getByLabel('Closes').selectOption('9');
 await page.getByLabel('Your email').fill(email);
 await page.getByLabel('Organization name').fill('  ');await page.getByRole('button',{name:'Create my business'}).click();
 await page.getByRole('alert').filter({hasText:'Give your business a name.'}).waitFor();await page.getByLabel('Organization name').fill('Fictional workshop');
 await page.getByRole('button',{name:'Create my business'}).click();
 await page.getByRole('alert').filter({hasText:'Closing time must be after opening time'}).waitFor();
 await page.getByLabel('Opens').selectOption('0');await page.getByLabel('Closes').selectOption('24');
 await page.screenshot({path:`${evidence}/setup-desktop.png`,fullPage:true});
 await page.setViewportSize({width:390,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
 await page.screenshot({path:`${evidence}/setup-mobile.png`,fullPage:true});
 await page.getByRole('button',{name:'Create my business'}).click();
 await page.getByRole('heading',{name:'Choose your password',exact:true}).waitFor();assert.equal(page.url(),origin+'/');
 // The setup container now stops. On the same machine that briefly interrupts Chrome's connections, so let it finish first.
 const closed=Date.now()+30000;while((await page.request.get(origin+'/setup')).status()!==404){assert.ok(Date.now()<closed,'Setup stayed open');await page.waitForTimeout(250);}
 await page.waitForTimeout(2000);
 await page.getByLabel('New password',{exact:true}).fill(password);await page.getByLabel('Repeat new password',{exact:true}).fill(password);
 await page.getByRole('button',{name:'Save password',exact:true}).click();
 await page.getByLabel('Email',{exact:true}).fill(email);await page.getByLabel('Password',{exact:true}).fill(password);
 await page.getByRole('button',{name:'Sign in',exact:true}).click();
 await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();
 const secret=(await page.locator('.setup-secret').innerText()).trim();
 await page.getByLabel('Authenticator code').fill(totp(secret));await page.getByRole('button',{name:'Verify code',exact:true}).click();
 await page.getByRole('button',{name:'Issue Review ticket',exact:true}).click();
 await page.getByText('Request completed.',{exact:false}).waitFor();
 // A real business raises its own limits; a demo never sees this form.
 await page.getByRole('button',{name:'Configuration',exact:true}).click();await page.getByText('Add, turn off or remove services. Up to 8.').waitFor();
 await page.getByLabel('Most services').fill('9');await page.getByLabel('Most bays').fill('7');await page.getByRole('button',{name:'Save limits',exact:true}).click();
 await page.getByText('Add, turn off or remove services. Up to 9.').waitFor();await page.getByText('Add, rename, pause or remove bays. Up to 7.').waitFor();
 assert.deepEqual(errors,[]);
 assert.deepEqual(urls.filter(u=>!u.startsWith(origin+'/')&&!u.startsWith('data:')),[],'The install must use no other site');
 assert.equal(urls.some(u=>u.replace(/#\S*/,'').includes(code)),false);
 console.log('setup-browser: passed');
}catch(error){await page?.screenshot({path:`${evidence}/setup-failure.png`,fullPage:true});throw error;}
finally{await browser.close();}
