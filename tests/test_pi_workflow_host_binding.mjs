/** Complete host extension with an explicit subprocess fixture; no SDK/process ownership claim. */
import assert from 'node:assert/strict';
import * as fs from 'node:fs';
import * as path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createHash } from 'node:crypto';
import { stripTypeScriptTypes } from 'node:module';
import { homedir } from 'node:os';
import vm from 'node:vm';

const source = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const root = process.argv[2], workflow = path.join(source, 'adapters/pi/project-workflow');
const file = path.join(workflow, 'everyday-workflow.ts');
const canonical = value => value && typeof value === 'object'
  ? Array.isArray(value) ? value.map(canonical) : Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])])) : value;
const hash = value => createHash('sha256').update(JSON.stringify(canonical(value))).digest('hex');
const clone = value => JSON.parse(JSON.stringify(value));
const launches = [], tools = new Map();
let mode = 'success';
const wrappedFs = { ...fs, readFileSync(name, ...args) {
  if (path.basename(String(name)) === 'everyday-runtime.json') return JSON.stringify({
    python: 'explicit-fixture-python', runtime: path.join(root, 'runtime'),
    helper_sha256: createHash('sha256').update(fs.readFileSync(path.join(workflow, 'everyday_workflow.py'))).digest('hex'),
  });
  return fs.readFileSync(name, ...args);
} };
const execFile = (_python, argv, _options, callback) => {
  const launch = { argv }; launches.push(launch);
  return { stdin: { on() {}, end() {}, write(raw) {
    launch.input = JSON.parse(raw);
    const binding = launch.input.binding;
    let host = { status: 'supplied_predicate_passed', receipt: 'retained-original-receipt',
      ...(binding ? { binding: clone(binding), binding_sha256: hash(binding) } : {}) };
    if (mode === 'missing') delete host.binding;
    if (mode === 'wrong') host.binding.card_id = 'different-card';
    if (mode === 'hash') host.binding_sha256 = '0'.repeat(64);
    queueMicrotask(() => callback(null, JSON.stringify(host), ''));
  } } };
};
const Type = new Proxy({}, { get: () => () => ({}) });
const dependencies = { typebox: { Type }, 'node:child_process': { execFile }, 'node:fs': wrappedFs,
  'node:path': path, 'node:crypto': { createHash }, 'node:url': { fileURLToPath }, 'node:os': { homedir } };
const context = vm.createContext({ Buffer, process, console, setTimeout, clearTimeout });
const module = new vm.SourceTextModule(stripTypeScriptTypes(fs.readFileSync(file, 'utf8')),
  { context, initializeImportMeta(meta) { meta.url = pathToFileURL(file).href; } });
await module.link(name => {
  const values = dependencies[name]; assert.ok(values, name);
  return new vm.SyntheticModule(Object.keys(values), function () {
    for (const [key, value] of Object.entries(values)) this.setExport(key, value);
  }, { context });
});
await module.evaluate();
module.namespace.default({ on() {}, registerTool(tool) { tools.set(tool.name, tool); } });
const tool = tools.get('workflow_step');
const params = { objective: 'Original operation', cwd: root, action: ['action'], verify: ['check'], outputs: ['result.txt'] };
const definition = { title: 'Original task', body: 'Original criteria — café', completion_contract: 'local-only', parents: [] };
const binding = { schema: 'pi-workflow-binding/v1', session_id: 'session-a', tool_call_id: 'call-a', tool_name: 'workflow_step',
  project_root: root, project_id: 'project-a', board_id: 'board-a', task_id: 'task-alias', card_id: 'card-a',
  task_definition: definition, task_definition_sha256: hash(definition), request_sha256: hash(params) };
const selection = { type: 'custom', customType: 'pi-kanban-selection/v1', data: {
  project: { root, projectId: 'project-a', boardId: 'board-a' }, task: { taskId: 'task-alias', cardId: 'card-a' }, boardAdmissionFailed: false } };
const admitted = { type: 'custom', customType: 'pi-workflow-binding/v1', data: binding };
const native = (branch, session = 'session-a') => ({ sessionManager: { getBranch: () => branch, getSessionId: () => session } });
const execute = (ctx, input = params, id = 'call-a', signal) => tool.execute(id, input, signal, undefined, ctx);
let checks = 0;
async function held(ctx, input = params, id = 'call-a') {
  const before = launches.length, result = await execute(ctx, input, id);
  assert.equal(result.isError, true); assert.equal(launches.length, before); checks++;
}

await held(undefined);
await held({ sessionManager: { getBranch: () => null, getSessionId: () => 'session-a' } });
await held(native([selection]));
await held(native([selection, admitted, admitted]));
await held(native([selection, admitted], 'other-session'));
await held(native([selection, admitted]), { ...params, objective: 'Changed objective' });
await held(native([selection, admitted]), params, 'wrong-call');
await held(native([selection]), { ...params, binding, _host_binding: binding });
for (const key of ['root', 'projectId', 'boardId']) {
  const changed = clone(selection); changed.data.project[key] = 'changed'; await held(native([changed, admitted]));
}
for (const key of ['taskId', 'cardId']) {
  const changed = clone(selection); changed.data.task[key] = 'changed'; await held(native([changed, admitted]));
}
const failed = clone(selection); failed.data.boardAdmissionFailed = true; await held(native([failed, admitted]));
const cleared = clone(selection); cleared.data.project = null; cleared.data.task = null; await held(native([cleared]));
let result = await execute(native([selection, admitted]));
assert.equal(result.isError, false);
assert.deepEqual(launches.at(-1).input, { request: params, binding });
assert.ok(launches.at(-1).argv.includes('--native-workflow-request')); checks++;
assert.equal(result.details.host.binding_sha256, hash(binding));
assert.equal(result.details.host.binding.card_id, 'card-a');
const inherited = clone(admitted); inherited.data.session_id = 'previous-native-session';
await held(native([inherited]));
result = await execute(native([selection, inherited, admitted]));
assert.equal(result.isError, false);
assert.equal(launches.at(-1).input.binding.session_id, 'session-a'); checks++;
for (mode of ['missing', 'wrong', 'hash']) {
  result = await execute(native([selection, admitted]));
  assert.equal(result.isError, true);
  assert.equal(result.details.host.receipt, 'retained-original-receipt');
  assert.match(result.details.host.binding_error, /never replay/); checks++;
}
mode = 'success';
const lifecycleInput = { ...params, acceptance_criteria: ['bytes'] };
const lifecycleBinding = { ...clone(binding), request_sha256: hash(lifecycleInput), lifecycle: {
  schema: 'pi-workflow-lifecycle/v1', baseline_sha256: 'b'.repeat(64), native_run_id: 7,
  phase: 'implementation', implementation_run_id: null, criterion_revisions: { bytes: 'c'.repeat(64) },
} };
const lifecycleEntry = { ...clone(admitted), data: lifecycleBinding };
result = await execute(native([selection, lifecycleEntry]), lifecycleInput);
assert.equal(result.isError, false);
assert.deepEqual(launches.at(-1).input.binding.lifecycle, lifecycleBinding.lifecycle); checks++;
for (const fault of ['run', 'phase', 'review', 'criteria', 'revision']) {
  const entry = clone(lifecycleEntry);
  if (fault === 'run') entry.data.lifecycle.native_run_id = 0;
  if (fault === 'phase') entry.data.lifecycle.phase = 'done';
  if (fault === 'review') entry.data.lifecycle.phase = 'review';
  if (fault === 'criteria') entry.data.lifecycle.criterion_revisions = { other: 'c'.repeat(64) };
  if (fault === 'revision') entry.data.lifecycle.criterion_revisions.bytes = 'not-a-hash';
  await held(native([selection, entry]), lifecycleInput);
}
const unboundCriteria = { ...clone(admitted), data: { ...binding, request_sha256: hash(lifecycleInput) } };
await held(native([selection, unboundCriteria]), lifecycleInput);
result = await execute(native([]));
assert.equal(result.isError, false); assert.deepEqual(launches.at(-1).input, params);
assert.ok(!launches.at(-1).argv.includes('--native-workflow-request')); checks++;
const abort = new AbortController(); abort.abort();
const before = launches.length;
assert.equal((await execute(native([selection, admitted]), params, 'call-a', abort.signal)).details.ok, false);
assert.equal(launches.length, before); checks++;
console.log(JSON.stringify({ checks, passed: true, subprocess_fixture: true, native_sdk: false }));
