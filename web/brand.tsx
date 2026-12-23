import {useSyncExternalStore} from 'react';
import {t} from './text';

// A business's own name and colour, shown in place of the product's. The notice "OpenTurn by HunteInvest" in
// about.tsx stays on every page whatever is set here.
export type Brand={name:string;color:string|null};
export const DEFAULT_COLOR='#1c5847',THEME='#164b40';
const listeners=new Set<()=>void>();
// The install's own (known before anyone signs in, when it has one business) and the one of the business in view.
let install:Brand|null=null,inView:Brand|null=null,shown:Brand|null=null;

function clean(value:unknown):Brand|null{
 const b=value as Partial<Brand>|null|undefined;
 if(!b||typeof b.name!=='string'||!b.name.trim())return null;
 return {name:b.name,color:typeof b.color==='string'&&/^#[0-9a-f]{6}$/.test(b.color)?b.color:null};
}
function darker(color:string){return '#'+[1,3,5].map(at=>Math.round(parseInt(color.slice(at,at+2),16)*.72).toString(16).padStart(2,'0')).join('');}
function apply(){
 const next=inView??install;
 if(next?.name===shown?.name&&next?.color===shown?.color)return;
 shown=next;
 const root=document.documentElement;
 // The darker shade is for a button under the pointer.
 if(next?.color){root.style.setProperty('--brand',next.color);root.style.setProperty('--brand-dark',darker(next.color));}
 else{root.style.removeProperty('--brand');root.style.removeProperty('--brand-dark');}
 document.querySelector('meta[name="theme-color"]')?.setAttribute('content',next?.color??THEME);
 document.title=next?.name??'OpenTurn';
 listeners.forEach(tell=>tell());
}
export function setInstallBrand(value:unknown){install=clean(value);apply();}
// Null goes back to the install's own, as when someone signs out.
export function setBrandInView(value:unknown){inView=clean(value);apply();}
export function useBrand(){return useSyncExternalStore(tell=>{listeners.add(tell);return()=>{listeners.delete(tell);};},()=>shown);}

// White text has to stay readable on the colour: the same rule the server applies (backend/brand.py).
export function readableWithWhite(color:string){
 const part=(at:number)=>{const v=parseInt(color.slice(at,at+2),16)/255;return v<=0.04045?v/12.92:((v+0.055)/1.055)**2.4;};
 return 1.05/(0.2126*part(1)+0.7152*part(3)+0.0722*part(5)+0.05)>=4.5;
}
export function Powered(){return useBrand()?<small className="brand-powered">{t('brand.powered')}</small>:null;}
