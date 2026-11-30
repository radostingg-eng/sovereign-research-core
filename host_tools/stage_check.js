// STAGE CHECK v1
function blobSha(t){const m=[];for(const c of t){const p=c.codePointAt(0),n=p<128?0:p<2048?1:p<65536?2:3;m.push(n?240<<3-n&255|p>>6*n:p);for(let i=n;i--;)m.push(128|p>>6*i&63)}
const H=[0x67452301,0xEFCDAB89,0x98BADCFE,0x10325476,0xC3D2E1F0],B=[...'blob '+m.length+'\0'].map(c=>c.charCodeAt(0)).concat(m),L=B.length,r=(x,k)=>x<<k|x>>>32-k;
B.push(128);while(B.length%64-56)B.push(0);B.push(0,0,0,L>>>29,L>>>21&255,L>>>13&255,L>>>5&255,L<<3&255);
for(let o=0;o<B.length;o+=64){const w=[];let[a,b,c,d,e]=H;for(let i=0;i<80;i++){w[i]=i<16?B[o+4*i]<<24|B[o+4*i+1]<<16|B[o+4*i+2]<<8|B[o+4*i+3]:r(w[i-3]^w[i-8]^w[i-14]^w[i-16],1);
const T=r(a,5)+(i<20?b&c|~b&d:i>39&&i<60?b&c|b&d|c&d:b^c^d)+e+w[i]+[0x5A827999,0x6ED9EBA1,0x8F1BBCDC,0xCA62C1D6][i/20|0]|0;e=d;d=c;c=r(b,30);b=a;a=T}H.forEach((v,j)=>H[j]=v+[a,b,c,d,e][j]|0)}
return H.map(v=>(v>>>0).toString(16).padStart(8,'0')).join('')}
function shaSeen(x,s){try{return JSON.stringify(x).includes(s)}catch{return false}}
async function stageWrite(p,t,w,r,pause,feedback){if(typeof t!='string'||blobSha('')!='e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'||blobSha('hello\n')!='ce013625030ba8dba906f756967f9e9ca394464a')throw Error('self-check failed');
if(typeof p!='string')throw Error('stageWrite: destination path required');
const name=p.split('/').filter(e=>e&&e!='.').pop()||'';
if(name.endsWith('.semantic-patch.json'))throw Error('stageWrite: unsupported semantic patch destination; no write attempted');
if(p.startsWith('reports/research/checkpoints/'))preflightResearchCheckpoint(JSON.parse(t),p);
else preflightV2(JSON.parse(t),feedback,t);
const s=blobSha(t),a=[],call=async(f,...x)=>{try{return await f(...x)}catch(e){return{error:e?.message??e,name:e?.name,status:e?.status??e?.status_code}}};
console.log({path:p,length:t.length,sha:s});let x=await call(w,p,t),y=await call(r,p);a.push({write_result:x,read_result:y});const ok=()=>shaSeen(x,s)||shaSeen(y,s);
if(pause&&!ok()&&['The tool failed internally','Script error: The tool failed internally'].includes(x?.error)&&y?.status===404){const z=await call(pause,30000);if(!z?.error){y=await call(r,p);a.push({read_result:y});if(y?.status===404&&!ok()){x=await call(w,p,t);y=await call(r,p);a.push({write_result:x,read_result:y})}}else a.push({pause_result:z})}
return{path:p,length:t.length,sha:s,attempts:a,status:ok()?'landed':'unverified'}}
