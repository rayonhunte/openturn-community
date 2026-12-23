import {useEffect,useState,type ReactNode} from 'react';
import {ArrowUpRight,ArrowRight,ArrowLeft,CalendarClock,CalendarDays,Check,Clock3,Layers,Monitor,Pause,Play,RotateCcw,Settings2,Ticket as TicketIcon,Users,X} from 'lucide-react';
import {Modal,utcLabel} from './workflow';
import {estimateNote,hourLabel} from './sandbox';
import './tour.css';
// Coded feature walkthroughs: scripted, illustrative scenes built from the app's own styles.
// Nothing here calls the API or creates a ticket. Add a feature by adding an entry to TOURS.
export type TourId='join'|'book'|'move'|'serve'|'capacity'|'board'|'admin';
// offset: the org's minutes from UTC, so times read the way the app shows them.
type TourContext={services:{name:string;duration:number}[];bay:string;org:string;offset:number};
type Tour={id:TourId;title:string;summary:string;icon:ReactNode;view:string;steps:string[];scene:(step:number,c:TourContext)=>ReactNode};
const STEP_MS=3800;
const reducedMotion=()=>typeof matchMedia==='function'&&matchMedia('(prefers-reduced-motion: reduce)').matches;

function JoinScene(step:number,c:TourContext){
 const services=c.services.slice(0,3),picked=Math.min(1,services.length-1);
 const ahead=step<3?2:step===3?1:0,called=step===4;
 return <div className="tour-scene">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.org.toUpperCase()} · CUSTOMER</span>
   {step<2?<div className="tour-pane" key="form">
    {services.map((x,i)=><div key={i} className={`service-choice ${i===picked?'selected':''} ${i===picked&&step===0?'tour-tap':''}`}><span className="radio">{i===picked&&<span/>}</span><div><strong>{x.name}</strong></div><span>{x.duration} min</span></div>)}
    <div className={`btn primary full ${step===1?'tour-tap tour-pressed':''}`}>Get my ticket <ArrowRight size={14}/></div>
   </div>:<div className="tour-pane" key="ticket">
    <div className={`my-ticket ${called?'tour-called':''}`}>
     <div className="ticket-top"><span>YOUR TICKET</span><span className={`badge ${called?'called':'waiting'}`}>{called?'Called to bay':'In queue'}</span></div>
     <h2>OT-105</h2><p>{services[picked].name}</p>
     <div className="ticket-detail" key={step}><Clock3 size={14}/>{called?`Please go to ${c.bay}`:`${ahead} ahead · about ${ahead*6} min`}</div>
    </div>
   </div>}
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">THE QUEUE</span>
   <div className={`tour-bay ${called?'busy':''}`}><small>{c.bay}</small><strong>{called?'OT-105':step===3?'OT-103':'In service'}</strong></div>
   {[['OT-103',3],['OT-104',4]].map(([n,leaves])=><div key={n} className={`tour-token ${step>=(leaves as number)?'gone':''}`}>{n}</div>)}
   <div className={`tour-token you ${step<2?'gone':''} ${called?'gone':''}`}>OT-105 <em>you</em></div>
  </div>
 </div>;
}

function BookScene(step:number,c:TourContext){
 const service=c.services[Math.min(1,c.services.length-1)],slots=['10:30 AM','11:00 AM','11:30 AM'];
 const called=step===4,clock=step<3?'10:05 AM':step===3?'10:50 AM':'11:00 AM';
 return <div className="tour-scene">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.org.toUpperCase()} · CUSTOMER</span>
   {step<2?<div className="tour-pane" key="form">
    <div className="service-choice selected"><span className="radio"><span/></span><div><strong>{service.name}</strong></div><span>{service.duration} min</span></div>
    <div className="tour-seg"><span>Join the queue</span><span className={`selected ${step===0?'tour-tap':''}`}>Book a time</span></div>
    <div className="tour-slots">{slots.map((x,i)=><span key={x} className={step===1&&i===1?'selected':''}>{x}<small>{c.bay}</small></span>)}</div>
    <div className={`btn primary full ${step===1?'tour-tap tour-pressed':''}`}>Reserve this time <CalendarDays size={14}/></div>
   </div>:<div className="tour-pane" key="ticket">
    <div className={`my-ticket ${called?'tour-called':''}`}>
     <div className="ticket-top"><span>YOUR BOOKING</span><span className={`badge ${called?'called':'booked'}`}>{called?'Called to bay':'Booked'}</span></div>
     <h2>OT-106</h2><p>{service.name}</p>
     <div className="ticket-detail" key={step}>{step===3?<Check size={14}/>:<Clock3 size={14}/>}{called?`Please go to ${c.bay}`:step===3?'Checked in for 11:00 AM':'Today · 11:00 AM'}</div>
     <div className="tour-extra">{step===2&&<span className="tour-hint">Check-in opens at 10:45 AM</span>}{step===3&&<span className="btn small tour-tap tour-pressed">I have arrived</span>}</div>
    </div>
   </div>}
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">THE SHOP · <span key={clock} className="tour-clock">{clock}</span></span>
   <div className={`tour-bay ${called?'busy':step>=2?'held':''}`}><small>{c.bay}</small><strong>{called?'OT-106':step>=2?'Reserved 11:00 AM':'Open at 11:00 AM'}</strong></div>
   {['OT-107','OT-108'].map(n=><div key={n} className={`tour-token ${step<3?'gone':''}`}>{n} <em>walk-in</em></div>)}
  </div>
 </div>;
}

function ServeScene(step:number,c:TourContext){
 const service=c.services[0],active=step===2||step===3;
 const label=step===2?'Start service':step===3?'Complete service':'Call next eligible';
 return <div className="tour-scene">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.org.toUpperCase()} · STAFF DESK</span>
   <div className="tour-pane" key={active?'busy':step===4?'done':'ready'}>
    <div className={`my-ticket ${step===2?'tour-called':''}`}>
     <div className="ticket-top"><span>{c.bay.toUpperCase()}</span><span className={`badge ${step===2?'called':step===3?'serving':'waiting'}`}>{step===2?'Called to bay':step===3?'In service':'Ready'}</span></div>
     {active?<><h2>OT-103</h2><p>{service.name} · {service.duration} min plan</p></>:<p className="tour-empty">{step===4?'Free again. Ready for the next eligible ticket.':'Review arrivals before calling.'}</p>}
     <div className={`btn primary full ${step>=1&&step<=3?'tour-tap tour-pressed':''}`} key={label}>{label} <ArrowRight size={14}/></div>
    </div>
    {step===4&&<div className="tour-hint tour-done"><Check size={14}/> OT-103 completed</div>}
   </div>
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">AT THE DESK</span>
   <div className={`tour-token ${step<2?'you':''} ${step>=2?'gone':''}`}>OT-103 <em>oldest</em></div>
   {['OT-104','OT-105'].map(n=><div key={n} className="tour-token">{n} <em>walk-in</em></div>)}
  </div>
 </div>;
}

// Times in the move scene are fixed illustrations, labelled with the org's UTC offset like the app does.
const SLOTS=['9:45 AM','10:15 AM','10:45 AM','11:15 AM'];
const tap=(on:boolean)=>on?'tour-tap tour-pressed':'';
function Slots({zone,chosen,bay,moving}:{zone:string;chosen:number;bay:string;moving?:string}){
 return <>{moving&&<p className="move-note">Moving {moving} · keeps its ticket number</p>}
  <p className="tour-hint">Available starts · {zone} · each slot reserves one bay</p>
  <div className="slots">{SLOTS.map((t,i)=><span key={t} className={`tour-slot ${i===chosen?'selected tour-tap':''}`}>{t} {zone}<small>{bay}</small></span>)}</div></>;
}
function TicketCard({status,label,service,detail,actions}:{status:string;label:string;service:string;detail:string;actions?:ReactNode}){
 return <div className="my-ticket">
  <div className="ticket-top"><span>YOUR TICKET</span><span className={`badge ${status}`}>{label}</span></div>
  <h2>OT-105</h2><p>{service}</p>
  <div className="ticket-detail"><Clock3 size={14}/>{detail}</div>
  {actions&&<div className="row-actions tour-actions">{actions}</div>}
 </div>;
}

function MoveScene(step:number,c:TourContext){
 const zone=utcLabel(c.offset),service=c.services[0],at=SLOTS[step>=3?3:1];
 return <div className="tour-scene">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.org.toUpperCase()} · CUSTOMER</span>
   {step===0?<div className="tour-pane" key="queued">
    <TicketCard status="waiting" label="In queue" service={service.name} detail="Estimated wait ~12 minutes. Start time is not guaranteed." actions={<span className={`btn small ${tap(true)}`}>Book a time instead</span>}/>
   </div>:step===2?<div className="tour-pane" key="booked">
    <TicketCard status="booked" label="Booked" service={service.name} detail={`${at} ${zone}`} actions={<span className="btn small">Change time</span>}/>
   </div>:step===4?<div className="tour-pane" key="clash">
    <Slots zone={zone} chosen={2} bay={c.bay}/>
    <div className="clash"><p>You already have OT-105 for {service.name}.</p><div className="row-actions tour-actions"><span className="btn primary small">Move OT-105 to this time</span><span className="btn small tour-tap">Book a separate visit</span><span className="btn small">Cancel</span></div></div>
   </div>:<div className="tour-pane" key={`move-${step}`}>
    <Slots zone={zone} chosen={step===1?1:3} bay={c.bay} moving="OT-105"/>
    <div className={`btn primary full ${tap(true)}`}>Move OT-105 to this time <CalendarDays size={14}/></div>
   </div>}
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">THE QUEUE</span>
   <div className={`tour-bay ${step>=2?'held':''}`}><small>{c.bay}</small><strong key={at}>{step>=2?`Reserved ${at} · OT-105`:'No upcoming reservation'}</strong></div>
   <div className="tour-token">OT-104</div>
   <div className={`tour-token you ${step>=2?'gone':''}`}>OT-105 <em>you</em></div>
   {step===4&&<div className="tour-token" key="new">OT-107 <em>new visit</em></div>}
  </div>
 </div>;
}

function AdminScene(step:number,c:TourContext){
 const service=c.services[0],minutes=service.duration+5,zone=utcLabel(step>=3?c.offset-60:c.offset);
 const field=(label:string,value:string,on:boolean)=><div className={`tour-field ${on?'tour-focus':''}`}><small>{label}</small><span key={value}>{value}</span></div>;
 return <div className="tour-scene">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.org.toUpperCase()} · ADMIN</span>
   <div className="tour-form">
    <div className="tour-row">{field('Service',service.name+' ▾',false)}{field('Estimated minutes',String(step===0?service.duration:minutes),step<2)}</div>
    {step<2&&<p className="tour-hint">{estimateNote()}</p>}
    <div className="tour-row">{field('Opens',hourLabel(9)+' ▾',step===2)}{field('Closes',hourLabel(17)+' ▾',step===2)}</div>
    <p className="tour-hint">Your local time ({zone}).</p>
    {step>=3&&<div className="tour-pane" key="zone"><div className="tour-row">{field('Time zone',zone+' ▾',step===3)}<span className={`btn primary small ${tap(step===3)}`}>Save time zone</span></div>
     {step===4&&<p className="tour-hint">Hours keep their local clock times. A change that moves a booking outside them is refused.</p>}</div>}
   </div>
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">CUSTOMERS SEE</span>
   <div className="tour-bay"><small>{service.name}</small><strong key={step===0?'a':'b'}>About {step===0?service.duration:minutes} min</strong></div>
   <div className="tour-bay"><small>Opening hours</small><strong key={zone}>{hourLabel(9)} – {hourLabel(17)} {zone}</strong></div>
  </div>
 </div>;
}

// One bay from 10:15 to 11:15. Positions are minutes after 10:15 as a share of the hour.
function CapacityScene(step:number,c:TourContext){
 const pct=(minutes:number)=>`${minutes/60*100}%`,now=step<3?0:step===3?15:35;
 const block=(key:string,start:number,length:number,label:string,kind:string)=><div key={key} className={`tour-block ${kind}`} style={{left:pct(start),width:pct(length)}}><strong>{label}</strong></div>;
 return <div className="tour-scene tour-wide">
  <div className="tour-phone">
   <span className="tour-phone-label">{c.bay.toUpperCase()} · TODAY</span>
   <div className="tour-track">
    {block('booking',15,20,'OT-106 booked',step===3?'booking live':'booking')}
    {step===1&&block('ghost',0,20,'OT-107 · 20 min','ghost')}
    {step>=2&&block('short',0,10,'OT-108',step===2?'walkin live':'walkin')}
    {step===4&&block('long',35,20,'OT-107',`walkin live`)}
    <i className="tour-now" style={{left:pct(now)}}/>
   </div>
   <div className="tour-ticks">{['10:15','10:30','10:45','11:00','11:15'].map(x=><span key={x}>{x}</span>)}</div>
   <span className="tour-phone-label tour-waiting-label">WAITING WALK-INS</span>
   <div className="tour-chips">
    <div className={`tour-token ${step===1?'blocked':''} ${step===4?'gone':''}`}>OT-107 <em>20 min{step===1?' · does not fit':step<4?' · oldest':''}</em></div>
    <div className={`tour-token ${step>=2?'gone':''}`}>OT-108 <em>10 min</em></div>
   </div>
  </div>
 </div>;
}

function BoardScene(step:number,c:TourContext){
 const number=step===0?'OT-103':'OT-104';
 return <div className="tour-scene">
  <div className="tour-phone tour-board">
   <span className="tour-phone-label">{c.org.toUpperCase()} · NOW SERVING</span>
   <div className="tour-pane" key={number+(step===1)}>
    <h2>{number}</h2><p>{c.bay}</p><span className={step===1?'tour-callout':''}>{step===1?'Please come to the bay':'In service'}</span>
   </div>
  </div>
  <div className="tour-queue">
   <span className="tour-phone-label">IN THE QUEUE</span>
   <div className={`tour-token ${step>=1?'gone':''}`}>OT-104</div>
   <div className="tour-token">OT-105</div>
   <div className={`tour-token ${step<3?'gone':''}`}>OT-106</div>
   <p className="tour-hint">Numbers only. No names.</p>
  </div>
 </div>;
}

export const TOURS:Tour[]=[
 {id:'join',title:'Join the queue',summary:'Take a walk-in ticket and follow your place in line.',icon:<TicketIcon size={18}/>,view:'customer',scene:JoinScene,steps:[
  'A customer opens the page and chooses what they came in for.',
  'They tap “Get my ticket”. No account and no sign-up.',
  'They get an anonymous ticket number and a place in line.',
  'The estimate updates as staff serve the people ahead. It is a forecast, not a promise.',
  'When a bay is free, the ticket is called and the customer knows where to go.']},
 {id:'book',title:'Book an appointment',summary:'Reserve a time and a bay ahead, then check in on the day.',icon:<CalendarDays size={18}/>,view:'customer',scene:BookScene,steps:[
  'A customer chooses a service and switches to “Book a time”.',
  'They pick one of the offered start times. Each one reserves a bay for that service.',
  'The booking is confirmed with a ticket number. That bay is now held for them at that time.',
  'From 15 minutes before, they check in with “I have arrived”.',
  'At the booked time the reserved bay calls them, ahead of walk-ins who are still waiting.']},
 {id:'move',title:'Move or change a booking',summary:'Turn a queue ticket into a booking, or change its time, and keep the same number.',icon:<CalendarClock size={18}/>,view:'customer',scene:MoveScene,steps:[
  'A customer waiting in the queue sees “Book a time instead” on their ticket.',
  'They pick a slot and tap “Move OT-105 to this time”.',
  'The ticket keeps its number, OT-105, and turns Booked.',
  '“Change time” moves it again. It still keeps the same number.',
  'Booking a service they already have a ticket for asks first. They can move that ticket, book a separate visit with a new number, or cancel.']},
 {id:'serve',title:'Call and serve',summary:'Staff call the next ticket, start the service and complete it.',icon:<Users size={18}/>,view:'staff',scene:ServeScene,steps:[
  'Staff see each bay and everyone waiting at the desk.',
  'They tap “Call next eligible”. A due, checked-in booking goes first on its bay; otherwise the oldest walk-in that fits.',
  'The ticket is called to the bay. When the customer arrives, staff tap “Start service”.',
  'The bay stays occupied until staff tap “Complete service”, even if the service runs over.',
  'The bay is free again and ready for the next ticket.']},
 {id:'capacity',title:'Shared bays',summary:'Bookings and walk-ins share the same bays without double-booking.',icon:<Layers size={18}/>,view:'staff',scene:CapacityScene,steps:[
  'Bookings and walk-ins share the same bays. This bay has a booking at 10:30.',
  'The oldest walk-in needs 20 minutes. It would run into the booking, so it is not called to this bay yet.',
  'A 10-minute walk-in behind it does fit before the booking, so it goes first.',
  'At 10:30 the booked customer gets the bay that was reserved for them.',
  'When the booking is done, the 20-minute walk-in is served. Nobody was double-booked.']},
 {id:'board',title:'Public board',summary:'A waiting-room screen that shows ticket numbers only.',icon:<Monitor size={18}/>,view:'board',scene:BoardScene,steps:[
  'A screen in the waiting area shows who is being served. Ticket numbers only, never names.',
  'When staff call the next ticket, its number appears with the bay to go to.',
  'Once the service starts, the board shows that ticket as in service.',
  'New arrivals join the list as soon as they take a ticket.',
  'Customers can watch for their number from anywhere in the room, without asking the desk.']},
 {id:'admin',title:'Set up your org',summary:'Set service estimates, opening hours and your time zone.',icon:<Settings2 size={18}/>,view:'admin',scene:AdminScene,steps:[
  'In Admin, pick a service and set its “Estimated minutes”. It is a rough guide, not a promise.',
  'OpenTurn uses it to plan bookings and estimate waits. Existing tickets keep their original duration.',
  'Choose your opening days and when you open and close. Monday to Friday is the default; Saturday, Sunday or every day work too.',
  'Pick your time zone, or use your browser’s, then tap “Save time zone”. Daylight saving changes are followed.',
  'Opening hours keep their local clock times. A change that would move a booking outside them is refused.']},
];

export function TourCards({onPlay,note='Short animated walkthroughs. Nothing is created in your demo.'}:{onPlay:(id:TourId)=>void;note?:string}){
 return <section className="card tour-cards"><div className="card-heading"><div><h2>See it in action</h2><p>{note}</p></div><Play size={20}/></div>
  <div className="tour-card-row">{TOURS.map(t=><button key={t.id} className="tour-card" onClick={()=>onPlay(t.id)}><span className="tour-card-icon">{t.icon}</span><div><strong>{t.title}</strong><small>{t.summary}</small></div><span className="tour-card-play"><Play size={12}/> Watch · {Math.round(t.steps.length*STEP_MS/1000)} sec</span></button>)}</div></section>;
}

export function TourModal({id,context,onClose,onTry,tryLabel='Try it yourself'}:{id:TourId;context:TourContext;onClose:()=>void;onTry:(view:string)=>void;tryLabel?:string}){
 const tour=TOURS.find(t=>t.id===id)!,last=tour.steps.length-1;
 const [step,setStep]=useState(0),[playing,setPlaying]=useState(()=>!reducedMotion());
 useEffect(()=>{
  if(!playing)return;
  if(step>=last){setPlaying(false);return;}
  const timer=setTimeout(()=>setStep(step+1),STEP_MS);
  return()=>clearTimeout(timer);
 },[playing,step,last]);
 const go=(n:number)=>{setPlaying(false);setStep(Math.max(0,Math.min(last,n)));};
 const ended=step===last&&!playing;
 return <Modal titleId="tour-title" descriptionId="tour-caption" onClose={onClose}>
  <button className="modal-close" aria-label="Close walkthrough" onClick={onClose}><X/></button>
  <span className="eyebrow">FEATURE WALKTHROUGH · ILLUSTRATION</span>
  <h2 id="tour-title">{tour.title}</h2>
  <div className="tour-stage" aria-hidden="true">{tour.scene(step,context)}</div>
  <div className="tour-progress" aria-hidden="true">{tour.steps.map((_,i)=><i key={i} className={i<step?'done':i===step?(playing?'on run':'on'):''}/>)}</div>
  <p id="tour-caption" className="tour-caption" aria-live="polite"><strong>Step {step+1} of {tour.steps.length}.</strong> {tour.steps[step]}</p>
  <div className="tour-controls">
   <button className="btn small" disabled={step===0} onClick={()=>go(step-1)}><ArrowLeft size={13}/>Back</button>
   {ended?<button className="btn small" onClick={()=>{setStep(0);setPlaying(true);}}><RotateCcw size={13}/>Replay</button>
    :<button className="btn small" aria-pressed={playing} onClick={()=>setPlaying(!playing)}>{playing?<Pause size={13}/>:<Play size={13}/>}{playing?'Pause':'Play'}</button>}
   <button className="btn small" disabled={step===last} onClick={()=>go(step+1)}>Next<ArrowRight size={13}/></button>
   <button className="btn primary small tour-try" onClick={()=>onTry(tour.view)}>{tryLabel} <ArrowUpRight size={13}/></button>
  </div>
 </Modal>;
}
