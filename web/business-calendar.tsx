import {useEffect,useState,type ReactNode} from 'react';
import {ChevronLeft,ChevronRight} from 'lucide-react';
import {limitedFetch as fetch,poll} from './network';
import {WeekdayChoice,ZoneSelect} from './sandbox';
import {offsetAt,utcLabel,zonePlace} from './workflow';
import {locale,t} from './text';

export type CalendarException={date:string;closed:boolean;opening:number|null;closing:number|null;reason:string};
export type BusinessCalendar={bookingDays:30;timeZone:string;weekdays:number[];opening:number;closing:number;exceptions:CalendarException[]};
type CalendarDay={date:string;closed:boolean;opening:number;closing:number;reason:string;holiday:{name:string;tentative:boolean}|null;withinBookingWindow:boolean};
type Month={year:number;month:number;timeZone:string;days:CalendarDay[];holidaysComplete:boolean;holidaySource:string|null;now:number;expiresAt:number|null};
// Asked for when a calendar is drawn, so the names follow the language in use.
const months=()=>Array.from({length:12},(_,i)=>new Date(Date.UTC(2026,i,1)).toLocaleString(locale(),{month:'long',timeZone:'UTC'}));
// Monday first; 5 January 2026 was a Monday.
const weekdays=()=>Array.from({length:7},(_,i)=>new Date(Date.UTC(2026,0,5+i)).toLocaleDateString(locale(),{weekday:'narrow',timeZone:'UTC'}));
const namedDate=(day:string)=>new Date(day+'T12:00:00Z').toLocaleDateString(locale(),{weekday:'long',day:'numeric',month:'long',year:'numeric',timeZone:'UTC'});
const minuteText=(value:number)=>String(Math.floor(value/60)).padStart(2,'0')+':'+String(value%60).padStart(2,'0');
const inputTime=(value:number)=>value===1440?'00:00':minuteText(value);
const minutes=(value:string)=>Number(value.split(':')[0])*60+Number(value.split(':')[1]);
const closingMinutes=(value:string)=>value==='00:00'?1440:minutes(value);
// The server names the zone business dates follow: an IANA zone, or an older demo org's fixed 'UTC±HH:MM'.
export function zoneText(zone?:string,at=Date.now()){
 if(!zone)return t('zone.business');
 if(zone==='UTC')return 'UTC';
 const fixed=/^UTC([+-])(\d\d):(\d\d)$/.exec(zone);
 return fixed?utcLabel((fixed[1]==='-'?-1:1)*(Number(fixed[2])*60+Number(fixed[3]))):t('zone.named',{place:zonePlace(zone),offset:utcLabel(offsetAt(zone,at))});
}

export function BookingCalendar({entry,source,generation,now,date,onDate}:{entry:string;source?:string;generation:string;now:number;date:string;onDate:(date:string)=>void}){
 const [view,setView]=useState(()=>new Date(now).toISOString().slice(0,7)),[month,setMonth]=useState<Month|null>(null),[error,setError]=useState('');
 const [year,number]=view.split('-').map(Number);
 useEffect(()=>{let active=true;setMonth(null);setError('');const stop=poll(async()=>{try{const r=await fetch((source??'/public/'+entry+'/calendar')+'?year='+year+'&month='+number);if(!r.ok)throw Error(t('calendar.unavailable'));const value=await r.json();if(active){setMonth(value);setError('');}}catch(e){if(active){setMonth(null);setError((e as Error).message);}}},30000);return()=>{active=false;stop();};},[entry,source,generation,year,number]);
 const selected=month?.days.find(d=>d.date===date);
 const firstWeekday=(new Date(Date.UTC(year,number-1,1)).getUTCDay()+6)%7;
 const change=(y:number,m:number)=>{if(y>=2000&&y<=2100){const next=y+'-'+String(m).padStart(2,'0');setView(next);onDate(next+'-01');}};
 const move=(amount:number)=>{const d=new Date(Date.UTC(year,number-1+amount,1));change(d.getUTCFullYear(),d.getUTCMonth()+1);};
 const monthNames=months();
 const earliest=Math.min(new Date(now).getUTCFullYear(),year),latest=Math.max(earliest+10,year);
 return <section className="guest-calendar" aria-label={t('calendar.label')}><div className="guest-calendar-navigation"><button type="button" aria-label={t('calendar.previous')} onClick={()=>move(-1)} disabled={year===2000&&number===1}><ChevronLeft size={18} aria-hidden="true"/></button><label><span className="sr-only">{t('calendar.month')}</span><select aria-label={t('calendar.month')} value={number} onChange={e=>change(year,Number(e.target.value))}>{monthNames.map((m,i)=><option value={i+1} key={m}>{m}</option>)}</select></label><label><span className="sr-only">{t('calendar.year')}</span><select aria-label={t('calendar.year')} value={year} onChange={e=>change(Number(e.target.value),number)}>{Array.from({length:latest-earliest+1},(_,i)=>earliest+i).map(y=><option value={y} key={y}>{y}</option>)}</select></label><button type="button" aria-label={t('calendar.next')} onClick={()=>move(1)} disabled={year===2100&&number===12}><ChevronRight size={18} aria-hidden="true"/></button></div>
  <p className="guest-help">{t('calendar.follows',{zone:zoneText(month?.timeZone)})}</p>
  {error?<p role="alert">{error}</p>:!month?<p role="status">{t('calendar.loading')}</p>:<><div className="guest-month-grid" role="group" aria-label={monthNames[number-1]+' '+year}>{weekdays().map((day,i)=><span className="guest-weekday" key={i} aria-hidden="true">{day}</span>)}{Array.from({length:firstWeekday},(_,i)=><span key={'blank'+i} aria-hidden="true"/>)}{month.days.map(day=><button type="button" key={day.date} className={(day.closed?'closed ':'')+(day.holiday?'holiday':'')} aria-pressed={day.date===date} aria-label={namedDate(day.date)+(day.holiday?' · '+(day.holiday.tentative?t('calendar.tentative',{name:day.holiday.name}):day.holiday.name):'')+' · '+(day.closed?day.reason||t('calendar.closed'):!day.withinBookingWindow?t('calendar.outside'):t('calendar.open'))} onClick={()=>onDate(day.date)}><span>{Number(day.date.slice(-2))}</span>{day.holiday&&<span className="guest-holiday-mark" aria-hidden="true">●</span>}</button>)}</div><p className="guest-calendar-legend"><span>{t('calendar.legend.holiday')}</span><span className="closed">{t('calendar.legend.closed')}</span></p>{!month.holidaysComplete&&<p className="guest-help">{t('calendar.holidays.partial',{year})}</p>}{selected&&<p className="guest-calendar-day-note" aria-live="polite"><strong>{namedDate(selected.date)}</strong>{selected.holiday&&<span>{selected.holiday.tentative?t('calendar.tentative.date',{name:selected.holiday.name}):selected.holiday.name}</span>}<span>{selected.closed?(selected.reason||t('calendar.closed')):!selected.withinBookingWindow?t('calendar.outside.note'):minuteText(selected.opening)+'–'+minuteText(selected.closing)+' · '+zoneText(month.timeZone)}</span></p>}</>}
 </section>;
}

// zoneControl: a demo org's own time zone form. Its calendar always follows the org's zone, so the
// calendar's stored zone is kept unchanged; other workspaces choose the calendar's zone here.
export function CalendarSettings({calendar,opening,closing,busy,save,zoneControl}:{calendar?:BusinessCalendar;opening:number;closing:number;busy:boolean;save:(value:BusinessCalendar)=>void;zoneControl?:ReactNode}){
 const [zone,setZone]=useState(calendar?.timeZone||'UTC'),[weekdays,setWeekdays]=useState(calendar?.weekdays??[0,1,2,3,4]);
 const [open,setOpen]=useState(inputTime(calendar?.opening??opening*60)),[close,setClose]=useState(inputTime(calendar?.closing??closing*60));
 const [date,setDate]=useState(''),[closed,setClosed]=useState(true),[specialOpen,setSpecialOpen]=useState(open),[specialClose,setSpecialClose]=useState(close),[reason,setReason]=useState(''),[error,setError]=useState('');
 const value=(exceptions=calendar?.exceptions??[]):BusinessCalendar=>({bookingDays:calendar?.bookingDays??30,timeZone:zone,weekdays,opening:minutes(open),closing:closingMinutes(close),exceptions});
 const withExceptions=(exceptions:CalendarException[]):BusinessCalendar=>({...calendar??value(),exceptions});
 function storeException(){if(!date)return;const replacement={date,closed,opening:closed?null:minutes(specialOpen),closing:closed?null:closingMinutes(specialClose),reason};if(!closed&&replacement.opening!>=replacement.closing!){setError(t('calendar.settings.order'));return;}setError('');save(withExceptions([...(calendar?.exceptions??[]).filter(item=>item.date!==date),replacement]));}
 return <section className="card business-calendar-settings"><h2>{t('calendar.settings.title')}</h2><p>{zoneControl?t('calendar.settings.intro.own',{rest:t('calendar.settings.intro')}):t('calendar.settings.intro')}</p>{zoneControl&&<div className="calendar-zone">{zoneControl}</div>}<p>{t('calendar.settings.window',{days:30})}</p>{error&&<p role="alert">{error}</p>}
 <form onSubmit={e=>{e.preventDefault();if(minutes(open)>=closingMinutes(close)){setError(t('calendar.settings.order'));return;}setError('');save(value());}}>{!zoneControl&&<ZoneSelect label={t('calendar.settings.zone')} value={zone} onChange={setZone} at={Date.now()}/>}<WeekdayChoice legend={t('calendar.settings.days')} value={weekdays} onChange={setWeekdays}/><div className="form-row"><label>{t('calendar.settings.opening')}<input type="time" required value={open} onChange={e=>setOpen(e.target.value)}/></label><label>{t('calendar.settings.closing')}<input type="time" required value={close} onChange={e=>setClose(e.target.value)}/></label></div><p>{t('calendar.settings.midnight')}</p><button className="btn primary" disabled={busy}>{t('calendar.settings.save')}</button></form>
 <h3>{t('calendar.settings.overrides')}</h3><form onSubmit={e=>{e.preventDefault();storeException();}}><label>{t('calendar.settings.override.date')}<input type="date" required value={date} onChange={e=>setDate(e.target.value)}/></label><label>{t('calendar.settings.override.rule')}<select aria-label={t('calendar.settings.override.rule')} value={closed?'closed':'open'} onChange={e=>setClosed(e.target.value==='closed')}><option value="closed">{t('calendar.settings.override.closed')}</option><option value="open">{t('calendar.settings.override.open')}</option></select></label>{!closed&&<div className="form-row"><label>{t('calendar.settings.override.opening')}<input type="time" required value={specialOpen} onChange={e=>setSpecialOpen(e.target.value)}/></label><label>{t('calendar.settings.override.closing')}<input type="time" required value={specialClose} onChange={e=>setSpecialClose(e.target.value)}/></label></div>}<label>{t('calendar.settings.override.note')}<input maxLength={120} value={reason} onChange={e=>setReason(e.target.value)}/></label><button className="btn primary" disabled={busy||!date||((calendar?.exceptions.length??0)>=128&&!calendar?.exceptions.some(item=>item.date===date))}>{t('calendar.settings.override.save')}</button></form>
 {(calendar?.exceptions??[]).map(item=><div className="calendar-override" key={item.date}><div><strong>{namedDate(item.date)}</strong><p>{item.closed?t('calendar.settings.closed'):minuteText(item.opening!)+'–'+minuteText(item.closing!)}{item.reason?' · '+item.reason:''}</p></div><button className="btn" disabled={busy} aria-label={t('calendar.settings.remove.for',{date:item.date})} onClick={()=>save(withExceptions(calendar!.exceptions.filter(d=>d.date!==item.date)))}>{t('calendar.settings.remove')}</button></div>)}
 </section>;
}
