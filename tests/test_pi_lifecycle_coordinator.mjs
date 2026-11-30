/** Complete coordinator, explicit SDK/board fixtures; no native host or model claim. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import * as fs from 'node:fs';
import { stripTypeScriptTypes } from 'node:module';
import * as os from 'node:os';
import * as path from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';

const source = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temporary = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pi-lifecycle-coordinator-')));
const adapter = path.join(temporary, 'explicit-board-fixture.py');
fs.writeFileSync(adapter, '# Local mock transport; this file is never executed.\n');
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const ordered = value => Array.isArray(value) ? value.map(ordered) : value && typeof value === 'object'
  ? Object.fromEntries(Object.keys(value).sort().map(key => [key, ordered(value[key])])) : value;
const hash = value => sha(JSON.stringify(ordered(value)));
const clone = value => JSON.parse(JSON.stringify(value));
const extension = stripTypeScriptTypes(fs.readFileSync(path.join(source, 'adapters/pi/project-workflow/pi-kanban.ts'), 'utf8'));
const { projectKanbanReply } = await import('../adapters/pi/project-workflow/kanban-reply-projector.mjs');
const checks = [];
let fixtures = 0;
Object.assign(process.env, {
  PI_PROJECT_KANBAN_PYTHON: process.env.PI_EXECUTION_TEST_PYTHON,
  PI_PROJECT_KANBAN_ADAPTER: adapter,
  PI_PROJECT_KANBAN_ADAPTER_SHA256: sha(fs.readFileSync(adapter)),
});

async function fixture() {
  const roots = { a: path.join(temporary, 'project-a-' + ++fixtures), b: path.join(temporary, 'project-b-' + fixtures) };
  const projects = new Map(Object.entries(roots).map(([key, root]) => [root,
    { project_root: root, identity: { project_id: 'project-' + key, board_id: 'board-' + key } }]));
  const tasks = new Map();
  const makeTask = (root, id, additions = {}) => {
    const task = { id, title: 'Original ' + id, body: 'Deliver the original result; preserve naïve café evidence.',
      completion_contract: 'local-only', tenant: projects.get(root).identity.board_id, status: 'ready', parents: [], ...additions };
    tasks.set(root + ':' + id, task); return task;
  };
  makeTask(roots.a, 'card-a'); makeTask(roots.a, 'card-b'); makeTask(roots.b, 'card-a');
  const requests = [], branch = [], hooks = new Map(), tools = new Map(), failures = new Set();
  let sessionId = 'actual-session-a', sequence = 0, once;
  const spawn = (_python, argv) => {
    const child = new EventEmitter();
    child.stdout = new EventEmitter(); child.stderr = new EventEmitter(); child.stdin = new EventEmitter();
    child.kill = () => {};
    child.stdin.end = raw => queueMicrotask(async () => {
      const envelope = JSON.parse(raw), request = envelope.request ?? envelope;
      requests.push({ ...clone(request), native_host: envelope.host ? clone(envelope.host) : null, argv });
      try {
        if (failures.has(request.action)) throw new Error('Explicit ' + request.action + ' fixture failure');
        const project = projects.get(request.project_root);
        assert.ok(project, 'Requests must retain an admitted original project');
        let result = {};
        if (request.action === 'project_admit') result = clone(project);
        if (request.action === 'show') {
          const stored = tasks.get(request.project_root + ':' + request.task_id);
          assert.ok(stored, 'The original card must exist');
          const { parents, lifecycle, ...task } = clone(stored); result = { task, parents, ...(lifecycle === undefined ? {} : { lifecycle }) };
        }
        if (request.action === 'consultation_admit') result = { task: { id: request.card_id } };
        if (once?.matches(request)) { const action = once.action; once = undefined; await action(request); }
        child.stdout.emit('data', Buffer.from(JSON.stringify({ schema: 'pi-kanban-result/v1', ok: true, result })));
        child.emit('close', 0);
      } catch (error) {
        child.stdout.emit('data', Buffer.from(JSON.stringify({ schema: 'pi-kanban-result/v1', ok: false, error: String(error) })));
        child.emit('close', 1);
      }
    });
    return child;
  };
  const type = new Proxy({}, { get: () => () => ({}) });
  const dependencies = {
    typebox: { Type: type }, 'node:child_process': { spawn }, 'node:crypto': { createHash },
    'node:fs': fs, 'node:path': path,
    '../intake/request-intake-138.ts': { registerRequestIntake() { return {}; } },
    '../context/project-context.ts': { registerProjectContext() { return {}; } },
    './kanban-reply-projector.mjs': { projectKanbanReply },
  };
  const context = vm.createContext({ Buffer, process, setTimeout, clearTimeout, structuredClone });
  const module = new vm.SourceTextModule(extension, { context });
  await module.link(name => {
    const exports = dependencies[name]; assert.ok(exports, 'Unexpected import ' + name);
    return new vm.SyntheticModule(Object.keys(exports), function () {
      for (const [key, value] of Object.entries(exports)) this.setExport(key, value);
    }, { context });
  });
  await module.evaluate();
  const pi = {
    on(name, hook) { if (!hooks.has(name)) hooks.set(name, []); hooks.get(name).push(hook); },
    registerTool(tool) { tools.set(tool.name, tool); },
    appendEntry(customType, data) { branch.push({ id: 'entry-' + branch.length, type: 'custom', customType, data: clone(data) }); },
  };
  module.namespace.default(pi);
  const ctx = { sessionManager: { getSessionId: () => sessionId, getBranch: () => branch }, ui: { notify() {} } };
  const fire = async (name, event) => {
    let result;
    for (const hook of hooks.get(name) ?? []) result = await hook(event, ctx) ?? result;
    return result;
  };
  const invoke = async (name, input) => {
    const result = await tools.get(name).execute('navigation-' + (++sequence), input, undefined, undefined, ctx);
    assert.notEqual(result.isError, true, JSON.stringify(result)); return result;
  };
  const discover = async () => {
    await fire('tool_result', { toolName: 'agent_capabilities', details: { ok: true, snapshot: {} } });
    await fire('tool_result', { toolName: 'system_tool_query', details: { ok: true, results: [] } });
    await fire('tool_result', { toolName: 'validated_memory_query', details: { schema: 'validated-memory-query/v1', results: [] } });
    await fire('tool_result', { toolName: 'project_knowledge_query', details: { ok: true } });
  };
  const select = id => invoke('kanban_select', { task_id: id });
  const admit = async (root = roots.a, id = 'card-a') => {
    await invoke('project_admit', { project_root: root }); await select(id); await discover();
  };
  const call = (name = 'workflow_step') => ({ toolName: name, toolCallId: 'operation-' + (++sequence),
    input: { objective: 'Deliver original output', cwd: roots.a, action: ['fixture-action'],
      verify: ['fixture-predicate'], outputs: ['result.txt'] } });
  const binding = event => branch.find(entry => entry.customType === 'pi-workflow-binding/v1'
    && entry.data.tool_call_id === event.toolCallId)?.data;
  const returned = event => {
    const original = binding(event);
    const host = { status: 'supplied_predicate_passed', run_id: 'a'.repeat(32),
      receipt: path.join(roots.a, '.pi-workflow', 'step-fixture', 'receipt.json'),
      ...(original ? { binding: clone(original), binding_sha256: hash(original) } : {}) };
    return { ...clone(event), content: [{ type: 'text', text: 'ORIGINAL HOST RESULT' }],
      structuredContent: { original: 'complete structured host evidence' },
      isError: false, details: { ok: true, host, unrelated: { retained: 'evidence' } } };
  };
  await admit();
  return { roots, projects, tasks, requests, branch, failures, makeTask, fire, invoke, discover, select, admit, call, binding, returned, tools, ctx,
    setSession(value) { sessionId = value; }, onRequest(matches, action) { once = { matches, action }; } };
}
async function check(name, run) { await run(); checks.push(name); }
function held(f, original, actual) {
  assert.equal(actual?.isError, true);
  assert.equal(actual.details.project_audit.status, 'held');
  assert.deepEqual(clone(actual.details.host), clone(original.details.host), 'Original host evidence must remain intact');
  assert.deepEqual(clone(actual.details.unrelated), clone(original.details.unrelated));
  assert.deepEqual(clone(actual.content[0]), clone(original.content[0]));
  assert.deepEqual(clone(actual.structuredContent), clone(original.structuredContent));
  assert.ok(f.branch.some(entry => entry.customType === 'pi-project-execution-audit/v1'
    && entry.data.tool_call_id === original.toolCallId && entry.data.status === 'held'));
}
const comments = f => f.requests.filter(request => request.action === 'comment');

const snapshot = () => ({ status: 'bound', baseline_sha256: 'b'.repeat(64),
  native_run_id: 7, phase: 'implementation', implementation_run_id: null,
  actor_session_id: 'actual-session-a', criterion_revisions: { bytes: 'c'.repeat(64), boundary: 'd'.repeat(64) } });
async function boundFixture() {
  const f = await fixture(), task = f.tasks.get(f.roots.a + ':card-a');
  Object.assign(task, { status: 'running', current_run_id: 7, claim_lock: 'pi:actual-session-a',
    claim_expires: Math.floor(Date.now() / 1000) + 3600, lifecycle: snapshot() });
  return { ...f, task };
}
function actualSource(f, changes = {}) {
  const source = { id: 'owner-source', session: 'actual-session-a', text: 'Produce the original output and independently review its boundary.',
    source: 'interactive', at: Date.now(), images: 0, project: { root: f.roots.a, projectId: 'project-a', boardId: 'board-a' }, ...changes };
  source.sha256 = sha(JSON.stringify(source.text));
  const entry = { type: 'custom', id: 'native-owner-entry', customType: 'pi-request-capture/v1', data: source };
  f.branch.push(entry, { type: 'custom', id: 'native-route-entry', customType: 'pi-request-routed/v1', data: {
    id: source.id, bound: [{ kind: 'task', summary: 'Original scope', task_id: 'card-a' }],
    work: [{ root: f.roots.a, task: 'card-a', source: source.id }], cancel_task_ids: [], control: 'preserve' } });
  Object.assign(f.tasks.get(f.roots.a + ':card-a'), { session_id: source.session,
    body: `Pi request ${source.session}/${source.id}/0\nSource SHA256: ${source.sha256}\nDisposition: task\nOriginal scope` });
  return entry;
}
const bindInput = { task_id: 'card-a', source_id: 'owner-source', goal: 'Produce the original requested output.',
  criteria: [{ id: 'bytes', requirement: 'The saved bytes equal the declared result.' }], reopen_trigger: 'Reopen if original output changes.' };
async function direct(f, name, input, ctx = f.ctx) {
  return f.tools.get(name).execute('actual-native-tool', clone(input), undefined, undefined, ctx);
}
async function refused(f, event) {
  assert.equal((await f.fire('tool_call', event))?.block, true);
  assert.equal(f.binding(event), undefined);
}

try {
  await check('original native capture binds through host envelope', async () => {
    const f = await fixture(); const capture = actualSource(f);
    assert.notEqual((await direct(f, 'kanban_lifecycle_bind', bindInput)).isError, true);
    const request = f.requests.find(item => item.action === 'lifecycle_bind');
    assert.ok(request.argv.includes('--native-project-request'));
    assert.equal(request.native_host.session_id, 'actual-session-a');
    assert.equal(request.native_host.tool_call_id, 'actual-native-tool');
    assert.equal(request.native_host.source.entry_id, capture.id);
    assert.equal(request.native_host.source.sha256, sha(JSON.stringify(capture.data.text)));
    assert.equal(request.native_host.source.project.root, f.roots.a);
    assert.equal(request.actor_session_id, undefined);
  });
  for (const source of ['historical-unverified', 'extension']) await check('non-owner capture refused: ' + source, async () => {
    const f = await fixture(); actualSource(f, { source });
    assert.equal((await direct(f, 'kanban_lifecycle_bind', bindInput)).isError, true);
    assert.ok(!f.requests.some(item => item.action === 'lifecycle_bind'));
  });
  for (const fault of ['hash', 'session', 'project', 'duplicate', 'route', 'card', 'body', 'owner'])
    await check('source/card custody refuses ' + fault, async () => {
      const f = await fixture(), entry = actualSource(f), task = f.tasks.get(f.roots.a + ':card-a');
      if (fault === 'hash') entry.data.sha256 = '0'.repeat(64);
      if (fault === 'session') entry.data.session = 'foreign-session';
      if (fault === 'project') entry.data.project = null;
      if (fault === 'duplicate') f.branch.push(clone(entry));
      if (fault === 'route') f.branch.at(-1).data.work = [];
      if (fault === 'card') f.branch.at(-1).data.bound[0].task_id = 'card-b';
      if (fault === 'body') task.body = 'No original native marker';
      if (fault === 'owner') task.session_id = 'foreign-session';
      assert.equal((await direct(f, 'kanban_lifecycle_bind', bindInput)).isError, true);
      assert.ok(!f.requests.some(item => item.action === 'lifecycle_bind'));
    });
  await check('source selection race refuses before mutation', async () => {
    const f = await fixture(); actualSource(f);
    f.onRequest(r => r.action === 'show', async () => { await f.select('card-b'); });
    assert.equal((await direct(f, 'kanban_lifecycle_bind', bindInput)).isError, true);
    assert.ok(!f.requests.some(item => item.action === 'lifecycle_bind'));
  });
  await check('criteria input cannot drift during source admission', async () => {
    const f = await fixture(), input = clone(bindInput); actualSource(f);
    f.onRequest(r => r.action === 'show', () => { input.criteria[0].requirement = 'A weakened replacement'; });
    const result = await f.tools.get('kanban_lifecycle_bind').execute('actual-bind', input, undefined, undefined, f.ctx);
    assert.equal(result.isError, true);
    assert.ok(!f.requests.some(item => item.action === 'lifecycle_bind'));
  });
  await check('creation and transition actor come from actual host', async () => {
    const f = await fixture();
    await direct(f, 'kanban_create', { title: 'Host-created' });
    const creation = f.requests.find(r => r.action === 'create');
    assert.equal(creation.session_id, 'actual-session-a');
    assert.equal(creation.native_host.session_id, 'actual-session-a');
    assert.equal((await direct(f, 'kanban_create', { title: 'Spoof', session_id: 'foreign' })).isError, true);
    await direct(f, 'kanban_move', { task_id: 'card-a', transition: 'claim_review' });
    assert.equal(f.requests.at(-1).native_host.session_id, 'actual-session-a');
  });
  await check('workflow binds only declared criterion revisions to actual claim', async () => {
    const f = await boundFixture(), event = f.call(); event.input.acceptance_criteria = ['bytes'];
    assert.equal(await f.fire('tool_call', event), undefined);
    assert.deepEqual(f.binding(event).lifecycle, { schema: 'pi-workflow-lifecycle/v1', baseline_sha256: 'b'.repeat(64),
      native_run_id: 7, phase: 'implementation', implementation_run_id: null, criterion_revisions: { bytes: 'c'.repeat(64) } });
  });
  await check('intermediate work binds run without claiming a criterion', async () => {
    const f = await boundFixture(), event = f.call();
    assert.equal(await f.fire('tool_call', event), undefined);
    assert.deepEqual(f.binding(event).lifecycle.criterion_revisions, {});
  });
  for (const tool of ['run_step', 'run_ledger', 'task_agent']) await check('unbound alternate execution held: ' + tool, async () => {
    const f = await boundFixture(); await refused(f, f.call(tool));
  });
  for (const bad of [['unknown'], ['bytes', 'bytes'], [''], [1], null]) await check('invalid criterion subset refused: ' + JSON.stringify(bad), async () => {
    const f = await boundFixture(), event = f.call(); event.input.acceptance_criteria = bad; await refused(f, event);
  });
  for (const fault of ['held', 'actor', 'expired', 'run', 'lock', 'phase', 'review-run', 'revision'])
    await check('live lifecycle guard refuses ' + fault, async () => {
      const f = await boundFixture(), live = f.task.lifecycle;
      if (fault === 'held') f.task.lifecycle = { status: 'held', reason: 'Body changed' };
      if (fault === 'actor') live.actor_session_id = 'other';
      if (fault === 'expired') f.task.claim_expires = Date.now() / 1000 - 1;
      if (fault === 'run') f.task.current_run_id = 8;
      if (fault === 'lock') f.task.claim_lock = 'pi:other';
      if (fault === 'phase') live.phase = 'done';
      if (fault === 'review-run') live.phase = 'review';
      if (fault === 'revision') live.criterion_revisions.bytes = 'unverified';
      await refused(f, f.call());
    });
  await check('native claim drift during prerequisite wait is refused', async () => {
    const f = await boundFixture(); f.makeTask(f.roots.a, 'parent', { status: 'done' }); f.task.parents = ['parent'];
    f.onRequest(r => r.task_id === 'parent', () => { f.task.lifecycle.native_run_id = 8; f.task.current_run_id = 8; });
    await refused(f, f.call());
  });
  await check('operation exceeding native claim window is refused before execution', async () => {
    const f = await boundFixture(), event = f.call(); event.input.action_timeout_seconds = 3600;
    await refused(f, event);
  });
  await check('subdirectory workflow receipt retains original project observation', async () => {
    const f = await boundFixture(), event = f.call(); event.input.cwd = path.join(f.roots.a, 'subdir');
    event.input.acceptance_criteria = ['bytes'];
    assert.equal(await f.fire('tool_call', event), undefined);
    const returned = f.returned(event); returned.details.host.receipt = path.join(event.input.cwd, '.pi-workflow', 'step-fixture', 'receipt.json');
    fs.mkdirSync(path.dirname(returned.details.host.receipt), { recursive: true }); fs.writeFileSync(returned.details.host.receipt, 'subdir receipt');
    assert.equal(await f.fire('tool_result', returned), undefined);
    assert.equal(f.requests.find(r => r.action === 'lifecycle_observe').receipt_path, returned.details.host.receipt);
  });
  await check('actual success persists observation with original native call and receipt hash', async () => {
    const f = await boundFixture(), event = f.call(); event.input.acceptance_criteria = ['bytes'];
    assert.equal(await f.fire('tool_call', event), undefined);
    const returned = f.returned(event), file = returned.details.host.receipt;
    fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, 'retained actual host fixture receipt');
    assert.equal(await f.fire('tool_result', returned), undefined);
    const observation = f.requests.find(r => r.action === 'lifecycle_observe');
    assert.equal(observation.native_host.session_id, 'actual-session-a');
    assert.equal(observation.native_host.tool_call_id, event.toolCallId);
    assert.equal(observation.receipt_sha256, sha(fs.readFileSync(file)));
    assert.deepEqual(observation.binding, f.binding(event));
  });
  for (const fault of ['revision', 'run', 'expiry', 'observer']) await check('result drift preserves original evidence: ' + fault, async () => {
    const f = await boundFixture(), event = f.call(); event.input.acceptance_criteria = ['bytes'];
    assert.equal(await f.fire('tool_call', event), undefined);
    const returned = f.returned(event), file = returned.details.host.receipt;
    fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, 'retained fixture receipt');
    if (fault === 'revision') f.task.lifecycle.criterion_revisions.bytes = 'e'.repeat(64);
    if (fault === 'run') f.task.current_run_id = 8;
    if (fault === 'expiry') f.task.claim_expires = 1;
    if (fault === 'observer') f.failures.add('lifecycle_observe');
    held(f, returned, await f.fire('tool_result', returned));
    assert.equal(comments(f).length, 0);
    assert.equal(f.branch.filter(e => e.customType === 'pi-kanban-selection/v1').at(-1).data.boardAdmissionFailed, true);
  });
  await check('failed action cannot create successful lifecycle observation', async () => {
    const f = await boundFixture(), event = f.call(); await f.fire('tool_call', event);
    const returned = f.returned(event); returned.isError = true; returned.details.ok = false;
    assert.equal(await f.fire('tool_result', returned), undefined);
    assert.ok(!f.requests.some(r => r.action === 'lifecycle_observe'));
  });
  console.log(JSON.stringify({ success: true, checks, count: checks.length, scope: 'Complete coordinator with explicit transport/session fixtures; no native backend or semantic outcome claim.' }));
} finally { fs.rmSync(temporary, { recursive: true, force: true }); }

