import {limitedFetch as fetch} from './network';
import {useEffect,useState} from 'react';
import {t} from './text';

export type Config={authMode:string;source?:string};
let loading:Promise<Config>|null=null;
// Asked once per page, for the app and the notice alike.
export function configuration(){return loading??=fetch('/api/config').then(async r=>{if(!r.ok)throw Error(t('about.config.failed'));return r.json();}).catch(e=>{loading=null;throw e;});}

// The notice the license asks every copy to keep, with the source code of the version that is running. On every screen.
// Its first words are fixed in every language: the license terms name them.
export function Notice(){
 const [source,setSource]=useState('');
 useEffect(()=>{configuration().then(c=>setSource(c.source?.startsWith('https://')?c.source:''),()=>{});},[]);
 return <footer className="app-notice">OpenTurn by HunteInvest · <a href="/license" target="_blank" rel="noreferrer">{t('about.license')}</a>{source&&<> · <a href={source} target="_blank" rel="noreferrer">{t('about.source')}</a></>}</footer>;
}
