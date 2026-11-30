/** Actual Pi1.4 tool/ModelRuntime/OpenAI serializer; synthetic SSE, zero HTTP/inference. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const options = {};
for (let i = 2; i < process.argv.length; i += 2) {
  assert.ok(process.argv[i].startsWith('--') && process.argv[i + 1]);
  options[process.argv[i].slice(2)] = process.argv[i + 1];
}
for (const key of ['source', 'pi-package', 'research-python', 'fixture-parent']) assert.ok(options[key], `Missing --${key}`);
assert.equal(process.platform, 'linux', 'This probe uses an explicit read-only environment alias');
const start = Date.now();
const source = fs.realpathSync(options.source);
const piPackage = fs.realpathSync(options['pi-package']);
const borrowedPython = path.resolve(options['research-python']);
const fixture = fs.mkdtempSync(path.join(fs.realpathSync(options['fixture-parent']), 'pi-research-mining-'));
const home = path.join(fixture, 'home');
const runtime = path.join(home, 'runtime');
const agentDir = path.join(home, 'agent');
const project = path.join(fixture, 'project with spaces');
const second = path.join(fixture, 'second project');
for (const dir of [runtime, agentDir, project, second, path.join(home, 'envs'), path.join(home, 'state')]) fs.mkdirSync(dir, { recursive: true });
const sha = value => createHash('sha256').update(value).digest('hex');
const digest = file => sha(fs.readFileSync(file));
const write = (file, value) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(value) + '\n'); };
const manifest = [];
function copy(relative) {
  for (const entry of fs.readdirSync(path.join(source, relative), { withFileTypes: true })) {
    if (entry.name === '__pycache__') continue;
    assert.ok(!entry.isSymbolicLink());
    const name = path.join(relative, entry.name);
    if (entry.isDirectory()) copy(name);
    else if (/\.(py|ts|mjs|md)$/.test(name) || ['claude-memory-patch.json', 'model-service-pins.json'].includes(entry.name)) {
      const destination = path.join(runtime, name);
      fs.mkdirSync(path.dirname(destination), { recursive: true }); fs.copyFileSync(path.join(source, name), destination);
      manifest.push({ path: name.split(path.sep).join('/'), sha256: digest(destination) });
    }
  }
}
for (const dir of ['harness', 'ssot', 'adapters/pi']) copy(dir);
for (const name of ['pi-task-worker.py', 'pi_native_events.py']) {
  const destination = path.join(runtime, name);
  fs.copyFileSync(path.join(runtime, 'adapters/pi/project-workflow', name), destination);
  manifest.push({ path: name, sha256: digest(destination) });
}
write(path.join(runtime, 'runtime-manifest.json'), { files: manifest });
write(path.join(home, 'home.json'), { schema: 'agent-home/v1', home,
  selected_packages: { research: 'native-fixture-readonly-alias' },
  runtime_manifest_sha256: digest(path.join(runtime, 'runtime-manifest.json')),
  model: 'synthetic-miner', base_url: 'http://127.0.0.1:1/v1',
  validated_registry_sha256: sha(Buffer.alloc(0)), bounded_compaction_sha256: sha(Buffer.from('{}')) });
// No dependency install/doctor claim: only executable alias in this fixture.
fs.symlinkSync(path.dirname(path.dirname(borrowedPython)), path.join(home, 'envs/research'), 'dir');
const python = path.join(home, 'envs/research/bin/python');
function py(script, args = []) {
  const result = spawnSync(python, ['-I', '-B', '-c', `import sys;sys.path.insert(0,${JSON.stringify(runtime)});` + script, ...args], {
    cwd: home, encoding: 'utf8', timeout: 30000, maxBuffer: 4 * 1024 * 1024,
    env: { ...process.env, PI_PROJECT_STATE_BASE: path.join(home, 'state/projects'), PYTHONDONTWRITEBYTECODE: '1' },
  });
  assert.equal(result.status, 0, result.stderr || result.stdout); return JSON.parse(result.stdout);
}
const guardBinding = py(`import json;from pathlib import Path;from harness import home_entry
h=Path(sys.argv[1]);b=home_entry.install(h);c=json.loads((h/'home.json').read_text());c['lifecycle_guard_sha256']=b['guard_sha256'];(h/'home.json').write_text(json.dumps(c));print(json.dumps(b))`, [home]);
const identities = py(`import importlib.util,json;from pathlib import Path
s=importlib.util.spec_from_file_location('identity',Path(sys.path[0])/'adapters/pi/project-workflow/project_identity.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
print(json.dumps([m.initialize_identity(Path(p))[0] for p in sys.argv[1:]]))`, [project, second]);
const text = 'The orchard has seven trees. SYNTHETIC_PUBLIC_RESEARCH_73 漢字🙂\n\t"\\\x01 '.repeat(2400);
const textFile = path.join(fixture, 'synthetic-text.txt'); fs.writeFileSync(textFile, text);
const seeded = py(`import json;from pathlib import Path;from harness import research_runtime as r
i=json.loads(sys.argv[1]);p={'project_id':i['project_id'],'board_id':i['board_id'],'canonical_root':i['canonical_root']}
t=Path(sys.argv[2]).read_text();v={'schema':'project-research-artifact/v1','project':p,'action':'fetch','authority':r.AUTHORITY,'payload':{'ok':True,'status':'ok','response':{'final_url':'https://example.org/orchard','cleaned_text_full':t,'raw_content_base64':'HOST_ONLY_BINARY','cleaned_text':'short'}}}
print(json.dumps({'artifact_id':r.ArtifactStore(i['state_root'],p).put(v),'text_sha256':r.digest(t.encode())}))`, [JSON.stringify(identities[0]), textFile]);
Object.assign(process.env, py(`import json;from pathlib import Path;from harness.home import environment;print(json.dumps(environment(Path(sys.argv[1]))))`, [home]),
  { PI_OFFLINE: '1', PI_SKIP_VERSION_CHECK: '1', PI_CODING_AGENT_DIR: agentDir });
Object.assign(process.env, py(`import json,hashlib;from pathlib import Path;from harness import home_entry
h=Path(sys.argv[1]);p=str(h/'envs/research/bin/python');c=home_entry.guarded_command(h,[p,'-I','-B',str(h/'runtime/harness/research_runtime.py'),'--home',str(h)],python=p);raw=json.dumps(c);print(json.dumps({'PI_WEB_RESEARCH_COMMAND':raw,'PI_WEB_RESEARCH_COMMAND_SHA256':hashlib.sha256(raw.encode()).hexdigest()}))`, [home]));
const definition = { id: 'synthetic-miner', name: 'Synthetic miner', input: ['text'], reasoning: true,
  contextWindow: 32768, maxTokens: 4096, compat: { thinkingFormat: 'qwen-chat-template', supportsReasoningEffort: true,
    supportsFinishReason: false },
  cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } };
write(path.join(agentDir, 'models.json'), { providers: { local: { baseUrl: 'http://127.0.0.1:1/v1',
  api: 'openai-completions', apiKey: 'local', models: [definition] } } });
let mode = 'valid', hook = () => {}, retryRemaining = 0;
const CAPTURE_PADDING_EVENTS = 7000;
const providerCalls = [], oldFetch = globalThis.fetch;
// The final native wire request receives an owned in-memory response. This
// fetch trap never delegates to a network transport or starts inference.
globalThis.fetch = async (input, init) => {
  const request = new Request(input, init), payload = JSON.parse(await request.text());
  providerCalls.push({ url: request.url, payload }); hook();
  assert.equal(request.url, 'http://127.0.0.1:1/v1/chat/completions');
  if (mode === 'abort') return await new Promise((_resolve, reject) => {
    const abort = () => reject(new Error('synthetic abort'));
    request.signal.addEventListener('abort', abort, { once: true });
    if (request.signal.aborted) abort();
  });
  if (mode === 'transport') throw new Error('synthetic unavailable');
  if (mode === 'retry' && retryRemaining > 0) {
    retryRemaining--;
    return new Response(JSON.stringify({ error: { message: 'Synthetic temporary unavailability', type: 'server_error' } }),
      { status: 503, headers: { 'content-type': 'application/json', 'retry-after': '1' } });
  }
  const claim = { field: 'count', claim: 'There are seven trees.', relevance: 3, confidence: 0.9,
    evidence_span: mode === 'quote' ? 'invented source quote' : 'The orchard has seven trees.' };
  const content = mode === 'malformed' ? '{}' : mode === 'empty' ? '{"claims":[]}' : JSON.stringify({ claims: [claim] });
  const reportedModel = mode === 'reported_alias' ? 'stable-reported-alias' : 'synthetic-miner';
  const choiceIndex = mode === 'choice_mismatch' ? 1 : 0;
  const chunks = [
    { id: 'synthetic-response', model: reportedModel, choices: [{ index: choiceIndex,
      delta: { role: 'assistant', content, ...(mode === 'empty_tools' ? { tool_calls: null, function_call: null } : {}) }, finish_reason: null }] },
    ...(mode === 'capture_limit' ? Array.from({ length: CAPTURE_PADDING_EVENTS }, () => ({ id: 'synthetic-response', model: reportedModel, choices: [] })) : []),
    ...(mode === 'truncated' ? [] : [{ id: 'synthetic-response', model: mode === 'model_mismatch' ? 'conflicting-reported-model' : reportedModel,
      choices: [{ index: choiceIndex, delta: mode === 'empty_tools' ? { tool_calls: [] } : {},
        finish_reason: mode === 'length' ? 'length' : mode === 'empty_tools' ? 'end' : 'stop' }] }]),
  ];
  return new Response(chunks.map(x => 'data: ' + JSON.stringify(x) + '\n\n').join('') + 'data: [DONE]\n\n',
    { headers: { 'content-type': 'text/event-stream' } });
};
const sdk = await import(pathToFileURL(path.join(piPackage, 'dist/index.js')));
const settings = sdk.SettingsManager.inMemory({ extensions: [path.join(runtime, 'adapters/pi/research/research-tools.ts')], cacheWarming: 'off', defaultTools: [] });
const loader = new sdk.DefaultResourceLoader({ cwd: project, agentDir, settingsManager: settings,
  noSkills: true, noPromptTemplates: true, noThemes: true, disabledBuiltinExtensions: ['mcp', 'codemode', 'tool-search'] });
await loader.reload(); assert.deepEqual(loader.getExtensions().errors, []);
const sessionManager = sdk.SessionManager.inMemory(project);
const credentials = { async read() {}, async list() { return []; }, async modify(_id, fn) { return fn(undefined); }, async delete() {} };
const catalog = new Map();
const modelsStore = { async read(id) { return catalog.get(id); }, async write(id, value) { catalog.set(id, value); }, async delete(id) { catalog.delete(id); } };
const modelRuntime = await sdk.ModelRuntime.create({ credentials, modelsStore, modelsPath: path.join(agentDir, 'models.json'), allowModelNetwork: false, refreshOnCreate: false });
const model = (await modelRuntime.getAvailable('local')).find(m => m.id === definition.id); assert.ok(model);
const { session } = await sdk.createAgentSession({ cwd: project, agentDir, resourceLoader: loader, settingsManager: settings,
  sessionManager, modelRuntime, thinkingLevel: 'off', model });
const errors = [], checks = [], trace = [], sdkComponentControls = [];
await session.bindExtensions({ onError: error => errors.push(error) });
let sequence = 0;
const select = identity => sessionManager.appendCustomEntry('pi-kanban-selection/v1', { project: { root: identity.canonical_root, projectId: identity.project_id, boardId: identity.board_id }, task: null, boardAdmissionFailed: false });
async function tool(input, signal = new AbortController().signal) {
  const runner = session.extensionRunner;
  const id = `research-native-${++sequence}`;
  const blocked = await runner.emitToolCall({ type: 'tool_call', toolCallId: id, toolName: 'web_research', input });
  assert.ok(!blocked?.block, JSON.stringify(blocked));
  const registered = runner.getAllRegisteredTools().find(item => item.definition.name === 'web_research');
  assert.ok(registered, 'Actual tool must register');
  const value = await sdk.wrapRegisteredTool(registered, runner).execute(id, input, signal);
  const changed = await runner.emitToolResult({ type: 'tool_result', toolCallId: id, toolName: 'web_research', input, ...value, isError: value.isError === true });
  const result = { ...value, ...changed };
  assert.ok(Buffer.byteLength(result.content[0].text) <= 12288);
  assert.equal(result.content[0].text.includes('HOST_ONLY_BINARY'), false);
  trace.push({ input, result }); return result;
}
const input = { action: 'mine', artifact_ids: [seeded.artifact_id], query: 'How many trees?', extraction_schema: ['count'], timeout: 30 };
const artifact = id => py(`import json;from harness import research_runtime as r
i=json.loads(sys.argv[1]);p={k:i[k] for k in ('project_id','board_id','canonical_root')}
print(json.dumps(r.ArtifactStore(i['state_root'],p).get(sys.argv[2])))`, [JSON.stringify(identities[0]), id]);
const observedCalls = mine => mine.payload.execution_provenance.call_artifact_ids.map(artifact);
try {
  // Direct observer checks complement, but do not replace, the registered-tool
  // path below. Delegation must preserve the SDK's exact transport semantics.
  const require = createRequire(path.join(piPackage, 'package.json'));
  const { createJiti } = require('jiti');
  const jiti = createJiti(path.join(piPackage, 'package.json'));
  const { createMiningCallObserver, MAX_MINING_OBSERVATION_BYTES } = await jiti.import(path.join(runtime, 'adapters/pi/research/mining-call-observer.ts'));
  // The projected empty events alone must exceed the entire observation limit;
  // stay below the event-count bound so this probes retained bytes specifically.
  const projectedPaddingBytes = Buffer.byteLength(JSON.stringify({ id: 'synthetic-response', model: definition.id, choices: [] }));
  assert.ok(projectedPaddingBytes * CAPTURE_PADDING_EVENTS > MAX_MINING_OBSERVATION_BYTES);
  const secret = 'SYNTHETIC_CREDENTIAL_CANARY_6349';
  const originalResponse = new Response('unconsumed provider body', { headers: {
    'content-type': 'text/event-stream; private=' + secret, 'set-cookie': secret, authorization: secret,
  } });
  const originalInput = `https://user:${secret}@example.org/v1/chat/completions?api_key=${secret}`;
  const originalInit = { method: 'POST', body: '{}', headers: { authorization: secret, cookie: secret }, signal: new AbortController().signal };
  let delegated = 0;
  const transparent = createMiningCallObserver(0, 0, async (receivedInput, receivedInit) => {
    delegated++; assert.equal(receivedInput, originalInput); assert.equal(receivedInit, originalInit); return originalResponse;
  });
  const effectivePayload = { model: definition.id, stream: true, messages: [{ role: 'user', content: 'Intentional prompt retained' }], api_key: secret };
  assert.equal(transparent.options.onPayload(effectivePayload), undefined);
  assert.equal(await transparent.options.fetch(originalInput, originalInit), originalResponse);
  assert.equal(delegated, 1); assert.equal(originalResponse.bodyUsed, false);
  transparent.options.onProviderStreamEvent({ id: 'safe-id', model: definition.id,
    choices: [{ index: 0, delta: { content: 'safe answer' }, finish_reason: 'stop' }], error: secret });
  const safeResult = { provider: 'local', model: definition.id, api: 'openai-completions', stopReason: 'stop',
    content: [{ type: 'text', text: 'safe answer' }, { type: 'thinking', thinking: secret }], errorMessage: secret, diagnostics: [secret] };
  const savedObservation = transparent.seal('returned', safeResult);
  assert.equal(savedObservation.attempts[0].route, 'https://example.org/v1/chat/completions');
  assert.equal(savedObservation.attempts[0].content_type, 'text/event-stream');
  assert.equal(savedObservation.capture_limited, true, 'Unsupported effective payload is retained as incomplete evidence');
  assert.equal(savedObservation.payloads[0].omitted_fields, 1);
  assert.equal(JSON.stringify(savedObservation).includes(secret), false);
  assert.ok(JSON.stringify(savedObservation).includes('Intentional prompt retained'));
  checks.push('observer-same-fetch-args-signal-and-response-body-untouched', 'observer-secret-safe-projection-unsupported-payload-incomplete');

  let settleFetch;
  const late = createMiningCallObserver(0, 0, () => new Promise(resolve => { settleFetch = resolve; }));
  const pending = late.options.fetch('https://example.org/v1/chat/completions', { method: 'POST' });
  const cancelledSnapshot = late.seal('cancelled');
  const sealedBytes = JSON.stringify(cancelledSnapshot);
  assert.equal(cancelledSnapshot.attempts[0].outcome, 'pending');
  settleFetch(originalResponse); assert.equal(await pending, originalResponse);
  late.options.onPayload(effectivePayload);
  late.options.onProviderStreamEvent({ id: 'late', model: definition.id, choices: [{ index: 0, delta: {}, finish_reason: 'stop' }] });
  assert.equal(JSON.stringify(cancelledSnapshot), sealedBytes);
  assert.throws(() => late.seal('returned', safeResult), /already sealed/);
  checks.push('observer-cancellation-seals-once-late-response-and-events-cannot-mutate');
  const tooManyChoices = createMiningCallObserver(0, 0);
  tooManyChoices.options.onProviderStreamEvent({ choices: new Array(1000000) });
  const bounded = tooManyChoices.seal('returned', safeResult);
  assert.equal(bounded.capture_limited, true); assert.deepEqual(bounded.provider_events, []);
  assert.ok(Buffer.byteLength(JSON.stringify(bounded)) <= MAX_MINING_OBSERVATION_BYTES);
  checks.push('observer-rejects-overlarge-choice-vector-before-copying');

  assert.equal((await tool(input)).isError, true); checks.push('unselected-refused');
  select(identities[0]);
  let result = await tool(input);
  assert.equal(result.isError, false, JSON.stringify(result));
  assert.equal(result.details.complete, true); assert.equal(result.details.claim_count, 1);
  const successful = result.details.artifact_id;
  assert.equal(providerCalls.length, 1);
  const body = providerCalls[0].payload;
  assert.equal(body.model, definition.id); assert.equal(body.max_tokens ?? body.max_completion_tokens, 1000);
  assert.equal(body.temperature, 0.1); assert.equal(body.chat_template_kwargs.enable_thinking, false);
  assert.ok(JSON.stringify(body.messages).includes('The orchard has seven trees.'));
  assert.ok(!body.tools?.length); checks.push('actual-native-model-registry-auth-serializer-source-prompt-thinking-off-no-tools');
  const successfulRecord = artifact(successful), successfulCalls = observedCalls(successfulRecord);
  assert.equal(successfulCalls.length, 1);
  const call = successfulCalls[0];
  assert.equal(call.action, 'mine_call');
  assert.equal(call.payload.observation.scope, 'sdk_call_observation');
  assert.equal(call.payload.observation.capture_limited, false);
  assert.equal(call.payload.observation.attempts.length, 1);
  assert.equal(call.payload.observation.attempts[0].outcome, 'response');
  assert.deepEqual(JSON.parse(call.payload.observation.payloads[0].payload_json), body);
  assert.equal(call.payload.observation.result.model, definition.id);
  assert.ok(call.payload.observation.provider_events.some(event => event.choices.some(choice => choice.index === 0 && choice.finish_reason === 'stop')));
  assert.ok(Buffer.byteLength(JSON.stringify(call.payload.observation)) <= MAX_MINING_OBSERVATION_BYTES);
  assert.equal(call.payload.derived.status, 'ok');
  checks.push('actual-call-owner-observation-admitted-and-finish-joined-by-artifact-reference');
  const beforeConsumer = providerCalls.length;
  const consumed = await tool({ action: 'consensus', artifact_ids: [successful] });
  assert.equal(consumed.isError, false, JSON.stringify(consumed));
  assert.equal(consumed.details.observed_coverage_complete, true);
  assert.equal(consumed.details.consensus_established, false);
  // Copy the actual owner result into explicitly adverse fixture artifacts.
  // Keep its valid source quote while changing its claim; separately remove
  // provenance. The ordinary consumer must rederive, not trust either record.
  const altered = py(`import copy,json;from harness import research_runtime as r
i=json.loads(sys.argv[1]);p={k:i[k] for k in ('project_id','board_id','canonical_root')};s=r.ArtifactStore(i['state_root'],p)
v=s.get(sys.argv[2]);claim=copy.deepcopy(v);claim['payload']['claims'][0]['claim']='There are seventy trees.'
stripped=copy.deepcopy(v);stripped['payload'].pop('execution_provenance')
print(json.dumps({'changed_claim':s.put(claim),'stripped_provenance':s.put(stripped)}))`, [JSON.stringify(identities[0]), successful]);
  for (const [mutation, id] of Object.entries(altered)) {
    const rejected = await tool({ action: 'consensus', artifact_ids: [id] });
    assert.equal(rejected.isError, true, mutation + ': ' + JSON.stringify(rejected));
  }
  assert.equal(providerCalls.length, beforeConsumer, 'Consumer validation must not schedule inference');
  checks.push('actual-owner-to-registered-consensus-observed-coverage', 'actual-consumer-rejects-changed-claim-and-stripped-provenance');
  const callsBeforeResume = providerCalls.length;
  result = await tool({ ...input, resume_artifact_id: successful });
  assert.equal(result.isError, false); assert.equal(result.details.artifact_id, successful);
  assert.equal(providerCalls.length, callsBeforeResume); checks.push('unchanged-success-resume-no-provider-call');
  result = await tool({ action: 'read', artifact_id: successful, limit: 8192 });
  assert.match(result.details.text, /evidence_start/); assert.match(result.details.text, /source_text_sha256/);
  assert.match(result.details.text, /synthetic-miner/); checks.push('cached-mining-provenance-offsets-actual-model');
  mode = 'reported_alias';
  result = await tool(input);
  assert.equal(result.isError, false, JSON.stringify(result));
  const alias = observedCalls(artifact(result.details.artifact_id))[0].payload;
  assert.equal(alias.observation.result.model, definition.id);
  assert.equal(alias.observation.result.responseModel, 'stable-reported-alias');
  assert.deepEqual(alias.derived.provider_reported_models, ['stable-reported-alias']);
  assert.equal(alias.derived.model_identity_authority, 'requested_route_and_provider_report_only');
  checks.push('stable-provider-alias-preserved-separately-from-requested-model');
  mode = 'empty_tools';
  result = await tool(input);
  assert.equal(result.isError, false, JSON.stringify(result));
  const emptyTools = observedCalls(artifact(result.details.artifact_id))[0].payload.observation;
  assert.ok(emptyTools.provider_events.flatMap(event => event.choices).every(choice => choice.tool_calls === false));
  assert.ok(emptyTools.provider_events.flatMap(event => event.choices).some(choice => choice.finish_reason === 'end'));
  checks.push('supported-end-terminal-and-null-empty-tool-fields-remain-ordinary-text');
  mode = 'retry'; retryRemaining = 1;
  const beforeNoRetry = providerCalls.length;
  result = await tool(input);
  assert.equal(result.isError, true, JSON.stringify(result));
  assert.equal(providerCalls.length, beforeNoRetry + 1);
  assert.deepEqual(observedCalls(artifact(result.details.artifact_id))[0].payload.observation.attempts.map(attempt => attempt.status), [503]);
  checks.push('registered-owner-retains-existing-zero-retry-policy-after503');
  // Pi1.4 defaults to zero retries. Exercise its supported optional retry path
  // directly, without changing the registered tool's options or claiming this
  // component observation passed the owner/admission path.
  mode = 'retry'; retryRemaining = 1;
  const beforeRetry = providerCalls.length;
  const retryObserver = createMiningCallObserver(0, 0);
  const retryResult = await modelRuntime.streamSimple(model, {
    systemPrompt: 'Synthetic SDK retry observation only.',
    messages: [{ role: 'user', content: 'Return a synthetic text response.', timestamp: Date.now() }],
  }, { reasoning: 'off', temperature: 0.1, maxTokens: 1000, signal: new AbortController().signal,
    maxRetries: 1, ...retryObserver.options }).result();
  assert.equal(retryResult.stopReason, 'stop');
  assert.equal(providerCalls.length, beforeRetry + 2);
  const retried = retryObserver.seal('returned', retryResult);
  assert.deepEqual(retried.attempts.map(attempt => attempt.status), [503, 200]);
  assert.equal(retried.payloads.length, 1);
  sdkComponentControls.push({ scope: 'Direct real SDK/observer only; fixture explicitly sets maxRetries:1. Registered owner remains at its unchanged zero-retry default; no admission or terminal-to-attempt attribution claim.', observation: retried });
  checks.push('direct-sdk-explicit-fixture-retry-retains-two-attempts-no-production-policy-change');
  for (const failure of ['empty', 'malformed', 'quote', 'length', 'truncated', 'model_mismatch', 'choice_mismatch', 'capture_limit', 'transport']) {
    mode = failure; result = await tool(input);
    assert.equal(result.isError, true, failure); assert.equal(result.details.complete, false, failure);
    assert.equal(result.details.status, failure === 'empty' ? 'zero_claims' : 'all_failed');
    const saved = observedCalls(artifact(result.details.artifact_id));
    assert.equal(saved.length, 1, 'The actual attempted call remains available for failed and partial output');
    assert.ok(Buffer.byteLength(JSON.stringify(saved[0].payload.observation)) <= MAX_MINING_OBSERVATION_BYTES);
    if (failure === 'truncated') {
      assert.equal(saved[0].payload.observation.result.stopReason, 'stop', 'Fixture SDK permits missing finish_reason');
      assert.notEqual(saved[0].payload.derived.status, 'ok', 'Default SDK stop is not provider completion evidence');
    }
    if (failure === 'model_mismatch') {
      assert.equal(saved[0].payload.observation.result.model, definition.id);
      assert.equal(saved[0].payload.observation.result.responseModel, 'conflicting-reported-model');
      assert.equal(saved[0].payload.derived.status, 'model_changed');
    }
    if (failure === 'capture_limit') assert.equal(saved[0].payload.observation.capture_limited, true);
    const response = await tool({ ...input, resume_artifact_id: result.details.artifact_id });
    assert.equal(response.isError, true); checks.push('native-' + failure + '-ledger-not-seen');
  }
  const beforeDead = providerCalls.length;
  result = await tool({ ...input, extraction_schema: ['count', ...Array.from({ length: 8 }, (_, n) => 'field' + n)] });
  assert.equal(result.details.expected_shards, 2); assert.equal(result.details.attempted_shards, 1);
  assert.equal(providerCalls.length, beforeDead + 1); checks.push('first-dead-native-route-stops-before-remaining-shards');
  mode = 'valid';
  const aborted = new AbortController(); aborted.abort();
  const beforeAbort = providerCalls.length;
  assert.equal((await tool(input, aborted.signal)).isError, true);
  assert.equal(providerCalls.length, beforeAbort); checks.push('preabort-no-provider-call');
  const abort = new AbortController(); mode = 'abort'; hook = () => { setTimeout(() => abort.abort(), 20); };
  result = await tool(input, abort.signal);
  assert.equal(result.details.status, 'cancelled'); assert.equal(result.details.complete, false);
  checks.push('native-abort-propagates-and-failure-ledger-not-seen');
  hook = () => {}; mode = 'abort';
  result = await tool({ ...input, timeout: 2 });
  assert.equal(result.details.status, 'deadline'); assert.equal(result.details.complete, false);
  checks.push('declared-mine-deadline-no-session-limit');
  mode = 'valid';
  hook = () => select(identities[1]);
  result = await tool(input); assert.equal(result.isError, true);
  assert.match(result.details.reason, /admission changed/); checks.push('native-admission-epoch-change-refuses-publish');
  select(identities[0]); hook = () => sessionManager.appendCustomEntry('synthetic-new-input', { text: 'new request' });
  result = await tool(input); assert.equal(result.isError, true);
  assert.match(result.details.reason, /admission changed/); checks.push('native-session-leaf-input-change-refuses-publish');
  hook = () => {};
  const modelFile = path.join(agentDir, 'models.json'), bytes = fs.readFileSync(modelFile);
  hook = () => fs.appendFileSync(modelFile, ' ');
  result = await tool(input); assert.equal(result.isError, true);
  assert.match(result.details.reason, /model or transport changed/); fs.writeFileSync(modelFile, bytes);
  checks.push('native-configured-model-byte-drift-refuses-publish'); hook = () => {};
  hook = () => { session.model.headers = { 'x-synthetic-route': 'changed' }; };
  result = await tool(input); assert.equal(result.isError, true);
  assert.match(result.details.reason, /model or transport changed/); delete session.model.headers;
  checks.push('actual-native-in-memory-header-drift-refuses-publish'); hook = () => {};
  const beforeHeaders = providerCalls.length;
  session.model.headers = { 'x-synthetic-route': 'unbound' };
  result = await tool(input); assert.equal(result.isError, true); delete session.model.headers;
  assert.equal(providerCalls.length, beforeHeaders); checks.push('unbound-native-routing-headers-refused-before-provider');
  const long = await tool({ ...input, timeout: 86401 }); assert.equal(long.isError, true);
  assert.match(long.details.reason, /86400/); checks.push('per-operation-budget-validation');

  // Hold only the copied helper's finish-entry boundary. The production body
  // remains unchanged; bind the explicit test instrumentation in its manifest.
  const helper = path.join(runtime, 'harness/research_runtime.py'), originalHelper = fs.readFileSync(helper);
  const marker = path.join(fixture, 'finish-entered'), release = path.join(fixture, 'finish-release');
  const replacement = `request = json.loads(raw)\n        if request.get('action') == 'mine_finish' and os.environ.get('PI_RESEARCH_TEST_FINISH') == '1':\n            Path(${JSON.stringify(marker)}).write_text('entered')\n            while not Path(${JSON.stringify(release)}).exists(): __import__('time').sleep(0.01)\n        result = ResearchRuntime(args.home).execute(request)`;
  const instrumented = originalHelper.toString().replace('result = ResearchRuntime(args.home).execute(json.loads(raw))', replacement);
  assert.notEqual(instrumented, originalHelper.toString());
  const bindingItem = manifest.find(item => item.path === 'harness/research_runtime.py');
  function rebindHelper(bytes) {
    fs.writeFileSync(helper, bytes); bindingItem.sha256 = digest(helper);
    write(path.join(runtime, 'runtime-manifest.json'), { files: manifest });
    const config = JSON.parse(fs.readFileSync(path.join(home, 'home.json')));
    config.runtime_manifest_sha256 = digest(path.join(runtime, 'runtime-manifest.json')); write(path.join(home, 'home.json'), config);
    process.env.PI_WEB_RESEARCH_HELPER_SHA256 = bindingItem.sha256;
  }
  const completed = () => py(`import json;from pathlib import Path
p=Path(sys.argv[1])/'research/artifacts';v=[json.loads(f.read_text()) for f in p.glob('*.json')];print(json.dumps(sum(x.get('action')=='mine' and x['payload'].get('complete') is True for x in v)))`, [identities[0].state_root]);
  const finishBoundaries = [];
  rebindHelper(instrumented); process.env.PI_RESEARCH_TEST_FINISH = '1';
  try {
    for (const kind of ['input', 'headers', 'cancel']) {
      for (const file of [marker, release]) if (fs.existsSync(file)) fs.unlinkSync(file);
      const before = completed(), controller = new AbortController();
      const operation = tool(input, controller.signal);
      const began = Date.now();
      while (!fs.existsSync(marker) && Date.now() - began < 5000) await new Promise(resolve => setTimeout(resolve, 10));
      assert.ok(fs.existsSync(marker), 'Actual guarded finish helper must reach the held boundary');
      let value;
      if (kind === 'input') sessionManager.appendCustomEntry('synthetic-input-during-finish', {});
      if (kind === 'headers') session.model.headers = { 'x-synthetic-route': 'during-finish' };
      if (kind === 'cancel') {
        controller.abort();
        value = await Promise.race([operation, new Promise(resolve => setTimeout(() => resolve(null), 2000))]);
      }
      fs.writeFileSync(release, 'release');
      value ??= await operation;
      delete session.model.headers;
      finishBoundaries.push({ kind, isError: value.isError, status: value.details.status,
        reason: value.details.reason, completed_before: before, completed_after: completed() });
    }
  } finally {
    fs.writeFileSync(release, 'release'); delete session.model.headers;
    delete process.env.PI_RESEARCH_TEST_FINISH; rebindHelper(originalHelper);
  }
  write(path.join(fixture, 'finish-boundaries.json'), { finishBoundaries,
    original_helper_sha256: sha(originalHelper), instrumented_sha256: sha(Buffer.from(instrumented)),
    scope: 'Explicit copied-helper pre-publication finish barrier. Drift may hold delivery after immutable publication; the cancellation case holds before publication.' });
  assert.ok(finishBoundaries.every(row => row.isError === true), JSON.stringify(finishBoundaries));
  for (const row of finishBoundaries.filter(row => row.kind !== 'cancel')) {
    assert.match(row.reason, /delivery held/);
    assert.equal(row.completed_after, row.completed_before + 1, 'Post-publication drift preserves the old bound immutable artifact');
  }
  const cancelledFinish = finishBoundaries.find(row => row.kind === 'cancel');
  assert.equal(cancelledFinish.completed_after, cancelledFinish.completed_before, 'Pre-publication abort must not write successful seen');
  assert.equal(cancelledFinish.status, 'cancelled');
  checks.push('finish-await-input-epoch-delivery-held', 'finish-await-native-header-delivery-held', 'prepublication-finish-abort-no-successful-seen');
  assert.deepEqual(errors, []);
  write(path.join(fixture, 'receipt.json'), { schema: 'pi-research-mining-native-qualification/v1', ok: true, checks, fixture,
    elapsed_ms: Date.now() - start, source_files: manifest, trace, borrowed_python: borrowedPython,
    native_provider_calls: providerCalls.length, provider_wire: providerCalls, finishBoundaries, sdkComponentControls, network_requests: 0, model_inferences: 0,
    scope: 'Actual Pi1.4 registered tool, selected ModelRuntime/auth/OpenAI serializer, per-call SDK-hook observer and installed guarded Python admission/finish helpers. Synthetic SSE in memory; zero HTTP/inference. Observed SDK payload/event/result consistency, not raw-wire completeness, checkpoint/family proof, terminal-to-HTTP-attempt attribution, useful-research quality, coordinator/intake or root-task acceptance.' });
  console.log(JSON.stringify({ ok: true, checks: checks.length, fixture, receipt: path.join(fixture, 'receipt.json'), elapsed_ms: Date.now() - start }));
} catch (error) {
  write(path.join(fixture, 'failure.json'), { ok: false, checks, error: String(error.stack || error), trace, source_files: manifest, providerCalls }); throw error;
} finally { hook = () => {}; globalThis.fetch = oldFetch; await session.dispose(); }
