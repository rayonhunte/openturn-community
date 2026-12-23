// Every mutating browser suite requires an owned fixture, never just a loopback URL.
import {readFile} from 'node:fs/promises';
import assert from 'node:assert/strict';
import {browserTarget} from './browser-target.mjs';
export function fixtureIdentity(fixture,base,mode){
 assert.equal(fixture?.api?.url,base,'Fixture origin mismatch');
 assert.match(fixture?.api?.instance??'',/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/,'Explicit test instance required');
 assert.ok(['demo','secure'].includes(fixture.api.mode),'Invalid fixture mode');
 if(mode)assert.equal(fixture.api.mode,mode,'Wrong fixture mode');
 return fixture.api.instance;
}
export async function browserFixture(mode){
 const base=browserTarget(process.env.OPENTURN_TEST_URL);
 assert.ok(process.env.OPENTURN_TEST_AUTH_CREDENTIALS,'Explicit fixture manifest required');
 const fixture=JSON.parse(await readFile(process.env.OPENTURN_TEST_AUTH_CREDENTIALS,'utf8'));
 const instance=fixtureIdentity(fixture,base,mode);
 await verifyHealth(base,instance,fixture.api.mode);
 return {base,fixture};
}

export async function verifyHealth(base,instance,mode,fetcher=fetch){
 const health=await fetcher(base+'/health',{redirect:'error'});
 assert.ok(health.ok,'Disposable API unavailable');
 assert.equal(health.headers.get('x-openturn-test-instance'),instance,'Refuse a different service');
 assert.equal((await health.json()).mode,mode==='secure'?'secure-local-validation':'fictional-local-demo','Unexpected API mode');
}
