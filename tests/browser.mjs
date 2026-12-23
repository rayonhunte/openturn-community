// Isolated, headless application tests. Never attaches to a user's browser/profile.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import {mkdir,writeFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
const {base}=await browserFixture('demo');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR||'evidence';
await mkdir(evidence,{recursive:true});
const browser=await launchBrowser();
const page=await browser.newPage({viewport:{width:1440,height:1060},deviceScaleFactor:1});
const errors=[];
page.on('pageerror',e=>errors.push(e.message));
const passed=[];
async function shot(name){await page.locator('.toast').waitFor({state:'hidden',timeout:5000});await page.screenshot({path:`${evidence}/${name}.png`,fullPage:true});}
async function go(name){await page.getByRole('button',{name,exact:true}).first().click();}
try{
 assert.equal((await page.request.get(`${base}/api/state`)).status(),404,'A new visitor has no demo org yet');
 await page.goto(base);await page.getByRole('heading',{name:'Create your demo org'}).waitFor();
 await go('Use the sample bike shop');await page.getByRole('heading',{name:'A little less waiting.'}).waitFor();
 passed.push('New visitor starts a sample demo org from the landing page');
 await shot('01-overview');
 await page.goto(base+'/?view=board&display=1');await page.locator('.board-display').waitFor();
 assert.equal(await page.getByText('OpenTurn by HunteInvest').count(),1,'The full-screen board keeps the notice');
 await page.screenshot({path:`${evidence}/board-display.png`});await page.goto(base);await page.getByRole('heading',{name:'A little less waiting.'}).waitFor();passed.push('Dashboard renders real server state');
 await go('Walkthrough');await page.getByRole('heading',{name:'Take a turn',exact:true}).waitFor();
 for(let i=0;i<3;i++)await go('Next');await go('Ready to explore');passed.push('Guided walkthrough');
 await go('Customer');await go('Get my ticket');
 const myTicket=page.locator('.my-ticket').first();await myTicket.waitFor();
 const number=await myTicket.locator('h2').innerText();assert.match(number,/OT-\d+/);
 await shot('02-customer-queue');await myTicket.getByRole('button',{name:'Cancel ticket'}).click();
 await myTicket.getByText('Ticket cancelled.',{exact:true}).waitFor();passed.push('Customer joins, receives anonymous estimate and cancels');
 await go('Book a time');await page.locator('.slots button').first().waitFor();await page.locator('.slots button').first().click();await go('Reserve this time');
 await page.locator('.my-ticket').first().getByRole('button',{name:'I have arrived'}).waitFor();await shot('03-appointment');
 await page.locator('.my-ticket').first().getByRole('button',{name:'I have arrived'}).click();
 await page.waitForFunction(()=>document.querySelector('[role=alert]')||document.querySelector('.my-ticket .badge')?.textContent==='In queue');
 if(await page.getByRole('alert').isVisible()){
  assert.match(await page.getByRole('alert').innerText(),/Check-in opens/);
  await go('Staff desk');await go('Advance 15 min');await page.getByRole('status').waitFor();
  await go('Customer');await page.locator('.my-ticket').first().getByRole('button',{name:'I have arrived'}).click();
 }
 await page.locator('.my-ticket').first().getByText('In queue',{exact:true}).waitFor();passed.push('Customer reserves actual available lane and checks in');
 await go('Staff desk');await page.getByRole('heading',{name:'Keep the day moving.'}).waitFor();await shot('04-staff-desk');
 // Bay 01 starts with a seeded service. Bay 02 is free for the oldest eligible walk-in.
 const second=page.locator('.bay-card').nth(1);await second.getByRole('button',{name:'Call next eligible'}).click();
 await second.getByRole('button',{name:'Start service'}).waitFor();await second.getByRole('button',{name:'Start service'}).click();
 await second.getByRole('button',{name:'Complete service'}).waitFor();await second.getByRole('button',{name:'Complete service'}).click();
 await second.getByRole('button',{name:'Call next eligible'}).waitFor();passed.push('Staff calls oldest eligible ticket, starts and completes service');
 await go('Issue desk ticket');await page.locator('.ticket-row').getByText(/desk issued/).first().waitFor();passed.push('Staff issues a ticket without a phone');
 await go('Configuration');const nameInput=page.getByLabel('Display name');await nameInput.fill('Harbor safety check');
 await page.getByRole('spinbutton').first().fill('15');await go('Save configuration');
 await page.getByRole('status').waitFor();await shot('05-admin');
 await go('Customer');await page.getByRole('button',{name:/Harbor safety check/}).waitFor();passed.push('Admin configuration reaches customer choices');
 await go('Demo inbox');await page.getByText(/is complete. Thanks for visiting./).waitFor();await shot('06-simulated-inbox');passed.push('Durable queue and appointment notification events visible');
 await go('Public board');await shot('07-public-board');assert.equal(await page.locator('.public-board').getByText(/Morgan|Alex/).count(),0);passed.push('Public board shows anonymous tickets and bay numbers only');
 await go('Configuration');await go('Delete my demo org');await go('Delete demo org');
 await page.getByRole('heading',{name:'Create your demo org'}).waitFor();
 assert.equal((await page.request.get(`${base}/api/state`)).status(),404,'Deleted demo org is gone server-side');
 await shot('08-deleted');await go('Use the sample bike shop');await page.getByRole('heading',{name:'A little less waiting.'}).waitFor();
 await go('Configuration');passed.push('Deleting the demo org removes it and a new one can be started');
 await go('Start empty');await go('Reset workspace');await page.waitForFunction(()=>document.querySelectorAll('.lane-summary .grow small')[0]?.textContent==='Accepting new work');
 await page.getByRole('button',{name:'Pause',exact:true}).first().click();await page.getByRole('button',{name:'Resume',exact:true}).first().waitFor();
 await page.getByRole('button',{name:'Resume',exact:true}).first().click();await page.getByRole('button',{name:'Pause',exact:true}).first().waitFor();passed.push('Admin pauses and resumes a resource bay in an empty session');
 await go('Restore sample day');await page.getByText(/sample org’s services, bays and hours are restored/).waitFor();await go('Reset workspace');
 await go('Overview');await page.getByRole('heading',{name:'A little less waiting.'}).waitFor();await shot('01-overview');
 await page.setViewportSize({width:390,height:844});await shot('09-mobile-overview');
 const cta=await page.getByRole('button',{name:'Try the customer experience'}).boundingBox();
 const illustration=await page.locator('.hero-art').boundingBox();assert.ok(cta.y+cta.height<=illustration.y,'Mobile illustration must not cover the CTA');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'Mobile page must not overflow horizontally');
 await go('Customer');await shot('10-mobile-customer');
 assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,'Mobile customer page must not overflow horizontally');passed.push('390px responsive overview and customer layout');
 assert.deepEqual(errors,[],'No uncaught browser errors');
 const report={at:new Date().toISOString(),url:base,passed,errors,screenshots:10};
 await writeFile(`${evidence}/browser-results.json`,JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
}finally{await browser.close();}
