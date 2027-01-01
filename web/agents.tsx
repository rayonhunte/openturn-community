import {limitedFetch as fetch} from './network';
import {useEffect,useRef,useState} from 'react';
import {staffMatch,type StaffSession} from './messages';
import {locale,t} from './text';

type Key={id:string;name:string;permissions:string[];state:'working'|'ended'|'stopped';createdAt:number;expiresAt:number;lastUsedAt:number|null;mine:boolean;app:boolean};
type Values=Record<string,unknown>;
type Change={at:number;key:string;action:string;before:Values|null;after:Values|null;who:'me'|'other'|'operator'};
type Agents={address:string;apps:boolean;keys:Key[];changes:Change[]};
export const DAYS=90;
const day=(at:number)=>new Date(at).toLocaleDateString(locale(),{dateStyle:'medium'});
const moment=(at:number)=>new Date(at).toLocaleString(locale(),{dateStyle:'medium',timeStyle:'short'});
// A date input speaks in the reader's own days.
export const dateValue=(ahead:number)=>{const d=new Date();d.setDate(d.getDate()+ahead);return [d.getFullYear(),d.getMonth()+1,d.getDate()].map(n=>String(n).padStart(2,'0')).join('-');};
export const endOf=(value:string)=>new Date(value+'T23:59:59').getTime();
const allowed=(permissions:unknown)=>{const has=(x:string)=>Array.isArray(permissions)&&permissions.includes(x);
 return has('manage')?has('staff')?t('agents.permission.all'):t('agents.permission.manage'):has('staff')?t('agents.permission.staff'):t('agents.permission.read');};
const describe=(k:Key)=>[k.app&&t('agents.app'),allowed(k.permissions),k.state==='stopped'?t('agents.stopped'):k.state==='ended'?t('agents.ended',{date:day(k.expiresAt)}):t('agents.ends',{date:day(k.expiresAt)}),
 k.lastUsedAt?t('agents.used',{date:moment(k.lastUsedAt)}):t('agents.unused'),k.mine?t('agents.mine'):t('agents.other')].filter(Boolean).join(' · ');
const WHAT={'key-created':'agents.record.created','key-cancelled':'agents.record.cancelled','app-connected':'agents.record.connected',
 'app-stopped':'agents.record.stopped','apps-on':'agents.record.apps.on','apps-off':'agents.record.apps.off'} as const;
const WHO={me:'agents.record.me',other:'agents.record.colleague',operator:'agents.record.operator'} as const;
// What an agent did with a key, rather than what was done to the key.
const DID={'service-added':'agents.record.service.added','service-changed':'agents.record.service.changed','service-removed':'agents.record.service.removed',
 'bay-added':'agents.record.bay.added','bay-changed':'agents.record.bay.changed','bay-removed':'agents.record.bay.removed','hours-changed':'agents.record.hours.changed',
 'staff-added':'agents.record.staff.added','staff-off':'agents.record.staff.off'} as const;
const FIELDS={name:'agents.field.name',description:'agents.field.description',minutes:'agents.field.minutes',offered:'agents.field.offered',open:'agents.field.open',
 openDays:'agents.field.days',opens:'agents.field.opens',closes:'agents.field.closes',changedDates:'agents.field.dates'} as const;
// 4 January 2021 was a Monday. The record keeps English day names, as agents send them.
const DAYNAMES=[0,1,2,3,4,5,6].map(n=>new Date(2021,0,4+n).toLocaleDateString('en-US',{weekday:'long'}));
const dayName=(name:string)=>new Date(2021,0,4+DAYNAMES.indexOf(name)).toLocaleDateString(locale(),{weekday:'short'});
const dated=(d:{date:string;closed:boolean;opens:string|null;closes:string|null;reason:string})=>
 (d.closed?t('agents.value.closed',{date:d.date}):`${d.date} ${d.opens}–${d.closes}`)+(d.reason?` (${d.reason})`:'');
function worded(field:string,value:unknown):string{
 if(typeof value==='boolean')return value?t('agents.value.yes'):t('agents.value.no');
 if(Array.isArray(value))return value.length?value.map(x=>field==='openDays'?dayName(x):dated(x)).join(', '):t('agents.value.none');
 return value===''||value==null?t('agents.value.none'):String(value);
}
function values(c:Change):string[]{
 const {before,after}=c;
 return (Object.keys(FIELDS) as (keyof typeof FIELDS)[]).filter(f=>f in (after??before??{})).flatMap(f=>{
  const field=t(FIELDS[f]);
  if(before&&after){const old=worded(f,before[f]),now=worded(f,after[f]);return old===now?[]:[t('agents.value.was',{field,old,new:now})];}
  return f==='name'?[]:[t('agents.value.is',{field,value:worded(f,(after??before)![f])})];
 });
}
function Entry({change:c}:{change:Change}){
 const did=c.action in DID,name=String((c.before??c.after)?.name??'');
 return <li><div>{did?t(DID[c.action as keyof typeof DID],{key:c.key,name}):c.action in WHAT?t(WHAT[c.action as keyof typeof WHAT],{name:c.key}):c.key}
  {['key-created','app-connected'].includes(c.action)&&<small>{allowed(c.after?.permissions)}</small>}
  {did&&values(c).map(line=><small key={line}>{line}</small>)}
  <small>{moment(c.at)} · {did?(c.who==='me'?t('agents.record.keymine'):t('agents.record.keyother')):c.action==='app-stopped'?t('agents.record.server'):t(WHO[c.who])}</small></div></li>;
}

// What a key or an app may do, with what that means. Staff accounts can be managed here only where they are built in,
// which is where the Team tab is.
export function Permission({value,team,onChange}:{value:string;team:boolean;onChange:(value:string)=>void}){
 const manages=value==='manage'||value==='all',staffs=value==='staff'||value==='all';
 return <><label>{t('agents.add.permission')}<select value={value} aria-describedby={[manages&&'agents-manage-note',staffs&&'agents-staff-note'].filter(Boolean).join(' ')||undefined} onChange={e=>onChange(e.target.value)}><option value="read">{t('agents.add.read')}</option><option value="manage">{t('agents.add.manage')}</option>{team&&<><option value="staff">{t('agents.add.staff')}</option><option value="all">{t('agents.add.all')}</option></>}</select></label>
  {manages&&<p className="mini-note" id="agents-manage-note">{t('agents.add.manage.note')}</p>}
  {staffs&&<p className="mini-note" id="agents-staff-note">{t('agents.add.staff.note')}</p>}</>;
}

// Loaded when an administrator opens the tab; nothing here polls.
export function Agents({session,team,onInvalid}:{session:StaffSession;team:boolean;onInvalid:()=>void}){
 const [agents,setAgents]=useState<Agents|null>(null),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
 const [secret,setSecret]=useState<{name:string;value:string}|null>(null),[copied,setCopied]=useState('');
 const [name,setName]=useState(''),[ends,setEnds]=useState(()=>dateValue(DAYS)),[permission,setPermission]=useState('read'),[asking,setAsking]=useState('');
 const active=useRef(true);
 async function call(body?:object){
  const r=await fetch('/api/agents',body?{method:'POST',headers:{'Content-Type':'application/json','x-openturn-csrf':session.csrf},body:JSON.stringify(body)}:undefined);
  if(!active.current)return null;
  if(r.status===401||(r.ok&&!staffMatch(r,session))){onInvalid();return null;}
  const b=await r.json().catch(()=>({}));
  if(r.status===403){onInvalid();return null;}
  if(!r.ok)throw Error(b.error||(body?t('agents.change.failed'):t('agents.load.failed')));
  return active.current?b:null;
 }
 async function load(){const b=await call();if(b)setAgents(b);}
 async function run(fn:()=>Promise<void>){
  setBusy(true);setError('');setNotice('');
  try{await fn();}catch(e){if(active.current)setError(e instanceof TypeError?t('agents.unreachable'):(e as Error).message);}
  finally{if(active.current)setBusy(false);}
 }
 useEffect(()=>{active.current=true;void run(load);return()=>{active.current=false;};},[]);
 // The new key's field is not on the page until React has drawn it, so wait for that rather than for a frame.
 useEffect(()=>{if(secret)document.getElementById('agent-secret')?.focus();},[secret]);
 const focus=(id:string)=>requestAnimationFrame(()=>document.getElementById(id)?.focus());
 const make=()=>run(async()=>{
  setSecret(null);setCopied('');
  const b=await call({action:'create',name:name.trim(),expiresAt:endOf(ends),permission});if(!b)return;
  setSecret({name:name.trim(),value:b.secret});setName('');setEnds(dateValue(DAYS));setPermission('read');setNotice(t('agents.add.done'));
  await load();
 });
 const cancel=(k:Key)=>run(async()=>{if(!await call({action:'cancel',key:k.id}))return;setNotice(t('agents.cancel.done',{name:k.name}));focus('agents-title');await load();});
 const apps=(allow:boolean)=>run(async()=>{if(!await call({action:'apps',allow}))return;setNotice(allow?t('agents.apps.allowed'):t('agents.apps.stopped'));focus('agents-title');await load();});
 const copy=()=>{
  const blocked=()=>setCopied(t('agents.secret.blocked'));
  if(!navigator.clipboard)blocked();else navigator.clipboard.writeText(secret!.value).then(()=>setCopied(t('agents.secret.copied')),blocked);
 };
 return <section className="card"><h2 id="agents-title" tabIndex={-1}>{t('agents.title')}</h2><p>{t('agents.intro')}</p>
 {error&&<p role="alert" className="note">{error}</p>}{notice&&<p role="status">{notice}</p>}
 {secret&&<div className="note team-link"><p>{t('agents.secret.note')}</p><label>{t('agents.secret.label',{name:secret.name})}<input id="agent-secret" readOnly value={secret.value} autoComplete="off" spellCheck={false} onFocus={e=>e.currentTarget.select()}/></label><p className="setup-copy"><button className="btn primary small" onClick={copy}>{t('agents.secret.copy')}</button><button className="btn small" onClick={()=>{setSecret(null);focus('agents-title');}}>{t('agents.secret.done')}</button><span aria-live="polite">{copied}</span></p></div>}
 {!agents&&!error&&<p role="status">{t('agents.loading')}</p>}
 {agents&&<>
  <label>{t('agents.address')}<input readOnly value={agents.address} aria-describedby="agents-address-note" onFocus={e=>e.currentTarget.select()}/></label><p className="mini-note" id="agents-address-note">{t('agents.address.note')}</p>
  {!agents.keys.length&&<p>{t('agents.none')}</p>}
  <ul className="team-list">{agents.keys.map(k=><li key={k.id} id={'agent-'+k.id} tabIndex={-1} aria-label={k.name}><div><strong>{k.name}</strong><small>{describe(k)}</small></div>
   {asking===k.id?<div className="controls" role="group" aria-label={t('agents.confirm')}><p>{t('agents.cancel.ask')}</p><button className="btn primary small" autoFocus disabled={busy} onClick={()=>{setAsking('');void cancel(k);}}>{t('agents.confirm.yes')}</button><button className="btn small" disabled={busy} onClick={()=>{setAsking('');focus('agent-'+k.id);}}>{t('agents.confirm.no')}</button></div>
   :<div className="controls"><button className="btn small" disabled={busy} onClick={()=>{setAsking(k.id);setNotice('');setError('');}}>{t('agents.cancel')}</button></div>}</li>)}</ul></>}
 <form onSubmit={e=>{e.preventDefault();void make();}}><h3>{t('agents.add.title')}</h3>
  <label>{t('agents.add.name')}<input autoComplete="off" required maxLength={60} value={name} onChange={e=>setName(e.target.value)}/></label>
  <Permission value={permission} team={team} onChange={setPermission}/>
  <label>{t('agents.add.ends')}<input type="date" required min={dateValue(1)} max={dateValue(365)} value={ends} onChange={e=>setEnds(e.target.value)}/></label>
  <button className="btn primary" disabled={busy||!name.trim()}>{t('agents.add.submit')}</button></form>
 {agents&&<><h3>{t('agents.apps.title')}</h3><p>{t('agents.apps.note')}</p><p>{agents.apps?t('agents.apps.on'):t('agents.apps.off')}</p>
  {asking==='apps'?<div className="controls" role="group" aria-label={t('agents.apps.stop')}><p>{t('agents.apps.stop.ask')}</p><button className="btn primary small" autoFocus disabled={busy} onClick={()=>{setAsking('');void apps(false);}}>{t('agents.apps.yes')}</button><button className="btn small" disabled={busy} onClick={()=>{setAsking('');focus('agents-apps');}}>{t('agents.apps.no')}</button></div>
  :<button className="btn" id="agents-apps" disabled={busy} onClick={()=>{if(agents.apps){setAsking('apps');setNotice('');setError('');}else void apps(true);}}>{agents.apps?t('agents.apps.stop'):t('agents.apps.allow')}</button>}</>}
 {agents&&<><h3>{t('agents.record.title')}</h3>{agents.changes.length?<ul className="team-list">{agents.changes.map((c,i)=><Entry key={c.at+'-'+i} change={c}/>)}</ul>:<p>{t('agents.record.none')}</p>}</>}
 <button className="btn" disabled={busy} onClick={()=>void run(load)}>{t('agents.refresh')}</button></section>;
}
