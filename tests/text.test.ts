import {afterEach,expect,test} from 'bun:test';
import {readFileSync,readdirSync} from 'node:fs';
import ts from 'typescript';
import {faults,locale,plural,setLanguage,start,t} from '../web/text';
import {en} from '../web/text/en';
import {roleWord,statusWord} from '../web/workflow';

afterEach(()=>setLanguage('en'));

test('English is the built-in wording, with its parts filled in',()=>{
 expect(t('status.waiting')).toBe('In queue');
 expect(t('arrival.early',{time:'5 Jan 2026, 09:00 UTC'})).toBe('Check-in opens 5 Jan 2026, 09:00 UTC.');
 expect(t('booking.slot.select',{time:'09:00',bay:'Bay 1'})).toBe('Select 09:00 · Bay 1');
 expect(plural('guest.tickets.count',1)).toBe('1 ticket');
 expect(plural('guest.tickets.count',3)).toBe('3 tickets');
 expect([locale(),locale(true)]).toEqual(['en-GB','en-US']);
});

test('a translation replaces the wording it gives and English stands in for the rest',()=>{
 setLanguage('pl',{'status.waiting':'W kolejce','arrival.early':'Odprawa od {time}.',
  'guest.tickets.count.one':'{count} bilet','guest.tickets.count.few':'{count} bilety','guest.tickets.count.other':'{count} biletów'});
 expect(t('status.waiting')).toBe('W kolejce');
 expect(t('arrival.early',{time:'09:00'})).toBe('Odprawa od 09:00.');
 expect(t('status.booked')).toBe('Booked');
 // Polish has a form English lacks: 2 to 4 take "few".
 expect([1,3,5].map(count=>plural('guest.tickets.count',count))).toEqual(['1 bilet','3 bilety','5 biletów']);
 expect(locale()).toBe('pl');
 setLanguage('en');
 expect(t('status.waiting')).toBe('In queue');
});

test('a translation that names wording or parts no page has is refused whole',()=>{
 expect(faults({'status.waiting':'W kolejce','guest.tickets.count.few':'{count} bilety'})).toEqual([]);
 expect(faults({'status.missing':'x','arrival.early':'{when}','status.booked.few':'x'})).toEqual(
  ['status.missing: not wording a page uses','arrival.early: {when} is not a part of this wording','status.booked.few: not wording a page uses']);
 expect(()=>setLanguage('pl',{'status.waiting':'W kolejce','status.missing':'x'})).toThrow('status.missing');
 expect(t('status.waiting')).toBe('In queue');
 expect(()=>setLanguage('not a language')).toThrow();
 // A part the page would not fill, whatever it is spelt with, would be shown as it stands.
 expect(faults({'arrival.early':'{Time}','status.waiting':'{año}','status.booked':'{}'})).toEqual(
  ['arrival.early: {Time} is not a part of this wording','status.waiting: {año} is not a part of this wording','status.booked: {} is not a part of this wording']);
});

// The pages whose wording has been moved to the catalogue: everything a customer or a self-hosted business's
// staff can see. The demo's own desk, tours and start page (main.tsx, tour.tsx, start.tsx) are moved later.
const MOVED=['guest.tsx','guest-workspace.tsx','workflow.tsx','about.tsx','brand.tsx','network.ts','messages.tsx','business-calendar.tsx',
 'auth.tsx','team.tsx','agents.tsx','setup.tsx','sandbox.tsx'];
// The notice the license keeps unchanged in every language, a command to type, and names that are data, not wording.
const KEPT=new Set(['OpenTurn by HunteInvest ·','./openturn install','Tab','Universal','Zulu','Greenwich']);
const SILENT=new Set(['className','type','role','id','href','target','rel','key','autoComplete','htmlFor']);

function wording(file:string,only?:string[]):string[]{
 const source=ts.createSourceFile(file,readFileSync(new URL('../web/'+file,import.meta.url),'utf8'),ts.ScriptTarget.ES2022,true,file.endsWith('x')?ts.ScriptKind.TSX:ts.ScriptKind.TS);
 const found:string[]=[];
 const reads=(text:string)=>/\p{L}{2,}\s+\p{L}{2,}/u.test(text)||/^\p{Lu}\p{Ll}{2,}$/u.test(text.trim());
 const note=(text:string)=>{const shown=text.trim().replace(/\s+/g,' ');if(shown&&!KEPT.has(shown))found.push(file+': '+shown.slice(0,60));};
 const visit=(node:ts.Node)=>{
  if(ts.isImportDeclaration(node)||ts.isTypeNode(node))return;
  if(ts.isJsxAttribute(node)&&SILENT.has(node.name.getText()))return;
  if(ts.isJsxText(node)){if(/\p{L}/u.test(node.text))note(node.text);return;}
  if((ts.isStringLiteral(node)||ts.isNoSubstitutionTemplateLiteral(node)||ts.isTemplateHead(node)||ts.isTemplateMiddle(node)||ts.isTemplateTail(node))&&reads(node.text))note(node.text);
  ts.forEachChild(node,visit);
 };
 const named=(node:ts.Node)=>ts.isFunctionDeclaration(node)?[node.name?.text]:ts.isVariableStatement(node)?node.declarationList.declarations.map(d=>d.name.getText()):[];
 source.forEachChild(node=>{if(!only||named(node).some(name=>only.includes(name!)))visit(node);});
 return found;
}

test('the guard sees wording written into a page',()=>{
 // The demo's desk has not been moved: the guard must find its wording, in text, in a string and one word long.
 const demo=wording('main.tsx');
 expect(demo).toContain('main.tsx: Start fresh demo');
 expect(demo).toContain('main.tsx: Nothing is sent externally.');
 expect(demo.length).toBeGreaterThan(200);
 // Limited to named declarations, it reads those and nothing else.
 expect(wording('main.tsx',['SettingsForm']).length).toBeGreaterThan(0);
 expect(wording('main.tsx',['NoSuchName'])).toEqual([]);
});

test('customer and staff pages take all their wording from the catalogue',()=>{
 expect(MOVED.flatMap(file=>wording(file))).toEqual([]);
});

test('every piece of wording in the catalogue is used by a page',()=>{
 const pages=readdirSync(new URL('../web/',import.meta.url)).filter(name=>/\.tsx?$/.test(name)).map(name=>readFileSync(new URL('../web/'+name,import.meta.url),'utf8')).join('\n');
 const unused=Object.keys(en).filter(key=>!pages.includes("'"+key.replace(/\.(one|other)$/,'')+"'"));
 expect(unused).toEqual([]);
});

const answer=(body:unknown,ok=true)=>async()=>({ok,json:async()=>body}) as Response;

test('a page takes the language the server names and asks for its wording before it draws',async()=>{
 let asked=0;
 for(const language of ['en',''])await start(language,async()=>{asked++;return answer({})();});
 expect([asked,t('status.waiting'),locale()]).toEqual([0,'In queue','en-GB']);
 await start('es',answer({'status.waiting':'En espera'}));
 expect([t('status.waiting'),t('status.booked'),locale()]).toEqual(['En espera','Booked','es']);
});

test('a page whose translation cannot be loaded or does not fit stays in English',async()=>{
 const said=console.error,heard:unknown[]=[];console.error=(error:unknown)=>{heard.push(error);};
 try{
  await start('es',answer({'status.missing':'x'}));
  await start('es',answer({},false));
  await start('es',async()=>{throw Error('offline');});
 }finally{console.error=said;}
 expect([heard.length,t('status.waiting'),locale()]).toEqual([3,'In queue','en-GB']);
});

const shipped=readdirSync(new URL('../languages/',import.meta.url)).filter(name=>name.endsWith('.json'));
test('every shipped language fits the pages and leaves none of their wording in English',()=>{
 expect(shipped).toContain('es.json');
 const parts=(text:string)=>[...text.matchAll(/\{(\w+)\}/g)].map(match=>match[1]).sort().join();
 for(const name of shipped){
  const pages:Record<string,string>=JSON.parse(readFileSync(new URL('../languages/'+name,import.meta.url),'utf8')).pages;
  expect(faults(pages)).toEqual([]);
  expect(Object.keys(en).filter(key=>!(key in pages))).toEqual([]);
  expect(Object.entries(en).filter(([key,text])=>(text.trim()&&!pages[key].trim())||parts(text)!==parts(pages[key])||pages[key].includes('\u2014')).map(([key])=>key)).toEqual([]);
  setLanguage(name.slice(0,-5),pages);
 }
});

test('a status or role the server names is shown in the install language, and English keeps the server\'s word',()=>{
 expect([statusWord('waiting'),statusWord('cancelled'),roleWord('admin'),roleWord('staff'),t('page.skip')]).toEqual(['waiting','cancelled','admin','staff','Skip to main content']);
 expect([statusWord('later'),roleWord('owner')]).toEqual(['later','owner']);
 const pages=JSON.parse(readFileSync(new URL('../languages/es.json',import.meta.url),'utf8')).pages;
 setLanguage('es',pages);
 expect([statusWord('waiting'),roleWord('admin'),t('page.skip')]).toEqual(['en espera','administrador','Saltar al contenido principal']);
 // No page prints the server's own word for a status or a role (handing it on to a component is not printing it).
 const raw=readdirSync(new URL('../web/',import.meta.url)).filter(name=>name.endsWith('.tsx')&&!['main.tsx','tour.tsx','start.tsx'].includes(name))
  .flatMap(name=>[...readFileSync(new URL('../web/'+name,import.meta.url),'utf8').matchAll(/(?<!=)\{\s*\w+\.(status|role)\s*\}|status:ticket\.status\b|>Skip to main content</g)].map(match=>name+': '+match[0]));
 expect(raw).toEqual([]);
 expect(readFileSync(new URL('../web/main.tsx',import.meta.url),'utf8')).not.toContain('>Skip to main content<');
});

test('a page translation that drops, breaks or empties wording is refused, so the page stays in English',async()=>{
 expect(faults({'contact.current':'Correo de {number}'})).toEqual(['contact.current: {address} is left out']);
 expect(faults({'contact.label':'Correo para {number'})).toEqual(['contact.label: {number} is left out']);
 expect(faults({'contact.label':'Correo para {number}}'})).toEqual(['contact.label: a brace is left open or over']);
 expect(faults({'status.waiting':' '})).toEqual(['status.waiting: no wording']);
 // A count's own form may leave the number out: "one ticket".
 expect(faults({'guest.tickets.count.one':'un turno','guest.tickets.count.other':'{count} turnos'})).toEqual([]);
 const said=console.error;console.error=()=>{};
 try{await start('es',answer({'status.waiting':'En espera','contact.current':'Correo de {number}'}));}finally{console.error=said;}
 expect([t('status.waiting'),t('contact.current',{number:'OT-1',address:'a@b.co'}),locale()]).toEqual(['In queue',en['contact.current'].replace('{number}','OT-1').replace('{address}','a@b.co'),'en-GB']);
});

test('a page left in English says so, for a screen reader, and a translated page keeps its language',async()=>{
 const said=console.error,named:string[]=[];console.error=()=>{};
 try{
  await start('es',answer({'status.missing':'x'}),language=>{named.push(language);});
  await start('es',answer({},false),language=>{named.push(language);});
  await start('es',async()=>{throw Error('offline');},language=>{named.push(language);});
  expect(named).toEqual(['en','en','en']);
  await start('es',answer({'status.waiting':'En espera'}),language=>{named.push(language);});
  await start('en',answer({}),language=>{named.push(language);});
  expect(named).toEqual(['en','en','en']);
 }finally{console.error=said;}
});
