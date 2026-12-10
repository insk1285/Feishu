// Subject-only task triage for the existing local unanswered-review queue.
// These are review hints, never evidence of a completed task or financial event.
export const MAIL_TASK_LABELS = Object.freeze({
 DEADLINE:"\uAE34\uAE09 \uAE30\uD55C", QUOTE:"\uACAC\uC801", SAMPLE:"\uC2DC\uB8CC/QC",
 ANALYSIS:"\uBD84\uC11D", DATA:"\uB370\uC774\uD130/\uBCF4\uACE0\uC11C",
 BILLING:"\uACB0\uC81C/\uC815\uC0B0", PROJECT:"\uACC4\uC57D/\uD504\uB85C\uC81D\uD2B8",
 MULTI_REVIEW:"\uBCF5\uD569 \uAC80\uD1A0", GENERAL:"\uC77C\uBC18 \uAC80\uD1A0"
});
const RULES = [
 ["DEADLINE", /(?:data deletion|deletion warning|(?:deadline|due date)\b|\uC0AD\uC81C\s*\uC608\uC815|\uB9C8\uAC10\s*\uC77C|\uAE30\uD55C)/i],
 ["QUOTE", /(?:\bquot(?:e|ation)s?\b|\bpricing\b|\uACAC\uC801|\uB2E8\uAC00)/i],
 ["SAMPLE", /(?:\bsamples?\s*(?:received|submission|shipment|qc|quality|requirements?)\b|\b(?:library|sample)\s+qc\b|\uC2DC\uB8CC|\uC0D8\uD50C|\uAC80\uCCB4)/i],
 ["ANALYSIS", /(?:\b(?:bioinformatics|bi analysis|data analysis|reanalysis|differential expression)\b|\uBD84\uC11D|\uC7AC\uBD84\uC11D)/i],
 ["DATA", /(?:\b(?:final report|report ready|data ready|data download|fastq|md5sum|raw data|hdd shipment)\b|\uB370\uC774\uD130|\uACB0\uACFC\s*\uBCF4\uACE0|\uB2E4\uC6B4\uB85C\uB4DC)/i],
 ["BILLING", /(?:\b(?:invoice|payment|statement confirmation|statement confirmed|statement ready|revised statement|refund)\b|\uC138\uAE08\uACC4\uC0B0\uC11C|\uAC70\uB798\uBA85\uC138\uC11C|\uACB0\uC81C|\uC785\uAE08|\uC815\uC0B0)/i],
 ["PROJECT", /(?:\b(?:sif|contract|purchase order|project status|project progress)\b|\uACC4\uC57D|\uBC1C\uC8FC|\uD504\uB85C\uC81D\uD2B8\s*\uC9C4\uD589)/i]
];
const PRIORITY = new Map(["P0","P1","P2","WATCH","OLD_REVIEW"].map((v,i)=>[v,i]));
const rank = v => PRIORITY.get(v) ?? PRIORITY.size;
const safeString = v => typeof v === "string" ? v : "";
export function classifyMailTask(mail) {
 const subject = safeString(mail?.subject).normalize("NFKC").slice(0,1000);
 const tags = RULES.filter(([,pattern])=>pattern.test(subject)).map(([type])=>type);
 const type = tags.length > 1 ? "MULTI_REVIEW" : tags[0] || "GENERAL";
 return {type,tags,source:"SUBJECT_ONLY",reviewOnly:true};
}
export function mailTaskCounts(rows) {
 const counts = Object.fromEntries(Object.keys(MAIL_TASK_LABELS).map(type=>[type,0]));
 for(const row of rows || []) counts[classifyMailTask(row).type]++;
 return counts;
}
function timestamp(value) {
 // The existing Sheets queue may use KST timestamps without an offset.
 // Never interpret a bare date/time using the browser's timezone.
 const s = safeString(value).trim();
 const match = s.match(/^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})(:\d{2}(?:\.\d{1,3})?)?$/);
 if (!match && !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}.*(?:Z|[+-]\d{2}:\d{2})$/i.test(s)) return null;
 const iso = match ? match[1]+"T"+match[2]+(match[3]||":00")+"+09:00" : s;
 const time = Date.parse(iso);
 return Number.isFinite(time) ? time : null;
}
export function sortMailTasks(rows, mode="PRIORITY_NEWEST") {
 if (mode === "SOURCE_ORDER") return [...rows];
 return [...rows].sort((a,b)=>{
   if(mode !== "NEWEST") {
     const d = rank(a.priority)-rank(b.priority);
     if(d) return d;
   }
   const ta=timestamp(a.received),tb=timestamp(b.received);
   if(ta===null && tb===null)return 0;
   if(ta===null)return 1;
   if(tb===null)return -1;
   return tb-ta;
 });
}

// Read-only hints from the current, verified cached body. Do not interpret
// quoted history, missing bodies or topic words alone as new requests.
const REQUEST_CUE=/(?:\b(?:please|could you|would you|can you|kindly|request(?:ing)?|would like|need your)\b|\uBD80\uD0C1|\uC694\uCCAD|\uBB38\uC758|\uD655\uC778\uD574|\uC54C\uB824\uC8FC|\uAC00\uB2A5\uD55C\uC9C0|\uAC00\uB2A5\s*\uC5EC\uBD80|\uBCF4\uB0B4\uC8FC|\uC804\uB2EC\uD574)/i;
const NEGATED=/(?:\b(?:no need|not required|do not|don't|cancel(?:led)?|already resolved)\b|\uD544\uC694\s*\uC5C6|\uC694\uCCAD\uD558\uC9C0|\uC694\uCCAD\s*\uCDE8\uC18C|\uC774\uBBF8\s*\uD574\uACB0)/i;
const HISTORY=/^(?:[-_ ]*(?:original message|forwarded message|reply message|\uC6D0\uBCF8\s*\uBA54\uC77C|\uC804\uB2EC\s*\uBA54\uC77C)[-_ ]*|on .{1,350} wrote:|from:.*|sent:.*|\uBCF4\uB0B8\s*\uC0AC\uB78C\s*[:\uFF1A].*|\uBCF4\uB0B8\s*\uB0A0\uC9DC\s*[:\uFF1A].*|--\s*)$/i;
const DEADLINE_WARNING=/(?:\bdata deletion\b|\bdeletion warning\b|\uC0AD\uC81C\s*\uC608\uC815)/i;
export function mailTaskKey(row){
 return JSON.stringify([safeString(row?.key),safeString(row?.uid)]);
}
export function analyzeMailBody(mail,result){
 const out={state:"BODY_UNAVAILABLE",tasks:[],reviewOnly:true,scope:"VERIFIED_CACHE_PREFIX"};
 if(!mail?.key||!mail?.uid||result?.key!==mail.key||result?.uid!==mail.uid||
    result?.bodyIdentityVerified!==true||result?.bodyStatus!=="WEB_REVIEW_CACHE"||
    typeof result.body!=="string"||!result.body.trim())return out;
 const limit=12000;
 const text=result.body.slice(0,limit).normalize("NFKC").replace(/\r\n?/g,"\n");
 const tags=new Map();
 for(const raw of text.split("\n")){
   const line=raw.trim();
   if(HISTORY.test(line))break;
   if(!line||line.startsWith(">")||NEGATED.test(line))continue;
   const warning=DEADLINE_WARNING.test(line);
   if(!REQUEST_CUE.test(line)&&!warning)continue;
   const matched=classifyMailTask({subject:line}).tags;
   if(warning&&!matched.includes("DEADLINE"))matched.unshift("DEADLINE");
   for(const type of matched.length?matched:["GENERAL"]){
     if(!tags.has(type))tags.set(type,{type,evidence:line.slice(0,180),status:"REVIEW_REQUIRED"});
   }
 }
 return {...out,state:tags.size?"BODY_REQUEST_CANDIDATES":"BODY_NO_EXPLICIT_REQUEST",
         partial:result.bodyTruncated===true||result.body.length>limit,
         tasks:[...tags.values()]};
}

