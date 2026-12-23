// Pure validation: reject unsupported targets before browser launch or network activity.
export function browserTarget(value){
 if(!value)throw new Error('OPENTURN_TEST_URL must explicitly name a disposable test server.');
 let target;
 try{target=new URL(value);}catch{throw new Error('OPENTURN_TEST_URL must be an absolute HTTP URL.');}
 if(target.protocol!=='http:'||!['127.0.0.1','localhost'].includes(target.hostname)||!target.port||target.port==='4317'||target.username||target.password||target.pathname!=='/'||target.search||target.hash)throw new Error('Use a root HTTP URL on 127.0.0.1 or localhost with an explicit test port other than 4317, without credentials, query or fragment. IPv6 browser targets are unsupported.');
 return target.origin;
}
