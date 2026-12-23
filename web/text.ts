import {en} from './text/en';

// Every word a page shows comes from here, so that it can be translated. English is built in and
// stands in for anything a translation leaves out. The language is set once, before a page is drawn.
type En=typeof en;
export type Key=keyof En;
type Names<S>=S extends `${string}{${infer N}}${infer R}`?N|Names<R>:never;
type Values<K extends Key>=[Names<En[K]>] extends [never]?[]:[values:Record<Names<En[K]>,string|number>];
type Plural={[K in Key]:K extends `${infer Base}.other`?Base:never}[Key];
const FORMS=['zero','one','two','few','many','other'];
const english:Record<string,string>=en;
let code='en',table:Record<string,string>={};

const fill=(text:string,values?:Record<string,string|number>)=>values?text.replace(/\{(\w+)\}/g,(whole,name:string)=>name in values?String(values[name]):whole):text;
const names=(text:string)=>[...text.matchAll(/\{(\w+)\}/g)].map(match=>match[1]);

// The type check refuses a key that does not exist and a call that leaves out a part the wording names.
export function t<K extends Key>(key:K,...[values]:Values<K>):string{return fill(table[key]??english[key],values);}

// The form a language uses for this count: English has two, some languages have more.
export function plural(key:Plural,count:number):string{
 const form=new Intl.PluralRules(code).select(count);
 return fill(table[key+'.'+form]??table[key+'.other']??english[key+'.'+form]??english[key+'.other'],{count});
}

// What is wrong with a translation: wording for nothing on a page, a part the page never supplies, a part
// left out or left open, or no wording at all. One fault is named for each entry.
export function faults(candidate:Record<string,string>):string[]{
 const found:string[]=[];
 for(const [key,text] of Object.entries(candidate)){
  const form=key.slice(key.lastIndexOf('.')+1),base=key.slice(0,key.lastIndexOf('.'));
  const source=english[key]??(FORMS.includes(form)?english[base+'.other']:undefined);
  if(source===undefined||typeof text!=='string'){found.push(key+': not wording a page uses');continue;}
  const allowed=names(source),given=[...text.matchAll(/\{([^{}]*)\}/g)].map(match=>match[1]);
  // A form for a count may leave the number out ("one ticket"); every other part has to be there.
  const counted=FORMS.includes(form)&&english[base+'.other']!==undefined;
  const unknown=given.find(name=>!allowed.includes(name)),missing=allowed.find(name=>!given.includes(name)&&!(counted&&name==='count'));
  if(unknown!==undefined)found.push(key+': {'+unknown+'} is not a part of this wording');
  else if(missing!==undefined)found.push(key+': {'+missing+'} is left out');
  else if(/[{}]/.test(text.replace(/\{[^{}]*\}/g,'')))found.push(key+': a brace is left open or over');
  else if(source.trim()&&!text.trim())found.push(key+': no wording');
 }
 return found;
}

// A translation with faults is refused whole: a page half in one language helps nobody.
export function setLanguage(language:string,translation:Record<string,string>={}){
 const found=faults(translation);
 if(found.length)throw Error(found.join('; '));
 Intl.PluralRules.supportedLocalesOf(language);
 code=language;table=translation;
}

// Run once before a page is drawn. The server names the install's language on the page itself; for any
// but English the page asks for its wording. A translation that cannot be used leaves the page in English.
export async function start(language=document.documentElement.lang,load=()=>fetch('/api/language'),name=(code:string)=>{if(typeof document!=='undefined')document.documentElement.lang=code;}){
 if(!language||language==='en')return;
 try{const answer=await load();if(!answer.ok)throw Error('The translation could not be loaded.');setLanguage(language,await answer.json());}
 catch(error){console.error(error);name('en');}  // English wording must not be read out as another language.
}

// The format of dates and numbers. English keeps the day-first form, and the 12-hour one where a page asks for it.
export const locale=(twelveHour=false)=>code==='en'?(twelveHour?'en-US':'en-GB'):code;
