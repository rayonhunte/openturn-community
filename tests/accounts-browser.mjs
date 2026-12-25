// Built-in accounts: from an operator's one-time link to a working administrator, with no outside service.
import {launchBrowser} from './browser-launch.mjs';
import {browserFixture} from './browser-fixture.mjs';
import assert from 'node:assert/strict';
import {mkdir,writeFile} from 'node:fs/promises';
import {createHmac} from 'node:crypto';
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
