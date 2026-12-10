'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const path=require('node:path');
const {projectAutomationConsole,REQUIRED_WORKFLOWS,OPTIONAL_WORKFLOWS}=require('../lib/automation-console');

const MASTER_HEAD=['Task ID','Area','Deliverable','Baseline Status','Acceptance',
  'Evidence URL','Owner','Last Checked KST','Blocker','CI Run','Notes'];
const TRACK_HEAD=['Track','Result','Checked KST','GitHub Run','Checked Scope','Boundary','Run Number'];
function master(){
  return [MASTER_HEAD,...Array.from({length:50},(_,i)=>[
    'A'+String(i+1).padStart(2,'0'),
    i<8?'QQ Mail / CSS':i<15?'SFDC Report':'Revenue / Feishu / Web',
    'Task '+i, i<11?'done':i<38?'partial':'todo','NOT_VERIFIED'
  ])];
}
function parallel(){
  return [TRACK_HEAD,...['A · SFDC Report / Lead','B · Revenue','C · SFDC Desktop','D · Web Dashboard']
    .map((v,i)=>[v,'SUCCESS','2026-10-30 00:30:30 KST',
      'https://github.com/insk1285/Feishu/actions/runs/'+(40902185186+i),
      'Read-only verification','No CRM Save',3])];
}
test('central projector preserves baseline 50, does not invent acceptance',()=>{
  const o=projectAutomationConsole(master(),parallel(),[['Component','Date','State','Detail']]);
  assert.equal(o.progress.total,50);
  assert.deepEqual([o.progress.done,o.progress.partial,o.progress.todo,o.progress.accepted],[11,27,12,0]);
  assert.equal(o.progress.baselineOnly,true);
  assert.equal(o.tracks.items.length,4);
  assert.ok(o.tracks.items.every(t=>t.result==='SUCCESS'&&t.runUrl));
  assert.equal(o.readOnly,true);
});
test('test-success is never official verification or live CRM save',()=>{
  const p=master();const run=parallel();
  const health=[['Component','Date','State','Detail'],
    ['SFDC Quote','2026-10-30','VALIDATED_PARTIAL','partial'],
    ['SFDC 3-Report Email Ingest','2026-10-30','STAGED_NOT_PROMOTED','staged'],
    ['Tax Invoice Due Watch','2026-10-30','REVIEW','one overdue']];
  const o=projectAutomationConsole(p,run,health);
  assert.equal(o.progress.accepted,0);
  assert.ok(o.issues.some(x=>x.includes('STAGED_NOT_PROMOTED')));
  assert.ok(o.issues.some(x=>x.includes('REVIEW')));
});
test('rejects duplicate task IDs and invalid status without silent progress inflation',()=>{
 const p=master();p[2][0]=p[1][0];
 assert.throws(()=>projectAutomationConsole(p,parallel(),[]),/PROGRESS_TASK_ID_INVALID/);
 const t=master();t[1][3]='accepted_by_guess';
 assert.throws(()=>projectAutomationConsole(t,parallel(),[]),/PROGRESS_STATUS_INVALID/);
});
test('prevents run URL open redirect and flags a failed workflow',()=>{
 const p=parallel();p[1][1]='FAILURE';p[1][3]='https://evil.example/steal';
 const a=projectAutomationConsole(master(),p,[]);
 assert.equal(a.tracks.items[0].runUrl,null);
 assert.ok(a.issues.includes('PARALLEL_TRACKS_NOT_ALL_SUCCESSFUL'));
});
function runtime(){
 const head=['Workflow','Domain','Run State','Last Run UTC','Age Hours',
   'GitHub Run URL','Event','Checked KST','Verification Boundary','Workflow File'];
 const items=Object.entries(REQUIRED_WORKFLOWS).map(([name,file],i)=>[
   name,'System',
   name==='Feishu Schema Audit'?'FAILED':'PASS_EXECUTION_ONLY','2026-10-29T15:00:00Z','1.0',
   'https://github.com/insk1285/Feishu/actions/runs/'+(40903357351+i),
   'schedule','2026-10-30 00:50:00 KST','Read-only evidence',file
 ]);
 return [head,...items];
}
test('required GitHub run identities centralize failures without fake success',()=>{
 const o=projectAutomationConsole(master(),parallel(),[],runtime());
 assert.equal(o.workflows.available,true);
 assert.equal(o.workflows.items.length,Object.keys(REQUIRED_WORKFLOWS).length);
 assert.equal(o.workflows.items.find(x=>x.name==='Feishu Schema Audit').state,'FAILED');
 assert.ok(o.issues.some(x=>x.includes('Feishu Schema Audit')&&x.includes('FAILED')));
 assert.equal(o.progress.accepted,0);
});
test('unsafe URL never becomes an outbound link; missing statuses remain unverified',()=>{
 const r=runtime();r[1][5]='https://example.com/phishing';
 const s=projectAutomationConsole(master(),parallel(),[],r);
 assert.equal(s.workflows.items[0].runUrl,null);
 r.pop();const x=projectAutomationConsole(master(),parallel(),[],r);
 assert.equal(x.workflows.available,false);
 assert.ok(x.issues.includes('GITHUB_WORKFLOW_HEALTH_INCOMPLETE'));
});
test('duplicate workflow state and fabricated run result are rejected',()=>{
 const r=runtime();r[2][0]=r[1][0];
 assert.throws(()=>projectAutomationConsole(master(),parallel(),[],r),/WORKFLOW_RUN_SCHEMA_INVALID/);
 const invalid=runtime();invalid[1][2]='GREEN';
 assert.throws(()=>projectAutomationConsole(master(),parallel(),[],invalid),/WORKFLOW_RUN_SCHEMA_INVALID/);
});
test('missing / incomplete master and parallel source stays visible, not fabricated',()=>{
 const r=projectAutomationConsole([MASTER_HEAD,['A01','Area','task','done','VERIFIED_ACCEPTED']],
   [TRACK_HEAD],[]);
 assert.equal(r.progress.available,false);
 assert.equal(r.progress.accepted,0);
 assert.equal(r.tracks.available,false);
 assert.ok(r.issues.length>=2);
});
test('dashboard inline script parses; central UI IDs exist and no write calls introduced',()=>{
 const page=fs.readFileSync(path.join(__dirname,'..','index.html'),'utf8');
 const code=page.match(/<script>([\s\S]*?)<\/script>/);
 assert.ok(code,'inline script required');
 assert.doesNotThrow(()=>new vm.Script(code[1]));
 for(const id of ['automationKpi','trackRows','workflowRows','areaRows','automationIssues','healthRows'])
   assert.ok(page.includes('id="'+id+'"'),id);
 assert.ok(page.includes('run-link'));
 assert.equal(page.includes("fetch('/api/save'"),false);
});
test('lifecycle remains owner-authenticated and uses only central read-only tabs',()=>{
 const api=fs.readFileSync(path.join(__dirname,'..','api','lifecycle.js'),'utf8');
 assert.ok(api.includes("if(!owner.valid)return res.status(401)"));
 const check=fs.readFileSync(path.join(__dirname,'..','lib','lifecycle-owner-auth.js'),'utf8');
 assert.ok(check.includes('bearerValid||sessionValid||oauthValid'));
 assert.ok(check.includes('timingSafeEqual'));
 assert.ok(api.includes("'Automation Master Progress'!A5:K55"));
 assert.ok(api.includes("'Parallel Track Status'!A1:G5"));
 assert.ok(api.includes("'Automation Workflow Runs'!A1:J35"));
 assert.ok(api.includes('projectAutomationConsole('));
 assert.ok(!api.includes('spreadsheets.values.update('));
});

test('mail backfill coverage is available only through authenticated read-only central API',()=>{
 const api=fs.readFileSync(path.join(__dirname,'..','api','lifecycle.js'),'utf8');
 const html=fs.readFileSync(path.join(__dirname,'..','index.html'),'utf8');
 assert.ok(api.includes("'CSS Mail Backfill Status'!A1:O2"));
 assert.ok(api.includes("mailBackfill,automation"));
 assert.ok(api.includes("state:'NOT_VERIFIED'"));
 assert.ok(api.includes("if(!owner.valid)return res.status(401)"));
 const check=fs.readFileSync(path.join(__dirname,'..','lib','lifecycle-owner-auth.js'),'utf8');
 assert.ok(check.includes('bearerValid||sessionValid||oauthValid'));
 assert.ok(check.includes('timingSafeEqual'));
 assert.ok(html.includes('id="mailBackfillStatus"'));
 assert.ok(html.includes('bf.remaining'));
 assert.ok(!html.includes('mailBackfillApprove'));
});


test('consumer registry matches all published workflow identities',()=>{
 const ops=path.resolve(__dirname,'../../../automation/ops');
 const publisher=fs.readFileSync(path.join(ops,'publish_central_workflow_health.py'),'utf8');
 const watchdog=fs.readFileSync(path.join(ops,'css_writer_schedule_watchdog.py'),'utf8');
 const constants=Object.fromEntries([...watchdog.matchAll(/^(\w+)\s*=\s*"([^"]+\.yml)"$/gm)].map(m=>[m[1],m[2]]));
 const registry=publisher.match(/^WORKFLOWS\s*=\s*\(([\s\S]*?)^\)/m)[1];
 const entries=[...registry.matchAll(/^\s*\("([^"]+)","[^"]+",(?:"([^"]+\.yml)"|(\w+)),/gm)]
   .map(m=>[m[1],m[2]||constants[m[3]]]);
 const expected={...REQUIRED_WORKFLOWS,...OPTIONAL_WORKFLOWS};
 assert.deepEqual(Object.fromEntries(entries),expected);
 assert.equal(entries.length,Object.keys(expected).length);
});
test('scope holds remain non-success and known optional QQ row is safe',()=>{
 const r=runtime(),watchdog=r.find(x=>x[0]==='Feishu Recovery Watchdog'),writer=r.find(x=>x[0]==='Feishu Unified Writer');
 for(const [ws,ms] of [['NO_APPLY','NO_MONITOR'],['UNVERIFIED_WRITER_SCOPE','UNVERIFIED_MONITOR_SCOPE']]){
   watchdog[2]=ms;writer[2]=ws;
   const o=projectAutomationConsole(master(),parallel(),[],r);
   assert.equal(o.workflows.available,true);
   assert.equal(o.workflows.items.find(x=>x.name===watchdog[0]).state,ms);
   assert.ok(o.issues.some(x=>x.includes(ms)));
   assert.ok(o.issues.some(x=>x.includes(ws)));
   assert.equal(o.progress.accepted,0);
 }
 r.push(['QQ General Mail Sync','Mail','STALE','','','','schedule','','No replay',OPTIONAL_WORKFLOWS['QQ General Mail Sync']]);
 const o=projectAutomationConsole(master(),parallel(),[],r);
 assert.equal(o.workflows.available,true);
 assert.equal(o.workflows.items.length,Object.keys(REQUIRED_WORKFLOWS).length+1);
 assert.ok(o.issues.some(x=>x.includes('QQ General Mail Sync')&&x.includes('STALE')));
});
test('reject same-count substituted identity and wrong workflow filename',()=>{
 const r=runtime();r[1][0]='Untracked Workflow';
 assert.throws(()=>projectAutomationConsole(master(),parallel(),[],r),/WORKFLOW_RUN_SCHEMA_INVALID/);
 const s=runtime();s[1][9]='wrong.yml';
 assert.throws(()=>projectAutomationConsole(master(),parallel(),[],s),/WORKFLOW_RUN_SCHEMA_INVALID/);
});
