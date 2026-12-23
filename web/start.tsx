import {useState} from 'react';
import {BrandMark} from './logo';
import {ArrowDown,ArrowUpRight,Settings2,Ticket as TicketIcon,Users} from 'lucide-react';
import {CreateOrg,browserZonePayload,createSandbox} from './sandbox';
import {TourCards,TourModal,type TourId} from './tour';
import './start.css';
// First screen of the demo for a visitor with no demo org: a short introduction, the feature
// walkthroughs, then the create-your-demo-org form. It makes no API call until the visitor starts
// a demo. The static marketing page (pricing, waitlist, licence) is web/landing.html at /welcome.
const SAMPLE={org:'Harbor Cycle',bay:'Bay 01 · Morgan',offset:0,services:[{name:'Cycle tune-up',duration:20},{name:'Safety check',duration:10},{name:'Bike fitting',duration:30}]};
const POINTS=[
 [<TicketIcon size={18}/>,'For customers','Take a ticket or book a time from any phone, with no account. See your place in line and an honest estimate.'],
 [<Users size={18}/>,'For staff','One desk view of every bay, walk-in and booking. Call the next eligible ticket with one tap.'],
 [<Settings2 size={18}/>,'For owners','Set your services, hours and bays. Bookings and walk-ins share capacity without double-booking.'],
] as const;
export function StartPage({onCreated}:{onCreated:(view?:string,booking?:boolean)=>void}){
 const [tour,setTour]=useState<TourId|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 async function sample(view?:string,booking?:boolean){
  setBusy(true);setError('');
  try{await createSandbox({template:'sample',seed:true,...browserZonePayload()});try{localStorage.removeItem('openturn-tickets');}catch{/* optional */}onCreated(view,booking);}
  catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 return <main id="main-content" tabIndex={-1} className="landing">
  <header className="landing-top"><a className="brand" href="/"><BrandMark/>OpenTurn<span className="beta">DEMO</span></a><nav aria-label="Page"><a href="/welcome">About OpenTurn</a><a href="/privacy">Privacy</a><a className="btn small" href="#start">Create your demo org</a></nav></header>
  <section className="start-intro">
   <div><h1 tabIndex={-1}>Try the OpenTurn demo</h1>
   <p>Watch a feature below, then create a fictional demo org of your own. Demo orgs are deleted after 48 hours.</p></div>
   <div className="landing-actions"><a className="btn primary" href="#start">Create your demo org <ArrowDown size={16}/></a><button className="btn" disabled={busy} onClick={()=>void sample()}>Try the sample bike shop <ArrowUpRight size={16}/></button></div>
  </section>
  {error&&<p role="alert" className="error">{error}</p>}
  <TourCards onPlay={setTour} note="Short animated walkthroughs of each feature. They are illustrations; nothing is created."/>
  <div className="landing-points">{POINTS.map(([icon,title,text])=><section className="card" key={title}><span className="tour-card-icon">{icon}</span><h2>{title}</h2><p>{text}</p></section>)}</div>
  <CreateOrg onCreated={()=>onCreated()}/>
  {tour&&<TourModal id={tour} context={SAMPLE} tryLabel="Try it in the sample shop" onClose={()=>setTour(null)} onTry={view=>{const booking=tour==='book';setTour(null);void sample(view,booking);}}/>}
 </main>;
}
