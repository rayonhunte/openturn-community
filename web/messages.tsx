import {limitedFetch as fetch} from './network';
import {useEffect,useRef,useState} from 'react';
import {locale,plural,t} from './text';

export type StaffSession={csrf:string;role:string|null;scope:{tenant_id:string;workspace_id:string}|null};
export const staffMatch=(r:Response,s:StaffSession)=>r.headers.get('x-openturn-session')===s.csrf&&r.headers.get('x-openturn-role')===s.role&&r.headers.get('x-openturn-tenant')===s.scope?.tenant_id&&r.headers.get('x-openturn-workspace')===s.scope?.workspace_id;
type Overview={enabled:boolean;dailyCap:number;usedToday:number;cappedToday:number;tickets:{ticketId:string;number:string;destination:string;delivery:string;returning:null|{visits:number;firstVisit:number;lastVisit:number;services:string[]}}[]};
const day=(at:number)=>new Date(at).toLocaleDateString(locale(),{timeZone:'UTC',dateStyle:'medium'});
const OPEN=['waiting','booked','called'];

// The customer's own optional email for one ticket. The notice shown is the one recorded with their consent.
export function TicketContact({id,number,status,contact,notice,disabled,add,withdraw}:{id:string;number:string;status:string;contact:string|null|undefined;notice:string;disabled:boolean;add:(address:string)=>void;withdraw:()=>void}){
 const [value,setValue]=useState('');
 if(contact)return <div className="ticket-contact"><p>{t('contact.current',{number,address:contact})}</p><button className="btn" disabled={disabled} onClick={withdraw}>{t('contact.stop',{number})}</button></div>;
 if(!OPEN.includes(status))return null;
 return <form className="ticket-contact" onSubmit={e=>{e.preventDefault();add(value);}}><label>{t('contact.label',{number})}<input type="email" autoComplete="email" maxLength={254} required value={value} onChange={e=>setValue(e.target.value)} aria-describedby={'contact-notice-'+id}/></label><p className="mini-note" id={'contact-notice-'+id}>{notice}</p><button className="btn" disabled={disabled||!value.trim()}>{t('contact.start',{number})}</button></form>;
}

// Loaded only when staff open the tab; nothing here polls.
export function CustomerMessages({session,onInvalid,services}:{session:StaffSession;onInvalid:()=>void;services:{id:string;name:string}[]}){
 const [view,setView]=useState<Overview|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const active=useRef(true);
 async function load(){
  setBusy(true);setError('');
  try{const r=await fetch('/api/notifications');if(!active.current)return;if(r.status===401||r.status===403||(r.ok&&!staffMatch(r,session))){onInvalid();return;}if(!r.ok)throw Error();const b=await r.json();if(active.current)setView(b);}
  catch{if(active.current)setError(t('messages.load.failed'));}
  finally{if(active.current)setBusy(false);}
 }
 useEffect(()=>{active.current=true;void load();return()=>{active.current=false;};},[]);
 const name=(id:string)=>services.find(s=>s.id===id)?.name||id;
 const limit=!view?.enabled?'':view.cappedToday>0?plural('messages.limit.reached',view.cappedToday):view.usedToday>=view.dailyCap*.8?t('messages.limit.close'):'';
 return <section className="card"><h2>{t('messages.title')}</h2>
 {error&&<p role="alert">{error}</p>}
 {!view&&!error&&<p role="status">{t('messages.loading')}</p>}
 {view&&!view.enabled&&<p>{t('messages.off')}</p>}
 {view?.enabled&&<><p>{t('messages.used',{used:view.usedToday,cap:view.dailyCap})}</p>
 {limit&&<p role="status" className="note">{limit}</p>}
 {!view.tickets.length&&<p>{t('messages.none')}</p>}
 {view.tickets.map(row=><div className="ticket-row" key={row.ticketId}><strong>{row.number}</strong><span>{row.destination} · {row.delivery}</span>{row.returning&&<span>{t('messages.returning',{visits:plural('messages.returning.visits',row.returning.visits),first:day(row.returning.firstVisit),last:day(row.returning.lastVisit)})}{row.returning.services.length>0&&' · '+row.returning.services.map(name).join(', ')}</span>}</div>)}</>}
 <button className="btn" disabled={busy} onClick={()=>void load()}>{t('messages.refresh')}</button></section>;
}
