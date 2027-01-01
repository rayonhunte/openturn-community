// Built-in accounts: from an operator's one-time link to a working administrator, with no outside service.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHash,createHmac,randomBytes} from 'node:crypto';
import {createServer} from 'node:http';
const {base,fixture}=await browserFixture('secure');
const evidence=process.env.OPENTURN_TEST_EVIDENCE_DIR;assert.ok(evidence,'Explicit evidence directory required');
await mkdir(evidence,{recursive:true});
const {email,token}=fixture.invite,password='quiet harbour lantern 42',link=`${base}/#password=${token}`;
function totp(secret,ahead=0){let bits='';for(const char of secret)bits+='ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'.indexOf(char).toString(2).padStart(5,'0');const bytes=[];for(let i=0;i+8<=bits.length;i+=8)bytes.push(parseInt(bits.slice(i,i+8),2));const counter=Buffer.alloc(8);counter.writeBigUInt64BE(BigInt(Math.floor(Date.now()/30000)+ahead));const mac=createHmac('sha1',Buffer.from(bytes)).update(counter).digest(),offset=mac[mac.length-1]&15;return String((mac.readUInt32BE(offset)&0x7fffffff)%1000000).padStart(6,'0');}
const browser=await launchBrowser();
const errors=[],passed=[],urls=[];
const heading=(page,name)=>page.getByRole('heading',{name,exact:true}).waitFor();
async function fill(page,first,second){await page.getByLabel('New password',{exact:true}).fill(first);await page.getByLabel('Repeat new password',{exact:true}).fill(second);await page.getByRole('button',{name:'Save password',exact:true}).click();}
async function signIn(page){await heading(page,'Staff sign in');await page.getByLabel('Email',{exact:true}).fill(email);await page.getByLabel('Password',{exact:true}).fill(password);await page.getByRole('button',{name:'Sign in',exact:true}).click();}
async function verify(page,code){await page.getByLabel('Authenticator code').fill(code);await page.getByRole('button',{name:'Verify code',exact:true}).click();}
try{
 const context=await browser.newContext({viewport:{width:1280,height:900}}),page=await context.newPage();
 page.on('pageerror',e=>errors.push(e.message));page.on('request',r=>urls.push(r.url()+' '+(r.headers().referer??'')));
 await page.goto(link);await heading(page,'Choose your password');assert.equal(await page.getByText('OpenTurn by HunteInvest').count(),1);assert.equal(await page.getByRole('link',{name:'AGPL-3.0, no warranty',exact:true}).getAttribute('href'),'/license');
 assert.equal(page.url(),base+'/');
 await page.reload();await heading(page,'Staff sign in');
 await page.evaluate(hash=>{location.hash=hash;},`password=${token}`);await heading(page,'Choose your password');
 // Playwright includes the fragment in a navigation's own URL, so check what a server could see: path, query and referrer.
 assert.equal(page.url(),base+'/');assert.equal(urls.some(u=>u.replace(/#\S*/,'').includes(token)),false);
 passed.push('The link secret leaves the address bar, reaches no request address, and works pasted into an open tab');
 await fill(page,password,password+'!');await page.getByText('The two passwords do not match.',{exact:true}).waitFor();
 await fill(page,email,email);await page.getByText('Your password cannot be your email address.',{exact:true}).waitFor();
 await page.screenshot({path:`${evidence}/password-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.screenshot({path:`${evidence}/password-mobile.png`,fullPage:true});
 await fill(page,password,password);await page.getByText('Password saved. Sign in with your email and new password.',{exact:true}).waitFor();
 passed.push('Mismatched and unsafe passwords keep the link usable; a good one is saved; the phone layout fits');
 const late=await context.newPage();await late.goto(link);await heading(late,'Choose your password');await fill(late,password,password);
 await late.getByText('This link has expired or was already used.',{exact:false}).waitFor();
 await late.getByRole('button',{name:'Go to sign in',exact:true}).click();await heading(late,'Staff sign in');await late.close();
 passed.push('A used link explains itself and leads back to sign in');
 await signIn(page);await heading(page,'Verify your authenticator');await page.getByRole('button',{name:'Set up authenticator',exact:true}).click();
 const secret=(await page.locator('.setup-secret').innerText()).trim(),code=totp(secret);
 await verify(page,code);await heading(page,'Staff desk');
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await signIn(page);await heading(page,'Verify your authenticator');
 await verify(page,code);await page.getByRole('alert').waitFor();
 await verify(page,totp(secret,1));await heading(page,'Staff desk');
 assert.deepEqual(await page.evaluate(()=>Object.keys(localStorage)),[]);
 passed.push('The new administrator enrolls, signs in again, and cannot reuse a code');
 // The Team screen: add a colleague, let them in, then shut them out again.
 const colleague='colleague@example.test',their='another quiet harbour 77';
 await page.getByRole('button',{name:'Team',exact:true}).click();await heading(page,'Team');
 const me=page.getByRole('listitem',{name:email,exact:true});await me.waitFor();assert.equal(await me.getByRole('button').count(),0);
 await page.getByLabel('Their email',{exact:true}).fill(colleague);await page.getByRole('button',{name:'Add and get their link',exact:true}).click();
 const invite=await page.getByLabel(`Link for ${colleague}`,{exact:true}).inputValue();assert.ok(invite.startsWith(base+'/#password='));
 const row=page.getByRole('listitem',{name:colleague,exact:true});await row.getByText('has not chosen a password yet',{exact:false}).waitFor();
 await page.screenshot({path:`${evidence}/team-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.screenshot({path:`${evidence}/team-mobile.png`,fullPage:true});await page.setViewportSize({width:1280,height:900});
 const other=await browser.newContext(),theirs=await other.newPage();theirs.on('pageerror',e=>errors.push(e.message));
 await theirs.goto(invite);await heading(theirs,'Choose your password');await fill(theirs,their,their);await heading(theirs,'Staff sign in');
 const enter=async()=>{await theirs.getByLabel('Email',{exact:true}).fill(colleague);await theirs.getByLabel('Password',{exact:true}).fill(their);await theirs.getByRole('button',{name:'Sign in',exact:true}).click();};
 await enter();await heading(theirs,'Staff desk');assert.equal(await theirs.getByRole('button',{name:'Team',exact:true}).count(),0);
 await row.getByRole('button',{name:'Turn off',exact:true}).click();await row.getByRole('button',{name:'Cancel',exact:true}).click();
 const focused=()=>page.waitForFunction(name=>document.activeElement?.getAttribute('aria-label')===name,colleague);await focused();
 await row.getByRole('button',{name:'Turn off',exact:true}).click();await row.getByRole('button',{name:'Yes, continue',exact:true}).click();
 await page.getByText(`${colleague} can no longer sign in.`,{exact:true}).waitFor();await focused();
 assert.equal(await page.getByLabel(`Link for ${colleague}`,{exact:true}).count(),0);
 await theirs.reload();await heading(theirs,'Staff sign in');await enter();await theirs.getByRole('alert').waitFor();
 await row.getByRole('button',{name:'Turn on',exact:true}).click();await page.getByText(`${colleague} can sign in again.`,{exact:true}).waitFor();
 await enter();await heading(theirs,'Staff desk');await other.close();
 passed.push('An administrator adds a colleague from the Team screen, turns them off at once, and turns them back on');
 // An agent's key: made, shown once, used from outside the browser, and cancelled.
 await page.getByRole('button',{name:'Agents',exact:true}).click();await heading(page,'Agents');
 await page.getByText('No keys yet.',{exact:false}).waitFor();
 assert.equal(await page.getByLabel('Address for the agent (MCP over HTTP)',{exact:true}).inputValue(),base+'/mcp');
 const ask=key=>fetch(base+'/mcp',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+key},body:JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name:'open_bays'}})});
 assert.equal((await ask('openturn_key_'+'x'.repeat(43))).status,404);
 await page.getByLabel('Name, such as the agent that will use it',{exact:true}).fill('Front desk helper');
 await page.getByRole('button',{name:'Make key',exact:true}).click();
 const shown=page.getByLabel('Key for Front desk helper',{exact:true});await shown.waitFor();const agentKey=await shown.inputValue();
 await page.waitForFunction(()=>document.activeElement?.id==='agent-secret');
 const entry=page.getByRole('listitem',{name:'Front desk helper',exact:true});await entry.getByText('not used yet',{exact:false}).waitFor();
 await page.screenshot({path:`${evidence}/agents-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.screenshot({path:`${evidence}/agents-mobile.png`,fullPage:true});await page.setViewportSize({width:1280,height:900});
 const reply=await ask(agentKey);assert.equal(reply.status,200);assert.ok((await reply.json()).result.structuredContent.bays.length);
 await page.getByRole('button',{name:'Done',exact:true}).click();assert.equal(await shown.count(),0);
 await page.getByRole('button',{name:'Refresh keys',exact:true}).click();await entry.getByText('last used',{exact:false}).waitFor();
 assert.equal((await page.content()).includes(agentKey),false);
 await entry.getByRole('button',{name:'Cancel key',exact:true}).click();await entry.getByRole('button',{name:'Keep it',exact:true}).click();
 await page.waitForFunction(()=>document.activeElement?.getAttribute('aria-label')==='Front desk helper');
 await entry.getByRole('button',{name:'Cancel key',exact:true}).click();await entry.getByRole('button',{name:'Yes, cancel it',exact:true}).click();
 await page.getByText('Front desk helper was cancelled.',{exact:true}).waitFor();assert.equal((await ask(agentKey)).status,404);
 await page.getByText('Front desk helper was made',{exact:false}).waitFor();
 passed.push('An administrator makes a key for an agent, it reads the bays, and cancelling stops it at once');
 // A key that may change things: only when chosen, and what it changes is on record with the old and new values.
 const add=page.locator('form').filter({has:page.getByRole('heading',{name:'Make a key',exact:true})}),can=add.getByRole('combobox',{name:'What it can do'});
 assert.equal(await can.inputValue(),'read');await can.selectOption('manage');await add.getByText('Changes apply at once',{exact:false}).waitFor();
 await add.getByLabel('Name, such as the agent that will use it',{exact:true}).fill('Office helper');await add.getByRole('button',{name:'Make key',exact:true}).click();
 const second=page.getByLabel('Key for Office helper',{exact:true});await second.waitFor();const managing=await second.inputValue();assert.equal(await can.inputValue(),'read');
 await page.getByRole('button',{name:'Done',exact:true}).click();await page.getByRole('listitem',{name:'Office helper',exact:true}).getByText('Can read and change services, bays and hours',{exact:false}).waitFor();
 const use=async(name,args={})=>{const r=await fetch(base+'/mcp',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+managing},body:JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:args}})});const {result}=await r.json();assert.equal(result.isError,false,JSON.stringify(result));return result.structuredContent;};
 const settings=await use('business_settings'),service=settings.services[0],version=(await use('save_service',{settingsVersion:settings.settingsVersion,id:service.id,minutes:service.minutes+5})).settingsVersion;
 const hoursSet=await use('set_hours',{settingsVersion:version,openDays:[...settings.openDays,'Sunday'],changedDates:[...settings.changedDates,{date:'2099-12-25',closed:true,reason:'Christmas'}]});
 const extra=await use('save_bay',{settingsVersion:hoursSet.settingsVersion,name:'Bay by an agent'});
 await page.getByRole('button',{name:'Refresh keys',exact:true}).click();
 await page.getByText(`Office helper changed the service ${service.name}`,{exact:false}).waitFor();
 await page.getByText(`Minutes: ${service.minutes} → ${service.minutes+5}`,{exact:true}).waitFor();
 await page.getByText('2099-12-25 closed (Christmas)',{exact:false}).waitFor();await page.getByText('Office helper added the bay Bay by an agent',{exact:false}).waitFor();
 await page.screenshot({path:`${evidence}/agents-changes-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.screenshot({path:`${evidence}/agents-changes-mobile.png`,fullPage:true});await page.setViewportSize({width:1280,height:900});
 // Put things back as they were for the scenarios that follow.
 const undone=await use('remove_bay',{settingsVersion:extra.settingsVersion,id:extra.id}),again=await use('save_service',{settingsVersion:undone.settingsVersion,id:service.id,minutes:service.minutes});
 await use('set_hours',{settingsVersion:again.settingsVersion,openDays:settings.openDays,changedDates:settings.changedDates});
 const office=page.getByRole('listitem',{name:'Office helper',exact:true});await office.getByRole('button',{name:'Cancel key',exact:true}).click();await office.getByRole('button',{name:'Yes, cancel it',exact:true}).click();
 await page.getByText('Office helper was cancelled.',{exact:true}).waitFor();
 passed.push('A key made to manage changes a service, a bay and the hours, and the page shows the old and new values');
 // A key for staff: the agent adds someone, who waits for a link that only the Team page makes.
 await can.selectOption('staff');await add.getByText('cannot sign in until you make their password link',{exact:false}).waitFor();
 await add.getByLabel('Name, such as the agent that will use it',{exact:true}).fill('People helper');await add.getByRole('button',{name:'Make key',exact:true}).click();
 const third=page.getByLabel('Key for People helper',{exact:true});await third.waitFor();const staffKey=await third.inputValue();await page.getByRole('button',{name:'Done',exact:true}).click();
 const hire='hired-by-agent@example.test',people=async(name,args={})=>{const r=await fetch(base+'/mcp',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+staffKey},body:JSON.stringify({jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:args}})});const {result}=await r.json();assert.equal(result.isError,false,JSON.stringify(result));return result.structuredContent;};
 const hired=await people('add_staff',{email:hire});assert.deepEqual(Object.keys(hired).sort(),['changed','done','id']);
 await page.getByRole('button',{name:'Refresh keys',exact:true}).click();await page.getByText(`People helper added ${hire} to the staff`,{exact:false}).waitFor();
 await page.getByRole('button',{name:'Team',exact:true}).click();const newcomer=page.getByRole('listitem',{name:hire,exact:true});await newcomer.getByText('has not chosen a password yet',{exact:false}).waitFor();
 await newcomer.getByRole('button',{name:'New password link',exact:true}).click();await newcomer.getByRole('button',{name:'Yes, continue',exact:true}).click();
 assert.match(await page.getByLabel(`Link for ${hire}`,{exact:true}).inputValue(),/#password=/);
 await people('turn_off_staff',{id:hired.id});await page.getByRole('button',{name:'Agents',exact:true}).click();await page.getByText(`People helper turned off ${hire}`,{exact:false}).waitFor();
 await page.screenshot({path:`${evidence}/agents-staff-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.setViewportSize({width:1280,height:900});
 const helper=page.getByRole('listitem',{name:'People helper',exact:true});await helper.getByRole('button',{name:'Cancel key',exact:true}).click();await helper.getByRole('button',{name:'Yes, cancel it',exact:true}).click();
 await page.getByText('People helper was cancelled.',{exact:true}).waitFor();
 passed.push('A key made for staff adds someone who waits for a link from the Team page, and turns them off');
 // An app that signs in: it knows only the address, sends the administrator here, and waits on this device for the answer.
 await page.getByRole('button',{name:'Let apps connect',exact:true}).click();await page.getByText('Apps can now ask to connect.',{exact:true}).waitFor();
 let arrived;const landed=new Promise(done=>{arrived=done;}),listener=createServer((q,r)=>{if(q.url.startsWith('/callback'))arrived(new URL(q.url,'http://127.0.0.1').searchParams);r.setHeader('Content-Type','text/html');r.end('<title>App</title><h1>Back in the app</h1>');});
 await new Promise(done=>listener.listen(0,'127.0.0.1',done));const callback=`http://127.0.0.1:${listener.address().port}/callback`;
 const lost=await fetch(base+'/mcp',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});assert.equal(lost.status,401);
 const described=await (await fetch(lost.headers.get('www-authenticate').match(/resource_metadata="([^"]+)"/)[1])).json(),issuer=described.authorization_servers[0];
 const known=await (await fetch(issuer+'/.well-known/oauth-authorization-server')).json();
 const registered=await (await fetch(known.registration_endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({client_name:'Pocket assistant',redirect_uris:['http://127.0.0.1/callback']})})).json();
 const verifier=randomBytes(48).toString('base64url'),wants=new URL(known.authorization_endpoint);
 for(const [k,v] of Object.entries({response_type:'code',client_id:registered.client_id,redirect_uri:callback,state:'kept & returned',scope:'read',resource:described.resource,code_challenge_method:'S256',code_challenge:createHash('sha256').update(verifier).digest('base64url')}))wants.searchParams.set(k,v);
 const handset=await browser.newContext({viewport:{width:390,height:844}}),phone=await handset.newPage();
 await phone.goto(wants.href);await heading(phone,'Staff sign in');assert.equal(new URL(phone.url()).pathname,'/connect');await handset.close();
 // The administrator is already signed in in this browser, so the approval comes straight up.
 const approval=await context.newPage();await approval.setViewportSize({width:390,height:844});await approval.goto(wants.href);await heading(approval,'Connect an app');
 await approval.getByText('127.0.0.1',{exact:true}).waitFor();await approval.getByText('It calls itself “Pocket assistant”',{exact:false}).waitFor();
 await approval.screenshot({path:`${evidence}/connect-mobile.png`,fullPage:true});
 for(const width of [390,320]){await approval.setViewportSize({width,height:844});assert.equal(await approval.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 assert.equal(await approval.getByRole('combobox',{name:'What it can do'}).inputValue(),'read');
 await approval.getByRole('button',{name:'Connect this app',exact:true}).click();await approval.getByRole('heading',{name:'Back in the app',exact:true}).waitFor();await approval.close();
 const answered=await landed;assert.equal(answered.get('state'),'kept & returned');assert.equal(answered.get('iss'),known.issuer);
 const swap=fields=>fetch(known.token_endpoint,{method:'POST',body:new URLSearchParams({client_id:registered.client_id,resource:described.resource,...fields})}).then(r=>r.json());
 const first=await swap({grant_type:'authorization_code',code:answered.get('code'),redirect_uri:callback,code_verifier:verifier}),renewed=await swap({grant_type:'refresh_token',refresh_token:first.refresh_token});
 assert.equal((await ask(first.access_token)).status,200);assert.equal((await ask(renewed.access_token)).status,200);
 await page.getByRole('button',{name:'Refresh keys',exact:true}).click();const connected=page.getByRole('listitem',{name:'Pocket assistant (127.0.0.1)',exact:true});
 await connected.getByText('app that signed in',{exact:false}).waitFor();await page.screenshot({path:`${evidence}/connect-agents.png`,fullPage:true});
 await page.getByRole('button',{name:'Stop all apps',exact:true}).click();await page.getByRole('button',{name:'Yes, stop them',exact:true}).click();
 // The notice comes before the refreshed list, so wait for the app to leave it.
 await page.getByText('Every app that signed in was stopped.',{exact:true}).waitFor();await connected.waitFor({state:'detached'});assert.equal((await ask(renewed.access_token)).status,404);
 listener.close();
 passed.push('An app finds the sign-in, an administrator approves it on a phone screen, and stopping apps stops it at once');
 // The business's own name and colour lead; the product's notice stays.
 const title=()=>page.evaluate(()=>document.title),shade=()=>page.evaluate(()=>document.documentElement.style.getPropertyValue('--brand'));
 const business=(await page.locator('.secure-app > header > h1').innerText()).trim();
 assert.ok(business&&business!=='OpenTurn');assert.equal(await title(),business);assert.equal(await shade(),'');
 await page.getByRole('button',{name:'Configuration',exact:true}).click();await heading(page,'Name and colour');
 const card=page.locator('.brand-settings'),save=card.getByRole('button',{name:'Save name and colour',exact:true});
 // Buttons fade between colours, so wait for the one they settle on. A button under the pointer is darker, so move it off first.
 const painted=async colour=>{await page.mouse.move(0,0);await page.waitForFunction(c=>getComputedStyle(document.querySelector('.brand-settings .btn.primary')).backgroundColor===c,colour);};
 assert.equal(await card.getByLabel('Business name',{exact:true}).inputValue(),business);
 await card.getByLabel('Business name',{exact:true}).fill('Corner Barbers');
 await card.getByLabel('Colour',{exact:true}).fill('#ffcc00');
 await card.getByRole('alert').getByText('too light',{exact:false}).waitFor();assert.equal(await save.isDisabled(),true);
 await card.getByLabel('Colour',{exact:true}).fill('#7a1f3d');assert.equal(await card.getByRole('alert').count(),0);
 assert.equal(await card.locator('.brand-preview span').evaluate(e=>getComputedStyle(e).backgroundColor),'rgb(122, 31, 61)');
 await save.click();await page.getByText('Name and colour saved.',{exact:true}).waitFor();
 await page.waitForFunction(()=>document.querySelector('.secure-app > header > h1')?.textContent==='Corner Barbers');
 assert.equal(await title(),'Corner Barbers');assert.equal(await shade(),'#7a1f3d');
 assert.equal(await page.locator('meta[name="theme-color"]').getAttribute('content'),'#7a1f3d');
 await painted('rgb(122, 31, 61)');
 assert.equal(await page.locator('.secure-app > header').getByText('Powered by OpenTurn',{exact:true}).count(),1);
 assert.equal(await page.locator('.secure-app > header > p').innerText(),'Secure workspace');
 assert.equal(await page.getByText('OpenTurn by HunteInvest').count(),1);
 await page.screenshot({path:`${evidence}/brand-desktop.png`,fullPage:true});
 for(const width of [390,320]){await page.setViewportSize({width,height:844});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.setViewportSize({width:1280,height:900});
 // Customers see the same name and colour on the page the business publishes.
 await page.getByLabel('Enable customer join and booking',{exact:true}).check();await page.getByRole('button',{name:'Save public access',exact:true}).click();
 const published=page.locator('a[href^="/?guest="]');await published.waitFor();
 const customers=await browser.newContext(),theirPage=await customers.newPage();theirPage.on('pageerror',e=>errors.push(e.message));
 await theirPage.goto(base+await published.getAttribute('href'));
 await theirPage.locator('.guest-wordmark').getByText('Corner Barbers',{exact:true}).waitFor();
 assert.equal(await theirPage.evaluate(()=>document.title),'Corner Barbers');
 assert.equal(await theirPage.evaluate(()=>document.documentElement.style.getPropertyValue('--brand')),'#7a1f3d');
 assert.equal(await theirPage.getByText('Powered by OpenTurn',{exact:true}).count(),1);assert.equal(await theirPage.getByText('OpenTurn by HunteInvest').count(),1);
 await customers.close();
 // The default colour comes back on request, and the name stays.
 await card.getByRole('button',{name:'Use the default colour',exact:true}).click();await save.click();
 await page.waitForFunction(()=>document.documentElement.style.getPropertyValue('--brand')==='');
 await painted('rgb(28, 88, 71)');assert.equal(await title(),'Corner Barbers');
 // Signed out, the page shows what the install says about itself: its one business, or the product when it serves several.
 const own=(await (await page.request.get(base+'/api/config')).json()).brand;
 await page.getByRole('button',{name:'Sign out',exact:true}).click();await heading(page,'Staff sign in');
 assert.equal((await page.locator('.secure-app > header > h1').innerText()).trim(),own?.name??'OpenTurn');assert.equal(await title(),own?.name??'OpenTurn');
 passed.push('An administrator sets the business name and colour; staff and customer pages show them and keep the OpenTurn notice');
 assert.deepEqual(errors,[]);await context.close();
 await writeFile(`${evidence}/accounts-browser-results.json`,JSON.stringify({passed,errors,screenshots:5},null,2));console.log(JSON.stringify({passed,errors},null,2));
}finally{await browser.close();}
