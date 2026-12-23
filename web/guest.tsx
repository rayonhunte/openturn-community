import {limitedFetch as fetch,poll,PacingError} from './network';
import {statusLabel,statusWord,arrivalText,estimateText,keepActionFocus,type Estimate} from './workflow';
import {useEffect,useRef,useState} from 'react';
import {plural,t} from './text';
import {Powered,setBrandInView,useBrand} from './brand';
import {staffMatch,TicketContact,type StaffSession} from './messages';
import {ChevronDown,Clock3,Ticket as TicketIcon} from 'lucide-react';
import {availabilityLabel,GuestBooking,guestClock,type GuestCatalog} from './guest-workspace';

type Session={csrf:string;tag:string;serverNow:number;expiresAt:number};
type Ticket={id:string;number:string;status:string;version:number;kind:string;service:string;bay:string|null;scheduledAt?:number;generation:string;estimate?:Estimate;contact?:string|null};
type Catalog=GuestCatalog;
type Own=Session&{entry:string;now:number;generation:string;tickets:Ticket[];contact?:{available:boolean;notice:string;noticeVersion:string}};
type Board={serving:{number:string;status:string;bay:string|null}[];waitingCount:number};
// A later rejection cannot disprove an earlier unacknowledged commit.
type Attempt={body:string;key:string;entry:string;epoch:number;tag:string;uncertain?:boolean};
const json=(csrf:string)=>({'Content-Type':'application/json','x-openturn-csrf':csrf});

export function hasGuestRoute(){const p=new URLSearchParams(location.search);return p.has('guest')||p.has('board')||p.has('claim')||location.hash.startsWith('#ticket=');}

export function GuestApp(){
 const brand=useBrand();
 const params=new URLSearchParams(location.search),boardEntry=params.get('board');
 const [entry,setEntry]=useState(params.get('guest')||''),[claim,setClaim]=useState(()=>location.hash.startsWith('#ticket=')?location.hash.slice(8):'');
 const [session,setSession]=useState<Session|null>(null),[catalog,setCatalog]=useState<Catalog|null>(null),[own,setOwn]=useState<Own|null>(null),[board,setBoard]=useState<Board|null>(null),[service,setService]=useState('check'),[offers,setOffers]=useState<{service:string;generation:string;day:string;slots:{at:number;offer:string;bay:string}[]}|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[link,setLink]=useState(''),[pending,setPending]=useState<Attempt|null>(null);
 const [notice,setNotice]=useState(''),[snapshotError,setSnapshotError]=useState('');
 const [utc,setUtc]=useState(false),[offersError,setOffersError]=useState(false);
 const [bookingDate,setBookingDate]=useState(''),[linkExpires,setLinkExpires]=useState(0);
 const current=useRef<Session|null>(null),epoch=useRef(0),channel=useRef<BroadcastChannel|null>(null);
 const [deadline,setDeadline]=useState(0);
 const requested=useRef(0),applied=useRef(0),knownTickets=useRef<string[]>([]),linkTicket=useRef<string|null>(null);
 function hideLink(){linkTicket.current=null;setLink('');setLinkExpires(0);}
 const selectedService=catalog?.services.some(s=>s.id===service)?service:catalog?.services[0]?.id||'';
 const currentOffers=offers?.service===selectedService&&offers?.generation===catalog?.generation&&offers?.day===bookingDate?offers:null;
 const visibleOffers=currentOffers?.slots??[];
 function clear(){setNotice('');setSnapshotError('');epoch.current++;current.current=null;setSession(null);setOwn(null);knownTickets.current=[];setCatalog(null);hideLink();setPending(null);setOffers(null);setOffersError(false);setDeadline(0);}
 function activate(s:Session,started:number){
  if(current.current?.tag!==s.tag)clear();
  current.current=s;setSession(s);setDeadline(started+Math.max(0,s.expiresAt-s.serverNow));
 }
 async function bootstrap(){const started=performance.now(),g=epoch.current;const r=await fetch('/guest/csrf');if(!r.ok)throw Error(t('guest.unavailable'));const b=await r.json();if(g===epoch.current)activate(b,started);}
 async function refresh(target=entry){
  const g=epoch.current,tag=current.current?.tag,started=performance.now(),sequence=++requested.current;
  const valid=()=>g===epoch.current&&sequence>=applied.current;
  try{
   const [r,c]=await Promise.all([fetch('/guest/'+target+'/tickets'),fetch('/public/'+target+'/catalog')]);
   if(!valid())return;
   if(r.status===401){clear();setError(t('guest.expired.recovery'));return;}
   if(r.status===404){clear();setError(t('guest.entry.unavailable'));return;}
   if(!r.ok)throw Error(t('guest.entry.unavailable'));
   if(r.headers.get('x-openturn-guest')!==tag||r.headers.get('x-openturn-entry')!==target){clear();setError(t('guest.entry.changed'));return;}
   // A disabled entry returns 404 while existing ticket rights remain usable.
   const catalogFailed=!c.ok&&c.status!==404;
   const nextCatalog=c.ok?await c.json():null,value=await r.json();
   if(!valid())return;applied.current=sequence;
   knownTickets.current=value.tickets.map((ticket:Ticket)=>ticket.id);
   if(linkTicket.current&&!knownTickets.current.includes(linkTicket.current))hideLink();
   setCatalog(nextCatalog);setOwn(value);if(value.brand!==undefined)setBrandInView(value.brand);setDeadline(started+Math.max(0,value.expiresAt-value.serverNow));
   setSnapshotError(catalogFailed?t('guest.catalog.failed'):'');
   if(catalogFailed)setNotice('');
   return !catalogFailed;
  }catch(e){if(valid()){applied.current=sequence;setOwn(null);knownTickets.current=[];setCatalog(null);hideLink();setNotice('');setSnapshotError((e as Error).message);}}
  return false;
 }
 useEffect(()=>{if(location.hash)history.replaceState({},'',location.pathname+location.search);if(boardEntry)return;void bootstrap().catch(e=>setError(e.message));const bus=new BroadcastChannel('openturn-guest');channel.current=bus;bus.onmessage=message=>{clear();setClaim('');if(message.data==='forgotten'){setError(t('guest.forgotten'));return;}void bootstrap().catch(e=>setError(e.message));};return()=>{channel.current=null;bus.close();};},[]);
 useEffect(()=>{if(!session||!entry||claim)return;return poll(()=>refresh(),5000);},[entry,session?.tag,claim]);
 useEffect(()=>{if(!deadline)return;const timer=setTimeout(()=>{clear();setClaim('');setError(t('guest.expired.link'));},Math.max(0,deadline-performance.now()));return()=>clearTimeout(timer);},[deadline]);
 useEffect(()=>{
  if(!boardEntry)return;let active=true;const load=async()=>{try{const r=await fetch('/public/'+boardEntry+'/board');if(!r.ok)throw Error(t('board.unavailable'));const b=await r.json();if(active){setBoard(b);if(b.brand!==undefined)setBrandInView(b.brand);setError('');}}catch{if(active){setBoard(null);setError(t('board.unavailable'));}}};const stop=poll(load,5000);return()=>{active=false;stop();};
 },[boardEntry]);
 useEffect(()=>{
  if(!entry||!catalog||claim||!selectedService)return;let active=true;setOffersError(false);const generation=catalog.generation;const load=async()=>{try{const r=await fetch('/public/'+entry+'/slots?service='+encodeURIComponent(selectedService)+(bookingDate?'&day='+encodeURIComponent(bookingDate):''));if(!r.ok)throw Error();const b=await r.json();if(active){setOffers({service:selectedService,generation,day:bookingDate,slots:b.slots});setOffersError(false);}}catch{if(active){setOffers(null);setOffersError(true);}}};const stop=poll(load,15000);return()=>{active=false;stop();};
 },[entry,catalog?.generation,selectedService,claim,bookingDate]);
 async function post(path:string,body:unknown={}){
  const g=epoch.current,tag=current.current?.tag;if(!current.current)throw Error(t('guest.session.unavailable'));
  const r=await fetch(path,{method:'POST',headers:json(current.current.csrf),body:JSON.stringify(body)});const b=await r.json();
  if(g!==epoch.current)throw Error(t('guest.session.changed'));
  if(r.status===401||r.status===403){clear();throw Error(t('guest.access.reload'));}
  if(!r.ok)throw Error(b.error||t('guest.request.incomplete'));
  if(path!=='/guest/claim'&&path!=='/guest/logout'&&(r.headers.get('x-openturn-guest')!==tag||r.headers.get('x-openturn-entry')!==entry)){clear();throw Error(t('guest.entry.changed'));}
  return b;
 }
 async function run(fn:()=>Promise<void>){if(busy)return;setBusy(true);setError('');setNotice('');try{await fn();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 async function submit(attempt:Attempt){
  const restoreFocus=keepActionFocus();
  const valid=()=>attempt.epoch===epoch.current&&attempt.tag===current.current?.tag;
  if(!valid())throw Error(t('guest.session.changed'));
  let r:Response,b;
  const send=()=>fetch('/guest/'+attempt.entry+'/command',{method:'POST',headers:{...json(current.current!.csrf),'idempotency-key':attempt.key},body:attempt.body});
  try{try{r=await send();}catch(e){if(!valid())return;if(!(e instanceof PacingError))attempt.uncertain=true;r=await send();}b=await r.json();}catch(e){if(!(e instanceof PacingError))attempt.uncertain=true;if(valid())setPending(attempt);if(e instanceof PacingError)throw e;throw Error(t('guest.request.uncertain'));}
  if(!valid())return;
  if(r.status===503&&!attempt.uncertain&&r.headers.get('x-openturn-outcome')==='rejected'){setPending(null);throw Error(b.error||t('guest.request.capacity'));}
  if(r.status===429){setPending(attempt);throw Error(b.error||t('guest.request.wait'));}
  if(r.status>=500){attempt.uncertain=true;setPending(attempt);throw Error(t('guest.request.uncertain'));}
  setPending(null);
  if(r.status===401||r.status===403){clear();throw Error(t('guest.access.link'));}
  if(r.ok&&(r.headers.get('x-openturn-guest')!==attempt.tag||r.headers.get('x-openturn-entry')!==attempt.entry)){clear();throw Error(t('guest.entry.changed'));}
  const refreshed=await refresh(attempt.entry);restoreFocus();if(r.ok&&refreshed&&valid())setNotice(t('guest.request.done'));if(!r.ok)throw Error(b.error||t('guest.request.failed'));
 }
 async function command(value:unknown){const generation=own?.generation||catalog?.generation;if(!current.current||!generation||pending)return;await submit({body:JSON.stringify({generation,command:value}),key:crypto.randomUUID(),entry,epoch:epoch.current,tag:current.current.tag});}
 useEffect(()=>{requestAnimationFrame(()=>document.querySelector<HTMLElement>('main h1')?.focus());},[session?.tag,entry,claim,boardEntry]);
 const locked=busy||pending!==null;
 const clock=guestClock(utc,own?.now??catalog?.now??session?.serverNow??Date.now());
 return <main id="main-content" tabIndex={-1} className={'secure-app'+(!boardEntry&&!claim?' customer-workspace':'')}><header className="guest-header">{boardEntry||claim?<><h1 tabIndex={-1}>{brand?.name??'OpenTurn'}</h1><p>{boardEntry?t('guest.header.board'):t('guest.header.tickets')}</p><Powered/></>:<><div><span className="guest-wordmark">{brand?.name??'OpenTurn'}</span><p className="guest-brand-caption">{t('guest.header.caption')}</p></div>{catalog&&<span className={'guest-availability-badge '+(catalog.availability?.state||'')}>{availabilityLabel(catalog.availability)}</span>}</>}<a className="guest-staff-link" href="/">{t('guest.header.staff')}</a></header>
 {notice&&<p role="status">{notice}</p>}
 {(error||snapshotError)&&<p role="alert" className="note">{error||snapshotError}</p>}
 {boardEntry?<section className="card"><h2>{t('board.title')}</h2>{board?.serving.map(ticket=><p key={ticket.number}><strong>{ticket.number}</strong> · {ticket.bay} · {ticket.status==='called'?t('board.called',{bay:ticket.bay||t('board.bay')}):t('status.serving')}</p>)}{board&&<p>{t('board.waiting',{count:board.waitingCount})}</p>}</section>:
 claim?<section className="card auth-card"><h2>{t('claim.title')}</h2><p>{t('claim.note')}</p><button className="btn primary" disabled={busy||!session} onClick={()=>void run(async()=>{const started=performance.now(),b=await post('/guest/claim',{secret:claim});clear();setClaim('');setEntry(b.entry);activate(b,started);history.replaceState({},'','/?guest='+b.entry);channel.current?.postMessage('changed');})}>{t('claim.open')}</button><button className="btn" disabled={busy} onClick={()=>{clear();setClaim('');location.replace(entry?'/?guest='+encodeURIComponent(entry):'/');}}>{t('claim.discard')}</button></section>:
 <><div className="guest-page-heading"><div><h1 tabIndex={-1}>{t('guest.heading')}</h1><p>{t('guest.heading.note')}</p></div><label className="guest-timezone">{t('guest.times')}<span className="guest-zone-control"><select value={utc?'utc':'local'} onChange={e=>setUtc(e.target.value==='utc')}><option value="local">{t('guest.times.local')}</option><option value="utc">{t('guest.times.utc')}</option></select><ChevronDown size={16} aria-hidden="true"/></span></label></div>
 {pending&&<section className="guest-panel guest-pending"><p>{t('guest.request.pending')}</p><button className="btn primary" disabled={busy} onClick={()=>void run(()=>submit(pending))}>{t('guest.request.retry')}</button></section>}
 <div className="guest-workspace-grid">
 <div>{catalog&&session&&<GuestBooking key={entry+':'+catalog.generation} entry={entry} date={bookingDate} onDate={setBookingDate} catalog={catalog} service={selectedService} onService={setService} offers={currentOffers?visibleOffers:null} offersError={offersError} locked={locked} clock={clock} onJoin={()=>void run(()=>command({type:'join',serviceId:selectedService}))} onBook={offer=>void run(()=>command({type:'book',offer}))}/>}{!catalog&&own&&<section className="guest-panel"><h2>{t('guest.visits.unavailable')}</h2><p>{t('guest.visits.unavailable.note')}</p></section>}{!session&&!error&&<p role="status">{t('guest.opening')}</p>}</div>
 <aside className="guest-sidebar" aria-label={t('guest.sidebar')}>
 {own&&<section className="guest-panel guest-ticket-panel" aria-labelledby="guest-tickets-title"><div className="guest-section-heading"><h2 id="guest-tickets-title">{t('guest.header.tickets')}</h2><span className="guest-count">{own.tickets.length?plural('guest.tickets.count',own.tickets.length):t('guest.tickets.none')}</span></div>{!own.tickets.length&&<div className="guest-empty"><TicketIcon size={32} aria-hidden="true"/><h3>{t('guest.empty.title')}</h3><p>{t('guest.empty.note')}</p><p className="guest-help">{t('guest.empty.recover')}</p></div>}{own.tickets.map(ticket=><article className="guest-ticket" aria-labelledby={"ticket-"+ticket.id} key={ticket.id}><span className={'guest-ticket-status '+ticket.status}>{statusLabel(ticket.status)??ticket.status}</span><h3 id={"ticket-"+ticket.id}>{ticket.number} · {ticket.service}</h3>{ticket.scheduledAt&&<p className="guest-ticket-schedule"><Clock3 size={16} aria-hidden="true"/>{clock.full(ticket.scheduledAt)}</p>}{ticket.bay&&<p className="guest-bay">{ticket.bay}</p>}{ticket.status==='waiting'&&<p>{estimateText(ticket.estimate,own?.now??catalog?.now,clock.full,clock.day)}</p>}{ticket.status==='booked'&&<p id={'arrival-'+ticket.id}>{arrivalText(ticket.scheduledAt!,own?.now??catalog?.now??0,clock.full)}</p>}<div className="guest-ticket-actions">{['waiting','booked','called'].includes(ticket.status)&&<button className="btn" disabled={locked} onClick={()=>void run(()=>command({type:'cancel',ticketId:ticket.id,ticketVersion:ticket.version}))}>{t('guest.ticket.cancel')}</button>}{ticket.status==='booked'&&<button className="btn primary" aria-describedby={'arrival-'+ticket.id} disabled={locked} onClick={()=>void run(()=>command({type:'checkin',ticketId:ticket.id,ticketVersion:ticket.version}))}>{t('guest.ticket.checkin')}</button>}<button className="btn" disabled={locked} onClick={()=>void run(async()=>{const b=await post('/guest/'+entry+'/tickets/'+ticket.id+'/recovery');if(!knownTickets.current.includes(ticket.id))throw Error(t('guest.access.ticket'));linkTicket.current=ticket.id;setLinkExpires(b.expiresAt);setLink(location.origin+'/?claim=1#ticket='+b.secret);})}>{t('guest.ticket.recovery')}</button></div>{(own.contact?.available||ticket.contact)&&<TicketContact key={ticket.id} id={ticket.id} number={ticket.number} status={ticket.status} contact={ticket.contact} notice={own.contact?.notice||''} disabled={locked} add={destination=>void run(async()=>{await post('/guest/'+entry+'/tickets/'+ticket.id+'/contact',{destination,noticeVersion:own.contact?.noticeVersion});await refresh();setNotice(t('contact.saved',{number:ticket.number}));})} withdraw={()=>void run(async()=>{await post('/guest/'+entry+'/tickets/'+ticket.id+'/contact/withdraw');await refresh();setNotice(t('contact.stopped',{number:ticket.number}));})}/>}</article>)}</section>}
 {link&&<section className="guest-panel guest-recovery" role="region" aria-labelledby="guest-recovery-title"><h2 id="guest-recovery-title">{t('guest.recovery.title')}</h2><p>{t('guest.recovery.note')}</p><p>{t('guest.recovery.expires',{time:clock.full(linkExpires)})}</p><label>{t('guest.recovery.label')}<input readOnly value={link}/></label><button className="btn" onClick={()=>hideLink()}>{t('guest.recovery.hide')}</button></section>}
 {session&&<section className="guest-panel guest-access-panel"><p className="guest-access-cutoff">{t('guest.access.ends',{time:clock.full(own?.expiresAt||session.expiresAt)})}</p><details><summary>{t('guest.access.summary')}</summary><p>{t('guest.access.note')}</p><button className="btn" disabled={busy} onClick={()=>void run(async()=>{await post('/guest/logout');clear();channel.current?.postMessage('forgotten');await bootstrap();})}>{t('guest.access.forget')}</button><p className="guest-help">{t('clock.workspace',{time:clock.full(own?.now??catalog?.now??session.serverNow)})}</p></details></section>}
 </aside></div>
 </>}
 {boardEntry||claim?<p className="mini-note">{t('guest.retention')} <a href="/retention-policy" target="_blank" rel="noreferrer">{t('guest.retention.policy')}</a></p>:<footer className="guest-footer"><span>{t('brand.powered')}</span><details className="guest-retention"><summary>{t('guest.retention.summary')}</summary><p>{t('guest.retention')}</p></details><a href="/retention-policy" target="_blank" rel="noreferrer">{t('guest.retention.policy')}</a></footer>}
 </main>;
}

export function TicketGuestControls({ticketId,session,onInvalid,busy}:{ticketId:string;session:StaffSession;onInvalid:()=>void;busy:boolean}){
 const [link,setLink]=useState(''),[error,setError]=useState(''),[working,setWorking]=useState(false);
 const active=useRef(true);useEffect(()=>{active.current=true;return()=>{active.current=false;};},[]);
 async function change(issue:boolean){
  if(working)return;setWorking(true);setLink('');setError('');
  try{const r=await fetch('/api/tickets/'+ticketId+(issue?'/guest-link':'/revoke-guest'),{method:'POST',headers:json(session.csrf),body:'{}'});if(!active.current)return;if(r.status===401||r.status===403||(r.ok&&!staffMatch(r,session))){onInvalid();return;}const b=await r.json();if(!r.ok)throw Error(b.error||t('desk.access.failed'));if(active.current&&issue)setLink(location.origin+'/?claim=1#ticket='+b.secret);}catch{if(active.current)setError(t('desk.access.retry'));}finally{if(active.current)setWorking(false);}
 }
 return <div className="guest-access"><p className="mini-note">{t('desk.access.note')}</p><button className="btn small" disabled={busy||working} onClick={()=>void change(true)}>{t('desk.access.replace')}</button><button className="btn small" disabled={busy||working} onClick={()=>void change(false)}>{t('desk.access.revoke')}</button>{error&&<p role="alert">{error}</p>}{link&&<><p>{t('desk.claim.note')}</p><label>{t('desk.claim.label')}<input readOnly value={link}/></label><button className="btn small" onClick={()=>setLink('')}>{t('desk.claim.hide')}</button></>}</div>;
}

export function PublicAccessSettings({session,onInvalid}:{session:StaffSession;onInvalid:()=>void}){
 const [entry,setEntry]=useState<string|null>(null),[guest,setGuest]=useState(false),[board,setBoard]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[loaded,setLoaded]=useState(false);
 useEffect(()=>{let active=true;fetch('/api/access').then(async r=>{if(!active)return;if(r.status===401||r.status===403||(r.ok&&!staffMatch(r,session))){onInvalid();return;}if(!r.ok)throw Error();const b=await r.json();if(active){setEntry(b.entry);setGuest(b.guestEnabled);setBoard(b.boardEnabled);setLoaded(true);}}).catch(()=>{if(active)setError(t('desk.public.load'));});return()=>{active=false;};},[]);
 async function save(){setBusy(true);setError('');try{const r=await fetch('/api/access',{method:'POST',headers:json(session.csrf),body:JSON.stringify({guestEnabled:guest,boardEnabled:board})});if(r.status===401||r.status===403||(r.ok&&!staffMatch(r,session))){onInvalid();return;}if(!r.ok)throw Error();const b=await r.json();setEntry(b.entry);setGuest(b.guestEnabled);setBoard(b.boardEnabled);}catch{setError(t('desk.public.save'));}finally{setBusy(false);}}
 return <section className="card"><h2>{t('desk.public.title')}</h2><p>{t('desk.public.note')}</p>{error&&<p role="alert">{error}</p>}<label><input type="checkbox" disabled={busy||!loaded} checked={guest} onChange={e=>setGuest(e.target.checked)}/>{t('desk.public.guest')}</label><label><input type="checkbox" disabled={busy||!loaded} checked={board} onChange={e=>setBoard(e.target.checked)}/>{t('desk.public.board')}</label><button className="btn primary" disabled={busy||!loaded} onClick={()=>void save()}>{t('desk.public.submit')}</button>{entry&&<p>{guest&&<a href={'/?guest='+entry} target="_blank" rel="noreferrer">{t('desk.public.open.guest')}</a>} {board&&<a href={'/?board='+entry} target="_blank" rel="noreferrer">{t('desk.public.open.board')}</a>}</p>}</section>;
}

export function TicketGuestPanel({tickets,session,onInvalid,busy}:{tickets:{id:string;number:string;status:string}[];session:StaffSession;onInvalid:()=>void;busy:boolean}){
 const [chosen,setChosen]=useState('');
 const selected=tickets.find(ticket=>ticket.id===chosen)||tickets[0];
 return <section className="card"><h2>{t('desk.tickets.title')}</h2><p>{t('desk.tickets.note')}</p>{selected?<><label>{t('desk.tickets.label')}<select value={selected.id} onChange={e=>setChosen(e.target.value)}>{tickets.map(ticket=><option value={ticket.id} key={ticket.id}>{ticket.number} · {statusWord(ticket.status)}</option>)}</select></label><TicketGuestControls key={selected.id+session.csrf} ticketId={selected.id} session={session} onInvalid={onInvalid} busy={busy}/></>:<p>{t('desk.tickets.none')}</p>}</section>;
}
