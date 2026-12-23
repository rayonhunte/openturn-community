import {useState} from 'react';
import {CalendarDays,Clock3,Ticket} from 'lucide-react';
import {ActionNote,availabilityText,type Availability} from './workflow';
import {BookingCalendar} from './business-calendar';
import {locale,t} from './text';

export type GuestCatalog={generation:string;now:number;open:number;close:number;timeZone?:string;bookingDays?:number;workspaceExpiresAt?:number|null;availability?:Availability;services:{id:string;name:string;duration:number;description:string}[]};
export type GuestOffer={at:number;offer:string;bay:string};
export type GuestClock=ReturnType<typeof guestClock>;

// Presentation only: commands always submit the server-issued offer unchanged.
export function guestClock(utc:boolean,now:number){
 const zone=utc?'UTC':Intl.DateTimeFormat().resolvedOptions().timeZone;
 const date=(at:number,options:Intl.DateTimeFormatOptions)=>new Date(at).toLocaleString(locale(),{...options,timeZone:zone});
 const labelAt=(at:number)=>{
  // Read for its offset only, so the language asked is fixed.
  const offset=new Intl.DateTimeFormat('en-GB',{timeZone:zone,timeZoneName:'shortOffset'}).formatToParts(at).find(p=>p.type==='timeZoneName')?.value.replace('GMT','UTC').replace('-','−')||zone;
  return utc?'UTC':zone.split('/').at(-1)!.replaceAll('_',' ')+' · '+offset;
 };
 const label=labelAt(now);
 return {label,day:(at:number)=>date(at,{year:'numeric',month:'2-digit',day:'2-digit'}),
  date:(at:number)=>date(at,{weekday:'short',day:'numeric',month:'short'}),
  time:(at:number)=>date(at,{hour:'2-digit',minute:'2-digit'}),
  full:(at:number)=>date(at,{day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'})+' · '+labelAt(at)};
}

export const availabilityLabel=(value?:Availability)=>!value?t('badge.checking'):({open:t('badge.open'),closed:t('badge.closed'),paused:t('badge.paused'),expired:t('badge.expired')}[value.state]);

export function GuestBooking({entry,date,onDate,catalog,service,onService,offers,offersError,locked,clock,onJoin,onBook}:{entry:string;date:string;onDate:(date:string)=>void;catalog:GuestCatalog;service:string;onService:(id:string)=>void;offers:GuestOffer[]|null;offersError:boolean;locked:boolean;clock:GuestClock;onJoin:()=>void;onBook:(offer:string)=>void}){
 const [mode,setMode]=useState<'booking'|'queue'>('booking'),[day,setDay]=useState(''),[expandedDay,setExpandedDay]=useState('');
 const [selection,setSelection]=useState<{service:string;generation:string;at:number;bay:string}|null>(null);
 const days=[...new Map((offers??[]).map(o=>[clock.day(o.at),o.at])).entries()];
 const currentDay=days.some(([key])=>key===day)?day:days[0]?.[0];
 const slots=(offers??[]).filter(o=>clock.day(o.at)===currentDay);
 // Offers are re-encrypted on every poll. Keep the chosen time/bay only while it
 // is still offered for this service/generation, and use its latest opaque token.
 const selected=selection?.service===service&&selection.generation===catalog.generation?(offers??[]).find(o=>o.at===selection.at&&o.bay===selection.bay):undefined;
 const availability=catalog.availability,text=availabilityText(availability,{format:clock.full,ends:catalog.workspaceExpiresAt!=null});
 return <section className="guest-panel guest-booking" aria-labelledby="guest-booking-title">
  <div className="guest-section-heading"><div><p className="guest-eyebrow">{t('booking.eyebrow')}</p><h2 id="guest-booking-title">{t('booking.title')}</h2></div><CalendarDays size={22} aria-hidden="true"/></div>
  <div className="guest-visit-switch" role="group" aria-label={t('booking.type')}>
   <button type="button" aria-pressed={mode==='booking'} onClick={()=>setMode('booking')}>{t('booking.type.book')}</button>
   <button type="button" aria-pressed={mode==='queue'} onClick={()=>setMode('queue')}>{t('booking.type.join')}</button>
  </div>
  {text&&availability!.state!=='open'&&<p className="guest-availability"><strong>{text.title}</strong> {text.detail}</p>}
  <fieldset className="guest-services"><legend>{t('booking.service')}</legend>{catalog.services.map(s=><button type="button" className="guest-service" key={s.id} aria-pressed={s.id===service} onClick={()=>{setSelection(null);onService(s.id);}}><span className="guest-service-name"><span className="guest-service-radio" aria-hidden="true"/><strong>{s.name}</strong></span><span>{t('booking.duration',{minutes:s.duration})}</span></button>)}</fieldset>
  {!catalog.services.length&&<p className="guest-help">{t('booking.services.none')}</p>}
  {mode==='booking'?<div className="guest-booking-content">
   <div className="guest-section-heading"><h3>{t('booking.appointments')}</h3><span className="guest-zone-label">{clock.label}</span></div>
   <p className="guest-help">{catalog.workspaceExpiresAt!=null?t('booking.window.demo',{days:catalog.bookingDays??30,time:clock.full(catalog.workspaceExpiresAt)}):t('booking.window',{days:catalog.bookingDays??30})}</p>
   <BookingCalendar entry={entry} generation={catalog.generation} now={catalog.now} date={date} onDate={value=>{setSelection(null);onDate(value);}}/>
   {offersError?<p role="status" className="guest-help">{t('booking.times.failed')}</p>:offers===null?<p role="status" className="guest-help">{t('booking.times.loading')}</p>:!offers.length?<p className="guest-help">{t('booking.times.none')}</p>:<>
    <div className="guest-days" role="group" aria-label={t('booking.date')}>{days.map(([key,at])=><button type="button" aria-pressed={currentDay===key} key={key} onClick={()=>{setDay(key);setSelection(null);}}>{clock.date(at)}</button>)}</div>
    <div id="guest-appointment-times" className="guest-slots" role="group" aria-label={t('booking.time')}>{(expandedDay===currentDay?slots:slots.slice(0,6)).map(o=><button type="button" key={o.at+'-'+o.bay} aria-pressed={selected?.at===o.at&&selected?.bay===o.bay} aria-label={t('booking.slot.select',{time:clock.full(o.at),bay:o.bay})} disabled={locked} onClick={()=>setSelection({service,generation:catalog.generation,at:o.at,bay:o.bay})}><strong>{clock.time(o.at)}</strong><span>{o.bay}</span></button>)}</div>
    {slots.length>6&&<button type="button" className="guest-more-times" aria-controls="guest-appointment-times" aria-expanded={expandedDay===currentDay} onClick={()=>setExpandedDay(expandedDay===currentDay?'':currentDay??'')}>{expandedDay===currentDay?t('booking.times.fewer'):t('booking.times.more',{count:slots.length-6})}</button>}
   </>}
   <p className="guest-selection" aria-live="polite">{selected?t('booking.selected',{time:clock.full(selected.at),bay:selected.bay}):t('booking.choose')}</p>
   <ActionNote id="guest-book-note" text={text?.book??''}/>
   <button className="btn primary guest-primary" aria-describedby={text?.book?'guest-book-note':undefined} disabled={locked||!selected||!service} onClick={()=>{if(selected){onBook(selected.offer);setSelection(null);}}}><CalendarDays size={18} aria-hidden="true"/>{t('booking.submit')}</button>
   <p className="guest-help">{t('booking.capacity')}</p>
  </div>:<div className="guest-queue-content"><Clock3 size={24} aria-hidden="true"/><h3>{t('booking.queue.title',{service:catalog.services.find(s=>s.id===service)?.name||t('booking.queue.service')})}</h3><p>{t('booking.queue.note')}</p><ActionNote id="guest-join-note" text={text?.join??''}/><button className="btn primary guest-primary" aria-describedby={text?.join?'guest-join-note':undefined} disabled={locked||!service} onClick={onJoin}><Ticket size={18} aria-hidden="true"/>{t('booking.queue.submit')}</button></div>}
  <p className="guest-help guest-limits">{t('booking.limits')}</p>
 </section>;
}
