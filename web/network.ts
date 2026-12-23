import {t} from './text';
// In-memory pacing only: never persist authentication, ticket or capability material.
const waits=new Map<string,number>();
const routeKey=(input:string|URL|Request,init?:RequestInit)=>{
 const url=new URL(typeof input==='string'?input:input instanceof URL?input.href:input.url,location.origin);
 return (init?.method||'GET')+':'+url.pathname.replace(/[a-f0-9-]{32,36}/g,':id');
};
export class PacingError extends Error{
 constructor(seconds:number){super(t('network.wait',{seconds}));}
}
export async function limitedFetch(input:string|URL|Request,init?:RequestInit):Promise<Response>{
 const key=routeKey(input,init),remaining=(waits.get(key)||0)-performance.now();
 if(remaining>0)throw new PacingError(Math.ceil(remaining/1000));
 waits.delete(key);
 const response=await globalThis.fetch(input,init);
 if(response.status===429||response.status===503){
  const delay=Number(response.headers.get('retry-after'));
  waits.set(key,performance.now()+1000*(Number.isFinite(delay)&&delay>0?Math.min(delay,3600):5));
 }
 return response;
}
export function poll(load:()=>Promise<unknown>,milliseconds:number){
 let active=true,timer:ReturnType<typeof setTimeout>;
 async function next(){
  try{await load();}catch{/* The owning view renders its accessible error. */}
  finally{if(active)timer=setTimeout(()=>void next(),milliseconds);}
 }
 void next();
 return ()=>{active=false;clearTimeout(timer);};
}
