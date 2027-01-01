import {limitedFetch as fetch} from './network';
import {useEffect,useRef,useState} from 'react';
import {DAYS,Permission,dateValue,endOf} from './agents';
import {useBrand} from './brand';
import {staffMatch,type StaffSession} from './messages';
import {t} from './text';

// An app sent the browser here with its request in the address; see backend/connect.py. Signing in happens first.
export const connecting=()=>location.pathname==='/connect';
const FIELDS=['client_id','redirect_uri','response_type','state','code_challenge','code_challenge_method','resource'];
// A value given twice could be read one way here and another way elsewhere, so it is not used at all.
const asked=()=>{const given=new URLSearchParams(location.search);return Object.fromEntries(FIELDS.filter(f=>given.getAll(f).length===1).map(f=>[f,given.get(f)]));};
type App={host:string;name?:string;device?:boolean;problem?:string;return?:string};

export function Connect({session,admin,team,onInvalid}:{session:StaffSession;admin:boolean;team:boolean;onInvalid:()=>void}){
 const brand=useBrand(),active=useRef(true);
 const [app,setApp]=useState<App|null>(null),[error,setError]=useState(''),[busy,setBusy]=useState(false),[leaving,setLeaving]=useState(false);
 const [permission,setPermission]=useState('read'),[ends,setEnds]=useState(()=>dateValue(DAYS));
 async function call(body:object){
  setBusy(true);setError('');
  try{
   const r=await fetch('/api/connect',{method:'POST',headers:{'Content-Type':'application/json','x-openturn-csrf':session.csrf},body:JSON.stringify({...body,asked:asked()})});
   if(!active.current)return null;
   if(r.status===401||r.status===403||(r.ok&&!staffMatch(r,session))){onInvalid();return null;}
   const b=await r.json().catch(()=>({}));
   if(!r.ok)throw Error(b.error||t('connect.failed'));
   return active.current?b as App:null;
  }catch(e){if(active.current)setError(e instanceof TypeError?t('connect.unreachable'):(e as Error).message);return null;}
  finally{if(active.current)setBusy(false);}
 }
 useEffect(()=>{active.current=true;if(admin)void call({action:'look'}).then(setApp);return()=>{active.current=false;};},[]);
 const leave=(to:string)=>{setLeaving(true);location.assign(to);};
 const answer=async(body:object)=>{const b=await call(body);if(b?.return)leave(b.return);};
 return <section className="card"><h2>{t('connect.title')}</h2>
 {error&&<p role="alert" className="note">{error}</p>}
 {!admin?<p role="status">{t('connect.staff')}</p>
 :leaving?<p role="status">{t('connect.leaving')}</p>
 :!app?!error&&<p role="status">{t('connect.loading')}</p>
 :app.problem?<><p role="alert" className="note">{app.problem}</p><button className="btn" onClick={()=>leave(app.return!)}>{t('connect.back',{host:app.host})}</button></>
 :<form onSubmit={e=>{e.preventDefault();void answer({action:'approve',permission,expiresAt:endOf(ends)});}}>
  <p>{t('connect.asks',{business:brand?.name??'OpenTurn'})}</p><p className="connect-host"><strong>{app.host}</strong></p>
  {app.name&&<p>{t('connect.name',{name:app.name})}</p>}
  <p className="note">{app.device?t('connect.check.device'):t('connect.check',{host:app.host})}</p>
  <Permission value={permission} team={team} onChange={setPermission}/>
  <label>{t('agents.add.ends')}<input type="date" required min={dateValue(1)} max={dateValue(365)} value={ends} onChange={e=>setEnds(e.target.value)}/></label>
  <p className="mini-note">{t('connect.after')}</p>
  <div className="controls"><button className="btn primary" disabled={busy}>{t('connect.approve')}</button><button type="button" className="btn" disabled={busy} onClick={()=>void answer({action:'refuse'})}>{t('connect.refuse')}</button></div></form>}
 </section>;
}
