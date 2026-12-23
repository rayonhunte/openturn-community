import {useMemo,useState} from 'react';
import {ArrowRight,Plus,Store,Trash2} from 'lucide-react';
import {offsetAt,utcLabel,zoneName} from './workflow';
import {t} from './text';
// The starting limits, as in backend/domain.py SANDBOX_MAX_SERVICES/LANES. A business may raise its own up to the ceiling.
export const MAX_SERVICES=8,MAX_LANES=6,CEILING={services:50,bays:30};
type Row={name:string;duration:number};
const headers={'Content-Type':'application/json','x-openturn-demo':'local'};
// The visitor's own offset from UTC in minutes, and their named time zone (e.g. America/Toronto).
export const browserOffset=()=>-new Date().getTimezoneOffset();
export const browserZone=()=>{try{return Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';}catch{return 'UTC';}};
// Named zones this browser knows, UTC first. The server checks every name against its own list.
export function timeZones(...extra:string[]){
 let known:string[]=[];try{known=Intl.supportedValuesOf('timeZone');}catch{/* older browsers: UTC and extras only */}
 return [...new Set(['UTC',...extra.filter(Boolean),...known])];
}
// A new demo org's zone: the browser's named zone, or its current offset if the browser has no name for it.
export const browserZonePayload=():{timeZone:string}|{tzOffset:number}=>{const zone=browserZone();return timeZones().includes(zone)?{timeZone:zone}:{tzOffset:browserOffset()};};
export const weekdayNames=()=>[t('business.weekday.monday'),t('business.weekday.tuesday'),t('business.weekday.wednesday'),t('business.weekday.thursday'),t('business.weekday.friday'),t('business.weekday.saturday'),t('business.weekday.sunday')];
export function WeekdayChoice({legend,value,onChange}:{legend:string;value:number[];onChange:(days:number[])=>void}){
 return <fieldset><legend>{legend}</legend><div className="calendar-weekdays">{weekdayNames().map((day,i)=><label key={day}><input type="checkbox" checked={value.includes(i)} onChange={e=>onChange(e.target.checked?[...value,i].sort():value.filter(d=>d!==i))}/>{day}</label>)}</div></fieldset>;
}
// Every named zone, grouped by region, with its UTC offset at ``at`` (offsets change with daylight saving).
export function ZoneSelect({label,value,onChange,at,placeholder}:{label:string;value:string;onChange:(zone:string)=>void;at:number;placeholder?:string}){
 const groups=useMemo(()=>{const map=new Map<string,string[]>();
  for(const zone of timeZones(value,browserZone())){const region=zone.includes('/')?zone.split('/')[0]:'';map.set(region,[...(map.get(region)??[]),zone]);}
  return [...map.entries()];},[value]);
 return <label>{label}<select aria-label={label} value={value} onChange={e=>onChange(e.target.value)}>
  {placeholder&&<option value="" disabled>{placeholder}</option>}
  {groups.map(([region,zones])=><optgroup key={region} label={region||t('business.zone.general')}>{zones.map(zone=><option key={zone} value={zone}>{zone.replaceAll('_',' ')} · {utcLabel(offsetAt(zone,at))}</option>)}</optgroup>)}
 </select></label>;
}
export const hourLabel=(h:number)=>{const time=h%24<12?t('business.hour.am',{hour:h%12||12}):t('business.hour.pm',{hour:h%12||12});return h===24?t('business.hour.midnight',{time}):time;};
export function HourSelect({label,value,onChange,from,to}:{label:string;value:number;onChange:(h:number)=>void;from:number;to:number}){
 return <label>{label}<select aria-label={label} value={value} onChange={e=>onChange(+e.target.value)}>{Array.from({length:to-from+1},(_,i)=>from+i).map(h=><option key={h} value={h}>{hourLabel(h)}</option>)}</select></label>;
}
// Number fields may be cleared while typing: NaN shows as empty and fails the 5–120 checks.
export const shownNumber=(n:number)=>Number.isNaN(n)?'':n;
export const typedNumber=(v:string)=>v===''?NaN:+v;
// current: the org's named zone, or an older org's fixed offset in minutes (which can only be replaced by a named zone).
export function TimeZoneForm({current,at,busy,send}:{current:string|number;at:number;busy:boolean;send:(c:{type:'time_zone';timeZone:string})=>void}){
 const [zone,setZone]=useState(typeof current==='string'?current:''),mine=browserZone();
 return <form className="time-zone" onSubmit={e=>{e.preventDefault();if(zone)send({type:'time_zone',timeZone:zone});}}>
  <ZoneSelect label={t('business.zone')} value={zone} onChange={setZone} at={at} placeholder={typeof current==='number'?t('business.zone.fixed',{offset:utcLabel(current)}):undefined}/>
  <div className="controls"><button type="button" className="btn small" onClick={()=>setZone(mine)}>{t('business.zone.mine',{zone:zoneName(mine,at)})}</button>
  <button className="btn primary small" disabled={busy||!zone||zone===current}>{t('business.zone.save')}</button></div>
  <p className="mini-note">{t('business.zone.note')}</p></form>;
}
export const estimateNote=()=>t('business.estimate.note');
export function configProblem(name:string,open:number,close:number,services:Row[],bays:string[],weekdays:number[]=[0],noun=t('business.noun.demo')){
 if(!name.trim())return t('business.problem.name',{noun});
 if(!weekdays.length)return t('business.problem.days');
 if(!(close>open))return t('business.problem.order');
 if(!services.length||services.some(s=>!s.name.trim()))return t('business.problem.service.name');
 if(services.some(s=>!(s.duration>=5&&s.duration<=120)))return t('business.problem.service.duration',{min:5,max:120});
 if(services.some(s=>s.duration>(close-open)*60))return t('business.problem.service.fit');
 if(!bays.length||bays.some(b=>!b.trim()))return t('business.problem.bay.name');
 return '';
}
export async function createSandbox(body:object){
 const r=await fetch('/api/sandboxes',{method:'POST',headers,body:JSON.stringify(body)});
 if(r.status===429)throw Error(t('business.create.busy'));
 if(!r.ok)throw Error((await r.json().catch(()=>({}))).error||t('business.create.failed'));
}
// The business details shared by the demo's org form and a self-hosted install's setup page.
export function useBusinessFields(demo:boolean){
 const [name,setName]=useState(''),[open,setOpen]=useState(9),[close,setClose]=useState(17);
 const [services,setServices]=useState<Row[]>([{name:t('business.service.first'),duration:15}]),[bays,setBays]=useState<string[]>([t('business.bay.first')]);
 // Monday to Friday by default; a business can also open on Saturday, Sunday or every day.
 const [zone,setZone]=useState(()=>{const own=browserZonePayload();return 'timeZone' in own?own.timeZone:'UTC';}),[weekdays,setWeekdays]=useState([0,1,2,3,4]);
 const now=Date.now();
 const setService=(i:number,patch:Partial<Row>)=>setServices(services.map((s,j)=>j===i?{...s,...patch}:s));
 const problem=()=>configProblem(name,open,close,services,bays,weekdays,demo?t('business.noun.demo'):t('business.noun.business'));
 const config=()=>({name:name.trim(),open,close,
  calendar:{bookingDays:30,timeZone:zone,weekdays,opening:open*60,closing:close*60,exceptions:[]},
  services:services.map((s,i)=>({id:`svc-${i+1}`,name:s.name.trim(),description:'',duration:s.duration,enabled:true})),
  resources:bays.map((b,i)=>({id:`bay-${i+1}`,name:b.trim(),staffed:true}))});
 const uses=demo?t('business.zone.uses.demo',{zone:zoneName(zone,now)}):t('business.zone.uses',{zone:zoneName(zone,now)});
 const fields=<>
   <label>{t('business.name')}<input value={name} onChange={e=>setName(e.target.value)} maxLength={60} placeholder={t('business.name.example')} required/></label>
   <ZoneSelect label={t('business.zone')} value={zone} onChange={setZone} at={now}/>
   <p className="mini-note field-note">{zone===browserZone()?t('business.zone.uses.mine',{uses}):uses}</p>
   <WeekdayChoice legend={t('business.days')} value={weekdays} onChange={setWeekdays}/>
   <div className="form-row"><HourSelect label={t('business.opens')} value={open} onChange={setOpen} from={0} to={23}/><HourSelect label={t('business.closes')} value={close} onChange={setClose} from={1} to={24}/></div>
   <p className="mini-note field-note">{demo?t('business.hours.note.demo',{zone:zoneName(zone,now)}):t('business.hours.note',{zone:zoneName(zone,now)})}</p>
   <fieldset><legend>{t('business.services')}</legend><p className="mini-note fieldset-note">{t('business.estimate.intro',{note:estimateNote()})}</p>{services.map((s,i)=><div className="org-row" key={i}>
    <label>{t('business.service.name',{number:i+1})}<input value={s.name} onChange={e=>setService(i,{name:e.target.value})} maxLength={50} required/></label>
    <label>{t('business.estimate')}<input type="number" min={5} max={120} value={shownNumber(s.duration)} onChange={e=>setService(i,{duration:typedNumber(e.target.value)})} required/></label>
    <button type="button" className="btn small" aria-label={t('business.service.remove',{number:i+1})} disabled={services.length===1} onClick={()=>setServices(services.filter((_,j)=>j!==i))}><Trash2 size={13}/></button></div>)}
    <button type="button" className="btn small" disabled={services.length>=MAX_SERVICES} onClick={()=>setServices([...services,{name:'',duration:15}])}><Plus size={13}/>{t('business.service.add')}</button></fieldset>
   <fieldset><legend>{t('business.bays')}</legend>{bays.map((b,i)=><div className="org-row" key={i}>
    <label>{t('business.bay.name',{number:i+1})}<input value={b} onChange={e=>setBays(bays.map((x,j)=>j===i?e.target.value:x))} maxLength={50} required/></label>
    <button type="button" className="btn small" aria-label={t('business.bay.remove',{number:i+1})} disabled={bays.length===1} onClick={()=>setBays(bays.filter((_,j)=>j!==i))}><Trash2 size={13}/></button></div>)}
    <button type="button" className="btn small" disabled={bays.length>=MAX_LANES} onClick={()=>setBays([...bays,''])}><Plus size={13}/>{t('business.bay.add')}</button></fieldset>
 </>;
 return {fields,problem,config,zone};
}
export function CreateOrg({onCreated}:{onCreated:()=>void}){
 const business=useBusinessFields(true);
 const [error,setError]=useState(''),[busy,setBusy]=useState(false);
 async function submit(body:object){
  setBusy(true);setError('');
  try{await createSandbox(body);try{localStorage.removeItem('openturn-tickets');}catch{/* optional */}onCreated();}
  catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 function custom(){
  const problem=business.problem();
  if(problem){setError(problem);return;}
  void submit({config:{...business.config(),timeZone:business.zone}});
 }
 // Rendered inside the landing page, which owns <main>, the brand and the page's h1.
 return <section id="start" tabIndex={-1} className="create-card card" aria-labelledby="start-title">
  <h2 id="start-title">{t('business.create.title')}</h2>
  <p>{t('business.create.intro')}</p>
  {error&&<p role="alert" className="error">{error}</p>}
  <form onSubmit={e=>{e.preventDefault();custom();}}>
   {business.fields}
   <button className="btn primary full" disabled={busy}>{t('business.create.submit')} <ArrowRight size={16}/></button>
  </form>
  <div className="sample-choice"><Store size={20}/><p>{t('business.sample.note')}</p><button className="btn" disabled={busy} onClick={()=>void submit({template:'sample',seed:true,...browserZonePayload()})}>{t('business.sample.submit')}</button></div>
 </section>;
}
type Service={id:string;name:string;duration:number;description:string;enabled:boolean};
type Send=(c:{type:string;[key:string]:unknown})=>unknown;
export function ServicesCard({services,busy,send,max=MAX_SERVICES}:{services:Service[];busy:boolean;send:Send;max?:number}){
 const [name,setName]=useState(''),[duration,setDuration]=useState(15);
 const enabled=services.filter(x=>x.enabled).length;
 return <section className="card"><div className="card-heading"><div><h2>{t('business.services.title')}</h2><p>{t('business.services.intro',{max})}</p></div></div>
  {services.map(x=><div className="service-row" key={x.id}><div className="grow"><strong>{x.name}</strong><small>{x.enabled?t('business.services.row.on',{minutes:x.duration}):t('business.services.row.off',{minutes:x.duration})}</small></div>
   <button className="btn small" disabled={busy||(x.enabled&&enabled===1)} onClick={()=>send({type:'service_upsert',serviceId:x.id,name:x.name,description:x.description,duration:x.duration,enabled:!x.enabled})}>{x.enabled?t('business.service.off'):t('business.service.on')}</button>
   <button className="btn small danger" aria-label={t('business.service.remove.named',{name:x.name})} disabled={busy||(x.enabled&&enabled===1)} onClick={()=>send({type:'service_remove',serviceId:x.id})}><Trash2 size={13}/>{t('business.service.remove.short')}</button></div>)}
  <form className="add-row" onSubmit={e=>{e.preventDefault();if(!name.trim())return;send({type:'service_upsert',name:name.trim(),duration});setName('');}}>
   <label>{t('business.service.new')}<input value={name} onChange={e=>setName(e.target.value)} maxLength={50} required/></label>
   <label>{t('business.estimate')}<input type="number" min={5} max={120} value={shownNumber(duration)} onChange={e=>setDuration(typedNumber(e.target.value))} required/></label>
   <button className="btn primary small" disabled={busy||services.length>=max}><Plus size={13}/>{t('business.service.add')}</button></form>
  <p className="mini-note">{t('business.services.note')}</p></section>;
}
export function AddBay({count,busy,send,max=MAX_LANES}:{count:number;busy:boolean;send:Send;max?:number}){
 const [name,setName]=useState('');
 return <form className="add-row" onSubmit={e=>{e.preventDefault();if(!name.trim())return;send({type:'lane_upsert',name:name.trim()});setName('');}}>
  <label>{t('business.bay.new')}<input value={name} onChange={e=>setName(e.target.value)} maxLength={50} required/></label>
  <button className="btn primary small" disabled={busy||count>=max}><Plus size={13}/>{t('business.bay.add')}</button></form>;
}
