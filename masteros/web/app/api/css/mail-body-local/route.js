import {spawn} from "node:child_process";
import {join} from "node:path";
import {authorizeCssMailLocal} from "../../../../lib/css-mail-local.mjs";

export const runtime="nodejs";
export const dynamic="force-dynamic";
const headers={
  "Content-Type":"application/json; charset=utf-8",
  "Cache-Control":"private, no-store, max-age=0",
  "X-Content-Type-Options":"nosniff",
  "Vary":"Origin,Host,Sec-Fetch-Site"
};
const send=(data,status=200)=>new Response(JSON.stringify(data),{headers,status});
const UID=/^inbox:[0-9]{1,14}$/i;
const KEY=/^[A-Za-z0-9_./|:-]{3,150}$/;

function validBodyResult(parsed,item,limit){
  return parsed&&parsed.status==="PASS"&&parsed.uid===item.uid&&parsed.key===item.key&&
    typeof parsed.body==="string"&&Array.from(parsed.body).length<=limit&&
    typeof parsed.bodyStatus==="string"&&parsed.bodyStatus.length<=80&&
    typeof parsed.bodyIdentityVerified==="boolean"&&typeof parsed.bodyTruncated==="boolean"&&
    (parsed.bodyIdentityVerified||!parsed.body);
}
async function readWorker(body) {
  return new Promise((resolve,reject)=>{
    const child=spawn(process.env.CSS_LOCAL_PYTHON||"python",[
      join(process.cwd(),"scripts","css_mail_local.py")
    ],{cwd:process.cwd(),windowsHide:true,shell:false,
      env:{...process.env,PYTHONIOENCODING:"utf-8",PYTHONDONTWRITEBYTECODE:"1"},
      stdio:["pipe","pipe","ignore"]});
    let output="",done=false;
    const timeout=setTimeout(()=>{child.kill();if(!done){done=true;reject(Error("TIMEOUT"))}},45000);
    child.stdout.setEncoding("utf8");
    child.stdout.on("data",part=>{output+=part;if(output.length>800000)child.kill()});
    child.on("error",()=>{clearTimeout(timeout);if(!done){done=true;reject(Error("WORKER"))}});
    child.on("close",()=>{
      clearTimeout(timeout);
      if(done)return;
      done=true;
      try {
        const parsed=JSON.parse(output);
        if(body.mode==="body_candidates"){
          if(parsed.status!=="PASS"||!Array.isArray(parsed.items)||parsed.items.length!==body.items.length||
             !parsed.items.every((item,i)=>validBodyResult(item,body.items[i],12000)))
            throw Error("BODY_BATCH_UNVERIFIED");
        }else if(!validBodyResult(parsed,body,150000))
          throw Error("BODY_SOURCE_UNVERIFIED");
        resolve(parsed);
      }catch{reject(Error("BODY_INVALID"))}
    });
    child.stdin.on("error",()=>{});
    child.stdin.end(JSON.stringify(body));
  });
}
export async function GET(request){
  const gate=authorizeCssMailLocal({
    enabled:process.env.CSS_LOCAL_MAIL_ENABLED==="1",
    method:request.method,host:request.headers.get("host"),
    origin:request.headers.get("origin"),
    fetchSite:request.headers.get("sec-fetch-site"),
    header:request.headers.get("x-css-local-mail"),
  });
  if(!gate.ok)return send({status:"BLOCK",code:gate.code},gate.status);
  const url=new URL(request.url);
  const uid=url.searchParams.get("uid")||"";
  const key=url.searchParams.get("key")||"";
  if(url.searchParams.size!==2||!UID.test(uid)||!KEY.test(key))
    return send({status:"BLOCK",code:"MAIL_BODY_KEY_INVALID"},400);
  try{
    return send(await readWorker({mode:"body",uid,key}));
  }catch{
    return send({status:"BLOCK",code:"MAIL_BODY_SOURCE_UNAVAILABLE"},503);
  }
}
export async function POST(request){
  const gate=authorizeCssMailLocal({
    enabled:process.env.CSS_LOCAL_MAIL_ENABLED==="1",
    method:request.method,host:request.headers.get("host"),
    origin:request.headers.get("origin"),
    fetchSite:request.headers.get("sec-fetch-site"),
    header:request.headers.get("x-css-local-mail"),
    contentType:request.headers.get("content-type")
  });
  if(!gate.ok)return send({status:"BLOCK",code:gate.code},gate.status);
  let body;
  try{
    const raw=await request.text();
    if(raw.length>4096||new URL(request.url).searchParams.size!==0)throw Error("REQUEST");
    body=JSON.parse(raw);
    if(!body||Object.keys(body).length!==2||body.mode!=="body_candidates"||
       !Array.isArray(body.items)||!body.items.length||body.items.length>10)throw Error("ITEMS");
    const keys=new Set(),uids=new Set();
    for(const item of body.items){
      if(!item||Object.keys(item).length!==2||typeof item.key!=="string"||
         typeof item.uid!=="string"||!KEY.test(item.key)||!UID.test(item.uid)||
         keys.has(item.key)||uids.has(item.uid.toLowerCase()))throw Error("ITEM");
      keys.add(item.key);uids.add(item.uid.toLowerCase());
    }
  }catch{return send({status:"BLOCK",code:"BODY_BATCH_REQUEST_INVALID"},400)}
  try{return send(await readWorker(body))}
  catch{return send({status:"BLOCK",code:"BODY_BATCH_SOURCE_UNAVAILABLE"},503)}
}
