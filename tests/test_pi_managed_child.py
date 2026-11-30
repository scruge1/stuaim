import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ManagedChildContractTests(unittest.TestCase):
    def test_actual_module_model_binding_and_invalid_requests(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node22.13+ is required")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(item) for item in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node22.13+ is required")
        script = r"""
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { join } from 'node:path';
import { stripTypeScriptTypes } from 'node:module';
import vm from 'node:vm';
let code = readFileSync(process.argv[1], 'utf8').replace(/^import .*;\r?\n/gm, '').replace(/^export /gm, '');
code = stripTypeScriptTypes(code) + '\nglobalThis.api={childModelBinding,runManagedChild};';
const sandbox = { createHash, readFileSync, realpathSync, join, Buffer, process,
  AbortController, setTimeout, clearTimeout };
vm.createContext(sandbox); vm.runInContext(code, sandbox);
const api = sandbox.api;
const model = { provider:'local',api:'openai-completions',id:'fixture',baseUrl:'http://127.0.0.1:1/v1',headers:{'x-route':'private-value'} };
const first = api.childModelBinding(model);
assert.match(first,/^[a-f0-9]{64}$/);
assert.ok(!first.includes('private-value'));
for (const field of ['headers','compat','baseUrl','contextWindow','maxTokens']) {
  const changed = { ...model, [field]:field==='headers'?{'x-route':'other'}:'changed' };
  assert.notEqual(api.childModelBinding(changed),first,field);
}
assert.throws(()=>api.childModelBinding({...model,provider:'foreign'}),/owned local model/);
assert.throws(()=>api.childModelBinding({...model,api:'unknown'}),/owned local model/);
for (const params of [{task:'',timeout_seconds:60},{task:'x',timeout_seconds:0},
  {task:'x',timeout_seconds:86386},{task:'x',timeout_seconds:1.2},
  {task:'x',timeout_seconds:60,provider:'foreign'},{task:'x'.repeat(4001),timeout_seconds:60}]) {
  await assert.rejects(api.runManagedChild({}, {}, 'fixture', params, {}, new AbortController().signal,()=>{}),/bounded task/);
}
console.log(JSON.stringify({checks:15,scope:'whole-module source contract; no SDK/model/provider invocation'}));
"""
        result = subprocess.run(
            [node, "--disable-warning=ExperimentalWarning", "--input-type=module", "-e", script,
             str(ROOT / "adapters/pi/project-workflow/managed-child.ts")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["checks"], 15)


    def test_actual_intake_child_journal_recovery(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node22.13+ is required")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(item) for item in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node22.13+ is required")
        script = r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';
import vm from 'node:vm';
let code=readFileSync(process.argv[1],'utf8').replace(/^import .*;\r?\n/gm,'').replace(/^export /gm,'');
code=stripTypeScriptTypes(code)+'\nglobalThis.check=unresolvedChildCalls;';
const sandbox={createHash};vm.createContext(sandbox);vm.runInContext(code,sandbox);
const project={root:'/owned/project',projectId:'p',boardId:'b'};
const identity={id:'same-native-id',project,card:'child',parent_card:'root',source:'source',source_sha256:'a'.repeat(64),parent_session:'parent'};
const row=(customType,data)=>({type:'custom',customType,data});
const start=row('pi-managed-child-start/v1',identity),result=row('pi-managed-child-result/v1',{...identity,state:'returned'});
const pending=rows=>Array.from(sandbox.check(rows,project.root));
assert.deepEqual(pending([start]),[identity.id]);
assert.deepEqual(pending([start,result]),[]);
assert.deepEqual(pending([result,start]),[identity.id]);
assert.deepEqual(pending([start,{...result,data:{...identity,card:'foreign'}}]),[identity.id]);
const resume=(root=project.root,source='interactive')=>[
 row('pi-request-capture/v1',{id:'resume',project:{root},source}),
 row('pi-request-route-intent/v1',{id:'resume',intent:{project:{root},control:'resume'}}),
 row('pi-request-routed/v1',{id:'resume',control:'resume'})];
assert.deepEqual(pending([start,...resume()]),[]);
assert.deepEqual(pending([...resume(),start]),[identity.id]);
assert.deepEqual(pending([start,...resume('/other/project')]),[identity.id]);
assert.deepEqual(pending([start,...resume(project.root,'extension')]),[identity.id]);
assert.deepEqual(pending([start,...resume(project.root,'historical-unverified')]),[identity.id]);
assert.deepEqual(pending([start,row('pi-request-work-state/v1',{mode:'running'})]),[identity.id]);
for(const state of ['failed','deadline','cancelled','delivery_held','unknown',undefined])
 assert.deepEqual(pending([start,row('pi-managed-child-result/v1',{...identity,state})]),[identity.id]);
assert.deepEqual(pending([start,row('pi-managed-child-result/v1',{...identity,state:'failed'}),...resume()]),[]);
assert.deepEqual(pending([row('pi-managed-child-start/v1',{...identity,project:{root:'/other/project'}})]),[]);
assert.throws(()=>pending([row('pi-managed-child-start/v1',{})]),/Invalid managed-child/);
console.log(JSON.stringify({checks:19,scope:'actual journal reducer, no alternate ledger or permission classifier'}));
"""
        result = subprocess.run(
            [node, "--disable-warning=ExperimentalWarning", "--input-type=module", "-e", script,
             str(ROOT / "adapters/pi/intake/request-intake-138.ts")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(json.loads(result.stdout)["checks"], 19)


    def test_bounded_projection_and_exact_journal_windows(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node22.13+ is required")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(item) for item in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node22.13+ is required")
        script = r"""
import assert from 'node:assert/strict';
import {pathToFileURL} from 'node:url';
import {createHash} from 'node:crypto';
const {childModelReply,inspectChildRecord,childRecordDigest,CHILD_REPLY_BYTES}=await import(pathToFileURL(process.argv[1]));
const project={root:'/owned/project',projectId:'p',boardId:'b'},sourceText='Synthetic original owner scope';
const sourceHash=childRecordDigest(sourceText),rawOnly='RAW_RETAINED_ONLY_🙂\n'.repeat(1500);
const messages=[{role:'assistant',content:[{type:'thinking',thinking:'Private intermediate fixture text'},{type:'text',text:'Actual final δ🙂\n'.repeat(1200)}],usage:{input:11,output:7,cacheRead:0,cacheWrite:0,totalTokens:18}}];
const calls=Array.from({length:30},(_,i)=>({name:'workflow_step',isError:false,input:{outputs:['result-'+i+'.txt']},result:{content:[{type:'text',text:i===0?rawOnly:'Fixture outcome'}],details:{host:{status:'supplied_predicate_passed',run_id:'run'+i,receipt:'/owned/project/.icm/receipt-'+i+'.json',task_spec:'/owned/project/.icm/task-'+i+'.json'}}}}));
const result={messages,calls,model_sha256:'b'.repeat(64)};
const record={id:'call',project,card:'child',parent_card:'root',source:'s',source_sha256:sourceHash,parent_session:'parent',child_session:'child-session',state:'returned',...result};
const copy=JSON.stringify(record),summary=childModelReply(result,record);
assert.ok(Buffer.byteLength(JSON.stringify(summary))<=CHILD_REPLY_BYTES);
assert.ok(summary.final_text.startsWith('Actual final'));
assert.ok(summary.final_text_truncated&&summary.calls_truncated&&!summary.evidence_complete);
assert.ok(summary.calls.length>0);
assert.equal(summary.calls[0].receipt,'.icm/receipt-0.json');assert.deepEqual(summary.calls[0].outputs,['result-0.txt']);
assert.equal(summary.native_reported_usage.input,11);assert.equal(summary.native_reported_usage.output,7);
assert.ok(!JSON.stringify(summary).includes('RAW_RETAINED_ONLY')&&!JSON.stringify(summary).includes('Private intermediate'));
assert.equal(JSON.stringify(record),copy);assert.equal(summary.record.sha256,childRecordDigest(record));
assert.equal(summary.inspect.tool,'task_agent_inspect');assert.equal(summary.inspect.arguments.record_sha256,summary.record.sha256);
const entry={type:'custom',customType:'pi-managed-child-result/v1',data:record};
const branch=[{type:'custom',customType:'pi-request-capture/v1',data:{id:'s',text:sourceText,sha256:sourceHash}},{type:'custom',customType:'pi-request-route-intent/v1',data:{id:'s',intent:{project}}},entry];
const metadata=inspectChildRecord(branch,project,'new-parent',{call_id:'call'});
assert.ok(metadata.requires_record_sha256&&metadata.record.historical_session&&metadata.record.historical_data&&!metadata.complete_record);
let offset=0,assembled='',pages=0;
do {
 const page=inspectChildRecord(branch,project,'parent',{call_id:'call',record_sha256:summary.record.sha256,offset,max_bytes:4096});
 assert.ok(Buffer.byteLength(JSON.stringify(page))<=4096);
 assert.equal(page.window_sha256,createHash('sha256').update(page.data).digest('hex'));
 assert.equal(page.offset,offset);assert.equal(page.scope,'one_native_record_window_not_whole_history');
 assembled+=page.data;offset=page.next_offset;if(offset!==null){assert.equal(page.next.arguments.offset,offset);assert.equal(page.next.arguments.record_sha256,summary.record.sha256);}assert.ok(++pages<400);
}while(offset!==null);
assert.ok(pages>1);assert.equal(assembled,copy);assert.equal(createHash('sha256').update(assembled).digest('hex'),summary.record.sha256);
assert.throws(()=>inspectChildRecord(branch,{...project,root:'/foreign'},'parent',{call_id:'call'}),/No matching/);
assert.throws(()=>inspectChildRecord(branch,project,'parent',{call_id:'call',record_sha256:'0'.repeat(64),offset:0}),/No matching/);
for(const extra of [{offset:0},{record_sha256:summary.record.sha256,offset:-1},{max_bytes:12289},{file:'/private/auth'}])assert.throws(()=>inspectChildRecord(branch,project,'parent',{call_id:'call',...extra}));
const changed=structuredClone(branch);changed[0].data.text+='changed';assert.throws(()=>inspectChildRecord(changed,project,'parent',{call_id:'call'}),/source is missing or changed/);
const stale=structuredClone(branch);stale.at(-1).data.state='changed';assert.throws(()=>inspectChildRecord(stale,project,'parent',{call_id:'call',record_sha256:summary.record.sha256,offset:0}),/No matching/);
console.log(JSON.stringify({pages,scope:'actual pure projection/inspection; bounded Unicode windows and full retained record unchanged'}));
"""
        result = subprocess.run(
            [node, "--input-type=module", "-e", script,
             str(ROOT / "adapters/pi/project-workflow/child-reply.mjs")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertGreater(json.loads(result.stdout)["pages"], 1)


    def test_provider_scope_refusal_and_callback_semantics(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node22.13+ is required")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(item) for item in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node22.13+ is required")
        script = r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {stripTypeScriptTypes} from 'node:module';
import vm from 'node:vm';
let code=readFileSync(process.argv[1],'utf8').replace(/^import .*;\r?\n/gm,'').replace(/^export /gm,'');
code=stripTypeScriptTypes(code)+'\nglobalThis.api={childModelBinding,observeChildProviderInput};';
const sandbox={createHash,Buffer};vm.createContext(sandbox);vm.runInContext(code,sandbox);
const api=sandbox.api, hash=value=>createHash('sha256').update(JSON.stringify(value)).digest('hex');
const model={provider:'local',api:'openai-completions',id:'fixture',baseUrl:'http://127.0.0.1:1/v1'};
const system='Synthetic system instructions.';
const prompt='Synthetic delegated task data.', receiver={marker:'previous receiver'};
const expected={modelBinding:api.childModelBinding(model),prompt,systemPrompt:()=>system,
 toolNames:['read','workflow_step']};
const payload=()=>({model:model.id,messages:[{role:'system',content:system},{role:'user',content:prompt}],
 tools:['read','workflow_step'].map(name=>({type:'function',function:{name,parameters:{type:'object',properties:{}}}}))});
const cases=[];
function observed(previous){
 const rows=[],agent=previous===undefined?{}:{onPayload:previous};
 api.observeChildProviderInput(agent,expected,row=>rows.push(JSON.parse(JSON.stringify(row))));
 return {agent,rows};
}
// This counter represents code after the awaited hook, not a network/SDK claim.
async function allowed(label,previous,input,replacement){
 const {agent,rows}=observed(previous);let providerBoundary=0;
 const returned=await agent.onPayload.call(receiver,input,model).then(value=>{providerBoundary++;return value;});
 assert.equal(returned,replacement,label+' callback return');assert.equal(providerBoundary,1);
 assert.equal(rows.length,1);assert.equal(rows[0].matches_expected_child_scope,true);
 assert.equal(rows[0].payload_sha256,hash(replacement===undefined?input:replacement));
 assert.equal(rows[0].request_index,1);cases.push(label);
}
await allowed('no-previous-callback',undefined,payload(),undefined);
const mutated=payload();let mutationCalls=0;
await allowed('undefined-preserves-mutation',async function(input,currentModel){
 assert.equal(this,receiver);assert.equal(input,mutated);assert.equal(currentModel,model);
 mutationCalls++;input.temperature=0.125;return undefined;
},mutated,undefined);
assert.equal(mutationCalls,1);assert.equal(mutated.temperature,0.125);
const original=payload();original.model='invalid-before-existing-callback';const replacement=payload();replacement.temperature=0.25;
const originalBytes=JSON.stringify(original);let replacementCalls=0;
await allowed('replacement-preserved',async function(input,currentModel){
 assert.equal(this,receiver);assert.equal(input,original);assert.equal(currentModel,model);replacementCalls++;return replacement;
},original,replacement);
assert.equal(replacementCalls,1);assert.equal(JSON.stringify(original),originalBytes);
const history=observed();
assert.equal(await history.agent.onPayload.call(receiver,payload(),model),undefined);
const second=payload();second.messages.push(
 {role:'assistant',tool_calls:[{id:'call-1',type:'function',function:{name:'read',arguments:'{"path":"fixture.txt"}'}}]},
 {role:'tool',tool_call_id:'call-1',content:'Synthetic tool result.'});
assert.equal(await history.agent.onPayload.call(receiver,second,model),undefined);
assert.equal(history.rows.length,2);assert.equal(history.rows[1].request_index,2);
assert.equal(history.rows[1].first_request_conversation_matches,null);
assert.equal(history.rows[1].matches_expected_child_scope,true);cases.push('valid-second-request-with-tool-history');
const mismatches=[
 ['payload-model',input=>{input.model='foreign';}],
 ['system',input=>{input.messages[0].content='Changed instructions';}],
 ['delegated-prompt',input=>{input.messages[1].content='Changed task';}],
 ['tool-set',input=>{input.tools.push({type:'function',function:{name:'write'}});}],
 ['first-request-history',input=>{input.messages.push({role:'assistant',content:'Unadmitted prior conversation'});}],
 ['unserializable',input=>{input.circular=input;}],
];
for(const [name,mutate] of mismatches){
 let callbackCalls=0,providerBoundary=0;const input=payload();
 const {agent,rows}=observed(async function(value,currentModel){
  assert.equal(this,receiver);assert.equal(value,input);assert.equal(currentModel,model);callbackCalls++;mutate(value);
 });
 await assert.rejects(agent.onPayload.call(receiver,input,model).then(()=>{providerBoundary++;}),/provider send refused/,name);
 assert.equal(callbackCalls,1);assert.equal(providerBoundary,0);assert.equal(rows.length,1);
 assert.equal(rows[0].matches_expected_child_scope,false);assert.equal(rows[0].request_index,1);
 cases.push('refused-'+name);
}
{
 const {agent,rows}=observed();let providerBoundary=0;
 await assert.rejects(agent.onPayload.call(receiver,payload(),{...model,baseUrl:'http://127.0.0.1:2/v1'})
  .then(()=>{providerBoundary++;}),/provider send refused/);
 assert.equal(providerBoundary,0);assert.equal(rows.length,1);assert.equal(rows[0].model_matches,false);
 assert.equal(rows[0].matches_expected_child_scope,false);cases.push('refused-model-binding');
}
{
 const invalid=payload();invalid.messages[1].content='Wrong replacement task';let called=0,providerBoundary=0;
 const {agent,rows}=observed(async function(){assert.equal(this,receiver);called++;return invalid;});
 await assert.rejects(agent.onPayload.call(receiver,payload(),model).then(()=>{providerBoundary++;}),/provider send refused/);
 assert.equal(called,1);assert.equal(providerBoundary,0);assert.equal(rows.length,1);
 assert.equal(rows[0].payload_sha256,hash(invalid));assert.equal(rows[0].matches_expected_child_scope,false);
 cases.push('refused-invalid-replacement');
}
{
 const error=new Error('Previous callback failure'),{agent,rows}=observed(async function(){assert.equal(this,receiver);throw error;});
 let providerBoundary=0;
 await assert.rejects(agent.onPayload.call(receiver,payload(),model).then(()=>{providerBoundary++;}),value=>value===error);
 assert.equal(providerBoundary,0);assert.equal(rows.length,0);cases.push('previous-error-preserved');
}
assert.throws(()=>observed(42),/Unsupported native payload callback/);cases.push('unsupported-previous-refused');
console.log(JSON.stringify({cases,scope:'actual whole-module payload hook; receiver/return and pre-send ordering only; no SDK or network invocation'}));
"""
        result = subprocess.run(
            [node, "--disable-warning=ExperimentalWarning", "--input-type=module", "-e", script,
             str(ROOT / "adapters/pi/project-workflow/managed-child.ts")],
            capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(len(report["cases"]), 14)
        self.assertIn("valid-second-request-with-tool-history", report["cases"])
        self.assertIn("refused-invalid-replacement", report["cases"])

    def test_final_delivery_requires_complete_text_and_current_grant(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("Node22.13+ is required")
        version = subprocess.check_output([node, "--version"], text=True).strip()
        if tuple(int(item) for item in version.lstrip("v").split(".")[:2]) < (22, 13):
            self.skipTest("Node22.13+ is required")
        script = r"""
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync,writeFileSync,mkdirSync,realpathSync} from 'node:fs';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {stripTypeScriptTypes} from 'node:module';
import vm from 'node:vm';
const {childModelReply}=await import(pathToFileURL(process.argv[2]));
const root=realpathSync(process.argv[3]),home=join(root,'home'),agentDir=join(home,'agent'),project=join(root,'project');
mkdirSync(agentDir,{recursive:true});mkdirSync(project);
const model={provider:'local',api:'openai-completions',id:'fixture',baseUrl:'http://127.0.0.1:1/v1'};
writeFileSync(join(home,'home.json'),JSON.stringify({schema:'agent-home/v1',home,model:model.id,base_url:model.baseUrl}));
writeFileSync(join(agentDir,'models.json'),'{}');writeFileSync(join(agentDir,'settings.json'),'{}');
const identity={project:{root:project,projectId:'fixture-project',boardId:'fixture-board'},card:'fixture-card',parent_card:'fixture-root',
 source:'fixture-owner-source',source_sha256:'a'.repeat(64),parent_session:'fixture-parent'};
let active;
// Dependencies only: the actual runManagedChild body decides every admission,
// delivery, failure and journal state. No SDK, provider or native grant is run.
class ResourceLoader{
 constructor(options){this.options=options;}
 async reload(){}
 getExtensions(){return {errors:[],extensions:[]};}
}
const sdkFixture={
 SettingsManager:{inMemory:value=>value},DefaultResourceLoader:ResourceLoader,
 ModelRuntime:{create:async()=>({getAvailable:async()=>[model]})},
 SessionManager:{inMemory:()=>({getSessionId:()=>active.label+'-child',getSessionFile:()=>undefined})},
 async createAgentSession(options){
  const state=active;state.created++;
  const child={agent:{},systemPrompt:options.resourceLoader.options.appendSystemPromptOverride(['Synthetic system.']).join('\n\n'),
   async bindExtensions(){state.phase='prepared';},subscribe(listener){state.listener=listener;},
   async prompt(prompt){
    state.promptCalls++;state.phase='prompt';
    const body={model:model.id,messages:[{role:'system',content:child.systemPrompt},{role:'user',content:prompt}],
     tools:options.customTools.map(tool=>({type:'function',function:{name:tool.name,parameters:tool.parameters}}))};
    if(!state.spec.skipPayloadHook){await child.agent.onPayload.call(child.agent,body,model);state.providerBoundary++;}
    if(state.spec.tool){
     state.phase='before-tool';
     await options.customTools.find(tool=>tool.name==='read').execute('fixture-call',{path:'synthetic'},new AbortController().signal);
    }
    if(!state.spec.noFinal){
     const message={role:'assistant',api:model.api,provider:model.provider,model:model.id,timestamp:1,
      stopReason:'stop',content:[{type:'text',text:'Synthetic successful final text.'}],
      usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0}};
     if(Object.hasOwn(state.spec,'reason'))message.stopReason=state.spec.reason;
     if(state.spec.missingReason)delete message.stopReason;
     if(Object.hasOwn(state.spec,'content'))message.content=state.spec.content;
     state.listener({type:'message_end',message});
    }
    state.phase='after-prompt';
   },
   async abort(){state.abortCalls++;await Promise.resolve();state.phase='after-abort';},
   dispose(){state.disposeCalls++;},
  };
  return {session:child};
 },
};
let code=readFileSync(process.argv[1],'utf8').replace(/^import .*;\r?\n/gm,'').replace(/^export /gm,'');
code=stripTypeScriptTypes(code)+'\nglobalThis.api={runManagedChild};';
const sandbox={...sdkFixture,childModelReply,createHash,readFileSync,realpathSync,join,Buffer,
 process:{env:{AGENT_HOME:home,PI_CODING_AGENT_DIR:agentDir}},AbortController,setTimeout,clearTimeout};
vm.createContext(sandbox);vm.runInContext(code,sandbox);
const rows=[];
async function run(label,spec={},expected='returned'){
 const state=active={label,spec,phase:'starting',created:0,promptCalls:0,providerBoundary:0,effectCalls:0,
  abortCalls:0,disposeCalls:0,entries:[],parentChecks:[],grantChecks:[]};
 const grant={identity,async verify(){state.grantChecks.push(state.phase);if(spec.grantFails===state.phase)throw Error('Synthetic grant became stale');}};
 const ctx={cwd:project,model,thinkingLevel:'off',sessionManager:{getSessionId:()=>identity.parent_session},
  modelRegistry:{getRegisteredProviderConfig:()=>undefined,getRegisteredNativeProvider:()=>undefined},
  tools:['read','workflow_step'].map(name=>({name,description:'Synthetic dependency',parameters:{type:'object',properties:{}}})),
  async executeTool(){state.effectCalls++;state.phase='after-tool';return {result:{content:[{type:'text',text:'Synthetic tool result'}]},isError:false};}};
 const parentCurrent=()=>{state.parentChecks.push(state.phase);if(spec.parentFails===state.phase)throw Error('Synthetic parent became stale');};
 let delivered,error;
 try{delivered=await sandbox.api.runManagedChild({appendEntry:(customType,data)=>state.entries.push({customType,data:JSON.parse(JSON.stringify(data))})},
   ctx,label,{task:'Synthetic bounded task',timeout_seconds:30},grant,new AbortController().signal,parentCurrent);
 }catch(value){error=value;}
 const record=state.entries.findLast(entry=>entry.customType==='pi-managed-child-result/v1')?.data;
 assert.ok(record,label+' retained result');assert.equal(record.state,expected,label+' journal state');
 assert.equal(state.abortCalls,state.created,label+' abort settles each created child');
 assert.equal(state.disposeCalls,state.created,label+' each created child disposed');
 if(expected==='returned'){
  assert.equal(error,undefined,label);assert.equal(delivered.details.ok,true);
  assert.equal(record.messages.at(-1).stopReason,'stop');assert.equal(state.providerBoundary,1);
 }else{
  assert.equal(delivered,undefined,label+' no delivered result');assert.ok(error,label+' refuses');
  if(spec.errorPattern)assert.match(String(error),spec.errorPattern,label);
 }
 if(expected==='delivery_held'){
  assert.equal(state.providerBoundary,1);assert.equal(state.phase,'after-abort');
  assert.ok(!state.entries.some(entry=>entry.customType==='pi-managed-child-result/v1'&&entry.data.state==='returned'));
 }
 rows.push({label,state:record.state,delivered:delivered!==undefined,
  provider_boundary:state.providerBoundary,tool_effects:state.effectCalls});
}
await run('stop-with-text');
await run('stop-after-parent-tool',{tool:true});
await run('missing-provider-observation',{skipPayloadHook:true,errorPattern:/provider input did not match/},'failed');
// Complete confirmed Pi1.4 non-stop vocabulary plus missing/unknown/type drift.
for(const reason of ['pending','length','toolUse','error','aborted','deferred','future-stop',null,42])
 await run('refuse-stop-'+String(reason),{reason,errorPattern:/successful final text/},'failed');
await run('refuse-missing-stop',{missingReason:true,errorPattern:/successful final text/},'failed');
const invalidContent=[['missing',undefined],['null',null],['object',{}],['array',[]],['scalar','nonempty'],
 ['empty-text',[{type:'text',text:''}]],['whitespace',[{type:'text',text:' \n\t '}]],['nonstring-text',[{type:'text',text:42}]],
 ['thinking-only',[{type:'thinking',thinking:'nonempty private text'}]],['null-part',[null]]];
for(const [label,content] of invalidContent)await run('refuse-content-'+label,{content,errorPattern:/successful final text/},'failed');
await run('refuse-no-assistant-final',{noFinal:true,errorPattern:/successful final text/},'failed');
for(const boundary of ['after-prompt','after-abort']){
 await run('parent-'+boundary,{parentFails:boundary,errorPattern:/parent became stale/},boundary==='after-abort'?'delivery_held':'failed');
 await run('grant-'+boundary,{grantFails:boundary,errorPattern:/grant became stale/},boundary==='after-abort'?'delivery_held':'failed');
}
console.log(JSON.stringify({rows,scope:'actual runManagedChild with disposable filesystem and explicit SDK dependency fixtures; no real provider, SDK lifetime, native grant or model acceptance'}));
"""
        with tempfile.TemporaryDirectory(prefix="pi-managed-child-contract-") as temporary:
            result = subprocess.run(
                [node, "--disable-warning=ExperimentalWarning", "--input-type=module", "-e", script,
                 str(ROOT / "adapters/pi/project-workflow/managed-child.ts"),
                 str(ROOT / "adapters/pi/project-workflow/child-reply.mjs"), temporary],
                capture_output=True, text=True, timeout=30,
            )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(len(report["rows"]), 28)
        by_label = {row["label"]: row for row in report["rows"]}
        self.assertFalse(by_label["parent-after-abort"]["delivered"])
        self.assertEqual(by_label["grant-after-abort"]["state"], "delivery_held")


if __name__ == "__main__":
    unittest.main()
