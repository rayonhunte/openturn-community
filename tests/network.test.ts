import {afterEach,expect,test} from 'bun:test';
import {limitedFetch,poll} from '../web/network';

const originalFetch=globalThis.fetch;
const originalLocation=Object.getOwnPropertyDescriptor(globalThis,'location');
Object.defineProperty(globalThis,'location',{value:{origin:'http://127.0.0.1:4328'},configurable:true});
afterEach(()=>{globalThis.fetch=originalFetch;});
test('Retry-After suppresses requests, preserves payload and separates route budgets',async()=>{
 let requests=0;
 globalThis.fetch=(async(_input:RequestInfo|URL,init?:RequestInit)=>{
  requests++;expect(init?.body).toBe('{"original":"payload"}');
  return new Response('{"error":"Wait"}',{status:429,headers:{'Retry-After':'60'}});
 }) as unknown as typeof fetch;
 await limitedFetch('/guest/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/command',{method:'POST',body:'{"original":"payload"}'});
 await expect(limitedFetch('/guest/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb/command',{method:'POST',body:'{"original":"payload"}'})).rejects.toThrow('Please wait');
 expect(requests).toBe(1);
 globalThis.fetch=(async()=>new Response('{}',{status:200})) as unknown as typeof fetch;
 expect((await limitedFetch('/guest/logout',{method:'POST'})).status).toBe(200);
});
test('poll never overlaps a pending request and stop prevents further scheduling',async()=>{
 let release!:()=>void,calls=0;
 const gate=new Promise<void>(resolve=>{release=resolve;});
 const stop=poll(async()=>{calls++;await gate;},1);
 await new Promise(resolve=>setTimeout(resolve,15));
 expect(calls).toBe(1);
 stop();release();
 await new Promise(resolve=>setTimeout(resolve,10));
 expect(calls).toBe(1);
});
test('a failed poll can make bounded progress on a subsequent attempt',async()=>{
 let calls=0;
 const stop=poll(async()=>{calls++;throw Error('offline');},5);
 await new Promise(resolve=>setTimeout(resolve,22));
 stop();expect(calls).toBeGreaterThan(1);expect(calls).toBeLessThan(7);
});
process.on('exit',()=>{
 if(originalLocation)Object.defineProperty(globalThis,'location',originalLocation);
 else Reflect.deleteProperty(globalThis,'location');
});
