// Fictional, owned disposable API only. AX-tree checks are not actual screen-reader testing.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
const {base,fixture}=await browserFixture();
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;assert.ok(evidence);await mkdir(evidence,{recursive:true});
const browser=await launchBrowser();
const passed=[],failures=[],errors=[];let screenshots=0;
async function scenario(name,fn,options={}){
 if(process.env.OPENTURN_TEST_SCENARIO&&!new RegExp(process.env.OPENTURN_TEST_SCENARIO).test(name))return;
 const c=await browser.newContext({viewport:{width:1280,height:1000},...options}),p=await c.newPage();p.setDefaultTimeout(10000);
 p.on('pageerror',()=>errors.push(name));
 try{await fn(p);passed.push(name);}
 catch(e){failures.push({name,error:e.message.split('\n')[0],location:e.stack?.split('\n').find(x=>x.includes('workflow-browser.mjs:'))});}
 finally{await c.close();}
}
const demoHeaders={Origin:base,'x-openturn-demo':'local'};
// Each demo context is a new visitor: give it the seeded sample org unless it already has one.
async function sandbox(p,body={template:'sample',seed:true}){
 if(fixture.api.mode!=='demo'||(await (await p.request.get(base+'/api/sandbox')).json()).role==='owner')return;
 assert.equal((await p.request.post(base+'/api/sandboxes',{headers:demoHeaders,data:body})).status(),200);
}
async function ready(p){await sandbox(p);await p.goto(base);await p.getByRole('heading',{name:fixture.api.mode==='demo'?'A little less waiting.':'Staff sign in',exact:true}).waitFor();}
async function demoReset(p,seed=false){
 await sandbox(p);const r=await p.request.post(base+'/api/reset',{headers:{Origin:base,'x-openturn-demo':'local'},data:{seed}});
 assert.equal(r.status(),200);
}
async function command(p,value){
 const s=await (await p.request.get(base+'/api/state')).json();
 const r=await p.request.post(base+'/api/command',{headers:{Origin:base,'x-openturn-demo':'local','idempotency-key':crypto.randomUUID()},data:{command:value,version:s.version,session:s.session}});
 assert.equal(r.status(),200);return r.json();
}
async function guest(p){
 await p.goto(base+'/?guest='+fixture.publicEntries[0]);
 await p.getByRole('heading',{name:'Join or book',exact:true}).waitFor();
 await p.getByRole('button',{name:'Join now',exact:true}).click();
}
async function staff(p){
 await ready(p);await p.getByLabel('Email',{exact:true}).fill(fixture.staff.email);
 await p.getByLabel('Password',{exact:true}).fill(fixture.staff.password);
 await p.getByRole('button',{name:'Sign in',exact:true}).click();
 await p.getByRole('heading',{name:'Staff desk',exact:true}).waitFor();
}
async function contrast(p){
 const failures=await p.locator('main p,main label,main small,main .badge,.sidebar small,.nav-label,.nav,.live,.fiction,footer span,.step>span,.text-link,.slots small').evaluateAll(elements=>{
  const parse=s=>s.match(/[\d.]+/g)?.slice(0,3).map(Number)||[255,255,255];
  const light=rgb=>rgb.map(v=>v/255).map(v=>v<=.04045?v/12.92:((v+.055)/1.055)**2.4).reduce((sum,v,i)=>sum+v*[.2126,.7152,.0722][i],0);
  return elements.filter(e=>e.getClientRects().length&&e.textContent.trim()&&!e.closest('[aria-hidden="true"]')).flatMap(e=>{
   let parent=e,bg='rgba(0, 0, 0, 0)';
   while(parent){bg=getComputedStyle(parent).backgroundColor;if(bg!=='rgba(0, 0, 0, 0)'&&bg!=='transparent')break;parent=parent.parentElement;}
   const style=getComputedStyle(e),fg=light(parse(style.color)),back=light(parse(bg));
   const ratio=(Math.max(fg,back)+.05)/(Math.min(fg,back)+.05);
   const large=parseFloat(style.fontSize)>=24||(parseFloat(style.fontSize)>=18.66&&Number(style.fontWeight)>=700);
   return ratio+.01<(large?3:4.5)?[{tag:e.tagName,classes:e.className,parent:e.parentElement?.className,color:style.color,background:bg,ratio:Number(ratio.toFixed(2))}]:[];
  });
 });
 assert.deepEqual(failures,[],'Rendered text contrast failures '+JSON.stringify(failures));
}
try{
 if(fixture.api.mode==='demo'){
  await scenario('Walkthrough has named modal semantics, traps keyboard focus, closes with Escape and restores focus',async p=>{
   await ready(p);const trigger=p.getByRole('button',{name:'Walkthrough',exact:true});await trigger.click();
   const dialog=p.getByRole('dialog',{name:'Take a turn',exact:true});await dialog.waitFor();
   for(let i=0;i<8;i++){await p.keyboard.press('Tab');assert.ok(await dialog.evaluate(e=>e.contains(document.activeElement)));}
   for(let i=0;i<8;i++){await p.keyboard.press('Shift+Tab');assert.ok(await dialog.evaluate(e=>e.contains(document.activeElement)));}
   await p.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});assert.ok(await trigger.evaluate(e=>e===document.activeElement));
  });
  await scenario('Reset confirmation initially focuses the safe action and Escape preserves the workspace',async p=>{
   await ready(p);await p.getByRole('button',{name:'Configuration',exact:true}).click();
   const before=await (await p.request.get(base+'/api/state')).json();
   await p.getByRole('button',{name:'Start empty',exact:true}).click();
   const dialog=p.getByRole('dialog',{name:'Start a fresh session?',exact:true});await dialog.waitFor();
   assert.ok(await p.getByRole('button',{name:'Keep exploring',exact:true}).evaluate(e=>e===document.activeElement));
   await p.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
   assert.equal((await (await p.request.get(base+'/api/state')).json()).session,before.session);
  });
  await scenario('Reset failures stay inside the active modal and preserve the workspace',async p=>{
   await ready(p);await p.getByRole('button',{name:'Configuration',exact:true}).click();
   const before=await (await p.request.get(base+'/api/state')).json();
   await p.route('**/api/reset',route=>route.fulfill({status:503,json:{error:'Unavailable'}}));
   await p.getByRole('button',{name:'Start empty',exact:true}).click();
   const dialog=p.getByRole('dialog',{name:'Start a fresh session?',exact:true});await dialog.waitFor();
   await dialog.getByRole('button',{name:'Reset workspace',exact:true}).click();
   await dialog.getByRole('alert').filter({hasText:'Reset failed'}).waitFor();
   assert.ok(await dialog.evaluate(e=>e.contains(document.activeElement)));
   assert.equal((await (await p.request.get(base+'/api/state')).json()).session,before.session);
   await p.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  });
  await scenario('Skip link and view navigation provide logical keyboard focus',async p=>{
   await ready(p);await p.keyboard.press('Tab');
   assert.equal(await p.evaluate(()=>document.activeElement?.textContent),'Skip to main content');
   await p.keyboard.press('Enter');assert.ok(await p.locator('main').evaluate(e=>e===document.activeElement));
   await p.getByRole('button',{name:'Customer',exact:true}).click();
   await p.getByRole('heading',{name:'Your turn starts here.',exact:true}).waitFor();
   await p.waitForTimeout(100);assert.ok(await p.locator('main h1').evaluate(e=>e===document.activeElement));
  });
  await scenario('Closed and next-day states are honest while existing queue admission remains available',async p=>{
   await demoReset(p);
   // Open every day: with the default week, on a Friday the next opening falls after the 48-hour deletion.
   const hours=await (await p.request.get(base+'/api/state')).json();
   await command(p,{type:'calendar',calendar:{bookingDays:30,timeZone:'UTC',weekdays:[0,1,2,3,4,5,6],opening:hours.open*60,closing:hours.close*60,exceptions:[]}});
   for(let i=0;i<6;i++)await command(p,{type:'advance',minutes:120});
   await ready(p);await p.getByText('CURRENTLY CLOSED',{exact:true}).waitFor();
   await p.getByRole('button',{name:'Customer',exact:true}).click();
   await p.locator('.availability-note').filter({hasText:/Closed now\. Opens .+ UTC/}).waitFor();
   await p.locator('#join-note').filter({hasText:'Your ticket keeps your place'}).waitFor();
   await p.getByRole('button',{name:'Get my ticket',exact:false}).click();
   await p.locator('.my-ticket').first().waitFor();
   await p.getByText(/Start time is not guaranteed/).first().waitFor();
   await p.screenshot({path:evidence+'/closed-next-day.png',fullPage:true});screenshots++;
  });
  await scenario('Paused capacity explains unavailable estimates, preserves joins and disables dispatch with a reason',async p=>{
   await demoReset(p);
   for(const laneId of ['bay-1','bay-2'])await command(p,{type:'lane',laneId,staffed:false});
   await ready(p);await p.getByRole('button',{name:'Customer',exact:true}).click();
   await p.locator('.availability-note').filter({hasText:'All bays are paused'}).waitFor();
   await p.getByRole('button',{name:'Get my ticket',exact:false}).click();
   await p.locator('.my-ticket').first().waitFor();
   await p.getByText(/Estimate unavailable while no bay is staffed/).first().waitFor();
   await p.getByRole('button',{name:'Staff desk',exact:true}).click();
   const bay=p.getByRole('region',{name:'Bay 01 · Morgan',exact:true});
   assert.ok(await bay.getByRole('button',{name:/Call next eligible/}).isDisabled());
   await bay.getByText(/This bay is paused/).waitFor();
  });
  await scenario('Configuration still rejects changes that strand a booking and documents same-day local hours',async p=>{
   await demoReset(p,true);await ready(p);await p.getByRole('button',{name:'Configuration',exact:true}).click();
   await p.getByText(/Hours are in business time \(UTC\+0\) and must open and close on the same day/).waitFor();
   await p.getByLabel('Opens',{exact:true}).selectOption({label:'12:00 PM'});
   await p.getByRole('button',{name:/Save configuration/}).click();
   await p.getByRole('alert').filter({hasText:'Existing appointments'}).waitFor();
   assert.equal((await (await p.request.get(base+'/api/state')).json()).open,8);
   await p.getByText(/must open and close on the same day/).waitFor();
  });
  await scenario('Visitor creates a custom demo org that other browsers cannot see',async p=>{
   // A first visit is not an error: the create screen must not log failed API requests while it waits.
   const failed=[];p.on('response',r=>{if(r.url().startsWith(base+'/api/')&&r.status()>=400)failed.push(`${r.status()} ${r.url()}`);});
   await p.goto(base);await p.getByRole('heading',{name:'Create your demo org',exact:true}).waitFor();await contrast(p);
   await p.waitForResponse(r=>[base+'/api/sandbox',base+'/api/state'].includes(r.url()));// the next 3-second poll while the form is open
   await p.getByLabel('Organization name').fill('  ');await p.getByLabel('Service 1 name').fill('Check');await p.getByRole('button',{name:'Create my demo org'}).click();
   await p.getByRole('alert').filter({hasText:'Give your demo org a name.'}).waitFor();
   await p.getByLabel('Organization name').fill('Corner Clinic');
   // The browser runs in New York, so its named zone is the default and hours are shown in it.
   const offset=await p.evaluate(()=>-new Date().getTimezoneOffset());assert.ok([-300,-240].includes(offset),String(offset));
   assert.equal(await p.getByLabel('Time zone',{exact:true}).inputValue(),'America/New_York');
   await p.getByText(`Opening hours, dates and the demo clock use New York · UTC−${-offset/60}. This is your browser’s time zone.`,{exact:true}).waitFor();
   // Monday to Friday by default; this business also opens on Saturdays.
   const days=p.getByRole('group',{name:'Open on'});
   for(const [day,checked] of [['Monday',true],['Friday',true],['Saturday',false],['Sunday',false]])assert.equal(await days.getByLabel(day).isChecked(),checked,day);
   await days.getByLabel('Saturday').check();
   await p.getByText(/Estimated minutes: A rough guide, not a promise/).waitFor();
   await p.getByLabel('Opens',{exact:true}).selectOption({label:'1:00 PM'});await p.getByLabel('Closes',{exact:true}).selectOption({label:'1:00 PM'});
   await p.getByLabel('Service 1 name').fill('Consultation');
   await p.getByRole('button',{name:'Create my demo org'}).click();
   await p.getByRole('alert').filter({hasText:'Closing time must be after'}).waitFor();
   await p.getByLabel('Closes',{exact:true}).selectOption({label:'9:00 PM'});
   await p.getByRole('button',{name:'Add service',exact:true}).click();
   await p.getByLabel('Service 2 name').fill('Follow-up');
   // Clearing a number field leaves it empty (no stuck 0) so a new value can be typed straight in.
   const minutes=p.getByLabel('Estimated minutes').nth(1);await minutes.fill('');assert.equal(await minutes.inputValue(),'');
   await minutes.pressSequentially('10');assert.equal(await minutes.inputValue(),'10');
   await p.getByLabel('Bay 1 name').fill('Room 1');await p.getByRole('button',{name:'Add bay',exact:true}).click();
   await p.getByLabel('Bay 2 name').fill('Room 2');
   await p.getByRole('button',{name:'Create my demo org'}).click();
   await p.getByText('CORNER CLINIC · DEMO ORG',{exact:true}).waitFor();
   // A visitor's demo org runs on the shared demo server, so nothing calls it "local".
   assert.equal(await p.locator('aside.sidebar .brand .beta').innerText(),'DEMO');
   await p.locator('aside.sidebar').getByText('Your demo playground',{exact:true}).waitFor();
   await p.locator('.topbar .live').getByText('Live demo',{exact:true}).waitFor();
   assert.equal(await p.locator('.sidebar, .topbar, .fiction').getByText(/local/i).count(),0);
   assert.deepEqual(failed,[]);
   const s=await (await p.request.get(base+'/api/state')).json();
   assert.deepEqual(s.services.map(x=>x.duration),[15,10]);
   assert.deepEqual([s.name,s.open,s.close,s.timeZone,s.tzOffset,s.services.map(x=>x.name),s.lanes.map(x=>x.name)],
    ['Corner Clinic',13,21,'America/New_York',0,['Consultation','Follow-up'],['Room 1','Room 2']]);
   assert.deepEqual([s.calendar.weekdays,s.calendar.opening,s.calendar.closing],[[0,1,2,3,4,5],13*60,21*60]);
   assert.equal(s.tickets.length,0);
   await p.getByRole('button',{name:'Customer',exact:true}).click();
   // The service link note describes the hosted demo honestly: no "local" or loopback wording.
   const link=p.locator('.note').filter({has:p.locator('a[href^="/?view=customer"]')});
   await link.getByText('Customer link',{exact:true}).waitFor();
   await link.getByText(/Your demo org belongs to this browser/).waitFor();
   assert.equal(await link.getByText(/local|loopback/i).count(),0);
   await p.getByRole('button',{name:/Follow-up/}).click();await p.getByRole('button',{name:/Get my ticket/}).click();
   await p.locator('.my-ticket').getByText('CORNER CLINIC',{exact:true}).waitFor();
   await p.getByRole('button',{name:'Book a time',exact:true}).click();
   const slot=await p.locator('.slots button').first().innerText(),first=(await (await p.request.get(base+'/api/slots?service=svc-2')).json()).slots[0].at;
   const local=new Date(first+offset*60000);
   assert.ok(slot.includes(`${local.getUTCHours()%12||12}:${String(local.getUTCMinutes()).padStart(2,'0')} ${local.getUTCHours()<12?'AM':'PM'}`),slot);
   // Local times carry the org's UTC±x label, never a bare "UTC" that would mislabel them.
   const zone=`UTC−${-offset/60}`,bare=/UTC(?![+−])/;
   for(const text of [await p.locator('.demo-clock').innerText(),await p.locator('.booking-panel .muted').first().innerText()])
    assert.ok(text.includes(zone)&&!bare.test(text),text);
   await p.screenshot({path:evidence+'/custom-org.png',fullPage:true});screenshots++;
   await p.getByRole('button',{name:'Open notification inbox'}).click();
   const inbox=await p.getByText(/SIMULATED INBOX/).first().innerText();assert.ok(inbox.includes(zone)&&!bare.test(inbox),inbox);
   const other=await browser.newContext();
   try{
    const q=await other.newPage();await q.goto(base);
    await q.getByRole('heading',{name:'Create your demo org',exact:true}).waitFor();
    assert.equal((await q.request.get(base+'/api/state')).status(),404);
   }finally{await other.close();}
  },{timezoneId:'America/New_York'});
  await scenario('Admin adds, turns off and removes services and bays in a demo org',async p=>{
   await sandbox(p,{config:{name:'Corner Clinic',open:9,close:17,
    services:[{id:'consult',name:'Consultation',description:'',duration:15,enabled:true}],
    resources:[{id:'room-1',name:'Room 1',staffed:true}]}});
   await p.goto(base);await p.getByRole('button',{name:'Configuration',exact:true}).click();
   const services=p.locator('section').filter({has:p.getByRole('heading',{name:'Services offered'})});
   assert.ok(await services.getByRole('button',{name:'Turn off'}).isDisabled(),'The last offered service stays on');
   for(const field of [services.getByLabel('Estimated minutes'),p.locator('.admin-grid form').first().getByLabel('Estimated minutes')]){
    await field.fill('');assert.equal(await field.inputValue(),'');await field.pressSequentially('20');assert.equal(await field.inputValue(),'20');
   }
   await p.getByLabel('New service name').fill('Walk-in check');await services.getByRole('button',{name:'Add service'}).click();
   await services.getByText('Walk-in check',{exact:true}).waitFor();
   await command(p,{type:'join',serviceId:'consult'});
   await p.reload();await services.getByText('Walk-in check',{exact:true}).waitFor();
   await services.getByRole('button',{name:'Remove Consultation'}).click();
   await p.getByRole('alert').filter({hasText:'Turn it off instead'}).waitFor();
   await services.getByRole('button',{name:'Turn off'}).first().click();
   await services.getByText(/Turned off/).waitFor();
   assert.ok(await services.getByRole('button',{name:'Remove Walk-in check'}).isDisabled(),'The last offered service stays');
   await p.getByLabel('New bay name').fill('Room 2');await p.getByRole('button',{name:'Add bay',exact:true}).click();
   await p.locator('.lane-summary').getByText('Room 2',{exact:true}).waitFor();
   await p.getByRole('button',{name:'Remove Room 2'}).click();
   await p.locator('.lane-summary').getByText('Room 2',{exact:true}).waitFor({state:'detached'});
   assert.ok(await p.getByRole('button',{name:'Remove Room 1'}).isDisabled(),'The last bay stays');
   const s=await (await p.request.get(base+'/api/state')).json();
   assert.deepEqual([s.services.map(x=>[x.name,x.enabled]),s.lanes.map(x=>x.name)],[[['Consultation',false],['Walk-in check',true]],['Room 1']]);
  });
  await scenario('Landing page explains OpenTurn and opens the demo',async p=>{
   await p.goto(base+'/welcome');
   await p.getByRole('heading',{level:1}).waitFor();await contrast(p);
   for(const name of ['Self-host, free','Hosted','Setup & support'])await p.getByRole('heading',{name,exact:true}).waitFor();
   const waitlist=p.getByRole('link',{name:'Join the hosted waitlist'}).first();
   assert.equal(await waitlist.getAttribute('href'),'#waitlist');
   const signup=p.locator('#waitlist form');
   assert.equal(await signup.getAttribute('action'),'/waitlist');
   for(const label of ['Email','Business name (optional)'])await signup.getByLabel(label,{exact:true}).waitFor();
   assert.ok(await signup.locator('input[name=consent]').evaluate(e=>e.required),'Consent is required');
   await p.setViewportSize({width:320,height:800});
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
   await p.screenshot({path:evidence+'/landing-320.png',fullPage:true});screenshots++;
   await p.setViewportSize({width:1280,height:900});
   await p.getByRole('link',{name:'Try the demo'}).first().click();
   await p.waitForURL(base+'/');
   await p.getByRole('heading',{name:fixture.api.mode==='demo'?/Create your demo org|A little less waiting\./:'Staff sign in'}).first().waitFor();
  });
  await scenario('Feature walkthroughs step through captioned scenes, replay, create nothing and open their view',async p=>{
   await ready(p);
   const before=await (await p.request.get(base+'/api/state')).json();
   const tours=[['Join the queue','Your turn starts here.'],['Book an appointment','Your turn starts here.'],['Move or change a booking','Your turn starts here.'],
    ['Call and serve','Keep the day moving.'],['Shared bays','Keep the day moving.'],['Public board','You’re in the right place.'],['Set up your org','Set your own rhythm.']];
   // Exact copy for the tours that explain moving a ticket and org setup, so the captions cannot drift from the app.
   const captions={'Move or change a booking':[
    'A customer waiting in the queue sees “Book a time instead” on their ticket.',
    'They pick a slot and tap “Move OT-105 to this time”.',
    'The ticket keeps its number, OT-105, and turns Booked.',
    '“Change time” moves it again. It still keeps the same number.',
    'Booking a service they already have a ticket for asks first. They can move that ticket, book a separate visit with a new number, or cancel.'],
    'Set up your org':[
    'In Admin, pick a service and set its “Estimated minutes”. It is a rough guide, not a promise.',
    'OpenTurn uses it to plan bookings and estimate waits. Existing tickets keep their original duration.',
    'Choose your opening days and when you open and close. Monday to Friday is the default; Saturday, Sunday or every day work too.',
    'Pick your time zone, or use your browser’s, then tap “Save time zone”. Daylight saving changes are followed.',
    'Opening hours keep their local clock times. A change that would move a booking outside them is refused.']};
   assert.equal(await p.locator('.tour-card').count(),tours.length);
   for(const [title,heading] of tours){
    await p.getByRole('button',{name:'Overview',exact:true}).click();
    const card=p.locator('.tour-card').filter({hasText:title});await card.click();
    const dialog=p.getByRole('dialog',{name:title,exact:true});await dialog.waitFor();
    // Autoplay is on by default; pausing gives the visitor control of the pace.
    const pause=dialog.getByRole('button',{name:'Pause',exact:true});assert.equal(await pause.getAttribute('aria-pressed'),'true');await pause.click();
    const caption=dialog.locator('#tour-caption'),seen=new Set();
    assert.equal(await caption.getAttribute('aria-live'),'polite');
    assert.ok(await dialog.getByRole('button',{name:'Back',exact:true}).isDisabled());
    for(let step=1;step<=5;step++){
     const text=await caption.innerText();assert.ok(text.startsWith(`Step ${step} of 5.`),text);seen.add(text);
     if(captions[title])assert.equal(text,`Step ${step} of 5. ${captions[title][step-1]}`);
     assert.equal(await dialog.locator('.tour-stage').getAttribute('aria-hidden'),'true');
     if(step<5)await dialog.getByRole('button',{name:'Next',exact:true}).click();
    }
    assert.equal(seen.size,5,'every step needs its own caption');
    assert.ok(await dialog.getByRole('button',{name:'Next',exact:true}).isDisabled());
    await dialog.getByRole('button',{name:'Replay',exact:true}).click();
    await caption.getByText('Step 1 of 5.').waitFor();await dialog.getByRole('button',{name:'Pause',exact:true}).waitFor();
    for(let i=0;i<8;i++){await p.keyboard.press('Tab');assert.ok(await dialog.evaluate(e=>e.contains(document.activeElement)));}
    await contrast(p);
    if(title==='Join the queue'){await p.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});assert.ok(await card.evaluate(e=>e===document.activeElement));await card.click();await dialog.waitFor();}
    await dialog.getByRole('button',{name:'Try it yourself'}).click();await dialog.waitFor({state:'hidden'});
    await p.getByRole('heading',{name:heading,exact:true}).waitFor();
    if(heading==='Your turn starts here.')assert.equal(await p.locator('.segmented button.selected').innerText(),title==='Book an appointment'?'Book a time':'Join the queue');
   }
   const after=await (await p.request.get(base+'/api/state')).json();
   assert.deepEqual([after.version,after.tickets.length,after.events.length],[before.version,before.tickets.length,before.events.length],'walkthroughs are illustrations only');
  });
  await scenario('Start page shows the walkthroughs to a new visitor, honours reduced motion and opens the sample shop',async p=>{
   const failed=[];p.on('response',r=>{if(r.url().startsWith(base+'/api/')&&r.status()>=400)failed.push(`${r.status()} ${r.url()}`);});
   await p.goto(base);await p.getByRole('heading',{name:'Try the OpenTurn demo',level:1,exact:true}).waitFor();
   assert.equal(await p.locator('h1').count(),1);
   await p.getByRole('heading',{name:'Create your demo org',level:2,exact:true}).waitFor();
   assert.equal(await p.locator('.tour-card').count(),7);await contrast(p);
   await p.getByRole('link',{name:'About OpenTurn',exact:true}).waitFor();
   // The privacy notice is one click from the demo, and it is served (public, like the welcome page).
   assert.equal(await p.getByRole('navigation',{name:'Page'}).getByRole('link',{name:'Privacy',exact:true}).getAttribute('href'),'/privacy');
   assert.equal((await p.request.get(base+'/privacy')).status(),200);
   await p.locator('.tour-card').filter({hasText:'Book an appointment'}).click();
   const dialog=p.getByRole('dialog',{name:'Book an appointment',exact:true});await dialog.waitFor();
   // With reduced motion nothing plays by itself: the visitor steps through, or presses Play.
   await dialog.getByRole('button',{name:'Play',exact:true}).waitFor();await p.waitForTimeout(4500);
   await dialog.locator('#tour-caption').getByText('Step 1 of 5.').waitFor();
   assert.equal(await dialog.locator('.tour-pane').first().evaluate(e=>getComputedStyle(e).animationName),'none');
   await dialog.getByRole('button',{name:'Next',exact:true}).click();await dialog.locator('#tour-caption').getByText('Step 2 of 5.').waitFor();
   assert.equal((await (await p.request.get(base+'/api/sandbox')).json()).role,'none','watching creates no demo org');
   assert.deepEqual(failed,[]);
   await p.setViewportSize({width:320,height:800});
   assert.equal(await p.evaluate(()=>{const d=document.querySelector('dialog');return d.scrollWidth>d.clientWidth||document.documentElement.scrollWidth>innerWidth;}),false);
   await p.screenshot({path:evidence+'/walkthrough-320.png'});screenshots++;
   await p.setViewportSize({width:1280,height:1000});
   await dialog.getByRole('button',{name:'Try it in the sample shop'}).click();
   await p.getByRole('heading',{name:'Your turn starts here.',exact:true}).waitFor();
   assert.equal(await p.locator('.segmented button.selected').innerText(),'Book a time');
   const s=await (await p.request.get(base+'/api/state')).json();assert.equal(s.template,'sample');
  },{reducedMotion:'reduce'});
  await scenario('Customer moves a queued ticket to a booked time and changes it, keeping its number',async p=>{
   await sandbox(p,{config:{name:'Corner Clinic',open:0,close:24,tzOffset:0,
    services:[{id:'consult',name:'Consultation',description:'',duration:30,enabled:true}],
    resources:[{id:'room-1',name:'Room 1',staffed:true}]}});
   const state=async()=>(await p.request.get(base+'/api/state')).json();
   await p.goto(base+'/?view=customer');await p.getByRole('button',{name:/Get my ticket/}).click();
   const [queued]=(await state()).tickets;const number=queued.number;
   await p.locator('.my-ticket').getByRole('heading',{name:number,exact:true}).waitFor();
   // Booking the same service while holding a ticket asks whether to move it or book a separate visit.
   await p.getByRole('button',{name:'Book a time',exact:true}).click();
   await p.locator('.slots button').first().click();await p.getByRole('button',{name:/Reserve this time/}).click();
   const clash=p.getByRole('alert').filter({hasText:`You already have ${number} for Consultation.`});await clash.waitFor();
   await clash.getByRole('button',{name:`Move ${number} to this time`}).click();
   await p.locator('.my-ticket .badge.booked').waitFor();
   let s=await state();assert.equal(s.tickets.length,1);
   assert.deepEqual([s.tickets[0].id,s.tickets[0].number,s.tickets[0].kind,s.tickets[0].status],[queued.id,number,'appointment','booked']);
   await p.locator('.my-ticket').getByText(/UTC\+0$/).waitFor();
   // A booked ticket can change its time and still keeps its number.
   const first=s.tickets[0].scheduledAt;
   await p.getByRole('button',{name:'Change time',exact:true}).click();
   await p.getByText(`Moving ${number} · keeps its ticket number`).waitFor();
   // Fifteen minutes later overlaps its own 30-minute booking, which must not hide that start.
   const later=new Date(first+15*60000),label=`${later.getUTCHours()%12||12}:${String(later.getUTCMinutes()).padStart(2,'0')} ${later.getUTCHours()<12?'AM':'PM'}`;
   const day=later.toLocaleDateString('en-US',{month:'short',day:'numeric',timeZone:'UTC'});
   await p.locator('.slots button').filter({hasText:`${day} · ${label}`}).first().waitFor();
   await p.locator('.slots button').nth(4).click();await p.getByRole('button',{name:`Move ${number} to this time`}).click();
   await p.getByText(`Moving ${number} · keeps its ticket number`).waitFor({state:'hidden'});
   s=await state();assert.equal(s.tickets.length,1);assert.equal(s.tickets[0].number,number);assert.notEqual(s.tickets[0].scheduledAt,first);
   // Choosing a separate visit issues a new ticket, as before.
   await p.locator('.slots button').first().click();await p.getByRole('button',{name:/Reserve this time/}).click();
   await clash.getByRole('button',{name:'Book a separate visit'}).click();
   await p.locator('.my-ticket').nth(1).waitFor();
   s=await state();assert.equal(s.tickets.length,2);assert.notEqual(s.tickets[1].number,number);
  });
  await scenario('Admin changes the demo org time zone unless it would strand a booking',async p=>{
   await sandbox(p,{config:{name:'Corner Clinic',open:9,close:17,timeZone:'UTC',
    services:[{id:'consult',name:'Consultation',description:'',duration:15,enabled:true}],
    resources:[{id:'room-1',name:'Room 1',staffed:true}]}});
   const offset=await p.evaluate(()=>-new Date().getTimezoneOffset()),label=`New York · UTC−${-offset/60}`;
   const slot=(await (await p.request.get(base+'/api/slots?service=consult')).json()).slots[0];
   const booked=await command(p,{type:'book',serviceId:'consult',laneId:slot.laneId,at:slot.at});
   await p.goto(base);await p.getByRole('button',{name:'Configuration',exact:true}).click();
   await p.getByText(/Shop hours in business time \(UTC\+0\)/).waitFor();
   // The zone is chosen in the Business calendar card, beside the opening days and hours.
   const zone=p.locator('.business-calendar-settings').getByLabel('Time zone',{exact:true});assert.equal(await zone.inputValue(),'UTC');
   // Auckland is 13 hours ahead in its summer, which moves every 9-to-5 booking outside the shifted hours.
   await zone.selectOption('Pacific/Auckland');await p.getByRole('button',{name:'Save time zone'}).click();
   await p.getByRole('alert').filter({hasText:'Existing appointments'}).waitFor();
   assert.equal((await (await p.request.get(base+'/api/state')).json()).timeZone,'UTC');
   const t=(await (await p.request.get(base+'/api/state')).json()).tickets.find(x=>x.id===booked.ticketId);
   await command(p,{type:'cancel',ticketId:t.id,ticketVersion:t.version});
   await p.reload();await p.getByText(/Shop hours in business time \(UTC\+0\)/).waitFor();
   await p.getByRole('button',{name:`Use my browser's time zone (${label})`}).click();
   assert.equal(await zone.inputValue(),'America/New_York');
   await p.getByRole('button',{name:'Save time zone'}).click();
   await p.getByText(new RegExp(`Shop hours in business time \\(${label}\\)`)).waitFor();
   const s=await (await p.request.get(base+'/api/state')).json();
   assert.deepEqual([s.timeZone,s.open,s.close],['America/New_York',9,17]);
  },{timezoneId:'America/New_York'});
  await scenario('Turned-off services cannot be chosen by customers and never blank the app',async p=>{
   const errors=[];p.on('pageerror',e=>errors.push(e.message));
   await sandbox(p,{config:{name:'Corner Clinic',open:9,close:17,
    services:[{id:'consult',name:'Consultation',description:'',duration:15,enabled:true},
              {id:'review',name:'Review',description:'',duration:10,enabled:true}],
    resources:[{id:'room-1',name:'Room 1',staffed:true}]}});
   await p.goto(base+'/?view=customer');await p.getByRole('button',{name:/Consultation/}).click();
   await p.getByRole('button',{name:'Configuration',exact:true}).click();
   const services=p.locator('section').filter({has:p.getByRole('heading',{name:'Services offered'})});
   await services.getByRole('button',{name:'Turn off'}).first().click();await services.getByText(/Turned off/).waitFor();
   // The admin form may still select the turned-off service for editing.
   await p.locator('.admin-grid form select').first().selectOption('consult');
   await p.getByRole('button',{name:'Customer',exact:true}).click();
   await p.getByRole('button',{name:'Book a time',exact:true}).click();
   await p.locator('.slots button').first().waitFor();
   assert.equal(await p.locator('.service-choice').count(),1);
   assert.match(await p.locator('.service-choice.selected').innerText(),/Review/);
   await p.getByRole('button',{name:'Join the queue',exact:true}).click();
   await p.getByRole('button',{name:/Get my ticket/}).click();await p.locator('.my-ticket').first().waitFor();
   assert.equal((await (await p.request.get(base+'/api/state')).json()).tickets[0].serviceId,'review');
   await p.goto(base+'/?view=customer&service=consult');await p.getByRole('button',{name:'Book a time',exact:true}).click();
   await p.locator('.slots button').first().waitFor();
   assert.deepEqual(errors,[]);
  });
  await scenario('Demo text contrast and 320px reflow remain usable',async p=>{
   await demoReset(p,true);await ready(p);await contrast(p);
   await p.setViewportSize({width:320,height:900});
   await p.getByRole('button',{name:'Customer',exact:true}).click();await contrast(p);
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
   await p.screenshot({path:evidence+'/customer-320.png',fullPage:true});screenshots++;
  });
 }else{
  for(const role of ['staff','guest'])for(const failure of role==='staff'?['http','network']:['http','network','catalog']){
   await scenario(role+' does not announce a fresh snapshot when post-command refresh fails: '+failure,async p=>{
    if(role==='staff')await staff(p);else await guest(p);
    let afterCommand=false,commands=0;
    const path=role==='staff'?'/api/command':'/guest/'+fixture.publicEntries[0]+'/command';
    await p.route('**'+path,async route=>{
     commands++;const response=await route.fetch();assert.equal(response.status(),200);afterCommand=true;
     await route.fulfill({response});
    });
    const refresh=role==='staff'?'/api/state':failure==='catalog'?'/public/'+fixture.publicEntries[0]+'/catalog':'/guest/'+fixture.publicEntries[0]+'/tickets';
    await p.route('**'+refresh,async route=>{
     if(!afterCommand)return route.continue();
     if(failure==='network')await route.abort('failed');else await route.fulfill({status:500,json:{error:'Unavailable'}});
    });
    await (role==='staff'?p.getByRole('button',{name:/^Issue .* ticket$/}).first():p.getByRole('button',{name:'Join queue',exact:true})).click();
    await p.getByRole('alert').filter({hasText:/unavailable|fetch/i}).waitFor();
    assert.equal(await p.getByRole('status').filter({hasText:'up to date'}).count(),0);
    if(failure==='catalog')await p.locator('.guest-ticket').first().waitFor();
    // The mutation was acknowledged; refresh failure must not create a second command/retry.
    assert.equal(await p.getByRole('button',{name:'Retry last request',exact:true}).count(),0);
    await p.unroute('**'+refresh);
    if(role==='staff')await p.getByRole('heading',{name:'Staff desk',exact:true}).waitFor({timeout:12000});
    else await p.locator('.guest-ticket').first().waitFor({timeout:12000});
    await p.getByRole('alert').filter({hasText:/unavailable|fetch/i}).waitFor({state:'hidden',timeout:12000});
    assert.equal(commands,1);
   });
  }
  await scenario('Guest cancellation still refreshes existing tickets when new entry is disabled',async p=>{
   await guest(p);await p.getByRole('button',{name:'Join queue',exact:true}).click();
   const ticket=p.locator('.guest-ticket').first();await ticket.waitFor();
   const entry=fixture.publicEntries[0];
   await p.route('**/public/'+entry+'/catalog',route=>route.fulfill({status:404,json:{error:'Entry unavailable'}}));
   await ticket.getByRole('button',{name:'Cancel ticket',exact:true}).click();
   await ticket.getByText('cancelled',{exact:false}).waitFor();
   await p.getByRole('status').filter({hasText:'Ticket request completed'}).waitFor();
   assert.equal(await p.getByRole('alert').count(),0);
   assert.equal(await p.getByRole('heading',{name:'Join or book',exact:true}).count(),0);
  });
  await scenario('Guest slot empty state belongs to the selected service and generation',async p=>{
   await guest(p);await p.getByRole('button',{name:'Book a visit',exact:true}).click();await p.locator('.guest-slots button').first().waitFor();
   let release;const held=new Promise(resolve=>{release=resolve;});
   await p.route('**/slots?service=tune',async route=>{await held;await route.fulfill({json:{slots:[]}});});
   try{
    await Promise.all([p.waitForRequest(r=>r.url().endsWith('/slots?service=tune')),p.getByRole('button',{name:/Cycle tune-up/}).click()]);
    assert.equal(await p.getByText(/No appointment fits/).count(),0);
    assert.equal(await p.locator('.guest-slots button').count(),0);
    assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isDisabled(),true);
   }finally{release();}
   await p.getByText(/No appointment fits/).waitFor();
   // A new catalog generation invalidates the previous empty result while slots reload.
   const entry=fixture.publicEntries[0];let releaseNext;const next=new Promise(resolve=>{releaseNext=resolve;});
   await p.unroute('**/slots?service=tune');
   await p.route('**/slots?service=tune',async route=>{await next;await route.fulfill({json:{slots:[]}});});
   await p.route('**/public/'+entry+'/catalog',async route=>{const r=await route.fetch(),b=await r.json();b.generation='fictional-generation-review';await route.fulfill({response:r,json:b});});
   try{await p.waitForRequest(r=>r.url().endsWith('/slots?service=tune'),{timeout:12000});await p.waitForTimeout(100);assert.equal(await p.getByText(/No appointment fits/).count(),0);}
   finally{releaseNext();}
   await p.getByText(/No appointment fits/).waitFor();
  });
  await scenario('Secure booking choices expose full dates and UTC instead of ambiguous time-only names',async p=>{
   await guest(p);await p.getByRole('button',{name:'Book a visit',exact:true}).click();const button=p.locator('.guest-slots button').first();await button.waitFor();
   assert.match(await button.getAttribute('aria-label'),/Guyana · UTC−4/);
   const localHour=Number((await button.innerText()).match(/\d{2}:/)[0].slice(0,2));
   await button.click();await p.getByLabel('Display times in').selectOption('utc');
   const utcHour=Number((await button.innerText()).match(/\d{2}:/)[0].slice(0,2));assert.equal((utcHour-localHour+24)%24,4);
   assert.equal(await button.getAttribute('aria-pressed'),'true','Changing time display must preserve the same selected appointment');
   assert.match(await button.getAttribute('aria-label'),/Select \d{1,2} [A-Za-z]+ \d{4},? \d{2}:\d{2} · UTC · Bay/);
   await button.click();assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isEnabled(),true);
   await button.focus();
   const next=p.waitForResponse(r=>r.url().includes('/public/')&&r.url().includes('/slots?'),{timeout:20000});
   await next;await p.waitForTimeout(150);
   assert.ok(await button.evaluate(e=>e===document.activeElement),'Refreshing an offer must preserve keyboard focus');
   assert.equal(await button.getAttribute('aria-pressed'),'true','Offer token rotation must retain the selected time');
   assert.equal(await p.getByRole('button',{name:'Book selected time',exact:true}).isEnabled(),true);
  },{timezoneId:'America/Guyana'});
  await scenario('Guest action removes its focused control, announces success and restores logical focus',async p=>{
   await guest(p);await p.getByRole('button',{name:'Join queue',exact:true}).focus();await p.keyboard.press('Space');
   const ticket=p.locator('.guest-ticket').first();await ticket.waitFor();
   await p.getByRole('status').filter({hasText:'Ticket request completed'}).waitFor();
   await p.evaluate(()=>{
    window.workflowStatusCleared=false;
    const observer=new MutationObserver(()=>{if(!document.querySelector('[role="status"]'))window.workflowStatusCleared=true;});
    observer.observe(document.querySelector('main'),{childList:true,subtree:true});
   });
   await ticket.getByRole('button',{name:'Cancel ticket',exact:true}).click();
   await ticket.getByText('cancelled',{exact:false}).waitFor();await p.waitForTimeout(100);
   assert.ok(await p.locator('main h1').evaluate(e=>e===document.activeElement));
   await p.getByRole('status').filter({hasText:'Ticket request completed'}).waitFor();
   assert.ok(await p.evaluate(()=>window.workflowStatusCleared),'Each user command must create a fresh status announcement');
  });
  await scenario('Guest action preserves a newer deliberate focus target while its refresh is pending',async p=>{
   await guest(p);await p.getByRole('button',{name:'Join queue',exact:true}).click();
   const ticket=p.locator('.guest-ticket').first();await ticket.waitFor();
   await p.getByRole('status').filter({hasText:'Ticket request completed'}).waitFor();
   let afterCommand=false,release;const held=new Promise(resolve=>{release=resolve;});
   const entry=fixture.publicEntries[0];
   await p.route('**/guest/'+entry+'/command',async route=>{const r=await route.fetch();assert.equal(r.status(),200);afterCommand=true;await route.fulfill({response:r});});
   await p.route('**/guest/'+entry+'/tickets',async route=>{if(afterCommand)await held;await route.continue();});
   try{
    const requested=p.waitForRequest(r=>r.url().endsWith('/guest/'+entry+'/tickets'));
    await ticket.getByRole('button',{name:'Cancel ticket',exact:true}).click();await requested;
    await p.getByRole('link',{name:'Staff sign in',exact:true}).focus();
   }finally{release();}
   await ticket.getByText('cancelled',{exact:false}).waitFor();await p.waitForTimeout(150);
   assert.ok(await p.getByRole('link',{name:'Staff sign in',exact:true}).evaluate(e=>e===document.activeElement));
  });
  await scenario('Guest unavailable estimates and paused warnings are explicit in server projections',async p=>{
   await guest(p);await p.getByRole('button',{name:'Join queue',exact:true}).click();await p.locator('.guest-ticket').first().waitFor();
   const entry=fixture.publicEntries[0];
   await p.route('**/guest/'+entry+'/tickets',async route=>{
    const r=await route.fetch(),b=await r.json();for(const t of b.tickets)t.estimate={minutes:null,uncertain:true,reason:'paused'};
    await route.fulfill({response:r,json:b});
   });
   await p.route('**/public/'+entry+'/catalog',async route=>{
    const r=await route.fetch(),b=await r.json();b.availability={state:'paused',nextOpeningAt:null};await route.fulfill({response:r,json:b});
   });
   await p.locator('.guest-availability').filter({hasText:'All bays are paused'}).waitFor({timeout:10000});
   await p.getByText(/Estimate unavailable while no bay is staffed/).waitFor();
  });
  await scenario('Guest arrival guidance explains the early window before authoritative check-in feedback',async p=>{
   await guest(p);await p.getByRole('button',{name:'Book a visit',exact:true}).click();const book=p.locator('.guest-slots button').last();await book.waitFor();await book.click();await p.getByRole('button',{name:'Book selected time',exact:true}).click();
   const ticket=p.locator('.guest-ticket').first();await ticket.waitFor();
   await ticket.getByText(/Check-in opens /).waitFor();
   await ticket.getByRole('button',{name:'Check in',exact:true}).click();
   await p.getByRole('alert').filter({hasText:'Check-in opens 15 minutes'}).waitFor();
  });
  await scenario('Staff dispatch explanations and status-specific arrival actions are available without polling focus theft',async p=>{
   await staff(p);
   const bay=p.getByRole('region',{name:'Bay 01 · Morgan',exact:true});
   await bay.getByText(/overruns keep the bay occupied/).waitFor();
   const booked=p.locator('.ticket-row').filter({hasText:'booked'}).first();
   await booked.getByText(/Check-in opens/).waitFor();
   await booked.getByText(/Staff no-show release opens/).waitFor();
   assert.ok(await booked.getByRole('button',{name:'Release no-show',exact:true}).isDisabled());
   const waiting=p.locator('.ticket-row').filter({hasText:'waiting'}).first();
   assert.equal(await waiting.getByRole('button',{name:'Release no-show',exact:true}).count(),0);
   const signOut=p.getByRole('button',{name:'Sign out',exact:true});await signOut.focus();await p.waitForTimeout(5500);
   assert.ok(await signOut.evaluate(e=>e===document.activeElement));
  });
  await scenario('Calling from a scrolled desk keeps the page where the staff member was',async p=>{
   await staff(p);
   const call=p.locator('button:enabled',{hasText:/Call next eligible/}).last();
   await call.scrollIntoViewIfNeeded();await call.focus();
   const before=await p.evaluate(()=>window.scrollY),calls=await p.locator('button:enabled',{hasText:/Call next eligible/}).count();
   assert.ok(before>150,'The desk must be scrolled for this check, was at '+before);
   // A slow device draws the answer some frames after it arrives; focus must still be put back then.
   const device=await p.context().newCDPSession(p);await device.send('Emulation.setCPUThrottlingRate',{rate:6});
   await call.press('Enter');
   await p.waitForFunction(n=>[...document.querySelectorAll('button:enabled')].filter(b=>/Call next eligible/.test(b.textContent)).length<n,calls);
   // The call removed the focused button: focus goes to the heading for screen readers, without moving the page.
   await p.waitForFunction(()=>document.activeElement?.tagName==='H1');
   await device.send('Emulation.setCPUThrottlingRate',{rate:1});
   const after=await p.evaluate(()=>window.scrollY);
   assert.ok(after>before-120,'The page jumped from '+before+' to '+after);
  },{viewport:{width:1280,height:420}});
  await scenario('Secure accessibility tree contains named controls and mobile text contrast/reflow passes',async p=>{
   await ready(p);await p.getByRole('heading',{name:'Staff sign in',exact:true}).waitFor();
   const cdp=await p.context().newCDPSession(p),tree=await cdp.send('Accessibility.getFullAXTree');
   const controls=tree.nodes.filter(n=>!n.ignored&&['button','textbox','link'].includes(n.role?.value));
   assert.ok(controls.length>=4);assert.ok(controls.every(n=>typeof n.name?.value==='string'&&n.name.value.trim()));
   await cdp.detach();await contrast(p);await guest(p);await p.setViewportSize({width:320,height:900});await contrast(p);
   assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
   await p.screenshot({path:evidence+'/guest-320.png',fullPage:true});screenshots++;
  });
 }
 const report={passed,failures,errors,screenshots,actualScreenReaderTested:false,representativeUsersTested:false};
 await writeFile(evidence+'/workflow-browser-results.json',JSON.stringify(report,null,2));console.log(JSON.stringify(report,null,2));
 assert.deepEqual(failures,[]);assert.deepEqual(errors,[]);
}finally{await browser.close();}
