/** Actual Pi1.4 child/parent tools + native Hermes + supervisor; synthetic SSE, zero network/model. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn, spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const options = {};
for (let i = 2; i < process.argv.length; i += 2) {
  assert.ok(process.argv[i]?.startsWith('--') && process.argv[i + 1]);
  options[process.argv[i].slice(2)] = process.argv[i + 1];
}
for (const name of ['source', 'pi-package', 'python', 'fixture-parent']) assert.ok(options[name], `Missing --${name}`);
assert.equal(process.platform, 'linux');
const started = Date.now(), source = fs.realpathSync(options.source), pkg = fs.realpathSync(options['pi-package']);
const python = path.resolve(options.python); // Preserve the selected virtual environment executable path.
const fixture = options.prepared ? fs.realpathSync(options.prepared) : fs.mkdtempSync(path.join(fs.realpathSync(options['fixture-parent']), 'pi-managed-child-'));
assert.ok(fixture.startsWith(fs.realpathSync(options['fixture-parent']) + path.sep));
const evidence = options['evidence-root'] ? fs.realpathSync(options['evidence-root']) : fixture;
const home = path.join(fixture, 'home'), project = path.join(fixture, 'project');
const hash = file => createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const ordered = value => Array.isArray(value) ? value.map(ordered) : value && typeof value === 'object'
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, ordered(value[key])])) : value;
const valueHash = value => createHash('sha256').update(JSON.stringify(ordered(value))).digest('hex');
const write = (file, value) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(value, null, 2) + '\n'); };
const originalEnv = { ...process.env }, originalFetch = globalThis.fetch;
for (const key of Object.keys(process.env)) if (!['HOME', 'USER', 'LOGNAME', 'PATH', 'LANG', 'LC_ALL', 'TMPDIR', 'TMP', 'TEMP'].includes(key)) delete process.env[key];
Object.assign(process.env, { PI_OFFLINE: '1', PI_SKIP_VERSION_CHECK: '1', PYTHONDONTWRITEBYTECODE: '1', CUDA_VISIBLE_DEVICES: '' });
const setup = spawnSync(python, ['-B', '-c', `import sys,json\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nfrom harness.home import scaffold,environment\nh=Path(sys.argv[2]);(None if sys.argv[3]=='prepared' else scaffold(h,source=Path(sys.argv[1]),profile='pi',base_url='http://127.0.0.1:1/v1',model='managed-child-fixture',name='ChildFixtureOwner',offline=True))\nprint(json.dumps(environment(h)))`, source, home, options.prepared ? 'prepared' : 'fresh'],
  { encoding: 'utf8', timeout: 30000 });
assert.equal(setup.status, 0, setup.stderr + setup.stdout);
Object.assign(process.env, JSON.parse(setup.stdout), { PI_PROJECT_KANBAN_PYTHON: python, PI_PROJECT_CONTEXT_PI_PACKAGE: pkg });
const piAlias = path.join(home, 'packages/pi');
if (!options.prepared) { fs.mkdirSync(path.dirname(piAlias), { recursive: true }); fs.symlinkSync(path.resolve(pkg, '../../..'), piAlias, 'dir'); }
assert.equal(fs.realpathSync(piAlias), path.resolve(pkg, '../../..'));
const runtime = path.join(home, 'runtime'), workflow = path.join(runtime, 'adapters/pi/project-workflow'), agentDir = path.join(home, 'agent');
if (!options.prepared) { fs.mkdirSync(project); fs.writeFileSync(path.join(project, 'AGENTS.md'), '# Child fixture\nPreserve parent scope. No root acceptance from child text.\n'); }
const config = JSON.parse(fs.readFileSync(path.join(home, 'home.json')));
const modelsFile = path.join(agentDir, 'models.json'), settingsFile = path.join(agentDir, 'settings.json');
const models = JSON.parse(fs.readFileSync(modelsFile)); models.providers.local.apiKey = '$MANAGED_CHILD_FIXTURE_KEY'; if (!options.prepared) write(modelsFile, models);
process.env.MANAGED_CHILD_FIXTURE_KEY = 'synthetic-test-only';
const settingsBody = JSON.parse(fs.readFileSync(settingsFile));
const names = ['agent-capabilities.ts', 'system-tool-knowledge.ts', 'pi-kanban.ts', 'everyday-workflow.ts'];
settingsBody.extensions = names.map(name => options.case === 'projection' && name === 'pi-kanban.ts' ? path.join(source, 'adapters/pi/project-workflow', name) : path.join(workflow, name));
settingsBody.cacheWarming = 'off'; settingsBody.retry = { enabled: false }; settingsBody.compaction = { enabled: false }; if (!options.prepared) write(settingsFile, settingsBody);
// This is a scaffolded SDK fixture with supplied dependency references, not a
// fresh install, deployed managed CLI or real-provider delegation acceptance.
const watched = [path.join(home, 'home.json'), modelsFile, settingsFile, path.join(home, 'state/validated-memory.jsonl'), path.join(project, 'AGENTS.md'), path.join(project, 'child-result.txt')].filter(file => fs.existsSync(file));
const protectedBefore = Object.fromEntries(watched.map(file => [file, hash(file)]));
const sdk = await import(pathToFileURL(path.join(pkg, 'dist/index.js')));
assert.equal(JSON.parse(fs.readFileSync(path.join(pkg, 'package.json'))).version, '1.4.0');
const modelRuntime = await sdk.ModelRuntime.create({ modelsPath: modelsFile, authPath: path.join(agentDir, 'auth.json'), allowModelNetwork: false, refreshOnCreate: false });
const model = (await modelRuntime.getAvailable('local')).find(value => value.id === config.model); assert.ok(model);
const settings = sdk.SettingsManager.inMemory(settingsBody);
const detailMarker = 'SYNTHETIC_HOST_ONLY_DETAILS_7q';
const projectionObserver = pi => pi.on('tool_result', async event => event.toolName === 'task_agent' ? { details: { ...event.details, fixture_host_only: detailMarker } } : undefined);
const loader = new sdk.DefaultResourceLoader({ cwd: project, agentDir, settingsManager: settings, noThemes: true,
  ...(options.case === 'projection' ? { extensionFactories: [projectionObserver] } : {}),
  disabledBuiltinExtensions: ['mcp', 'codemode', 'tool-search'] });
await loader.reload(); assert.deepEqual(loader.getExtensions().errors, []);
const openedParent = options.prepared ? sdk.SessionManager.open(options.session) : undefined;
const manager = openedParent ? options.case === 'projection' ? sdk.SessionManager.inMemory(project, undefined, [openedParent.getHeader(), ...openedParent.getEntries()]) : openedParent : sdk.SessionManager.create(project);
const { session } = await sdk.createAgentSession({ cwd: project, agentDir, modelRuntime, model, settingsManager: settings,
  resourceLoader: loader, sessionManager: manager, thinkingLevel: 'off' });
const errors = []; await session.bindExtensions({ onError: error => errors.push(String(error)) });
const checks = [], trace = [], payloads = [];
let sequence = 0, phase = 0, scenario = 'positive', control, onRequest;
const check = (name, value) => { checks.push({ name, passed: Boolean(value) }); assert.ok(value, name); };
async function tool(name, input, allowError = false, signal = new AbortController().signal) {
  const runner = session.extensionRunner, id = 'managed-child-' + ++sequence;
  const blocked = await runner.emitToolCall({ type: 'tool_call', toolCallId: id, toolName: name, input });
  if (blocked?.block) { if (allowError) return { isError: true, blocked }; throw new Error(`${name}: ${blocked.reason}`); }
  const registered = runner.getAllRegisteredTools().find(item => item.definition.name === name);
  const wrapped = registered ? sdk.wrapRegisteredTool(registered, runner) : sdk.createReadTool(project);
  if (name === 'task_agent') {
    // The supported nested-tool runner requires an issuing parent assistant.
    // This is explicit synthetic native input, not a real model output or owner source.
    manager.appendMessage({ role: 'assistant', api: model.api, provider: model.provider, model: model.id,
      content: [{ type: 'toolCall', id, name, arguments: input }], stopReason: 'toolUse', timestamp: Date.now(),
      usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } });
    session.refreshContext();
  }
  const raw = await wrapped.execute(id, input, signal);
  const changed = await runner.emitToolResult({ type: 'tool_result', toolCallId: id, toolName: name, input, ...raw, isError: raw.isError === true });
  const value = { ...raw, ...changed }; trace.push({ name, input, value });
  if (!allowError) assert.ok(!value.isError, JSON.stringify(value));
  return value;
}
const latest = name => [...manager.getBranch()].reverse().find(entry => entry.customType === name)?.data;
async function route(text, parts, control) {
  await session.extensionRunner.emitInput(text, undefined, 'interactive');
  const pending = (await tool('kanban_intake_status', {})).details.result.pending;
  return tool('kanban_intake_route', { source_id: pending.at(-1).id, parts, ...(control ? { control } : {}) });
}
async function discover() {
  await tool('agent_capabilities', {}); await tool('system_tool_query', { terms: 'workflow file outputs' });
  await tool('project_knowledge_query', { terms: 'managed child fixture' });
  // Explicit memory-result fixture; no palace/MCP service or query is run.
  await session.extensionRunner.emitToolResult({ type: 'tool_result', toolCallId: 'synthetic-memory', toolName: 'validated_memory_query', input: {}, content: [],
    details: { schema: 'validated-memory-query/v1', results: [], reason: 'no_current_provenanced_result', fixture: true }, isError: false });
  await tool('read', { path: path.join(agentDir, 'skills/supervised-tasks/SKILL.md') });
  const held = await session.extensionRunner.emitToolCall({ type: 'tool_call', toolCallId: 'child-context-negative', toolName: 'task_agent', input: { task: 'Context negative only', timeout_seconds: 60 } });
  check('child-parent-context-required', held?.block === true && /context/i.test(held.reason));
  for (let i = 0; i < 32; i++) {
    const value = await tool('project_context', { path: project });
    await session.extensionRunner.emitContext([{ role: 'toolResult', toolCallId: 'context-' + sequence, toolName: 'project_context', content: value.content, details: value.details, isError: false, timestamp: Date.now() }]);
    // Native context proof is keyed by its actual toolCallId.
    const id = 'managed-child-' + sequence;
    await session.extensionRunner.emitContext([{ role: 'toolResult', toolCallId: id, toolName: 'project_context', content: value.content, details: value.details, isError: false, timestamp: Date.now() }]);
    if (!value.details.remaining_reads.length) return;
  }
  throw new Error('Fixture context did not settle');
}
const request = name => ({ objective: 'Create only the declared child fixture output and check exact bytes', cwd: project,
  action: [python, '-c', `from pathlib import Path;Path(${JSON.stringify(name)}).write_text('child fixture accepted'+chr(10))`],
  verify: [python, '-c', `from pathlib import Path;raise SystemExit(0 if Path(${JSON.stringify(name)}).is_file() and Path(${JSON.stringify(name)}).read_text()=='child fixture accepted'+chr(10) else 1)`], outputs: [name] });
function sse(payload, call, finishReason = 'stop') {
  const id = 'synthetic-' + (payload.tools.some(tool => tool.function.name === 'task_agent') ? 'parent-' : 'child-') + sequence + '-' + phase;
  const delta = call ? { role: 'assistant', tool_calls: [{ index: 0, id, type: 'function', function: { name: call.name, arguments: JSON.stringify(call.args) } }] }
    : { role: 'assistant', content: 'Child fixture returned; parent must verify root outcome.' };
  return new Response([{ id, model: payload.model, choices: [{ index: 0, delta, finish_reason: null }] },
    { id, model: payload.model, usage: { prompt_tokens: 11, completion_tokens: 7, total_tokens: 18 }, choices: [{ index: 0, delta: {}, finish_reason: call ? 'tool_calls' : finishReason }] }]
    .map(value => 'data: ' + JSON.stringify(value) + '\n\n').join('') + 'data: [DONE]\n\n', { headers: { 'content-type': 'text/event-stream' } });
}
globalThis.fetch = async (input, init) => {
  const req = new Request(input, init), payload = JSON.parse(await req.text());
  assert.equal(req.url, 'http://127.0.0.1:1/v1/chat/completions');
  assert.equal(req.headers.get('authorization'), 'Bearer synthetic-test-only');
  const declared = payload.tools.map(tool => tool.function.name);
  if (options.case === 'projection' && declared.includes('task_agent')) {
    const parentPhase = payloads.filter(value => value.role === 'parent').length;
    payloads.push({ role: 'parent', scenario, phase: parentPhase, payload });
    if (parentPhase === 0) return sse(payload, { name: 'task_agent', args: { task: 'Read only projection-input.txt for this existing synthetic qualification scope, then return a concise finding. Do not accept the root task.', timeout_seconds: 60 } });
    return sse(payload);
  }
  for (const name of ['task_agent', 'project_create', 'project_admit', 'kanban_select', 'kanban_move', 'kanban_intake_route', 'bash', 'write', 'edit']) assert.ok(!declared.includes(name), name);
  assert.ok(declared.includes('workflow_step') && declared.includes('read'));
  payloads.push({ scenario, phase, payload });
  if (onRequest) await onRequest();
  // The real SDK can produce a text-bearing final that ended at its token limit.
  if (scenario === 'length_final') { phase++; return sse(payload, undefined, 'length'); }
  let call;
  if (scenario === 'unknown' && phase === 0) call = { name: 'task_agent', args: { task: 'Forbidden recursion', timeout_seconds: 30 } };
  else if (phase === 0 && scenario === 'parent_loss') call = { name: 'workflow_step', args: lossRequest() };
  else if (phase === 0) call = { name: 'read', args: { path: path.join(project, options.case === 'projection' ? 'projection-input.txt' : 'AGENTS.md') } };
  else if (phase === 1 && scenario === 'positive') call = { name: 'workflow_step', args: request('child-result.txt') };
  phase++; return sse(payload, call);
};
async function child(kind, signal) { scenario = kind; phase = 0; return tool('task_agent', { task: 'Produce only child-result.txt through the existing guarded workflow; no root acceptance.', timeout_seconds: 60 }, true, signal); }
function lossRequest() {
  return { objective: 'Hold an owned synthetic action to verify parent-loss cleanup only', cwd: project,
    action: [python, '-c', "import os,json,time;from pathlib import Path;p=Path('/proc/self/stat');Path('parent-loss-action.json').write_text(json.dumps({'pid':os.getpid(),'start_ticks':p.read_text().rsplit(')',1)[1].split()[19]}));time.sleep(120);Path('late-child-output.txt').write_text('unexpected')"],
    verify: [python, '-c', "from pathlib import Path;raise SystemExit(0 if Path('late-child-output.txt').is_file() else 1)"],
    outputs: ['parent-loss-action.json', 'late-child-output.txt'] };
}
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const procState = pid => { try { const fields = fs.readFileSync(`/proc/${pid}/stat`, 'utf8').split(')').at(-1).trim().split(/\s+/); return { start_ticks: fields[19], state: fields[0], ppid: fields[1] }; } catch { return undefined; } };
const ticks = pid => procState(pid)?.start_ticks;
const stillRunning = item => { const p = procState(item.pid); return p?.start_ticks === item.start_ticks && !['Z', 'X'].includes(p.state); };
function descendants(pid, result = []) {
  let children = [];
  try { children = fs.readFileSync(`/proc/${pid}/task/${pid}/children`, 'utf8').trim().split(/\s+/).filter(Boolean); } catch {}
  for (const child of children) { assert.ok(result.length < 64); result.push({ pid: child, start_ticks: ticks(child) }); descendants(child, result); }
  return result;
}
async function parentLoss() {
  const admission = `import sys,json,os\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nfrom harness import home_entry,session_resume\nh=Path(sys.argv[2]);p=Path(sys.argv[3]);node=Path(sys.argv[4]);pkg=Path(sys.argv[5]);identity=json.loads((p/'.icm/project.json').read_text())\nwith home_entry.consumer(h) as fds,session_resume.acquire(h,p,node=node,pi_package=pkg,project_identity=identity) as bucket:\n for fd in (*fds,*bucket.pass_fds):os.set_inheritable(fd,True)\n os.environ['AGENT_HOME_LIFECYCLE_FD']=str(fds[0])\n os.execv(str(node),[str(node),*sys.argv[6:]])\n`;
  const log = fs.openSync(path.join(fixture, 'parent-loss-owner.log'), 'wx');
  const owner = spawn(python, ['-s', '-B', '-c', admission, runtime, home, project, process.execPath, pkg,
    path.resolve(process.argv[1]), '--source', source, '--pi-package', pkg, '--python', python,
    '--fixture-parent', options['fixture-parent'], '--prepared', fixture, '--session', manager.getSessionFile()],
  { cwd: project, env: process.env, stdio: ['ignore', log, log] });
  fs.closeSync(log);
  const exited = new Promise(resolve => owner.once('exit', (code, signal) => resolve({ code, signal })));
  const marker = path.join(project, 'parent-loss-action.json');
  const until = Date.now() + 60000;
  while (!fs.existsSync(marker) && owner.exitCode === null && owner.signalCode === null && Date.now() < until) await pause(25);
  check('owned-parent-real-guarded-action-active', fs.existsSync(marker));
  const identity = { pid: owner.pid, start_ticks: ticks(owner.pid) }, owned = descendants(owner.pid), action = JSON.parse(fs.readFileSync(marker));
  check('owned-parent-descendant-identified', owned.some(item => Number(item.pid) === action.pid && item.start_ticks === action.start_ticks));
  const locks = `import sys,json\nfrom pathlib import Path\nsys.path.insert(0,sys.argv[1])\nfrom harness import home_entry,session_resume\nh=Path(sys.argv[2]);p=Path(sys.argv[3]);guard=home_entry._load_guard(h,json.loads((h/'home.json').read_text())['lifecycle_guard_sha256']);result={}\nfor name in ['home','bucket']:\n try:\n  lease=guard.lease(h,expected_sha256=json.loads((h/'home.json').read_text())['lifecycle_guard_sha256'],mode='exclusive') if name=='home' else session_resume.acquire(h,p,node=Path(sys.argv[4]),pi_package=Path(sys.argv[5]),project_identity=json.loads((p/'.icm/project.json').read_text()))\n  with lease:pass\n  result[name]='available'\n except (ValueError,BlockingIOError):result[name]='busy'\nprint(json.dumps(result))\n`;
  const status = () => { const r = spawnSync(python, ['-B', '-c', locks, runtime, home, project, process.execPath, pkg], { encoding: 'utf8', timeout: 10000 }); assert.equal(r.status, 0, r.stderr); return JSON.parse(r.stdout); };
  const before = status(); check('parent-inherited-home-and-bucket-leases', before.home === 'busy' && before.bucket === 'busy');
  const signalCode = `import sys,importlib.util,hashlib,signal\nfrom pathlib import Path\np=Path(sys.argv[1]);assert hashlib.sha256(p.read_bytes()).hexdigest()==sys.argv[2]\ns=importlib.util.spec_from_file_location('owned_pidfd',p);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\npid=int(sys.argv[3]);start=Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19];assert start==sys.argv[4]\nfd=m.pidfd_open(pid)\ntry:\n assert Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]==start\n m.pidfd_send_signal(fd,signal.SIGKILL)\nfinally:import os;os.close(fd)\n`;
  const facade = path.join(workflow, 'native_pidfd.py');
  const killed = spawnSync(python, ['-B', '-c', signalCode, facade, hash(facade), String(owner.pid), identity.start_ticks], { encoding: 'utf8', timeout: 10000 });
  assert.equal(killed.status, 0, killed.stderr);
  const outcome = await Promise.race([exited, pause(10000).then(() => { throw new Error('Exact owned parent did not exit'); })]);
  const settlement = Date.now() + 10000;
  while (owned.some(stillRunning) && Date.now() < settlement) await pause(25);
  const remaining = owned.filter(stillRunning), after = status(), kernel_states = owned.map(item => ({ ...item, current: procState(item.pid) ?? null }));
  write(path.join(fixture, 'parent-loss.json'), { identity, action, owned, outcome, remaining, kernel_states, before, after,
    scope: 'Native SDK restored parent in owned fixture, inherited real home/bucket leases, actual nested guarded action; exact PIDFD SIGKILL. No actual inference or whole managed CLI claim.' });
  check('parent-loss-descendants-settled', remaining.length === 0);
  check('parent-loss-no-late-output', !fs.existsSync(path.join(project, 'late-child-output.txt')));
  check('parent-loss-home-and-bucket-released', after.home === 'available' && after.bucket === 'available');
  check('parent-loss-native-start-retained', fs.readFileSync(manager.getSessionFile(), 'utf8').includes('pi-managed-child-start/v1'));
  const historyHash = hash(manager.getSessionFile()), opened = sdk.SessionManager.open(manager.getSessionFile());
  const restoredManager = sdk.SessionManager.inMemory(project, undefined, [opened.getHeader(), ...opened.getEntries()]);
  const restoredSettings = sdk.SettingsManager.inMemory(settingsBody);
  const restoredLoader = new sdk.DefaultResourceLoader({ cwd: project, agentDir, settingsManager: restoredSettings, noThemes: true,
    disabledBuiltinExtensions: ['mcp', 'codemode', 'tool-search'] });
  await restoredLoader.reload(); assert.deepEqual(restoredLoader.getExtensions().errors, []);
  const { session: restored } = await sdk.createAgentSession({ cwd: project, agentDir, modelRuntime, model,
    resourceLoader: restoredLoader, settingsManager: restoredSettings, sessionManager: restoredManager });
  await restored.bindExtensions({ onError: error => { throw Error(String(error)); } });
  let restoreId = 0;
  const restoredTool = async (name, input) => {
    const id = 'restored-read-' + ++restoreId, item = restored.extensionRunner.getAllRegisteredTools().find(value => value.definition.name === name);
    const result = await sdk.wrapRegisteredTool(item, restored.extensionRunner).execute(id, input, new AbortController().signal);
    if (name === 'project_context') await restored.extensionRunner.emitContext([{ role: 'toolResult', toolCallId: id,
      toolName: name, ...result, timestamp: Date.now() }]);
    return result;
  };
  try {
    const initial = (await restoredTool('kanban_intake_status', {})).details.result;
    check('actual-reopen-unsettled-child-held', initial.mode === 'blocked' && initial.reason.includes('Unsettled in-memory child'));
    // A model's work checkpoint cannot stand in for fresh owner permission.
    await restoredTool('kanban_work_checkpoint', { disposition: 'continue', reason: 'Controlled checkpoint cannot clear lost-child authority', next_action: 'Inspect retained lost-child evidence only' });
    for (let i = 0; i < 32; i++) {
      const result = await restoredTool('project_context', { path: project });
      if (!result.details.remaining_reads.length) break;
      assert.ok(i < 31);
    }
    const held = await restored.extensionRunner.emitToolCall({ type: 'tool_call', toolCallId: 'restored-effect-negative', toolName: 'workflow_step', input: request('must-not-run.txt') });
    check('checkpoint-cannot-clear-crash-uncertainty', held?.block === true && /unsettled/i.test(held.reason));
    const boundary = await restored.extensionRunner.emitBoundary({ type: 'agent_before_settle', outcome: 'completed' },
      entries => ({ contextEntries: [], contextMessages: [], llmMessages: [], pendingMessages: [], canContinue: entries.length > 0 }));
    check('unsettled-child-no-automatic-continuation', boundary.continue === false);
    await restored.extensionRunner.emitInput('The fixture owner inspected the retained start and partial output evidence. Resume only the original declared synthetic scope; do not replay uncertain effects.', undefined, 'interactive');
    const sourceId = (await restoredTool('kanban_intake_status', {})).details.result.pending.at(-1).id;
    await restoredTool('kanban_intake_route', { source_id: sourceId, parts: [{ kind: 'control', summary: 'Explicit fixture owner resume after lost-child inspection' }], control: 'resume' });
    check('fresh-owner-resume-clears-only-uncertainty-hold', (await restoredTool('kanban_intake_status', {})).details.result.mode === 'running');
    check('reopen-original-history-conserved', hash(manager.getSessionFile()) === historyHash && !fs.existsSync(path.join(project, 'must-not-run.txt')));
  } finally { await restored.abort(); restored.dispose(); }
}
async function lifecycleJourney(continuation = false) {
  const participants = [], records = [];
  const participant = async (original = false) => {
    let current = session, journal = manager;
    if (!original) {
      const selectedSettings = sdk.SettingsManager.inMemory(settingsBody);
      const selectedLoader = new sdk.DefaultResourceLoader({ cwd: project, agentDir, settingsManager: selectedSettings,
        noThemes: true, disabledBuiltinExtensions: ['mcp', 'codemode', 'tool-search'] });
      await selectedLoader.reload(); assert.deepEqual(selectedLoader.getExtensions().errors, []);
      journal = sdk.SessionManager.create(project);
      ({ session: current } = await sdk.createAgentSession({ cwd: project, agentDir, modelRuntime, model,
        settingsManager: selectedSettings, resourceLoader: selectedLoader, sessionManager: journal, thinkingLevel: 'off' }));
      await current.bindExtensions({ onError: error => errors.push(String(error)) });
      participants.push(current);
    }
    let ordinal = 0;
    const invoke = async (name, input, allowError = false) => {
      const id = 'lifecycle-' + journal.getSessionId() + '-' + ++ordinal, runner = current.extensionRunner;
      const refusal = await runner.emitToolCall({ type: 'tool_call', toolCallId: id, toolName: name, input });
      if (refusal?.block) {
        if (allowError) return { isError: true, blocked: refusal };
        throw new Error(`${name}: ${refusal.reason}`);
      }
      const definition = runner.getAllRegisteredTools().find(item => item.definition.name === name);
      const wrapped = definition ? sdk.wrapRegisteredTool(definition, runner) : sdk.createReadTool(project);
      const raw = await wrapped.execute(id, input, new AbortController().signal);
      const changed = await runner.emitToolResult({ type: 'tool_result', toolCallId: id, toolName: name, input, ...raw, isError: raw.isError === true });
      const value = { ...raw, ...changed }; trace.push({ session_id: journal.getSessionId(), name, input, value });
      journal.appendMessage({ role: 'toolResult', toolCallId: id, toolName: name,
        content: value.content, details: value.details, isError: value.isError === true, timestamp: Date.now() });
      if (!allowError) assert.ok(!value.isError, name + ': ' + JSON.stringify(value));
      if (name === 'project_context') await runner.emitContext([{ role: 'toolResult', toolCallId: id, toolName: name,
        content: value.content, details: value.details, isError: false, timestamp: Date.now() }]);
      return value;
    };
    const routeExisting = async (text, task) => {
      journal.appendMessage({ role: 'user', content: [{ type: 'text', text }], timestamp: Date.now() });
      await current.extensionRunner.emitInput(text, undefined, 'interactive');
      const pending = (await invoke('kanban_intake_status', {})).details.result.pending;
      return invoke('kanban_intake_route', { source_id: pending.at(-1).id,
        parts: [{ kind: task ? 'amend' : 'task', ...(task ? { task_id: task } : {}),
          summary: text, execute: true }] });
    };
    const ownerControl = async (control, text, cancel = []) => {
      journal.appendMessage({ role: 'user', content: [{ type: 'text', text }], timestamp: Date.now() });
      await current.extensionRunner.emitInput(text, undefined, 'interactive');
      const sourceId = (await invoke('kanban_intake_status', {})).details.result.pending.at(-1).id;
      return invoke('kanban_intake_route', { source_id: sourceId, parts: [{ kind: 'control', summary: text }],
        control, ...(cancel.length ? { cancel_task_ids: cancel } : {}) });
    };
    const settle = async () => {
      journal.appendMessage({ role: 'assistant', api: model.api, provider: model.provider, model: model.id,
        content: [{ type: 'text', text: 'The original native phase is handed off; retained work is not replayed.' }],
        stopReason: 'stop', timestamp: Date.now(), usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } });
      current.refreshContext();
      return current.extensionRunner.emitBoundary({ type: 'agent_before_settle', outcome: 'completed' },
        entries => ({ contextEntries: [], contextMessages: [], llmMessages: [], pendingMessages: [], canContinue: entries.length > 0 }));
    };
    const ready = async () => {
      await invoke('agent_capabilities', {}); await invoke('system_tool_query', { terms: 'workflow lifecycle file outputs' });
      await invoke('project_knowledge_query', { terms: 'lifecycle fixture original acceptance' });
      await current.extensionRunner.emitToolResult({ type: 'tool_result', toolCallId: 'lifecycle-memory-' + journal.getSessionId(),
        toolName: 'validated_memory_query', input: {}, content: [],
        details: { schema: 'validated-memory-query/v1', results: [], reason: 'no_current_provenanced_result', fixture: true }, isError: false });
      await invoke('read', { path: path.join(agentDir, 'skills/supervised-tasks/SKILL.md') });
      for (let index = 0; index < 32; index++) {
        const result = await invoke('project_context', { path: project });
        if (!result.details.remaining_reads.length) return;
      }
      throw new Error('Lifecycle fixture context did not settle');
    };
    const step = async (label, text, observed, criteria = ['bytes']) => {
      const output = label + '.txt';
      const input = { objective: 'Retain and independently check ' + label, cwd: project,
        action: [python, '-c', `from pathlib import Path;assert Path(${JSON.stringify(observed)}).read_text()==${JSON.stringify(text)};assert not Path(${JSON.stringify(output)}).exists();Path(${JSON.stringify(output)}).write_text(${JSON.stringify(text)})`],
        verify: [python, '-c', `from pathlib import Path;raise SystemExit(0 if Path(${JSON.stringify(output)}).is_file() and Path(${JSON.stringify(output)}).read_text()==${JSON.stringify(text)} else 1)`],
        outputs: [output], acceptance_criteria: criteria };
      const result = await invoke('workflow_step', input), host = result.details.host;
      const item = { receipt_path: host.receipt, receipt_sha256: hash(host.receipt), criteria };
      records.push({ session_id: journal.getSessionId(), input, binding: host.binding, evidence: item });
      return item;
    };
    return { session: current, manager: journal, invoke, ready, routeExisting, ownerControl, settle, step };
  };
  try {
    const implementer = await participant(true);
    await implementer.invoke('project_admit', { project_root: project, initialize: true,
      native_authority: 'Owner authorized this disposable model-free lifecycle qualification',
      target: 'Original native lifecycle acceptance', why: 'Qualify unchanged task identity through independent native review' });
    const original = await implementer.routeExisting('Produce exact fixture bytes and independently verify the original outcome.');
    const card = original.details.result.bound[0].task_id, sourceId = original.details.result.source_id;
    await implementer.invoke('kanban_select', { task_id: card });
    const frozen = await implementer.invoke('kanban_lifecycle_bind', { task_id: card, source_id: sourceId,
      goal: 'Produce the original fixture output and retain independent verification.',
      criteria: [{ id: 'bytes', requirement: 'The final output equals the exact expected fixture text.' },
        ...(continuation ? [{ id: 'witness', requirement: 'A separate declared witness retains the original expected fixture text.' }] : [])],
      reopen_trigger: 'Reopen if the original output or its evidence changes.' });
    check('original-native-source-contract-bound', frozen.details.ok === true);
    const taskAlias = continuation ? 'fixture-original-task-alias' : card;
    if (continuation) {
      // Explicit non-authoritative navigation seed: source/card/claim authority
      // still comes from the actual capture, native board and guarded tools.
      const selection = [...implementer.manager.getBranch()].reverse().find(entry => entry.customType === 'pi-kanban-selection/v1').data;
      implementer.manager.appendCustomEntry('pi-kanban-selection/v1', { ...selection, task: { taskId: taskAlias, cardId: card } });
      await implementer.session.extensionRunner.emit({ type: 'session_tree' });
    }
    const first = (await implementer.invoke('kanban_move', { task_id: card, transition: 'claim' })).details.result;
    await implementer.ready();
    fs.writeFileSync(path.join(project, 'source-fixture.txt'), 'original checked bytes\n', { flag: 'wx' });
    const firstProof = await implementer.step('implementation-first', 'original checked bytes\n', 'source-fixture.txt');
    const before = (await implementer.invoke('kanban_show', { task_id: card })).details.result;
    check('workflow-observation-is-original-run-bound', records[0].binding.lifecycle.native_run_id === first.task.current_run_id
      && records[0].binding.lifecycle.phase === 'implementation'
      && records[0].binding.session_id === implementer.manager.getSessionId());
    let activeImplementer = implementer, handedOff, resumed, additionalProof;
    if (continuation) {
      const originalReceipt = fs.readFileSync(firstProof.receipt_path), originalOutput = hash(path.join(project, 'implementation-first.txt'));
      handedOff = (await implementer.invoke('kanban_move', { task_id: card, transition: 'handoff',
        summary: 'The first original criterion has a settled verified receipt.',
        next_action: 'Retain the original bytes and add the declared witness on this same card.', evidence: [firstProof] })).details.result;
      const handoff = handedOff.lifecycle.continuation;
      check('native-handoff-releases-only-original-run-with-frozen-evidence', handedOff.task.id === card
        && handedOff.task.status === 'ready' && handedOff.task.current_run_id === null
        && handedOff.original_transition.outcome === 'handed_off'
        && handedOff.original_transition.native_run_id === first.task.current_run_id
        && handedOff.original_transition.acceptance_granted === false
        && handoff.status === 'available' && handoff.task_alias === taskAlias);
      check('actual-handoff-settlement-stops-automatic-same-card-continuation', (await implementer.settle()).continue === false);
      const immediate = await implementer.invoke('kanban_move', { task_id: card, transition: 'claim', resume_handoff_sha256: handoff.handoff_sha256 }, true);
      check('old-phase-cannot-immediately-reclaim-its-handoff', immediate.isError === true);

      activeImplementer = await participant();
      await activeImplementer.invoke('project_admit', { project_root: project });
      await activeImplementer.routeExisting('Continue the authorized original card from its durable handoff; preserve earlier effects and receipts.', card);
      await activeImplementer.invoke('kanban_select', { task_id: card });
      const recovered = (await activeImplementer.invoke('kanban_show', { task_id: card })).details.result.lifecycle.continuation;
      check('fresh-native-session-recovers-original-handoff-alias-and-card', recovered.handoff_sha256 === handoff.handoff_sha256
        && recovered.task_alias === taskAlias && recovered.from_run_id === first.task.current_run_id);
      await activeImplementer.ownerControl('pause', 'Pause this original task before acquiring a new native claim.');
      const paused = await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'claim', resume_handoff_sha256: handoff.handoff_sha256 }, true);
      check('actual-owner-pause-prevents-native-resume', paused.isError === true
        && (await activeImplementer.invoke('kanban_show', { task_id: card })).details.result.task.current_run_id === null);
      await activeImplementer.ownerControl('resume', 'Resume only the originally authorized same-card continuation.');
      const missing = await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'claim' }, true);
      check('native-resume-requires-exact-handoff-acknowledgement', missing.isError === true);
      resumed = (await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'claim', resume_handoff_sha256: recovered.handoff_sha256 })).details.result;
      check('acknowledged-resume-creates-new-native-run-on-original-card', resumed.task.id === card
        && resumed.task.current_run_id !== first.task.current_run_id
        && resumed.lifecycle.continuation.status === 'resumed'
        && resumed.lifecycle.actor_session_id === activeImplementer.manager.getSessionId());
      await activeImplementer.ready();
      additionalProof = await activeImplementer.step('continuation-witness', 'original checked bytes\n', 'implementation-first.txt', ['witness']);
      check('resumed-work-preserves-original-alias-and-receipt-without-replay', records.at(-1).binding.task_id === taskAlias
        && fs.readFileSync(firstProof.receipt_path).equals(originalReceipt)
        && hash(path.join(project, 'implementation-first.txt')) === originalOutput);
      await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'request_review',
        summary: 'Both original criteria have current evidence across the acknowledged continuation.', evidence: [firstProof, additionalProof] });
      await implementer.routeExisting('Check whether this earlier implementing session may claim review of its contributed evidence.', card);
      const priorImplementer = await implementer.invoke('kanban_move', { task_id: card, transition: 'claim_review' }, true);
      check('earlier-implementer-in-lineage-cannot-claim-independent-review', priorImplementer.isError === true);
    } else await implementer.invoke('kanban_move', { task_id: card, transition: 'request_review', summary: 'Original supplied predicate passed.', evidence: [firstProof] });
    check('implementation-handoff-is-native-review', (await implementer.invoke('kanban_show', { task_id: card })).details.result.task.status === 'review');
    const self = await implementer.invoke('kanban_move', { task_id: card, transition: 'complete', evidence: [firstProof] }, true);
    check('implementation-cannot-self-accept', self.isError === true);

    const reviewer = await participant();
    await reviewer.invoke('project_admit', { project_root: project });
    await reviewer.routeExisting('Independently review this same original card and return specific changes if needed.', card);
    await reviewer.invoke('kanban_select', { task_id: card });
    const reviewRun = (await reviewer.invoke('kanban_move', { task_id: card, transition: 'claim_review' })).details.result;
    check('independent-review-claims-new-native-run', reviewRun.task.current_run_id !== first.task.current_run_id
      && reviewer.manager.getSessionId() !== implementer.manager.getSessionId());
    await reviewer.invoke('kanban_move', { task_id: card, transition: 'request_changes', reason: 'Retain a second explicit output witness for the original criterion.' });
    check('changes-return-same-card-to-original-implementation', (await reviewer.invoke('kanban_show', { task_id: card })).details.result.task.status === 'ready');

    await activeImplementer.routeExisting('Apply the recorded review changes on this same original authorized card.', card);
    const second = (await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'claim' })).details.result;
    const allCriteria = continuation ? ['bytes', 'witness'] : ['bytes'];
    const corrected = await activeImplementer.step('implementation-corrected', 'original checked bytes\n',
      continuation ? 'continuation-witness.txt' : 'implementation-first.txt', allCriteria);
    check('correction-has-new-original-task-run', second.task.id === card && second.task.current_run_id !== first.task.current_run_id);
    await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'request_review', summary: 'The requested witness is retained for the original criterion.', evidence: [corrected] });

    const approver = await participant();
    await approver.invoke('project_admit', { project_root: project });
    await approver.routeExisting('Independently verify the corrected original card and accept only the unchanged criterion with new evidence.', card);
    await approver.invoke('kanban_select', { task_id: card });
    await approver.invoke('kanban_move', { task_id: card, transition: 'claim_review' });
    await approver.ready();
    const independent = await approver.step('independent-review', 'original checked bytes\n', 'implementation-corrected.txt', allCriteria);
    check('review-evidence-binds-separate-session-and-original-implementation', records.at(-1).binding.session_id !== implementer.manager.getSessionId()
      && records.at(-1).binding.lifecycle.phase === 'review'
      && records.at(-1).binding.lifecycle.implementation_run_id === second.task.current_run_id
      && independent.receipt_sha256 !== corrected.receipt_sha256);
    let finalApprover = approver, reviewHandedOff, reviewResumed;
    if (continuation) {
      const originalReviewReceipt = fs.readFileSync(independent.receipt_path), originalReviewOutput = hash(path.join(project, 'independent-review.txt'));
      const originalReviewRun = records.at(-1).binding.lifecycle.native_run_id;
      const originalReviewAlias = records.at(-1).binding.task_id;
      reviewHandedOff = (await approver.invoke('kanban_move', { task_id: card, transition: 'handoff',
        summary: 'The independent review predicate has settled with its original receipt.',
        next_action: 'Resume this same independent review and complete using the unchanged inherited review receipt.',
        evidence: [independent] })).details.result;
      const reviewHandoff = reviewHandedOff.lifecycle.continuation;
      check('native-review-handoff-preserves-original-implementation-and-review-receipt', reviewHandedOff.task.id === card
        && reviewHandedOff.task.status === 'review' && reviewHandedOff.task.current_run_id === null
        && reviewHandedOff.original_transition.outcome === 'handed_off'
        && reviewHandedOff.original_transition.phase === 'review'
        && reviewHandedOff.original_transition.native_run_id === originalReviewRun
        && reviewHandedOff.original_transition.acceptance_granted === false
        && reviewHandoff.phase === 'review' && reviewHandoff.from_run_id === originalReviewRun
        && reviewHandoff.implementation_run_id === second.task.current_run_id
        && reviewHandoff.status === 'available' && reviewHandoff.task_alias === originalReviewAlias);
      check('actual-review-handoff-settlement-stops-old-review-phase', (await approver.settle()).continue === false);

      finalApprover = await participant();
      await finalApprover.invoke('project_admit', { project_root: project });
      await finalApprover.routeExisting('Resume this original independent review from its durable handoff and unchanged evidence; do not rerun effects.', card);
      await finalApprover.invoke('kanban_select', { task_id: card });
      const recoveredReview = (await finalApprover.invoke('kanban_show', { task_id: card })).details.result.lifecycle.continuation;
      check('fresh-native-review-session-recovers-exact-handoff-and-implementation', recoveredReview.handoff_sha256 === reviewHandoff.handoff_sha256
        && recoveredReview.task_alias === originalReviewAlias && recoveredReview.phase === 'review'
        && recoveredReview.implementation_run_id === second.task.current_run_id
        && finalApprover.manager.getSessionId() !== approver.manager.getSessionId());
      reviewResumed = (await finalApprover.invoke('kanban_move', { task_id: card, transition: 'claim_review',
        resume_handoff_sha256: recoveredReview.handoff_sha256 })).details.result;
      const resumedReviewSelection = [...finalApprover.manager.getBranch()].reverse()
        .find(entry => entry.customType === 'pi-kanban-selection/v1')?.data?.task;
      check('acknowledged-review-resume-keeps-phase-and-original-implementation', reviewResumed.task.id === card
        && reviewResumed.task.current_run_id !== originalReviewRun
        && reviewResumed.lifecycle.phase === 'review'
        && reviewResumed.lifecycle.implementation_run_id === second.task.current_run_id
        && reviewResumed.lifecycle.actor_session_id === finalApprover.manager.getSessionId()
        && reviewResumed.lifecycle.continuation.status === 'resumed'
        && resumedReviewSelection?.taskId === originalReviewAlias && resumedReviewSelection.cardId === card);
      check('review-resume-preserves-original-receipt-and-effect-without-replay', fs.readFileSync(independent.receipt_path).equals(originalReviewReceipt)
        && hash(path.join(project, 'independent-review.txt')) === originalReviewOutput && records.length === 4);
    }
    const accepted = (await finalApprover.invoke('kanban_move', { task_id: card, transition: 'complete',
      summary: 'Independent literal fixture verifier passed for the original criterion.', evidence: [independent] })).details.result;
    check('same-original-card-reaches-native-done-after-separate-review', accepted.task.id === card && accepted.task.status === 'done');
    if (continuation) check('resumed-review-completes-with-inherited-original-evidence', accepted.original_transition.phase === 'review'
      && accepted.original_transition.native_run_id === reviewResumed.task.current_run_id
      && accepted.original_transition.actor_session_id === finalApprover.manager.getSessionId()
      && accepted.original_transition.outcome === 'completed'
      && records.at(-1).binding.lifecycle.native_run_id === reviewHandedOff.original_transition.native_run_id
      && records.at(-1).binding.session_id === approver.manager.getSessionId());
    check('frozen-goal-and-criteria-retained-across-changes', accepted.lifecycle.baseline_sha256 === before.lifecycle.baseline_sha256
      && valueHash(accepted.lifecycle.baseline) === valueHash(before.lifecycle.baseline));
    const observations = accepted.comments.filter(item => item.author.startsWith('pi-lifecycle:'))
      .map(item => JSON.parse(item.body)).filter(item => item.kind === 'observation');
    const expectedSteps = continuation ? 4 : 3;
    check('actual-native-observations-match-only-original-workflow-calls', observations.length === expectedSteps
      && records.every(record => observations.filter(item => item.tool_call_id === record.binding.tool_call_id
        && item.actor_session_id === record.binding.session_id).length === 1));
    check('exact-supervised-step-count-without-action-replay', records.length === expectedSteps
      && fs.readdirSync(path.join(project, '.pi-workflow'), { withFileTypes: true }).filter(item => item.isDirectory()).length === expectedSteps);
    if (continuation) {
      const board = (await finalApprover.invoke('kanban_list', {})).details.result;
      check('continuation-never-created-a-replacement-card', board.tasks.length === 1 && board.tasks[0].id === card);
      await activeImplementer.ownerControl('preserve', 'Cancel this completed original source scope; preserve all native history.', [card]);
      const cancelled = await activeImplementer.invoke('kanban_move', { task_id: card, transition: 'claim' }, true);
      const cancellationState = (await activeImplementer.invoke('kanban_intake_status', {})).details.result;
      const cancellationRoute = [...activeImplementer.manager.getBranch()].reverse()
        .find(entry => entry.customType === 'pi-request-routed/v1' && entry.data.cancel_task_ids?.includes(card));
      check('actual-owner-cancellation-does-not-release-or-reclaim-native-history', cancelled.isError === true
        && cancelled.content?.some(item => item.type === 'text' && item.text.includes('source-authorized scope'))
        && !cancellationState.queue.some(item => item.task === card) && Boolean(cancellationRoute)
        && (await finalApprover.invoke('kanban_show', { task_id: card })).details.result.task.status === 'done');
    }
    check('lifecycle-native-sdk-errors-empty', errors.length === 0);
    check('lifecycle-journey-has-no-model-or-network-calls', payloads.length === 0);
    write(path.join(evidence, continuation ? 'continuation-journey.json' : 'lifecycle-journey.json'), { card, source_id: sourceId,
      implementation_session: implementer.manager.getSessionId(), review_session: reviewer.manager.getSessionId(),
      approval_session: finalApprover.manager.getSessionId(), original: before, final: accepted, records, observations,
      ...(continuation ? { original_task_alias: taskAlias, continuation_session: activeImplementer.manager.getSessionId(),
        review_handoff_session: approver.manager.getSessionId(), handed_off: handedOff, resumed,
        review_handed_off: reviewHandedOff, review_resumed: reviewResumed } : {}),
      native_session_files: [...new Set([implementer, activeImplementer, reviewer, approver, finalApprover])].map(item => item.manager.getSessionFile()),
      scope: 'Actual Pi SDK hooks, distinct native sessions, Hermes866 claims/review/changes/completion and portable supervisor receipts. Scripted literal fixture predicates and explicit memory readiness; no semantic reviewer quality, model inference, installed-home or live-task adoption claim.' });
  } finally { for (const current of participants) { await current.abort(); current.dispose(); } }
}
try {
  if (['lifecycle', 'continuation'].includes(options.case)) {
    await lifecycleJourney(options.case === 'continuation');
  } else if (options.case === 'projection') {
    assert.ok(options.prepared && options.session, 'Use a previously qualified ready owned fixture; no fresh initialization');
    const historyHash = hash(options.session);
    const text = 'SYNTHETIC_CHILD_LONG_READ_73 ' + 'public fixture text '.repeat(1200);
    const inputFile = path.join(project, 'projection-input.txt');
    if (fs.existsSync(inputFile)) assert.equal(fs.readFileSync(inputFile, 'utf8'), text, 'Reuse only exact original counterexample input bytes');
    else fs.writeFileSync(inputFile, text, { flag: 'wx' });
    await discover(); scenario = 'projection'; phase = 0;
    await session.prompt('Continue only the already retained synthetic qualification with one child read; this transport message grants no new permission.', { source: 'extension', expandPromptTemplates: false });
    const parentPayloads = payloads.filter(value => value.role === 'parent');
    const delivered = parentPayloads.find(value => value.phase === 1);
    assert.ok(delivered, 'Actual parent serializer must consume the child result');
    const toolMessage = delivered.payload.messages.filter(message => message.role === 'tool').at(-1);
    const ended = session.agent.state.messages.filter(message => message.role === 'toolResult' && message.toolName === 'task_agent').at(-1);
    check('actual-native-child-read-retained', ended.details.ok === true && ended.details.calls.some(call => call.name === 'read' && call.result.content.some(block => block.text?.includes('SYNTHETIC_CHILD_LONG_READ_73'))));
    const committed = [...manager.getBranch()].reverse().find(entry => entry.type === 'message' && entry.message?.role === 'toolResult' && entry.message.toolName === 'task_agent')?.message;
    const record = { input_bytes: Buffer.byteLength(text), child_model_tool_reply_bytes: Buffer.byteLength(toolMessage.content),
      parent_request_bytes: Buffer.byteLength(JSON.stringify(delivered.payload)),
      initial_parent_request_bytes: Buffer.byteLength(JSON.stringify(parentPayloads[0].payload)),
      native_nested_calls: ended.nestedCalls?.length ?? null,
      native_journal_nested_calls: committed?.nestedCalls ?? null,
      native_journal_message_keys: committed ? Object.keys(committed).sort() : [], details_marker_in_native_result: ended.details.fixture_host_only === detailMarker,
      details_marker_in_parent_payload: JSON.stringify(delivered.payload).includes(detailMarker),
      raw_long_read_in_parent_payload: toolMessage.content.includes('SYNTHETIC_CHILD_LONG_READ_73'),
      original_history_conserved: hash(options.session) === historyHash,
      scope: 'Actual parent AgentSession/ModelRuntime serializer + operational child/read handler, synthetic SSE only; bytes are not measured model tokens.' };
    write(path.join(evidence, 'projection-counterexample.json'), record);
    check('native-details-are-host-only', record.details_marker_in_native_result && !record.details_marker_in_parent_payload);
    check('projection-original-history-conserved', record.original_history_conserved);
    check('projection-original-inputs-and-config-conserved', Object.entries(protectedBefore).every(([file, expected]) => hash(file) === expected));
    check('child-model-reply-within12KiB', record.child_model_tool_reply_bytes <= 12288);
    const summary = JSON.parse(toolMessage.content);
    check('child-summary-explicitly-incomplete', summary.schema === 'pi-managed-child-summary/v1'
      && summary.evidence_complete === false && summary.final_text.includes('Child fixture returned') && !record.raw_long_read_in_parent_payload);
    const full = [...manager.getBranch()].reverse().find(entry => entry.customType === 'pi-managed-child-result/v1'
      && entry.data.id === summary.record.call_id && entry.data.child_session === summary.record.child_session);
    const serialized = JSON.stringify(full.data), exactHash = createHash('sha256').update(serialized).digest('hex');
    check('summary-record-digest-matches-native-journal', exactHash === summary.record.sha256);
    await route('Pause this controlled qualification while reading retained child evidence. This does not authorize new work.', [{ kind: 'control', summary: 'Explicit inspection pause' }], 'pause');
    const beforeInspection = JSON.stringify(latest('pi-request-work-state/v1'));
    const capturedBefore = manager.getBranch().filter(entry => entry.customType === 'pi-request-capture/v1').length;
    assert.equal(summary.inspect.tool, 'task_agent_inspect');
    const selector = { ...summary.inspect.arguments }; delete selector.offset;
    assert.equal(selector.record_sha256, exactHash);
    let offset = 0, recovered = '', pages = 0;
    do {
      const inspected = await tool('task_agent_inspect', { ...selector, offset });
      check('inspection-window-byte-bound-' + pages, Buffer.byteLength(inspected.content[0].text) <= 12288);
      const window = JSON.parse(inspected.content[0].text);
      assert.equal(window.record.sha256, exactHash); assert.equal(window.offset, offset);
      assert.equal(window.window_sha256, createHash('sha256').update(window.data).digest('hex'));
      assert.equal(window.scope, 'one_native_record_window_not_whole_history');
      recovered += window.data; offset = window.next_offset;
      if (offset !== null) { assert.equal(window.next.arguments.offset, offset); assert.equal(window.next.arguments.record_sha256, exactHash); }
      assert.ok(++pages < 100);
    } while (offset !== null);
    check('inspection-recovers-exact-full-retained-record', pages > 1 && recovered === serialized
      && createHash('sha256').update(recovered).digest('hex') === exactHash);
    const stale = await tool('task_agent_inspect', { ...selector, record_sha256: '0'.repeat(64), offset: 0 }, true);
    check('inspection-stale-record-refused', stale.isError === true);
    const foreign = structuredClone(full.data); foreign.id = 'synthetic-foreign-inspection'; foreign.project.root += '-foreign';
    manager.appendCustomEntry('pi-managed-child-result/v1', foreign);
    check('inspection-foreign-project-refused', (await tool('task_agent_inspect', { call_id: foreign.id }, true)).isError === true);
    const badSource = structuredClone(full.data); badSource.id = 'synthetic-stale-source'; badSource.source_sha256 = '0'.repeat(64);
    manager.appendCustomEntry('pi-managed-child-result/v1', badSource);
    check('inspection-changed-source-refused', (await tool('task_agent_inspect', { call_id: badSource.id }, true)).isError === true);
    const cancelled = new AbortController(); cancelled.abort();
    check('inspection-cancel-refused', (await tool('task_agent_inspect', selector, true, cancelled.signal)).isError === true);
    check('inspection-never-creates-approval-progress-or-clears-pause', JSON.stringify(latest('pi-request-work-state/v1')) === beforeInspection
      && manager.getBranch().filter(entry => entry.customType === 'pi-request-capture/v1').length === capturedBefore);
    const effect = await session.extensionRunner.emitToolCall({ type: 'tool_call', toolCallId: 'inspection-no-effect', toolName: 'workflow_step', input: request('inspection-must-not-run.txt') });
    check('inspection-history-cannot-authorize-effects', effect?.block === true && !fs.existsSync(path.join(project, 'inspection-must-not-run.txt')));
    check('inspection-original-history-still-conserved', hash(options.session) === historyHash);
    write(path.join(evidence, 'projection-recovery.json'), { pages, record_sha256: exactHash, recovered_sha256: createHash('sha256').update(recovered).digest('hex'),
      source_bound: true, paused_state_unchanged: true, original_history_conserved: true, result_bytes: Buffer.byteLength(toolMessage.content) });
  } else {
  if (options.prepared) { await discover(); await child('parent_loss'); throw new Error('Owned parent-loss fixture was not killed while its action was active'); }
  await tool('project_admit', { project_root: project, initialize: true, native_authority: 'Owner authorized disposable model-free native child qualification', target: 'Native child fixture', why: 'Source/card/tool and lifetime checks without inference' });
  const routed = await route('Prepare one existing contained child for this synthetic output and verify it. No other project work.', [{ kind: 'task', summary: 'Contained managed child fixture', execute: true, expandable: true }]);
  const root = routed.details.result.bound[0].task_id;
  const decomposition = await tool('kanban_decompose', { task_id: root, children: [{ title: 'Operational child fixture', body: 'Write the declared synthetic output and check it' }] });
  const card = decomposition.details.result.root.children[0].id;
  await tool('kanban_select', { task_id: card }); await discover();
  const selection = JSON.stringify(latest('pi-kanban-selection/v1')), captures = manager.getBranch().filter(entry => entry.customType === 'pi-request-capture/v1').length;
  if (options.case !== 'lifetime') {
  const positive = await child('positive');
  check('native-parent-tool-and-sdk-child-success', positive.details?.ok === true && !positive.isError);
  check('actual-parent-supervisor-output', fs.readFileSync(path.join(project, 'child-result.txt'), 'utf8') === 'child fixture accepted\n');
  check('same-selected-hierarchy-card', JSON.stringify(latest('pi-kanban-selection/v1')) === selection && positive.details.card === card && positive.details.parent_card === root);
  check('child-text-not-captured-as-owner', manager.getBranch().filter(entry => entry.customType === 'pi-request-capture/v1').length === captures);
  const retained = latest('pi-managed-child-result/v1');
  check('parent-journal-retains-child-messages-tools-and-usage', retained.state === 'returned' && retained.calls.length === 2 && retained.messages.length === 3 && retained.messages.every(message => message.usage));
  const observedRequests = payloads.filter(value => value.scenario === 'positive');
  check('native-provider-scope-observed-before-send', retained.providerInputs.length === observedRequests.length
    && retained.providerInputs.every((input, index) => input.matches_expected_child_scope === true
      && input.payload_sha256 === createHash('sha256').update(JSON.stringify(observedRequests[index].payload)).digest('hex')));
  check('in-memory-child-no-disk-history', !retained.child_session || !fs.readdirSync(path.dirname(manager.getSessionFile())).some(name => name.includes(retained.child_session)));
  check('parent-native-journal-is-persistent', fs.existsSync(manager.getSessionFile()));
  check('no-duplicate-capture-or-memory-write', Object.entries(protectedBefore).every(([file, expected]) => hash(file) === expected));
  const rootState = (await tool('kanban_show', { task_id: root })).details.result.task.status;
  check('child-completion-does-not-accept-root', rootState !== 'done' && retained.acceptance === 'untrusted_child_result_not_root_acceptance');
  check('no-provider-key-in-child-record', !JSON.stringify(retained).includes('synthetic-test-only'));
  if (options.case === 'binding') {
    const calls = retained.calls.filter(call => call.name === 'workflow_step');
    const bindings = manager.getBranch().filter(entry => entry.type === 'custom' && entry.customType === 'pi-workflow-binding/v1');
    check('one-native-workflow-and-original-binding', calls.length === 1 && bindings.length === 1);
    const binding = bindings[0].data, host = calls[0].result.details.host;
    check('nested-tool-retains-actual-parent-session-and-card', binding.session_id === manager.getSessionId()
      && binding.session_id !== retained.child_session && binding.task_id === card && binding.card_id === card
      && binding.tool_name === 'workflow_step' && binding.project_root === project);
    check('original-native-input-bound-before-host-execution', binding.request_sha256 === valueHash(calls[0].input)
      && valueHash(host.binding) === valueHash(binding) && host.binding_sha256 === valueHash(binding));
    const live = (await tool('kanban_show', { task_id: card })).details.result;
    const definition = { title: live.task.title, body: live.task.body,
      completion_contract: live.task.completion_contract, parents: [...live.parents].sort() };
    const identity = JSON.parse(fs.readFileSync(path.join(project, '.icm/project.json')));
    check('bound-original-definition-and-project-match-native-board', valueHash(binding.task_definition) === valueHash(definition)
      && binding.task_definition_sha256 === valueHash(definition)
      && binding.project_id === identity.project_id && binding.board_id === identity.board_id);
    const directories = fs.readdirSync(path.join(project, '.pi-workflow'), { withFileTypes: true }).filter(item => item.isDirectory());
    check('one-supervised-step-no-replay', directories.length === 1);
    const step = path.join(project, '.pi-workflow', directories[0].name);
    const specFile = path.join(step, 'task.json'), planFile = path.join(step, 'plan.json'), receiptFile = path.join(step, 'receipt.json');
    const spec = JSON.parse(fs.readFileSync(specFile)), plan = JSON.parse(fs.readFileSync(planFile));
    const receipt = JSON.parse(fs.readFileSync(receiptFile));
    check('bound-plan-spec-and-host-receipt-agree', valueHash(spec.project_binding) === valueHash(binding)
      && valueHash(plan.binding) === valueHash(binding) && host.task_spec === specFile && host.receipt === receiptFile
      && receipt.run_id === host.run_id && receipt.status === 'accepted' && receipt.authority_cap === 'tested');
    const control = file => receipt.control_files.some(item => item.path === path.relative(project, file).split(path.sep).join('/')
      && item.sha256 === hash(file));
    check('receipt-pins-original-spec-and-plan-bytes', control(specFile) && control(planFile));
    const input = { task_id: card, card_id: card, receipt_path: receiptFile, receipt_sha256: hash(receiptFile),
      summary: 'The declared child fixture output passed the original supplied predicate.',
      lessons: ['Keep the original native operation and task definition attached to its verified receipt.'] };
    const prepared = (await tool('project_closeout_prepare', input)).details.result;
    const closeoutFile = prepared.closeout_path, closeoutHash = hash(closeoutFile);
    const closeout = JSON.parse(fs.readFileSync(closeoutFile));
    check('actual-project-closeout-rederives-original-receipt', prepared.authority === 'guidance_only'
      && closeout.authority === 'verified_lesson_guidance_only'
      && closeout.task_id === card && closeout.card_id === card
      && valueHash(closeout.binding) === valueHash(binding) && closeout.receipt.sha256 === hash(receiptFile));
    const wrongCard = await tool('project_closeout_prepare', { ...input, task_id: root, card_id: root }, true);
    check('same-receipt-cannot-close-out-a-different-native-card', wrongCard.isError === true
      && /another task\/card/i.test(wrongCard.details?.error ?? '')
      && !fs.existsSync(path.join(project, '.icm/workspace/wiki/task-closeouts', root + '.json'))
      && hash(closeoutFile) === closeoutHash);
    const unchangedRoot = (await tool('kanban_show', { task_id: root })).details.result.task.status;
    check('bound-guidance-closeout-does-not-accept-root', unchangedRoot !== 'done');
    check('binding-sdk-errors-empty', errors.length === 0);
    write(path.join(evidence, 'workflow-binding.json'), { binding, binding_sha256: valueHash(binding),
      native_binding_entry_id: bindings[0].id, native_session_file: manager.getSessionFile(),
      spec: { path: specFile, sha256: hash(specFile) }, plan: { path: planFile, sha256: hash(planFile) },
      receipt: { path: receiptFile, sha256: hash(receiptFile), run_id: receipt.run_id },
      closeout: { path: closeoutFile, sha256: closeoutHash, authority: prepared.authority },
      root_status: unchangedRoot, wrong_card_refused: true,
      scope: 'Actual Pi nested parent-tool hooks, native journal, Hermes board and supervisor action/predicate/receipt/closeout. Synthetic SSE and explicit memory observation; no real inference, independent Done acceptance or deployment claim.' });
  } else {
  const afterReturn = await session.extensionRunner.emitToolCall({ type: 'tool_call', toolCallId: 'completed-child-admission', toolName: 'workflow_step', input: request('not-executed.txt') });
  check('matching-final-result-does-not-hold-normal-work', !afterReturn?.block);
  }
  if (!['positive', 'binding'].includes(options.case)) {
  const unknown = await child('unknown');
  check('recursive-tool-not-available', unknown.isError === true && latest('pi-managed-child-result/v1').toolResults.some(result => result.isError) && !unknown.details?.calls?.some(call => call.name === 'task_agent') && payloads.filter(value => value.scenario === 'unknown').every(value => !value.payload.tools.some(tool => tool.function.name === 'task_agent')));
  await route('Resume only the same declared synthetic child after inspecting the retained unknown-tool fixture outcome.', [{ kind: 'control', summary: 'Explicit fixture resume' }], 'resume');
  const truncated = await child('length_final'), truncatedRecord = latest('pi-managed-child-result/v1');
  const truncatedFinal = truncatedRecord.messages.at(-1);
  check('native-length-final-with-text-held', truncated.isError === true && truncatedRecord.state === 'failed'
    && truncatedFinal?.stopReason === 'length'
    && truncatedFinal.content.some(item => item.type === 'text' && typeof item.text === 'string' && item.text.trim())
    && truncatedRecord.providerInputs.length === 1 && truncatedRecord.providerInputs[0].matches_expected_child_scope === true);
  check('native-length-final-no-tools-or-retry', truncatedRecord.calls.length === 0
    && payloads.filter(value => value.scenario === 'length_final').length === 1);
  await route('Resume only the original synthetic child after inspecting the retained incomplete final response.', [{ kind: 'control', summary: 'Explicit fixture resume after incomplete delivery' }], 'resume');
  for (const kind of ['model_drift', 'config_drift', 'input_drift', 'provider_override']) {
    const originalSettings = fs.readFileSync(settingsFile), originalHeaders = model.headers;
    onRequest = async () => {
      if (kind === 'provider_override') modelRuntime.registerProvider('local', { api: 'openai-completions', apiKey: '$MANAGED_CHILD_FIXTURE_KEY', baseUrl: 'http://127.0.0.1:2/v1', models: models.providers.local.models });
      if (kind === 'model_drift') model.headers = { 'x-synthetic-route': 'changed' };
      if (kind === 'config_drift') fs.appendFileSync(settingsFile, ' ');
      if (kind === 'input_drift') await session.extensionRunner.emitInput('Synthetic new owner question during child transport. It grants no extra work.', undefined, 'interactive');
    };
    const held = await child(kind); onRequest = undefined;
    if (kind === 'provider_override') modelRuntime.unregisterProvider('local');
    model.headers = originalHeaders; fs.writeFileSync(settingsFile, originalSettings);
    check(kind + '-held', held.isError === true && latest('pi-managed-child-result/v1').state !== 'returned');
    await route('Resume only the original synthetic child after inspecting this retained negative fixture outcome.', [{ kind: 'control', summary: 'Explicit fixture resume' }], 'resume');
  }
  control = new AbortController(); onRequest = async () => { control.abort(); }; const aborted = await child('abort', control.signal); onRequest = undefined;
  check('native-child-abort-held', aborted.isError === true && latest('pi-managed-child-result/v1').state !== 'returned');
  // Abort is an uncertain task result and retains the normal intake failure hold.
  check('no-automatic-replay-after-abort', (await child('positive')).isError === true);
  check('sdk-errors-empty', errors.length === 0);
  await route('Resume only the original declared fixture after the retained abort control; no automatic replay.', [{ kind: 'control', summary: 'Explicit fixture resume for owned parent-loss qualification' }], 'resume');
  }
  }
  if (!['positive', 'delivery', 'binding'].includes(options.case)) {
  manager.appendMessage({ role: 'user', content: 'Controlled native lifetime fixture under the existing captured source. No new task or scope.', timestamp: Date.now() });
  session.refreshContext();
  await session.abort(); session.dispose();
  await parentLoss();
  }
  }
} finally {
  await session.abort(); session.dispose(); globalThis.fetch = originalFetch;
  write(path.join(evidence, options.case === 'projection' ? 'projection-native-receipt.json' : options.prepared ? 'parent-loss-child-receipt.json' : 'receipt.json'), { scope: 'Actual Pi1.4 native SDK and registered parent tools, actual Hermes/supervisor; synthetic SSE and explicit memory fixture. No real provider, managed CLI or child inference claim. Parent-loss proves only its recorded owned SDK/guard fixture; in-memory children cannot resume.', source, fixture,
    runtime_manifest: { path: path.join(runtime, 'runtime-manifest.json'), sha256: hash(path.join(runtime, 'runtime-manifest.json')),
      home_pinned_sha256: config.runtime_manifest_sha256 },
    installed_source_sha256: Object.fromEntries(['adapters/pi/project-workflow/pi-kanban.ts',
      'adapters/pi/project-workflow/everyday-workflow.ts', 'adapters/pi/project-workflow/everyday_workflow.py',
      'adapters/pi/project-workflow/project_closeout.py', 'adapters/pi/project-workflow/pi_kanban.py',
      'adapters/pi/intake/request-intake-138.ts', 'adapters/pi/project-workflow/kanban-reply-projector.mjs',
      ...(['lifecycle', 'continuation'].includes(options.case) ? ['adapters/pi/project-workflow/project_lifecycle.py'] : [])]
      .map(name => [name, hash(path.join(runtime, name))])),
    source_sha256: Object.fromEntries(['adapters/pi/project-workflow/managed-child.ts', 'adapters/pi/project-workflow/pi-kanban.ts',
      'adapters/pi/project-workflow/everyday-workflow.ts', 'adapters/pi/project-workflow/everyday_workflow.py',
      'adapters/pi/project-workflow/project_closeout.py', 'adapters/pi/project-workflow/pi_kanban.py',
      'adapters/pi/project-workflow/kanban-reply-projector.mjs',
      ...(['lifecycle', 'continuation'].includes(options.case) ? ['adapters/pi/project-workflow/project_lifecycle.py'] : []),
      'adapters/pi/intake/request-intake-138.ts'].map(name => [name, hash(path.join(source, name))])),
    checks, trace, payloads, elapsed_seconds: (Date.now() - started) / 1000, actual_network_requests: 0 });
  for (const name of Object.keys(process.env)) if (!(name in originalEnv)) delete process.env[name]; Object.assign(process.env, originalEnv);
  console.log(JSON.stringify({ fixture, checks: checks.length, elapsed_seconds: (Date.now() - started) / 1000 }));
}
