import {limitedFetch as fetch} from './network';
import {useEffect,useRef,useState} from 'react';
import {staffMatch,type StaffSession} from './messages';
import {t} from './text';

type Member={id:string;email:string;role:'staff'|'admin';enabled:boolean;passwordSet:boolean;twoStep:boolean;self:boolean};
const roleName=(role:Member['role'])=>role==='admin'?t('team.role.admin'):t('team.role.staff');
const describe=(m:Member)=>[roleName(m.role),!m.enabled&&t('team.state.off'),m.enabled&&!m.passwordSet&&t('team.state.pending'),m.twoStep&&t('team.state.authenticator')].filter(Boolean).join(' · ');

// Built-in accounts only. Loaded when an administrator opens the tab; nothing here polls.
export function Team({session,onInvalid}:{session:StaffSession;onInvalid:()=>void}){
 const [team,setTeam]=useState<Member[]|null>(null),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
 const [link,setLink]=useState<{email:string;url:string}|null>(null),[email,setEmail]=useState(''),[role,setRole]=useState('staff');
 const [asking,setAsking]=useState<{member:Member;action:string;question:string;done:string}|null>(null);
 const active=useRef(true);
 async function call(body?:object){
  const r=await fetch('/api/team',body?{method:'POST',headers:{'Content-Type':'application/json','x-openturn-csrf':session.csrf},body:JSON.stringify(body)}:undefined);
  if(!active.current)return null;
  if(r.status===401||(r.ok&&!staffMatch(r,session))){onInvalid();return null;}
  const b=await r.json().catch(()=>({}));
  if(r.status===403){onInvalid();return null;}
  if(!r.ok)throw Error(b.error||(body?t('team.change.failed'):t('team.load.failed')));
  return active.current?b:null;
 }
 async function load(){const b=await call();if(b)setTeam(b.team);}
 async function run(fn:()=>Promise<void>){
  setBusy(true);setError('');setNotice('');
  try{await fn();}catch(e){if(active.current)setError(e instanceof TypeError?t('team.unreachable'):(e as Error).message);}
  finally{if(active.current)setBusy(false);}
 }
 const change=(body:object,person:string,done:string)=>run(async()=>{
  setLink(null);const b=await call(body);if(!b)return;
  if(b.link){setLink({email:person,url:b.link});if('email' in body)setEmail('');}
  setNotice(done);await load();
 });
 useEffect(()=>{active.current=true;void run(load);return()=>{active.current=false;};},[]);
 // The buttons just used are gone: keep the keyboard on the same person.
 const refocus=(id:string)=>requestAnimationFrame(()=>document.getElementById('member-'+id)?.focus());
 const ask=(member:Member,action:string,question:string,done:string)=>{setAsking({member,action,question,done});setNotice('');setError('');};
 return <section className="card"><h2>{t('team.title')}</h2><p>{t('team.intro')}</p>
 {error&&<p role="alert" className="note">{error}</p>}{notice&&<p role="status">{notice}</p>}
 {link&&<div className="note team-link"><p>{t('team.link.send.before')}<strong>{link.email}</strong>{t('team.link.send.after')}</p><label>{t('team.link.for',{email:link.email})}<input readOnly value={link.url} onFocus={e=>e.currentTarget.select()}/></label><button className="btn small" onClick={()=>setLink(null)}>{t('team.link.done')}</button></div>}
 {!team&&!error&&<p role="status">{t('team.loading')}</p>}
 {team&&<ul className="team-list">{team.map(m=><li key={m.id} id={'member-'+m.id} tabIndex={-1} aria-label={m.email}><div><strong>{m.email}</strong>{m.self&&t('team.you')}<small>{describe(m)}</small></div>
  {asking?.member.id===m.id?<div className="controls" role="group" aria-label={t('team.confirm')}><p>{asking.question}</p><button className="btn primary small" autoFocus disabled={busy} onClick={()=>{const a=asking;setAsking(null);refocus(m.id);void change(a.action==='role'?{action:'role',member:m.id,role:a.member.role==='staff'?'admin':'staff'}:{action:a.action,member:m.id},m.email,a.done);}}>{t('team.confirm.yes')}</button><button className="btn small" disabled={busy} onClick={()=>{setAsking(null);refocus(m.id);}}>{t('team.confirm.cancel')}</button></div>
  :!m.self&&<div className="controls">
   <button className="btn small" disabled={busy} onClick={()=>ask(m,'role',m.role==='staff'?t('team.promote.ask'):t('team.demote.ask'),m.role==='staff'?t('team.promote.done',{email:m.email}):t('team.demote.done',{email:m.email}))}>{m.role==='staff'?t('team.promote'):t('team.demote')}</button>
   {m.enabled&&<button className="btn small" disabled={busy} onClick={()=>ask(m,'reset-password',t('team.password.ask'),t('team.password.done'))}>{t('team.password')}</button>}
   {m.twoStep&&<button className="btn small" disabled={busy} onClick={()=>ask(m,'reset-two-step',t('team.authenticator.ask'),t('team.authenticator.done'))}>{t('team.authenticator')}</button>}
   <button className="btn small" disabled={busy} onClick={()=>m.enabled?ask(m,'disable',t('team.disable.ask'),t('team.disable.done',{email:m.email})):void change({action:'enable',member:m.id},m.email,t('team.enable.done',{email:m.email}))}>{m.enabled?t('team.disable'):t('team.enable')}</button></div>}</li>)}</ul>}
 <form onSubmit={e=>{e.preventDefault();void change({action:'add',email:email.trim(),role},email.trim(),t('team.add.done'));}}><h3>{t('team.add.title')}</h3>
  <label>{t('team.add.email')}<input type="email" autoComplete="off" required maxLength={254} value={email} onChange={e=>setEmail(e.target.value)}/></label>
  <label>{t('team.add.role')}<select value={role} onChange={e=>setRole(e.target.value)}><option value="staff">{t('team.role.staff')}</option><option value="admin">{t('team.role.admin')}</option></select></label>
  <button className="btn primary" disabled={busy}>{t('team.add.submit')}</button></form>
 <button className="btn" disabled={busy} onClick={()=>void run(load)}>{t('team.refresh')}</button></section>;
}
