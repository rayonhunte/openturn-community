import {configuration} from './about';
import {DEFAULT_COLOR,Powered,readableWithWhite,setBrandInView,setInstallBrand,useBrand,type Brand} from './brand';
import {Team} from './team';
import {Agents} from './agents';
import {Connect,connecting} from './connect';
import {limitedFetch as fetch,poll,PacingError} from './network';
import {AvailabilityNotice,arrivalText,datedTime,keepActionFocus,roleWord,statusWord,type Availability} from './workflow';
import {useCallback,useEffect,useRef,useState,type ReactNode} from 'react';
import type {Command,State} from './types';
import './auth.css';
import {GuestApp,hasGuestRoute,PublicAccessSettings,TicketGuestPanel} from './guest';
import {CustomerMessages} from './messages';
import {qrPath} from './qr';
import {CalendarSettings} from './business-calendar';
import {locale,t} from './text';
import {AddBay,CEILING,MAX_LANES,MAX_SERVICES,ServicesCard} from './sandbox';

type Scope={tenant_id:string;workspace_id:string};
type Membership=Scope&{name:string;role:'staff'|'admin'};
const scopeKey=(scope:Scope|null|undefined)=>scope?scope.tenant_id+'/'+scope.workspace_id:'';
type Session={actor:string;role:'staff'|'admin'|null;scope:Scope|null;workspaces:Membership[];workspaceRequired:boolean;mfaRequired:boolean;factors:string[];team:boolean;agents:boolean;brand?:Brand|null;csrf:string;expiresAt:number;idleAt:number;serverNow:number;mfaExpiresAt:number|null;clientStart?:number};
type Snapshot=Omit<State,'receipts'>&{now:number;storage:string;availability:Availability;dispatch:Record<string,{ticketId:string|null;reason:string}>};
type Enrollment={factor:string;secret:string};
// A later rejection cannot disprove an earlier unacknowledged commit.
type Attempt={body:string;key:string;actor:string;csrf:string;generation:number;uncertain?:boolean};
const jsonHeaders=(csrf:string)=>({'Content-Type':'application/json','x-openturn-csrf':csrf});
const matchesSession=(response:Response,session:Session|null)=>!!session&&
 response.headers.get('x-openturn-session')===session.csrf&&
 response.headers.get('x-openturn-role')===session.role&&
 response.headers.get('x-openturn-workspace')===session.scope?.workspace_id&&
 response.headers.get('x-openturn-tenant')===session.scope?.tenant_id;

// A one-time link from the operator. The secret follows '#', so it is never sent in a page request.
const PASSWORD_LINK='#password=';
const passwordToken=()=>location.hash.startsWith(PASSWORD_LINK)?location.hash.slice(PASSWORD_LINK.length):'';

export function ModeGate({demo}:{demo:ReactNode}){
 const [mode,setMode]=useState(''),[error,setError]=useState('');
 useEffect(()=>{configuration().then(b=>{if(!['demo','secure'].includes(b.authMode))throw Error(t('secure.config.invalid'));if(b.authMode==='secure')setInstallBrand(b.brand);setMode(b.authMode);}).catch(e=>setError(e.message));},[]);
 return mode==='demo'?demo:mode==='secure'?(!connecting()&&hasGuestRoute()?<GuestApp/>:<SecureApp/>):<main id="main-content" tabIndex={-1} className="loading"><h1>{t('secure.opening')}</h1>{error&&<p role="alert">{error}</p>}</main>;
}

function SecureApp(){
 const [session,setSession]=useState<Session|null>(null),[checking,setChecking]=useState(true),[csrf,setCsrf]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[enrollment,setEnrollment]=useState<Enrollment|null>(null),[state,setState]=useState<Snapshot|null>(null),[tab,setTab]=useState('desk');
 const [pending,setPending]=useState<Attempt|null>(null),[notice,setNotice]=useState(''),[snapshotError,setSnapshotError]=useState('');
 const [passwordLink,setPasswordLink]=useState(passwordToken);
 const challengeRequired=!!session&&(session.mfaRequired||enrollment!==null);
 const [deadline,setDeadline]=useState(0),[warning,setWarning]=useState(false);
 const epoch=useRef(0), lastActivity=useRef(-Infinity),requestedSnapshot=useRef(0),appliedSnapshot=useRef(0);
 const activeSession=useRef<Session|null>(null),channel=useRef<BroadcastChannel|null>(null);
 function clear(){setNotice('');setSnapshotError('');epoch.current++;activeSession.current=null;setSession(null);setState(null);setEnrollment(null);setPending(null);setCsrf('');setDeadline(0);setTab('desk');lastActivity.current=-Infinity;}
 function activate(next:Session,notify=false){
  const previous=activeSession.current;
  if(previous?.actor!==next.actor||previous?.csrf!==next.csrf||previous?.role!==next.role||scopeKey(previous?.scope)!==scopeKey(next.scope))clear();
  activeSession.current=next;setSession(next);setCsrf(next.csrf);
  const end=Math.min(next.expiresAt,next.idleAt,(next.mfaRequired||next.workspaceRequired)?next.mfaExpiresAt??next.expiresAt:Infinity);
  setDeadline((next.clientStart??performance.now())+Math.max(0,end-next.serverNow));
  if(notify)channel.current?.postMessage('changed');
 }
 async function bootstrap(){const r=await fetch('/auth/csrf');if(!r.ok)throw Error(t('secure.signin.unavailable.retry'));setCsrf((await r.json()).csrf);}
 async function check(){const generation=epoch.current,started=performance.now();try{const r=await fetch('/auth/session');if(generation!==epoch.current)return;if(r.status===401){clear();await bootstrap();return;}if(r.status===403){const b=await (await fetch('/auth/csrf')).json();if(generation!==epoch.current)return;await fetch('/auth/logout',{method:'POST',headers:jsonHeaders(b.csrf),body:'{}'});clear();await bootstrap();throw Error(t('secure.access.removed'));}if(!r.ok)throw Error(t('secure.session.unavailable'));const b=await r.json();if(generation===epoch.current)activate({...b,clientStart:started});}catch(e){setError((e as Error).message);}finally{setChecking(false);}}
 // Session reconciliation uses refs and setters, so booking effects can keep a stable invalidator.
 const invalidateSession=useCallback(()=>{clear();void check();},[]);
 const brand=useBrand();
 // Signed in, the business in view is the one this session works for. Signed out, the install's own shows again.
 useEffect(()=>{setBrandInView(session?.brand??null);},[session?.brand?.name,session?.brand?.color]);
 useEffect(()=>{void check();},[]);
 useEffect(()=>{
  // Take the secret out of the address bar and history; a link pasted into an open tab only changes the hash.
  const take=()=>{const token=passwordToken();if(!token)return;history.replaceState({},'',location.pathname+location.search);setError('');setNotice('');setPasswordLink(token);};
  take();window.addEventListener('hashchange',take);
  return()=>window.removeEventListener('hashchange',take);
 },[]);
 useEffect(()=>{
  const bus=new BroadcastChannel('openturn-auth');channel.current=bus;
  bus.onmessage=()=>{clear();void check();};
  return()=>{channel.current=null;bus.close();};
 },[]);
 useEffect(()=>{
  if(!session||!deadline)return;
  const remaining=Math.max(0,deadline-performance.now());
  setWarning(remaining<=5*60000);
  const warn=setTimeout(()=>setWarning(true),Math.max(0,remaining-5*60000));
  const expire=setTimeout(()=>{clear();setError(t('secure.session.expired'));void bootstrap().catch(()=>{});},remaining);
  return()=>{clearTimeout(warn);clearTimeout(expire);};
 },[deadline,session]);
 async function request(path:string,body:unknown={}){
  const generation=epoch.current,started=performance.now();
  const r=await fetch(path,{method:'POST',headers:jsonHeaders(csrf),body:JSON.stringify(body)});
  const data=await r.json();
  if(typeof data.serverNow==='number')data.clientStart=started;
  if(generation!==epoch.current)throw Error(t('secure.session.changed.continue'));
  if(r.status===401){clear();await bootstrap();}
  if(r.status===403){setState(null);void check();}
  if(!r.ok)throw Error(data.error||t('secure.request.failed'));
  return data;
 }
 async function run(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError('');setNotice('');try{await fn();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 async function refresh(generation:number){
  const started=performance.now(),sequence=++requestedSnapshot.current;
  const valid=()=>generation===epoch.current&&sequence>=appliedSnapshot.current;
  try{const r=await fetch('/api/state');if(!valid())return;
   if(r.status===401){clear();await bootstrap();return;}
   if(r.status===403){appliedSnapshot.current=sequence;setState(null);await check();return;}
   if(!r.ok){appliedSnapshot.current=sequence;setState(null);throw Error(t('secure.workspace.unavailable'));}
   if(!matchesSession(r,activeSession.current)){clear();await check();return;}
   const b=await r.json();if(!valid())return;appliedSnapshot.current=sequence;
   const remaining=Number(r.headers.get('x-openturn-session-remaining'));
   if(Number.isFinite(remaining)&&remaining>=0)setDeadline(started+remaining);
   setState(b);setSnapshotError('');return true;
  }catch(e){if(valid()){appliedSnapshot.current=sequence;setNotice('');setSnapshotError((e as Error).message);}}
  return false;
 }
 useEffect(()=>{
  if(!session||session.workspaceRequired||challengeRequired)return;
  const generation=epoch.current;
  return poll(()=>refresh(generation),5000);
 },[session?.actor,session?.csrf,session?.role,session?.scope?.tenant_id,session?.scope?.workspace_id,session?.workspaceRequired,challengeRequired]);
 useEffect(()=>{
  if(!session||session.workspaceRequired||challengeRequired)return;
  const activity=(event:Event)=>{
   if(event.target instanceof Element&&event.target.closest('[data-session-action]'))return;
   const now=performance.now();
   if(now-lastActivity.current<60000)return;
   lastActivity.current=now;
   const generation=epoch.current;
   request('/auth/activity').then(b=>{if(generation===epoch.current)activate(b);}).catch(e=>{if(generation===epoch.current)setError(e.message);});
  };
  window.addEventListener('pointerdown',activity);window.addEventListener('keydown',activity);
  return()=>{window.removeEventListener('pointerdown',activity);window.removeEventListener('keydown',activity);};
 },[session?.actor,session?.workspaceRequired,challengeRequired,csrf]);
 async function command(command:Command){if(!state||!session||pending)return;await submit({body:JSON.stringify({command,version:state.version,session:state.session}),key:crypto.randomUUID(),actor:session.actor,csrf,generation:epoch.current});}
 async function submit(attempt:Attempt){
  const restoreFocus=keepActionFocus();
  const current=()=>attempt.generation===epoch.current&&attempt.actor===activeSession.current?.actor;
  if(!current())throw Error(t('secure.session.changed.retry'));
  const send=()=>fetch('/api/command',{method:'POST',headers:{...jsonHeaders(attempt.csrf),'idempotency-key':attempt.key},body:attempt.body});
  let r:Response,result;
  try{try{r=await send();}catch(e){if(!current())throw Error(t('secure.session.changed'));if(!(e instanceof PacingError))attempt.uncertain=true;r=await send();}result=await r.json();}
  catch(e){if(!(e instanceof PacingError))attempt.uncertain=true;if(current())setPending(attempt);if(e instanceof PacingError)throw e;throw Error(t('secure.request.uncertain'));}
  if(!current())return;
  if(r.status===503&&!attempt.uncertain&&r.headers.get('x-openturn-outcome')==='rejected'){setPending(null);throw Error(result.error||t('secure.request.capacity'));}
  if(r.status>=500||r.status===429){if(r.status>=500)attempt.uncertain=true;setPending(attempt);throw Error(result.error||t('secure.request.service'));}
  setPending(null);
  if(r.status===401){clear();await bootstrap();}if(r.status===403){setState(null);await check();}if(!r.ok)throw Error(result.error||t('secure.request.command'));if(current()){const refreshed=await refresh(attempt.generation);restoreFocus();if(refreshed&&current())setNotice(t('secure.request.done'));}
 }
 async function restart(){const r=await fetch('/auth/csrf');if(!r.ok)throw Error(t('secure.signin.unavailable'));const b=await r.json();await fetch('/auth/logout',{method:'POST',headers:jsonHeaders(b.csrf),body:'{}'});clear();channel.current?.postMessage('changed');await bootstrap();}
 async function signOut(all=false){await request(all?'/auth/logout-all':'/auth/logout');clear();channel.current?.postMessage('changed');await bootstrap();}
 const clock=(n:number)=>new Date(n).toLocaleTimeString(locale(),{hour:'2-digit',minute:'2-digit',timeZone:'UTC'});
 useEffect(()=>{requestAnimationFrame(()=>document.querySelector<HTMLElement>('main h1')?.focus());},[session?.csrf,session?.workspaceRequired,challengeRequired,tab,checking,passwordLink]);
 const locked=busy||pending!==null;
 if(checking)return <main id="main-content" tabIndex={-1} className="loading"><h1>{t('secure.checking')}</h1></main>;
 return <main id="main-content" tabIndex={-1} className="secure-app"><header><h1 tabIndex={-1}>{brand?.name??'OpenTurn'}</h1><p>{t('secure.header')}</p><Powered/></header>
 {notice&&<p role="status">{notice}</p>}
 {(error||snapshotError)&&<div role="alert" className="note">{error||snapshotError}<button className="btn" onClick={()=>void check()}>{t('secure.session.retry')}</button></div>}
 {pending&&<section className="card"><p>{t('secure.pending.note')}</p><button className="btn primary" disabled={busy} onClick={()=>void run(()=>submit(pending))}>{t('secure.pending.retry')}</button></section>}
 {passwordLink?<PasswordCard key={passwordLink} token={passwordLink} onDone={message=>{setPasswordLink('');setError('');setNotice(message);}}/>:!session?<section className="card auth-card"><h2>{t('secure.signin.title')}</h2><p>{t('secure.signin.note')}</p><form onSubmit={e=>{e.preventDefault();const data=new FormData(e.currentTarget);void run(async()=>{const b=await request('/auth/login',{email:data.get('email'),password:data.get('password')});activate(b,true);});e.currentTarget.reset();}}><label>{t('secure.signin.email')}<input name="email" type="email" autoComplete="username" required maxLength={254}/></label><label>{t('secure.signin.password')}<input name="password" type="password" autoComplete="current-password" required maxLength={4096}/></label><button className="btn primary" disabled={busy||!csrf}>{t('secure.signin.submit')}</button></form><button className="btn" disabled={busy} onClick={()=>void run(restart)}>{t('secure.signin.restart')}</button><p>{t('secure.signin.help')}</p></section>:
 <><section className="card" data-session-action><p>{session.workspaceRequired?t('secure.session.choose'):<>{t('secure.session.as.before')}<strong>{roleWord(session.role)}</strong></>}</p><button className="btn" disabled={busy} onClick={()=>void run(()=>signOut())}>{t('secure.signout')}</button> <button className="btn" disabled={busy} onClick={()=>void run(()=>signOut(true))}>{t('secure.signout.all')}</button><p className="mini-note">{t('secure.session.ends',{time:clock(session.expiresAt)})}</p>{warning&&<p role="status">{session.workspaceRequired||session.mfaRequired?t('secure.session.warning.signin'):t('secure.session.warning.idle')}</p>}</section>
 {(session.workspaceRequired||session.workspaces.length>1)&&<section className="card" data-session-action><h2>{session.workspaceRequired?t('secure.workspace.choose'):t('secure.workspace.current')}</h2><p>{session.workspaces.find(w=>scopeKey(w)===scopeKey(session.scope))?.name||t('secure.workspace.select')}</p><div className="controls">{session.workspaces.map(w=><button className="btn" key={scopeKey(w)} disabled={busy||scopeKey(w)===scopeKey(session.scope)} onClick={()=>void run(async()=>{const b=await request('/auth/workspace',{tenant_id:w.tenant_id,workspace_id:w.workspace_id});activate(b,true);})}>{w.name} · {roleWord(w.role)}</button>)}</div></section>}
 {session.workspaceRequired?<section className="card"><p role="status">{t('secure.workspace.required')}</p></section>:challengeRequired?<section className="card auth-card"><h2>{t('secure.mfa.title')}</h2><p>{t('secure.mfa.note')}</p>{!session.factors.length&&!enrollment&&<button className="btn primary" disabled={busy} onClick={()=>void run(async()=>setEnrollment(await request('/auth/mfa/enroll')))}>{t('secure.mfa.setup')}</button>}{enrollment&&<SetupKey secret={enrollment.secret}/>}{(session.factors.length>0||enrollment)&&<form onSubmit={e=>{e.preventDefault();const data=new FormData(e.currentTarget);void run(async()=>{const b=await request('/auth/mfa/verify',{factor:enrollment?.factor||session.factors[0],code:data.get('code')});activate(b,true);});e.currentTarget.reset();}}><label>{t('secure.mfa.code.label')}<input name="code" autoComplete="one-time-code" inputMode="numeric" pattern="[0-9]{6}" required maxLength={6}/></label><button className="btn primary" disabled={busy}>{t('secure.mfa.verify')}</button></form>}</section>:connecting()?<Connect key={session.csrf} session={session} admin={session.agents} team={!!session.team} onInvalid={invalidateSession}/>:
 <><nav className="card secure-tabs"><button className="btn" onClick={()=>setTab('desk')}>{t('secure.tabs.desk')}</button>{session.role==='admin'&&<button className="btn" onClick={()=>setTab('settings')}>{t('secure.tabs.settings')}</button>}{session.team&&<button className="btn" onClick={()=>setTab('team')}>{t('secure.tabs.team')}</button>}{session.agents&&<button className="btn" onClick={()=>setTab('agents')}>{t('secure.tabs.agents')}</button>}<button className="btn" onClick={()=>setTab('messages')}>{t('secure.tabs.messages')}</button><button className="btn" onClick={()=>setTab('security')}>{t('secure.tabs.security')}</button></nav>
 {tab==='security'&&<section className="card"><h2>{t('secure.security.title')}</h2>{session.factors.length?<p>{t('secure.security.enrolled')}</p>:<><button className="btn" disabled={busy} onClick={()=>void run(async()=>{setEnrollment(await request('/auth/mfa/enroll'));})}>{t('secure.mfa.setup')}</button></>}</section>}
 {state&&tab==='desk'&&<><section className="card"><h2>{t('secure.desk.title')}</h2><AvailabilityNotice value={state.availability} now={state.now}/><p>{state.expired?t('secure.desk.expired'):t('secure.desk.note')}</p><div className="controls">{state.services.filter(s=>s.enabled).map(s=><button className="btn primary" key={s.id} disabled={locked||state.expired} onClick={()=>void run(()=>command({type:'join',serviceId:s.id,source:'desk'}))}>{t('secure.desk.issue',{service:s.name})}</button>)}</div></section><div className="two-col">{state.lanes.map(l=>{const ticket=state.tickets.find(x=>x.laneId===l.id&&['called','serving'].includes(x.status));return <section className="card" aria-label={l.name} key={l.id}><h2>{l.name}</h2>{ticket?<><p>{ticket.number} · {statusWord(ticket.status)}</p><button className="btn primary" disabled={locked||state.expired} onClick={()=>void run(()=>command({type:ticket.status==='called'?'start':'complete',ticketId:ticket.id,ticketVersion:ticket.version}))}>{ticket.status==='called'?t('secure.desk.start'):t('secure.desk.complete')}</button></>:<button className="btn" disabled={locked||state.expired||!l.staffed||(!!state.dispatch?.[l.id]&&!state.dispatch[l.id].ticketId)} onClick={()=>void run(()=>command({type:'call',laneId:l.id}))}>{t('secure.desk.call')}</button>}<p>{state.dispatch?.[l.id]?.reason}</p></section>;})}</div><section className="card"><h2>{t('secure.desk.tickets.title')}</h2>{state.tickets.filter(x=>['waiting','booked','called'].includes(x.status)).map(ticket=><div className="ticket-row" key={ticket.id}><strong>{ticket.number}</strong><span>{statusWord(ticket.status)}{ticket.scheduledAt&&` · ${datedTime(ticket.scheduledAt)}`}</span>{['cancel',...(ticket.status==='booked'?['checkin','noshow']:[])].map(type=><button className="btn small" key={type} aria-describedby={'guidance-'+ticket.id} disabled={locked||state.expired||(type==='checkin'&&state.now<ticket.scheduledAt!-900000)||(type==='noshow'&&state.now<ticket.scheduledAt!+600000)} onClick={()=>void run(()=>command({type,ticketId:ticket.id,ticketVersion:ticket.version}))}>{type==='checkin'?t('secure.desk.checkin'):type==='noshow'?t('secure.desk.noshow'):t('secure.desk.cancel')}</button>)}<p id={'guidance-'+ticket.id}>{ticket.status==='booked'?t('secure.desk.guidance.booked',{number:ticket.number,arrival:arrivalText(ticket.scheduledAt!,state.now),time:datedTime(ticket.scheduledAt!+600000)}):t('secure.desk.guidance.active',{number:ticket.number,status:statusWord(ticket.status)})}</p></div>)}</section><TicketGuestPanel key={session.csrf+state.session} tickets={state.tickets} session={session} onInvalid={invalidateSession} busy={locked||state.expired}/><DeskBooking key={session.csrf} state={state} session={session} onSessionChange={invalidateSession} busy={locked} onBook={c=>void run(()=>command(c))}/></>}
 {state&&tab==='settings'&&session.role==='admin'&&<><BrandSettings key={`${brand?.name}-${brand?.color}`} brand={brand} busy={locked} save={(name,color)=>void run(async()=>{const b=await request('/api/brand',{name,color});setSession(s=>s&&{...s,brand:b.brand});if(activeSession.current)activeSession.current={...activeSession.current,brand:b.brand};setNotice(t('secure.brand.saved'));})}/><PublicAccessSettings key={session.csrf+state.session} session={session} onInvalid={invalidateSession}/><section className="card"><h2>{t('secure.bays.title')}</h2><p>{t('secure.bays.note',{max:state.limits?.bays??MAX_LANES})}</p>{state.lanes.map(l=><div className="lane-summary" key={l.id+l.name}><form className="add-row grow" onSubmit={e=>{e.preventDefault();const name=String(new FormData(e.currentTarget).get('name')).trim();if(name&&name!==l.name)void run(()=>command({type:'lane_upsert',laneId:l.id,name}));}}><label>{t('secure.bays.name.label')}<input name="name" defaultValue={l.name} aria-label={t('secure.bays.name.aria',{name:l.name})} required maxLength={50}/></label><button className="btn small" disabled={locked||state.expired}>{t('secure.bays.rename')}</button></form><button className="btn small" disabled={locked||state.expired} aria-label={t(l.staffed?'secure.bays.pause.aria':'secure.bays.resume.aria',{name:l.name})} onClick={()=>void run(()=>command({type:'lane',laneId:l.id,staffed:!l.staffed}))}>{t(l.staffed?'secure.bays.pause':'secure.bays.resume')}</button><button className="btn small danger" aria-label={t('secure.bays.remove.aria',{name:l.name})} disabled={locked||state.expired||state.lanes.length===1} onClick={()=>void run(()=>command({type:'lane_remove',laneId:l.id}))}>{t('secure.bays.remove')}</button></div>)}<AddBay count={state.lanes.length} max={state.limits?.bays??MAX_LANES} busy={locked||!!state.expired} send={c=>void run(()=>command(c))}/><p className="mini-note">{t('secure.bays.kept')}</p></section><SecureSettings state={state} busy={locked} save={c=>void run(()=>command(c))}/><ServicesCard services={state.services} max={state.limits?.services??MAX_SERVICES} busy={locked||!!state.expired} send={c=>void run(()=>command(c))}/>{state.expiresAt===null&&<section className="card"><h2>{t('secure.limits.title')}</h2><p>{t('secure.limits.note')}</p><form className="add-row" key={`${state.session}-${state.limits?.services}-${state.limits?.bays}`} onSubmit={e=>{e.preventDefault();const f=new FormData(e.currentTarget);void run(()=>command({type:'limits',services:Number(f.get('services')),bays:Number(f.get('bays'))}));}}><label>{t('secure.limits.services')}<input name="services" type="number" defaultValue={state.limits?.services??MAX_SERVICES} min={Math.max(1,state.services.length)} max={CEILING.services} required/></label><label>{t('secure.limits.bays')}<input name="bays" type="number" defaultValue={state.limits?.bays??MAX_LANES} min={Math.max(1,state.lanes.length)} max={CEILING.bays} required/></label><button className="btn primary small" disabled={locked||!!state.expired}>{t('secure.limits.save')}</button></form><p className="mini-note">{t('secure.limits.ceiling',{services:CEILING.services,bays:CEILING.bays})}</p></section>}</>}
 {state&&tab==='messages'&&<CustomerMessages key={session.csrf+state.session} session={session} onInvalid={invalidateSession} services={state.services}/>}
 {tab==='team'&&session.team&&<Team key={session.csrf} session={session} onInvalid={invalidateSession}/>}
 {tab==='agents'&&session.agents&&<Agents key={session.csrf} session={session} team={!!session.team} onInvalid={invalidateSession}/>}
 {!state&&!['security','team','agents'].includes(tab)&&<p role="status">{t('secure.loading')}</p>}</>}
 </>}
 </main>;
}

// The code is drawn in this page from the key the server just issued, so the key goes nowhere else.
function SetupKey({secret}:{secret:string}){
 const [copied,setCopied]=useState('');
 const brand=useBrand();
 // The authenticator app lists the entry under the business's name, when it is short enough for the code.
 const link=(issuer:string)=>qrPath(`otpauth://totp/${encodeURIComponent(issuer)}:${encodeURIComponent(location.hostname)}?secret=${encodeURIComponent(secret)}&issuer=${encodeURIComponent(issuer)}`);
 const code=(brand&&brand.name.length<=40?link(brand.name):null)??link('OpenTurn');
 const copy=()=>{
  const blocked=()=>setCopied(t('secure.key.blocked'));
  if(!navigator.clipboard)blocked();else navigator.clipboard.writeText(secret).then(()=>setCopied(t('secure.key.copied')),blocked);
 };
 return <>{code&&<><p>{t('secure.key.scan')}</p><svg className="setup-code" role="img" aria-label={t('secure.key.qr')} viewBox={`0 0 ${code.size} ${code.size}`} shapeRendering="crispEdges"><rect width={code.size} height={code.size} fill="#fff"/><path d={code.path} fill="#000"/></svg></>}
  <p>{code?t('secure.key.byhand'):t('secure.key.add')} <code className="setup-secret">{secret}</code></p>
  <p className="setup-copy"><button type="button" className="btn" onClick={copy}>{t('secure.key.copy')}</button> <span aria-live="polite">{copied}</span></p></>;
}
function PasswordCard({token,onDone}:{token:string;onDone:(message:string)=>void}){
 const [busy,setBusy]=useState(false),[error,setError]=useState('');
 async function save(form:HTMLFormElement){
  const data=new FormData(form),password=String(data.get('password'));
  if(password!==data.get('confirm')){setError(t('secure.password.mismatch'));return;}
  setBusy(true);setError('');
  try{
   const r=await fetch('/auth/password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token,password})});
   const b=await r.json().catch(()=>({}));
   if(!r.ok)throw Error(b.error||t('secure.password.failed'));
   onDone(t('secure.password.saved'));
  }catch(e){setError(e instanceof TypeError?t('secure.password.unreachable'):(e as Error).message);}finally{setBusy(false);}
 }
 return <section className="card auth-card"><h2>{t('secure.password.title')}</h2><p>{t('secure.password.note')}</p>
 {error&&<div role="alert" className="note">{error}</div>}
 <form onSubmit={e=>{e.preventDefault();void save(e.currentTarget);}}><label>{t('secure.password.new')}<input name="password" type="password" autoComplete="new-password" required minLength={12} maxLength={1024}/></label><label>{t('secure.password.repeat')}<input name="confirm" type="password" autoComplete="new-password" required minLength={12} maxLength={1024}/></label><button className="btn primary" disabled={busy}>{t('secure.password.save')}</button></form>
 <button className="btn" disabled={busy} onClick={()=>onDone('')}>{t('secure.password.signin')}</button></section>;
}

function DeskBooking({state,session,busy,onBook,onSessionChange}:{state:Snapshot;session:Session;busy:boolean;onBook:(c:Command)=>void;onSessionChange:()=>void}){
 const [service,setService]=useState(state.services[0]?.id||''),[slots,setSlots]=useState<{at:number;laneId:string}[]>([]),[error,setError]=useState(''),[loaded,setLoaded]=useState(false);
 useEffect(()=>{
  let active=true;setSlots([]);setError('');setLoaded(false);
  const load=()=>fetch(`/api/slots?service=${encodeURIComponent(service)}`).then(async r=>{
   if(!active)return;
   if(r.status===401||r.status===403||(r.ok&&!matchesSession(r,session))){onSessionChange();return;}
   if(!r.ok)throw Error(t('secure.booking.failed'));
   const body=await r.json();if(active){setSlots(body.slots);setError('');setLoaded(true);}
  }).catch(e=>{if(active)setError(e.message);});
  const stop=poll(load,15000);
  return()=>{active=false;stop();};
 },[service,state.version,session.csrf,session.role,session.scope?.tenant_id,session.scope?.workspace_id,onSessionChange]);
 return <section className="card"><h2>{t('secure.booking.title')}</h2><p>{t('secure.booking.note')}</p>{loaded&&!slots.length&&<p>{t('secure.booking.none')}</p>}{error&&<p role="alert">{error}</p>}<label>{t('secure.booking.service')}<select value={service} onChange={e=>setService(e.target.value)}>{state.services.map(s=><option value={s.id} key={s.id}>{s.name}</option>)}</select></label><div className="slots">{slots.slice(0,12).map(slot=><button className="btn" key={`${slot.at}-${slot.laneId}`} disabled={busy||state.expired} onClick={()=>onBook({type:'book',serviceId:service,at:slot.at,laneId:slot.laneId,source:'desk'})}>{datedTime(slot.at)} · {slot.laneId}</button>)}</div></section>;
}

function BrandSettings({brand,busy,save}:{brand:Brand|null;busy:boolean;save:(name:string,color:string|null)=>void}){
 const [name,setName]=useState(brand?.name??''),[color,setColor]=useState(brand?.color??null);
 const picked=color??DEFAULT_COLOR,readable=readableWithWhite(picked);
 return <section className="card brand-settings"><h2>{t('secure.brand.title')}</h2><p>{t('secure.brand.note')}</p>
  <form onSubmit={e=>{e.preventDefault();if(name.trim()&&readable)save(name.trim(),color);}}>
   <label>{t('secure.brand.name')}<input name="name" value={name} onChange={e=>setName(e.target.value)} required maxLength={100}/></label>
   <label>{t('secure.brand.colour')}<input name="color" type="color" value={picked} onChange={e=>setColor(e.target.value.toLowerCase())}/></label>
   <p className="brand-preview" aria-hidden="true"><span style={{background:picked}}>{name.trim()||t('secure.brand.preview')}</span></p>
   {!readable&&<p role="alert">{t('secure.brand.unreadable')}</p>}
   <div className="controls"><button className="btn primary small" disabled={busy||!readable||!name.trim()}>{t('secure.brand.save')}</button><button type="button" className="btn small" disabled={busy||color===null} onClick={()=>setColor(null)}>{t('secure.brand.default')}</button></div>
  </form></section>;
}
function SecureSettings({state,busy,save}:{state:Snapshot;busy:boolean;save:(c:Command)=>void}){
 return <><CalendarSettings key={state.session+JSON.stringify(state.calendar)} calendar={state.calendar} opening={state.open} closing={state.close} busy={busy||state.expired} save={calendar=>save({type:'calendar',calendar})}/><section className="card"><h2>{t('secure.services.title')}</h2><p>{t(state.calendar?'secure.services.calendar':'secure.services.utc')} {t('secure.services.note')}</p>{state.services.map(s=><form key={`${state.session}-${s.id}-${s.name}-${s.duration}-${state.open}-${state.close}`} onSubmit={e=>{e.preventDefault();const f=new FormData(e.currentTarget);save({type:'settings',serviceId:s.id,name:f.get('name'),duration:Number(f.get('duration')),open:Number(f.get('open')),close:Number(f.get('close'))});}}><label>{t('secure.services.name')}<input name="name" defaultValue={s.name} required maxLength={50}/></label><label>{t('secure.services.duration')}<input name="duration" type="number" defaultValue={s.duration} min={5} max={120} required/></label>{state.calendar?<><input type="hidden" name="open" value={state.open}/><input type="hidden" name="close" value={state.close}/></>:<><label>{t('secure.services.open')}<input name="open" type="number" defaultValue={state.open} min={0} max={23} required/></label><label>{t('secure.services.close')}<input name="close" type="number" defaultValue={state.close} min={1} max={24} required/></label></>}<button className="btn primary" disabled={busy||state.expired}>{t('secure.services.save')}</button></form>)}</section></>;
}
