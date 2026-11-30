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
const temporary = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pi-execution-binding-')));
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
Object.assign(process.env, {
  PI_PROJECT_KANBAN_PYTHON: process.env.PI_EXECUTION_TEST_PYTHON,
  PI_PROJECT_KANBAN_ADAPTER: adapter,
  PI_PROJECT_KANBAN_ADAPTER_SHA256: sha(fs.readFileSync(adapter)),
});

async function fixture() {
  const roots = { a: path.join(temporary, 'project-a'), b: path.join(temporary, 'project-b') };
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
  const spawn = () => {
    const child = new EventEmitter();
    child.stdout = new EventEmitter(); child.stderr = new EventEmitter(); child.stdin = new EventEmitter();
    child.kill = () => {};
    child.stdin.end = raw => queueMicrotask(async () => {
      const request = JSON.parse(raw); requests.push(clone(request));
      try {
        if (failures.has(request.action)) throw new Error('Explicit ' + request.action + ' fixture failure');
        const project = projects.get(request.project_root);
        assert.ok(project, 'Requests must retain an admitted original project');
        let result = {};
        if (request.action === 'project_admit') result = clone(project);
        if (request.action === 'show') {
          const stored = tasks.get(request.project_root + ':' + request.task_id);
          assert.ok(stored, 'The original card must exist');
          const { parents, ...task } = clone(stored); result = { task, parents };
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
  const context = vm.createContext({ Buffer, process, setTimeout, clearTimeout });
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
    appendEntry(customType, data) { branch.push({ type: 'custom', customType, data: clone(data) }); },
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
  return { roots, projects, tasks, requests, branch, failures, makeTask, fire, invoke, discover, select, admit, call, binding, returned,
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

try {
  await check('binds exact native operation and complete original task definition', async () => {
    const f = await fixture(); f.makeTask(f.roots.a, 'parent-z', { status: 'done' }); f.makeTask(f.roots.a, 'parent-a', { status: 'archived' });
    f.tasks.get(f.roots.a + ':card-a').parents = ['parent-z', 'parent-a'];
    const event = f.call(); assert.equal(await f.fire('tool_call', event), undefined);
    const binding = f.binding(event);
    assert.deepEqual(binding.task_definition.parents, ['parent-a', 'parent-z']);
    assert.equal(binding.task_definition.body, f.tasks.get(f.roots.a + ':card-a').body);
    assert.equal(binding.task_definition_sha256, hash(binding.task_definition));
    assert.equal(binding.request_sha256, hash(event.input));
    assert.equal(binding.session_id, 'actual-session-a'); assert.equal(binding.card_id, 'card-a');
    assert.equal(await f.fire('tool_result', f.returned(event)), undefined);
    assert.match(comments(f)[0].comment, /supplied predicate passed/);
    assert.equal(f.requests.filter(request => request.action === 'knowledge_build').length, 1);
  });
  await check('retains native null body instead of inventing a definition of done', async () => {
    const f = await fixture(); f.tasks.get(f.roots.a + ':card-a').body = null;
    const event = f.call(); assert.equal(await f.fire('tool_call', event), undefined);
    assert.equal(f.binding(event).task_definition.body, null);
    assert.equal(await f.fire('tool_result', f.returned(event)), undefined);
  });
  await check('canonical observation uses lexical numeric-key order before any executor is invoked', async () => {
    const f = await fixture(), event = f.call();
    // This directly exercises only the coordinator's hashing boundary. Native
    // workflow schema validation separately rejects these unsupported inputs.
    event.input = { '2': 'two', '10': { '2': false, '10': true } };
    assert.equal(await f.fire('tool_call', event), undefined);
    assert.equal(f.binding(event).request_sha256, sha('{"10":{"10":true,"2":false},"2":"two"}'));
    assert.equal(comments(f).length, 0);
  });
  for (const invalid of [undefined, NaN, Infinity]) await check('refuses non-JSON execution observation: ' + String(invalid), async () => {
    const f = await fixture(), event = f.call(); event.input.untrusted_extra = invalid;
    assert.equal((await f.fire('tool_call', event)).block, true); assert.equal(f.binding(event), undefined);
  });
  await check('late success follows original card after selection changes', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); await f.select('card-b');
    assert.equal(await f.fire('tool_result', f.returned(event)), undefined);
    assert.deepEqual(comments(f).map(row => row.task_id), ['card-a']);
  });
  await check('late success follows original project when another board reuses the card ID', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); await f.admit(f.roots.b);
    assert.equal(await f.fire('tool_result', f.returned(event)), undefined);
    assert.equal(comments(f)[0].project_root, f.roots.a);
    assert.equal(f.requests.filter(row => row.action === 'knowledge_build')[0].project_root, f.roots.a);
  });
  await check('consultation task alias survives actual selection restoration and rediscovery', async () => {
    const f = await fixture();
    const consultation = { toolName: 'codex_plan_consult', toolCallId: 'consultation-1',
      input: { task_id: 'external-alias', card_id: 'card-a', objective: 'Same task', draft_plan: 'Original plan' } };
    assert.equal(await f.fire('tool_call', consultation), undefined);
    await f.fire('tool_result', { ...consultation, details: { ok: true, task_id: 'external-alias', request_id: 'request-1' } });
    const event = f.call(); assert.equal(await f.fire('tool_call', event), undefined);
    assert.equal(f.binding(event).task_id, 'external-alias'); assert.equal(f.binding(event).card_id, 'card-a');
    await f.fire('session_start', {}); await f.discover();
    const restored = f.call(); assert.equal(await f.fire('tool_call', restored), undefined);
    assert.equal(f.binding(restored).task_id, 'external-alias'); assert.equal(f.binding(restored).card_id, 'card-a');
  });
  for (const invalid of ['', 'x'.repeat(129), 'invalid saved alias']) await check('invalid saved task alias refuses restored admission: ' + invalid.length, async () => {
    const f = await fixture();
    const saved = f.branch.filter(entry => entry.customType === 'pi-kanban-selection/v1').at(-1);
    saved.data.task.taskId = invalid;
    await f.fire('session_start', {}); await f.discover();
    const event = f.call(); assert.equal((await f.fire('tool_call', event)).block, true);
    assert.equal(f.binding(event), undefined);
  });
  for (const invalid of [undefined, '', 'x'.repeat(257)]) await check('refuses invalid native call ID ' + String(invalid?.length), async () => {
    const f = await fixture(), event = f.call(); event.toolCallId = invalid;
    assert.equal((await f.fire('tool_call', event)).block, true); assert.equal(f.binding(event), undefined);
  });
  await check('refuses duplicate admission and duplicate delivery without a second audit', async () => {
    const f = await fixture(), event = f.call(); assert.equal(await f.fire('tool_call', event), undefined);
    assert.equal((await f.fire('tool_call', event)).block, true);
    assert.equal(f.branch.filter(entry => entry.customType === 'pi-workflow-binding/v1').length, 1);
    const original = f.returned(event); assert.equal(await f.fire('tool_result', original), undefined);
    held(f, original, await f.fire('tool_result', original)); assert.equal(comments(f).length, 1);
  });
  for (const field of ['body', 'title', 'completion_contract', 'parents']) await check('holds success when original definition changes: ' + field, async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event);
    const original = f.returned(event), task = f.tasks.get(f.roots.a + ':card-a');
    task[field] = field === 'parents' ? ['new-parent'] : 'Different current ' + field;
    held(f, original, await f.fire('tool_result', original)); assert.equal(comments(f).length, 0);
  });
  for (const kind of ['missing', 'wrong-card', 'wrong-hash']) await check('holds host binding mismatch: ' + kind, async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); const original = f.returned(event);
    if (kind === 'missing') delete original.details.host.binding;
    if (kind === 'wrong-card') { original.details.host.binding.card_id = 'card-b'; original.details.host.binding_sha256 = hash(original.details.host.binding); }
    if (kind === 'wrong-hash') original.details.host.binding_sha256 = 'b'.repeat(64);
    held(f, original, await f.fire('tool_result', original)); assert.equal(comments(f).length, 0);
  });
  await check('holds result input drift without discarding host evidence', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); const original = f.returned(event);
    original.input.outputs = ['other.txt']; held(f, original, await f.fire('tool_result', original));
    assert.equal(comments(f).length, 0);
  });
  for (const kind of ['selection', 'session', 'input', 'definition']) await check('refuses admission race: ' + kind, async () => {
    const f = await fixture(), event = f.call();
    f.onRequest(request => request.action === 'show', async () => {
      if (kind === 'selection') await f.select('card-b');
      if (kind === 'session') f.setSession('different-session');
      if (kind === 'input') event.input.action = ['changed-action'];
      if (kind === 'definition') f.tasks.get(f.roots.a + ':card-a').body = 'Changed while admission was pending';
    });
    assert.equal((await f.fire('tool_call', event)).block, true); assert.equal(f.binding(event), undefined);
  });
  await check('rereads original definition after prerequisite inspection', async () => {
    const f = await fixture(), event = f.call(); f.makeTask(f.roots.a, 'parent-a', { status: 'done' });
    f.tasks.get(f.roots.a + ':card-a').parents = ['parent-a'];
    f.onRequest(request => request.task_id === 'parent-a', () => { f.tasks.get(f.roots.a + ':card-a').body = 'New acceptance criteria'; });
    assert.equal((await f.fire('tool_call', event)).block, true); assert.equal(f.binding(event), undefined);
  });
  for (const kind of ['foreign-board', 'incomplete-definition', 'unfinished-parent']) await check('refuses invalid original card: ' + kind, async () => {
    const f = await fixture(), event = f.call(), task = f.tasks.get(f.roots.a + ':card-a');
    if (kind === 'foreign-board') task.tenant = 'different-board';
    if (kind === 'incomplete-definition') delete task.body;
    if (kind === 'unfinished-parent') { task.parents = ['parent-a']; f.makeTask(f.roots.a, 'parent-a', { status: 'running' }); }
    assert.equal((await f.fire('tool_call', event)).block, true); assert.equal(f.binding(event), undefined);
  });
  for (const action of ['comment', 'knowledge_build']) await check('preserves original result after audit failure: ' + action, async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); const original = f.returned(event);
    f.failures.add(action); held(f, original, await f.fire('tool_result', original));
    assert.equal(f.requests.filter(request => request.action === action).length, 1, 'Audit effects are never replayed');
  });
  await check('a later audit-only failure remains held after native selection restoration', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); const original = f.returned(event);
    f.failures.add('comment'); held(f, original, await f.fire('tool_result', original)); f.failures.clear();
    const selection = f.branch.filter(entry => entry.customType === 'pi-kanban-selection/v1').at(-1).data;
    assert.equal(selection.boardAdmissionFailed, true);
    await f.fire('session_start', {}); await f.discover();
    const next = f.call(); assert.equal((await f.fire('tool_call', next)).block, true);
    assert.equal(f.binding(next), undefined, 'Restoring navigation cannot erase a retained audit failure');
  });
  await check('failure stays attached to original card after selection changes', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); await f.select('card-b');
    const original = f.returned(event); original.isError = true; original.details.ok = false; original.details.host.status = 'failed';
    assert.equal(await f.fire('tool_result', original), undefined);
    assert.equal(comments(f)[0].task_id, 'card-a'); assert.match(comments(f)[0].comment, /failed/);
    assert.equal(f.requests.filter(row => row.action === 'knowledge_build').length, 0);
  });
  await check('a different native session cannot attribute the original result', async () => {
    const f = await fixture(), event = f.call(); await f.fire('tool_call', event); const original = f.returned(event);
    f.setSession('different-session'); held(f, original, await f.fire('tool_result', original));
    assert.equal(comments(f).length, 0);
  });
  for (const name of ['run_step', 'run_ledger', 'task_agent']) await check('original attribution also covers ' + name, async () => {
    const f = await fixture(), event = f.call(name); assert.equal(await f.fire('tool_call', event), undefined);
    assert.equal(f.binding(event), undefined); await f.admit(f.roots.b);
    assert.equal(await f.fire('tool_result', f.returned(event)), undefined);
    assert.equal(comments(f)[0].project_root, f.roots.a); assert.equal(comments(f)[0].task_id, 'card-a');
  });
  process.stdout.write(JSON.stringify({ schema: 'pi-execution-binding-fixture/v1', success: true,
    checks, count: checks.length, scope: 'Complete TS coordinator with explicit SDK/board fixtures; no native transport, model or action execution.' }) + '\n');
} finally {
  fs.rmSync(temporary, { recursive: true, force: true });
}
