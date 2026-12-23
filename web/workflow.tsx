import {useEffect,useRef,type ReactNode} from 'react';
import {locale,t} from './text';
export type Availability={state:'open'|'closed'|'paused'|'expired';nextOpeningAt:number|null};
export type Estimate={minutes:number|null;uncertain:boolean;reason?:'paused'|'cutoff'};
// Demo orgs show times in their own business zone, 12-hour: a named zone (whose UTC offset follows
// daylight saving time) or an older org's fixed UTC offset in minutes. Other workspaces stay in UTC.
let shown:string|number|null=null,shownAt=Date.now();
export const showZone=(zone:string|number|null,at:number)=>{shown=zone;shownAt=at;};
export const utcLabel=(m:number)=>{const a=Math.abs(m);return 'UTC'+(m<0?'−':'+')+Math.floor(a/60)+(a%60?':'+String(a%60).padStart(2,'0'):'');};
// Minutes east of UTC that a named zone uses at an instant.
export const offsetAt=(zone:string,at:number)=>{
 try{const name=new Intl.DateTimeFormat('en-US',{timeZone:zone,timeZoneName:'longOffset'}).formatToParts(at).find(p=>p.type==='timeZoneName')?.value??'';
  const m=/GMT([+-])(\d\d):(\d\d)/.exec(name);return m?(m[1]==='-'?-1:1)*(Number(m[2])*60+Number(m[3])):0;}catch{return 0;}
};
const utcAliases=new Set(['UTC','Etc/UTC','Etc/UCT','UCT','Etc/GMT','GMT','Etc/Universal','Universal','Etc/Zulu','Zulu','Etc/Greenwich','Greenwich','Etc/GMT0','GMT0','Etc/GMT+0','Etc/GMT-0']);
// The place a named zone is called after: America/Argentina/Buenos_Aires → Buenos Aires.
export const zonePlace=(zone:string)=>zone.split('/').at(-1)!.replaceAll('_',' ');
// A compact zone name with its offset at an instant: "New York · UTC−5", or just "UTC−4" / "UTC+0".
export const zoneName=(zone:string|number,at:number)=>typeof zone==='number'?utcLabel(zone):utcAliases.has(zone)||zone.startsWith('Etc/')?utcLabel(offsetAt(zone,at)):zonePlace(zone)+' · '+utcLabel(offsetAt(zone,at));
const offsetOf=(at:number)=>typeof shown==='string'?offsetAt(shown,at):shown??0;
// The zone that clockTime/shortDate times are shown in: the org's business zone for sandboxes, otherwise plain UTC.
export const zoneLabel=()=>shown===null?'UTC':zoneName(shown,shownAt);
const inZone=(at:number,o:Intl.DateTimeFormatOptions)=>typeof shown==='string'?new Date(at).toLocaleString(locale(true),{...o,timeZone:shown}):new Date(at+(shown??0)*60000).toLocaleString(locale(true),{...o,timeZone:'UTC'});
export const clockTime=(at:number)=>shown===null?new Date(at).toLocaleTimeString(locale(),{hour:'2-digit',minute:'2-digit',timeZone:'UTC'}):inZone(at,{hour:'numeric',minute:'2-digit'});
export const shortDate=(at:number)=>shown===null?new Date(at).toLocaleDateString(locale(),{day:'numeric',month:'short',timeZone:'UTC'}):inZone(at,{day:'numeric',month:'short'});
// Dated times always name their zone's offset at that instant, so a booking, an opening or a
// check-in window is never ambiguous, even across a daylight saving change.
export const datedTime=(at:number)=>shown===null?new Date(at).toLocaleString(locale(),{day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit',timeZone:'UTC'})+' UTC':inZone(at,{weekday:'short',day:'numeric',month:'short',year:'numeric',hour:'numeric',minute:'2-digit'})+' '+utcLabel(offsetOf(at));
// One wording for every customer view: whether joining and booking work right now, why, and what happens next.
export type AvailabilityText={title:string;detail:string;join:string;book:string};
export function availabilityText(value:Availability|undefined,{format=datedTime,ends=false}:{format?:(at:number)=>string;ends?:boolean}={}):AvailabilityText|null{
 if(!value)return null;
 if(value.state==='open')return {title:t('availability.open.title'),detail:t('availability.open.detail'),join:'',book:''};
 if(value.state==='closed'){
  // A demo previews 30 days of bookings past its own deletion; elsewhere no opening means no bookable day.
  // Each case is one whole sentence in the catalogue, so a translator never joins fragments.
  const opening=value.nextOpeningAt?format(value.nextOpeningAt):null,title=t('availability.closed.title');
  if(opening)return {title,detail:t('availability.closed.opens.detail',{opening}),join:t('availability.closed.opens.join',{opening}),book:t('availability.closed.book')};
  if(ends)return {title,detail:t('availability.closed.demo.detail'),join:t('availability.closed.demo.join'),book:t('availability.closed.book')};
  return {title,detail:t('availability.closed.none.detail'),join:t('availability.closed.none.join'),book:t('availability.closed.none.book')};
 }
 if(value.state==='paused')return {title:t('availability.paused.title'),detail:t('availability.paused.detail'),join:t('availability.paused.join'),book:t('availability.paused.book')};
 return {title:t('availability.expired.title'),detail:t('availability.expired.detail'),join:t('availability.expired.join'),book:t('availability.expired.book')};
}
export function AvailabilityNotice({value,now,ends}:{value?:Availability;now?:number;ends?:boolean}){
 const text=availabilityText(value,{ends});
 if(!text)return null;
 return <>{now!==undefined&&<p className="workspace-clock">{t('clock.workspace',{time:datedTime(now)})}</p>}<p className={'availability-note '+value!.state}><strong>{text.title}</strong> {text.detail}</p></>;
}
// The reason an action is limited, shown beside the action itself; the action names it with aria-describedby.
export function ActionNote({id,text}:{id:string;text:string}){return text?<p className="action-note" id={id}>{text}</p>:null;}
// Customer-facing words for each ticket state, the same on every screen.
const STATUS:Record<string,()=>string>={waiting:()=>t('status.waiting'),booked:()=>t('status.booked'),called:()=>t('status.called'),serving:()=>t('status.serving'),completed:()=>t('status.completed'),cancelled:()=>t('status.cancelled')};
// The server's own word for a state or a role, where a staff page shows it as it is.
const WORD:Record<string,()=>string>={waiting:()=>t('status.word.waiting'),booked:()=>t('status.word.booked'),called:()=>t('status.word.called'),serving:()=>t('status.word.serving'),completed:()=>t('status.word.completed'),cancelled:()=>t('status.word.cancelled')};
const ROLE:Record<string,()=>string>={admin:()=>t('role.word.admin'),staff:()=>t('role.word.staff')};
export const statusWord=(status:string):string=>Object.hasOwn(WORD,status)?WORD[status]():status;
export const roleWord=(role:string|null):string=>role&&Object.hasOwn(ROLE,role)?ROLE[role]():role??'';
export const statusLabel=(status:string):string|undefined=>Object.hasOwn(STATUS,status)?STATUS[status]():undefined;
export function estimateText(value:Estimate|undefined,now?:number,format=datedTime,day=shortDate){
 if(!value)return t('estimate.none');
 if(value.minutes===null)return value.reason==='cutoff'?t('estimate.cutoff'):t('estimate.unstaffed');
 const at=now===undefined?null:now+value.minutes*60000;
 // Compare business days in the displayed zone, not UTC dates.
 const nextDay=at!==null&&day(at)!==day(now!);
 const minutes=value.minutes;
 if(nextDay)return value.uncertain?t('estimate.wait.at.delayed',{minutes,time:format(at!)}):t('estimate.wait.at',{minutes,time:format(at!)});
 return value.uncertain?t('estimate.wait.delayed',{minutes}):t('estimate.wait',{minutes});
}
export function arrivalText(at:number,now:number,format=datedTime){
 if(now<at-15*60000)return t('arrival.early',{time:format(at-15*60000)});
 if(now>at+10*60000)return t('arrival.late');
 return t('arrival.now');
}
export function Modal({titleId,descriptionId,onClose,children}:{titleId:string;descriptionId:string;onClose:()=>void;children:ReactNode}){
 const ref=useRef<HTMLDialogElement>(null),returnTo=useRef<Element|null>(null);
 useEffect(()=>{
  const dialog=ref.current!;returnTo.current=document.activeElement;
  dialog.showModal();
  return()=>{
   dialog.close();
   const target=returnTo.current;
   if(target instanceof HTMLElement&&target.isConnected)target.focus();
   else document.querySelector<HTMLElement>('main h1')?.focus();
  };
 },[]);
 return <dialog className="modal" ref={ref} aria-labelledby={titleId} aria-describedby={descriptionId} onCancel={e=>{e.preventDefault();onClose();}} onKeyDown={e=>{
  if(e.key!=='Tab')return;
  const elements=Array.from(e.currentTarget.querySelectorAll<HTMLElement>('button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])')).filter(node=>node.getClientRects().length>0);
  const first=elements[0],last=elements[elements.length-1];
  if(!first){e.preventDefault();e.currentTarget.focus();}
  else if(e.shiftKey&&(document.activeElement===first||!e.currentTarget.contains(document.activeElement))){e.preventDefault();last.focus();}
  else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
 }}>{children}</dialog>;
}
// Refocus only if the command removed the focused control, never on background polls. The heading
// takes focus for keyboard and screen-reader users without scrolling the page away from their work.
// The screen can update a few frames after the answer arrives, so look again before giving up.
export function keepActionFocus(){
 const previous=document.activeElement;
 return ()=>{
  let frames=0;
  const settle=()=>{
   if(!(previous instanceof HTMLElement))return;
   if(previous.isConnected){if(++frames<12)requestAnimationFrame(settle);return;}
   if(!document.activeElement||document.activeElement===document.body)document.querySelector<HTMLElement>('main h1')?.focus({preventScroll:true});
  };
  requestAnimationFrame(settle);
 };
}
