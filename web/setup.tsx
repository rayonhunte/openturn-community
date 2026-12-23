import {useEffect,useState} from 'react';
import {ArrowRight} from 'lucide-react';
import {useBusinessFields} from './sandbox';
import {t} from './text';

// The installer's link carries a one-time code after '#', so it is never sent in a page request or kept in history.
const PREFIX='#code=';
export function Setup(){
 const [code,setCode]=useState(()=>location.hash.startsWith(PREFIX)?location.hash.slice(PREFIX.length):'');
 const [linked]=useState(code!==''),[email,setEmail]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 const business=useBusinessFields(false);
 useEffect(()=>{document.title=t('setup.title');history.replaceState({},'',location.pathname);},[]);
 async function create(){
  const problem=business.problem();
  if(problem){setError(problem);return;}
  setBusy(true);setError('');
  try{
   const r=await fetch('/setup',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code:code.trim(),email:email.trim(),business:business.config()})});
   const b=await r.json().catch(()=>({}));
   if(r.ok&&typeof b.next==='string'){location.assign(b.next);return;}
   throw Error(b.error||(r.status===404?t('setup.gone',{command:'./openturn install'}):t('setup.failed')));
  }catch(e){setError(e instanceof TypeError?t('setup.unreachable'):(e as Error).message);setBusy(false);}
 }
 return <main id="main-content" tabIndex={-1} className="secure-app"><header><h1 tabIndex={-1}>{t('setup.title')}</h1><p>{t('setup.lead')}</p></header>
 <section className="card create-card" aria-labelledby="setup-title"><h2 id="setup-title">{t('setup.business')}</h2>
 {error&&<p role="alert" className="error">{error}</p>}
 <form onSubmit={e=>{e.preventDefault();void create();}}>
  {!linked&&<label>{t('setup.code')}<input value={code} onChange={e=>setCode(e.target.value)} maxLength={200} autoComplete="off" required/></label>}
  {business.fields}
  <p className="mini-note field-note">{t('setup.business.note')}</p>
  <label>{t('setup.email')}<input type="email" value={email} onChange={e=>setEmail(e.target.value)} maxLength={254} autoComplete="email" required/></label>
  <p className="mini-note field-note">{t('setup.email.note')}</p>
  <button className="btn primary full" disabled={busy}>{t('setup.submit')} <ArrowRight size={16}/></button>
 </form></section></main>;
}
