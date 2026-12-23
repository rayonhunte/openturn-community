// A small QR code maker for the authenticator setup key: bytes only, error correction level M,
// versions 1 to 10 (up to 213 bytes). Made here so the secret never leaves the page.
const TOTAL=[26,44,70,100,134,172,196,242,292,346],EC=[10,16,26,18,24,16,18,22,22,26],BLOCKS=[1,1,1,2,2,4,4,4,5,5];
const ALIGN=[[],[6,18],[6,22],[6,26],[6,30],[6,34],[6,22,38],[6,24,42],[6,26,46],[6,28,50]];

function multiply(x:number,y:number){let z=0;for(let i=7;i>=0;i--){z=(z<<1)^((z>>>7)*0x11d);z^=((y>>>i)&1)*x;}return z;}
function divisor(degree:number){
 const result=new Array<number>(degree).fill(0);result[degree-1]=1;let root=1;
 for(let i=0;i<degree;i++){
  for(let j=0;j<degree;j++){result[j]=multiply(result[j]!,root);if(j+1<degree)result[j]^=result[j+1]!;}
  root=multiply(root,2);
 }
 return result;
}
function remainder(data:number[],div:number[]){
 const result=div.map(()=>0);
 for(const b of data){const factor=b^result.shift()!;result.push(0);div.forEach((c,i)=>{result[i]^=multiply(c,factor);});}
 return result;
}
function codewords(bytes:Uint8Array,version:number){
 const total=TOTAL[version-1]!,ec=EC[version-1]!,blocks=BLOCKS[version-1]!,capacity=(total-ec*blocks)*8,countBits=version<10?8:16;
 const bits:number[]=[];
 const put=(value:number,length:number)=>{for(let i=length-1;i>=0;i--)bits.push((value>>>i)&1);};
 put(4,4);put(bytes.length,countBits);bytes.forEach(b=>put(b,8));
 put(0,Math.min(4,capacity-bits.length));put(0,(8-bits.length%8)%8);
 for(let pad=0xec;bits.length<capacity;pad^=0xec^0x11)put(pad,8);
 const data:number[]=[];for(let i=0;i<bits.length;i+=8)data.push(bits.slice(i,i+8).reduce((a,b)=>(a<<1)|b,0));
 const short=blocks-total%blocks,shortLength=Math.floor(total/blocks)-ec,div=divisor(ec),parts:number[][]=[],checks:number[][]=[];
 for(let i=0,at=0;i<blocks;i++){const length=shortLength+(i<short?0:1),part=data.slice(at,at+length);at+=length;parts.push(part);checks.push(remainder(part,div));}
 const result:number[]=[];
 for(let i=0;i<=shortLength;i++)for(const part of parts)if(i<part.length)result.push(part[i]!);
 for(let i=0;i<ec;i++)for(const check of checks)result.push(check[i]!);
 return result;
}
const MASKS:((x:number,y:number)=>boolean)[]=[
 (x,y)=>(x+y)%2===0,(_x,y)=>y%2===0,x=>x%3===0,(x,y)=>(x+y)%3===0,(x,y)=>(Math.floor(x/3)+Math.floor(y/2))%2===0,
 (x,y)=>x*y%2+x*y%3===0,(x,y)=>(x*y%2+x*y%3)%2===0,(x,y)=>((x+y)%2+x*y%3)%2===0];

function penalty(m:boolean[][]){
 const size=m.length;let result=0,dark=0;
 const lines=(get:(a:number,b:number)=>boolean)=>{
  for(let a=0;a<size;a++){
   let run=0,colour=false,history=[0,0,0,0,0,0,0];
   const finder=()=>{const n=history[1]!;return n>0&&history[2]===n&&history[3]===n*3&&history[4]===n&&history[5]===n;};
   const count=()=>{const core=finder();return (core&&history[0]!>=history[1]!*4&&history[6]!>=history[1]!?1:0)+(core&&history[6]!>=history[1]!*4&&history[0]!>=history[1]!?1:0);};
   const add=(length:number)=>{if(history[0]===0)length+=size;history=[length,...history.slice(0,6)];};
   for(let b=0;b<size;b++){
    if(get(a,b)===colour){run++;if(run===5)result+=3;else if(run>5)result++;}
    else{add(run);if(!colour)result+=count()*40;colour=get(a,b);run=1;}
   }
   if(colour){add(run);run=0;}
   run+=size;add(run);result+=count()*40;
  }
 };
 lines((y,x)=>m[y]![x]!);lines((x,y)=>m[y]![x]!);
 for(let y=0;y<size;y++)for(let x=0;x<size;x++){
  if(m[y]![x])dark++;
  if(y+1<size&&x+1<size&&m[y]![x]===m[y]![x+1]&&m[y]![x]===m[y+1]![x]&&m[y]![x]===m[y+1]![x+1])result+=3;
 }
 return result+(Math.ceil(Math.abs(dark*20-size*size*10)/(size*size))-1)*10;
}

/** Rows of dark (true) and light modules, without the quiet border; null when the text is too long. */
export function qr(text:string):boolean[][]|null{
 const bytes=new TextEncoder().encode(text);
 const version=TOTAL.findIndex((total,i)=>bytes.length<=Math.floor(((total-EC[i]!*BLOCKS[i]!)*8-4-(i<9?8:16))/8))+1;
 if(!version)return null;
 const size=version*4+17,m=Array.from({length:size},()=>new Array<boolean>(size).fill(false)),fixed=m.map(row=>row.map(()=>false));
 const set=(x:number,y:number,dark:boolean)=>{m[y]![x]=dark;fixed[y]![x]=true;};
 for(let i=0;i<size;i++){set(6,i,i%2===0);set(i,6,i%2===0);}
 for(const [cx,cy] of [[3,3],[size-4,3],[3,size-4]] as const)for(let dy=-4;dy<=4;dy++)for(let dx=-4;dx<=4;dx++){
  const x=cx+dx,y=cy+dy,d=Math.max(Math.abs(dx),Math.abs(dy));
  if(x>=0&&x<size&&y>=0&&y<size)set(x,y,d!==2&&d!==4);
 }
 const align=ALIGN[version-1]!,last=align.length-1;
 align.forEach((cy,i)=>align.forEach((cx,j)=>{
  if(i===0&&j===0||i===0&&j===last||i===last&&j===0)return;
  for(let dy=-2;dy<=2;dy++)for(let dx=-2;dx<=2;dx++)set(cx+dx,cy+dy,Math.max(Math.abs(dx),Math.abs(dy))!==1);
 }));
 const format=(mask:number)=>{
  const data=mask;let rem=data;for(let i=0;i<10;i++)rem=(rem<<1)^((rem>>>9)*0x537);
  const bits=(data<<10|rem)^0x5412,bit=(i:number)=>((bits>>>i)&1)!==0;
  for(let i=0;i<=5;i++)set(8,i,bit(i));
  set(8,7,bit(6));set(8,8,bit(7));set(7,8,bit(8));
  for(let i=9;i<15;i++)set(14-i,8,bit(i));
  for(let i=0;i<8;i++)set(size-1-i,8,bit(i));
  for(let i=8;i<15;i++)set(8,size-15+i,bit(i));
  set(8,size-8,true);
 };
 format(0);
 if(version>=7){
  let rem=version;for(let i=0;i<12;i++)rem=(rem<<1)^((rem>>>11)*0x1f25);
  const bits=version<<12|rem;
  for(let i=0;i<18;i++){const dark=((bits>>>i)&1)!==0,a=size-11+i%3,b=Math.floor(i/3);set(a,b,dark);set(b,a,dark);}
 }
 const data=codewords(bytes,version);let at=0;
 for(let right=size-1;right>=1;right-=2){
  if(right===6)right=5;
  for(let vertical=0;vertical<size;vertical++)for(let j=0;j<2;j++){
   const x=right-j,y=((right+1)&2)===0?size-1-vertical:vertical;
   if(!fixed[y]![x]&&at<data.length*8){m[y]![x]=((data[at>>>3]!>>>(7-(at&7)))&1)!==0;at++;}
  }
 }
 const apply=(mask:number)=>{for(let y=0;y<size;y++)for(let x=0;x<size;x++)if(!fixed[y]![x]&&MASKS[mask]!(x,y))m[y]![x]=!m[y]![x];};
 let best=0,least=Infinity;
 for(let mask=0;mask<8;mask++){apply(mask);format(mask);const score=penalty(m);if(score<least){least=score;best=mask;}apply(mask);}
 apply(best);format(best);
 return m;
}

/** One SVG path for the dark modules, with the four-module quiet border scanners need. */
export function qrPath(text:string):{path:string;size:number}|null{
 const m=qr(text);if(!m)return null;
 let path='';
 m.forEach((row,y)=>row.forEach((dark,x)=>{if(dark)path+=`M${x+4} ${y+4}h1v1h-1z`;}));
 return {path,size:m.length+8};
}
