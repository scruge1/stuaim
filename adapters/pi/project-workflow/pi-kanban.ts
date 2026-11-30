import type { ExtensionAPI } from '@earendil-works/pi-coding-agent';
import { Type } from 'typebox';
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync, realpathSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, relative } from 'node:path';
import { registerRequestIntake } from '../intake/request-intake-138.ts';
import { registerProjectContext } from '../context/project-context.ts';
import { projectKanbanReply } from './kanban-reply-projector.mjs';

function requiredEnvironment(name: string): string {
  const value = process.env[name]?.trim();
  if (!value) throw new Error(`${name} is required`);
  return value;
}

const PYTHON = requiredEnvironment('PI_PROJECT_KANBAN_PYTHON');
const ADAPTER = requiredEnvironment('PI_PROJECT_KANBAN_ADAPTER');
const ADAPTER_SHA256 = requiredEnvironment('PI_PROJECT_KANBAN_ADAPTER_SHA256');
const MAX_OUTPUT = 1024 * 1024;
const EXECUTION_TOOLS = new Set(['workflow_step', 'run_step', 'run_ledger', 'task_agent']);
const PHASE_ENDS = new Set(['handoff', 'request_review', 'request_changes', 'complete']);
const RARE_PROJECT_TOOLS = [
  'kanban_hierarchy', 'kanban_decompose', 'project_knowledge_rebuild',
  'project_closeout_prepare', 'project_skill_candidate_compile', 'project_memory_candidate_prepare',
  'kanban_list', 'kanban_show', 'kanban_create', 'kanban_comment',
  'kanban_lifecycle_bind', 'kanban_plan_change',
] as const;

type Reply = { schema: string; ok: boolean; action?: string; result?: unknown; limits?: string[]; error?: string };
type TaskDefinition = { title: string; body: string | null; completion_contract: string | null; parents: string[] };
type NativeHost = { session_id: string; tool_call_id: string; source?: Record<string, unknown>; settlement?: Record<string, unknown> };
type WorkflowLifecycle = {
  schema: 'pi-workflow-lifecycle/v1'; baseline_sha256: string; native_run_id: number;
  phase: 'implementation' | 'review'; implementation_run_id: number | null;
  criterion_revisions: Record<string, string>;
};
type WorkflowBinding = {
  schema: 'pi-workflow-binding/v1'; session_id: string; tool_call_id: string; tool_name: 'workflow_step';
  project_root: string; project_id: string; board_id: string; task_id: string; card_id: string;
  task_definition: TaskDefinition; task_definition_sha256: string; request_sha256: string;
  lifecycle?: WorkflowLifecycle;
};
function canonical(value: any): string {
  if (value === null || typeof value === 'string' || typeof value === 'boolean') return JSON.stringify(value);
  if (typeof value === 'number' && Number.isFinite(value)) return JSON.stringify(value);
  if (Array.isArray(value)) return '[' + Array.from(value, item => canonical(item)).join(',') + ']';
  if (value && typeof value === 'object') return '{' + Object.keys(value).sort()
    .map(key => JSON.stringify(key) + ':' + canonical(value[key])).join(',') + '}';
  throw new Error('Native execution evidence must be finite JSON');
}
function valueHash(value: any): string {
  return createHash('sha256').update(canonical(value)).digest('hex');
}
function nativeHost(id: string, ctx: any, source?: Record<string, unknown>): NativeHost {
  const session = ctx?.sessionManager?.getSessionId?.();
  if (typeof session !== 'string' || !session || session.length > 128
      || typeof id !== 'string' || !id || id.length > 256)
    throw new Error('Actual native session and tool call identity are required');
  return { session_id: session, tool_call_id: id, ...(source ? { source } : {}) };
}
function claimBudget(input: any): number {
  const action = input.action_timeout_seconds === undefined ? 585 : input.action_timeout_seconds;
  const check = input.check_timeout_seconds === undefined ? 45 : input.check_timeout_seconds;
  if (![action, check].every(value => Number.isSafeInteger(value) && value >= 1 && value <= 86385))
    throw new Error('Workflow action/check budgets must be whole seconds in 1..86385');
  return (action + 15) + 2 * (check + 15) + 60 + 5;
}
function workflowLifecycle(shown: any, session: string, criteria: any, budget?: number): WorkflowLifecycle | undefined {
  const selected = criteria === undefined ? [] : criteria;
  if (!Array.isArray(selected) || selected.length > 20 || new Set(selected).size !== selected.length
      || selected.some((id: any) => typeof id !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(id)))
    throw new Error('acceptance_criteria must contain unique criterion IDs');
  if (shown?.lifecycle === undefined || shown?.lifecycle === null) {
    if (criteria !== undefined) throw new Error('Bind the task lifecycle before naming acceptance criteria');
    return;
  }
  const live = shown.lifecycle, task = shown.task, revisions = live.criterion_revisions;
  if (live.status !== 'bound' || !/^[a-f0-9]{64}$/.test(live.baseline_sha256 ?? '')
      || !Number.isSafeInteger(live.native_run_id) || live.native_run_id < 1
      || !['implementation', 'review'].includes(live.phase)
      || (live.phase === 'implementation' ? live.implementation_run_id !== null
        : !Number.isSafeInteger(live.implementation_run_id) || live.implementation_run_id < 1
          || live.implementation_run_id === live.native_run_id)
      || live.actor_session_id !== session || task?.status !== 'running'
      || task.current_run_id !== live.native_run_id || task.claim_lock !== 'pi:' + session
      || !Number.isFinite(task.claim_expires) || task.claim_expires <= Date.now() / 1000
      || !revisions || typeof revisions !== 'object' || Array.isArray(revisions)
      || Object.entries(revisions).some(([id, revision]) => !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(id)
        || typeof revision !== 'string' || !/^[a-f0-9]{64}$/.test(revision))
      || selected.some((id: string) => !Object.prototype.hasOwnProperty.call(revisions, id)))
    throw new Error('The lifecycle baseline or this session’s current native claim is held, expired or changed');
  if (budget !== undefined && task.claim_expires - Date.now() / 1000 < budget)
    throw new Error('The declared workflow budgets exceed the remaining native claim. Heartbeat this claim and choose an operation that fits its window before execution');
  return { schema: 'pi-workflow-lifecycle/v1', baseline_sha256: live.baseline_sha256,
    native_run_id: live.native_run_id, phase: live.phase, implementation_run_id: live.implementation_run_id,
    criterion_revisions: Object.fromEntries([...selected].sort().map(id => [id, revisions[id]])) };
}
function taskDefinition(shown: any): TaskDefinition {
  const task = shown?.task;
  if (typeof task?.title !== 'string' || !(task.body === null || typeof task.body === 'string')
      || !(task.completion_contract === null || typeof task.completion_contract === 'string')
      || !Array.isArray(shown.parents)
      || shown.parents.some((id: any) => typeof id !== 'string' || !id)
      || new Set(shown.parents).size !== shown.parents.length)
    throw new Error('The original task definition or prerequisites are incomplete');
  return { title: task.title, body: task.body, completion_contract: task.completion_contract,
    parents: [...shown.parents].sort() };
}
const offsetSchema = () => Type.Integer({ minimum: 0, maximum: Number.MAX_SAFE_INTEGER });
const viewSchema = Type.Object({
  before_id: Type.Optional(offsetSchema()),
  comment_id: Type.Optional(offsetSchema()),
  offset: Type.Optional(offsetSchema()),
  body_offset: Type.Optional(offsetSchema()),
  items_offset: Type.Optional(offsetSchema()),
  items_limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 20 })),
  hierarchy_offset: Type.Optional(offsetSchema()),
  relation_offset: Type.Optional(offsetSchema()),
  max_bytes: Type.Optional(Type.Integer({ minimum: 1024, maximum: 12288 })),
  task_field: Type.Optional(Type.String({ minLength: 1, maxLength: 256 })),
  expected_reply_sha256: Type.Optional(Type.String({ pattern: '^[a-f0-9]{64}$' })),
}, { additionalProperties: false });

function callAdapter(request: Record<string, unknown>, signal?: AbortSignal, host?: NativeHost): Promise<Reply> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new Error('cancelled before native project operation')); return; }
    let adapterDigest: string;
    try { adapterDigest = createHash('sha256').update(readFileSync(ADAPTER)).digest('hex'); }
    catch { reject(new Error('kanban adapter is unavailable')); return; }
    if (adapterDigest !== ADAPTER_SHA256) { reject(new Error('kanban adapter byte drift')); return; }
    const child = spawn(PYTHON, ['-B', ADAPTER, ...(host ? ['--native-project-request'] : [])], { stdio: ['pipe', 'pipe', 'pipe'] });
    let stdout = Buffer.alloc(0);
    let stderr = Buffer.alloc(0);
    let settled = false;
    const finish = (error?: Error, value?: Reply) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener('abort', abort);
      if (error) reject(error); else resolve(value!);
    };
    const abort = () => { child.kill('SIGKILL'); finish(new Error('cancelled')); };
    const timer = setTimeout(() => { child.kill('SIGKILL'); finish(new Error('kanban adapter timeout')); }, 10000);
    signal?.addEventListener('abort', abort, { once: true });
    child.stdout.on('data', (chunk: Buffer) => {
      stdout = Buffer.concat([stdout, chunk]);
      if (stdout.length > MAX_OUTPUT) { child.kill('SIGKILL'); finish(new Error('kanban adapter output too large')); }
    });
    child.stderr.on('data', (chunk: Buffer) => {
      stderr = Buffer.concat([stderr, chunk]);
      if (stderr.length > 8192) { child.kill('SIGKILL'); finish(new Error('kanban adapter stderr too large')); }
    });
    child.on('error', (error) => finish(error));
    child.on('close', (code) => {
      if (settled) return;
      let value: Reply;
      try { value = JSON.parse(stdout.toString('utf8')); } catch { return finish(new Error(`invalid kanban adapter response (exit ${code})`)); }
      if (code !== 0 || value?.schema !== 'pi-kanban-result/v1' || value.ok !== true) return finish(new Error(value?.error || `kanban adapter failed (exit ${code})`));
      finish(undefined, value);
    });
    child.stdin.on('error', (error) => { child.kill('SIGKILL'); finish(error); });
    child.stdin.end(JSON.stringify(host ? { request, host } : request));
  });
}

function createManagedProject(name: string, signal?: AbortSignal): Promise<Reply> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new Error('Project creation cancelled before launch')); return; }
    let python: string, helper: string;
    try {
      const home = requiredEnvironment('AGENT_HOME');
      python = requiredEnvironment('AGENT_HOME_PYTHON');
      const config = JSON.parse(readFileSync(join(home, 'home.json'), 'utf8'));
      const raw = readFileSync(join(home, 'runtime', 'runtime-manifest.json'));
      if (config?.schema !== 'agent-home/v1' || config.home !== home
          || createHash('sha256').update(raw).digest('hex') !== config.runtime_manifest_sha256)
        throw new Error('Managed home/runtime binding differs');
      helper = join(home, 'runtime', 'adapters', 'pi', 'project-workflow', 'project_create.py');
      const expected = JSON.parse(raw.toString('utf8')).files.find((item: any) => item.path === 'adapters/pi/project-workflow/project_create.py')?.sha256;
      if (!expected || createHash('sha256').update(readFileSync(helper)).digest('hex') !== expected)
        throw new Error('Managed project helper source drift');
    } catch (error) { reject(error); return; }
    const child = spawn(python, ['-s', '-B', helper, '--name=' + name], {
      stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, PI_TASK_TIMEOUT: '90', CUDA_VISIBLE_DEVICES: '' },
    });
    let out = Buffer.alloc(0), error = Buffer.alloc(0), done = false;
    const finish = (failure?: Error, value?: Reply) => {
      if (done) return;
      done = true; clearTimeout(timer); signal?.removeEventListener('abort', abort);
      child.stdin.end(); // EOF asks the existing guard to settle its descendants.
      failure ? reject(failure) : resolve(value!);
    };
    const abort = () => finish(new Error('Project creation cancelled; inspect any partial project before adoption'));
    const timer = setTimeout(() => finish(new Error('Project creation deadline; preserve and inspect any partial project')), 105000);
    signal?.addEventListener('abort', abort, { once: true });
    child.on('error', failure => finish(failure));
    child.stdout.on('data', chunk => { out = Buffer.concat([out, chunk]); if (out.length > MAX_OUTPUT) finish(new Error('Project creation result exceeds its bound')); });
    child.stderr.on('data', chunk => { error = Buffer.concat([error, chunk]); if (error.length > 8192) finish(new Error('Project creation diagnostics exceed their bound')); });
    child.on('close', code => {
      let value: Reply;
      try { value = JSON.parse(out.toString('utf8')); }
      catch { finish(new Error('Project creation returned no complete result; inspect any partial project')); return; }
      if (code !== 0 || value.schema !== 'pi-kanban-result/v1' || value.ok !== true)
        finish(new Error(value.error || 'Project creation failed; inspect any partial project'));
      else finish(undefined, value);
    });
    child.stdin.on('error', () => finish(new Error('Project creation ownership pipe failed')));
    // Retain the owner pipe through the existing lifecycle/worker guard.
  });
}

function response(value: Reply, view: Record<string, unknown> = {}) {
  // Only the model view is projected. Full controller evidence stays intact.
  return { content: [{ type: 'text' as const, text: JSON.stringify(projectKanbanReply(value, view)) }], details: value };
}

function failure(error: unknown) {
  const message = error instanceof Error ? error.message : 'unknown kanban error';
  return { content: [{ type: 'text' as const, text: `Kanban operation failed: ${message}` }], details: { ok: false, error: message }, isError: true };
}

function successfulCanonicalMemorySearch(event: any): boolean {
  // Pi preserves the full MCP result here, before model-facing output limits.
  // MemPalace can report semantic errors as JSON without setting MCP isError.
  const raw = event.structuredContent;
  if (event.isError || raw?.isError) return false;
  const blocks = raw?.content ?? event.content;
  if (!Array.isArray(blocks) || blocks.length !== 1
      || blocks[0]?.type !== 'text' || typeof blocks[0].text !== 'string') return false;
  try {
    const value = JSON.parse(blocks[0].text);
    return value !== null && typeof value === 'object' && !Array.isArray(value)
      && Array.isArray(value.results)
      && !Object.prototype.hasOwnProperty.call(value, 'error');
  } catch {
    return false;
  }
}

export default function (pi: ExtensionAPI) {
  const nativeExposure = typeof pi.getAllTools === 'function'
    && typeof pi.getActiveTools === 'function' && typeof pi.setActiveTools === 'function';
  const enableRareToolDiscovery = () => {
    if (!nativeExposure) return; // Older API surfaces retain direct definitions.
    const active = pi.getActiveTools();
    try {
      const search = pi.getAllTools().find(tool => tool.name === 'tool_search');
      if (typeof search?.reachesTools === 'function' && search.exposure !== 'hidden') {
        if (!active.includes('tool_search')) pi.setActiveTools([...active, 'tool_search']);
        if (pi.getActiveTools().includes('tool_search')) return;
      }
    } catch { /* Preserve the previous direct surface if discovery cannot be used. */ }
    pi.setActiveTools([...new Set([...active, ...RARE_PROJECT_TOOLS])]);
  };
  const pendingConsultations = new Map<string, { taskId: string; cardId?: string; objective: string; draftPlan: string }>();
  const seenExecutions = new Set<string>();
  const pendingExecutions = new Map<string, {
    session: string; tool: string; project: { root: string; projectId: string; boardId: string };
    task: { taskId: string; cardId: string }; requestHash: string; binding?: WorkflowBinding;
  }>();
  const settledExecutions = new Map<string, { binding: WorkflowBinding;
    receipt?: { tool_call_id: string; binding_sha256: string; receipt_path: string; receipt_sha256: string } }>();
  const pendingPhaseMoves = new Map<string, { session: string; project: { root: string; projectId: string; boardId: string };
    card: string; generation: number; requestHash: string; resultHash: string; original: any }>();
  const phaseBoundaries = new Map<string, { generation: number; original: any }>();
  const seenLifecycleCalls = new Set<string>();
  let lifecycleGeneration = 1;
  let lifecycleBusy: string | undefined;
  const phaseKey = (session: string, root: string, card: string) => canonical([session, root, card]);
  const clearPhaseBoundaries = () => { lifecycleGeneration++; phaseBoundaries.clear(); };
  let activeProject: { root: string; projectId: string; boardId: string } | null = null;
  let activeTask: { taskId: string; cardId: string } | null = null;
  let boardAdmissionFailed = false;
  let capabilitiesObserved = false;
  let systemToolsQueried = false;
  let memoryQueried = false;
  let knowledgeQueried = false;
  const preparing = new Set<string>();
  const prepared = new Map<string, {
    project: NonNullable<typeof activeProject>; session: string; text: string;
    stamp: string; sources: [string, string][]; observations: string[]; signal?: AbortSignal;
    capabilitySnapshot?: any;
  }>();
  const sourceDigest = (file: string | URL) => createHash('sha256').update(readFileSync(file)).digest('hex');
  const preparationStamp = () => JSON.stringify([
    ...['PI_PROJECT_KANBAN_ADAPTER', 'PI_SYSTEM_TOOL_HELPER', 'PI_SYSTEM_TOOL_DATABASE',
      'PI_VALIDATED_MEMORY_HELPER', 'PI_VALIDATED_MEMORY_POLICY', 'PI_VALIDATED_MEMORY_REGISTRY',
      'PI_MEMORY_RUNTIME_WRAPPER'].map(key => {
      const file = process.env[key]; return [key, file ?? null, file ? sourceDigest(file) : null];
    }),
    ...['./pi-kanban.ts', './agent-capabilities.ts', './system-tool-knowledge.ts', './everyday-workflow.ts', './everyday-runtime.json',
      '../memory/validated-memory-query.ts', '../context/project-context.ts'].map(file =>
      [file, sourceDigest(new URL(file, import.meta.url))]),
  ]);

  // Navigation is persisted in the native branch. It is never execution permission.
  const saveSelection = () => pi.appendEntry('pi-kanban-selection/v1', {
    project: activeProject, task: activeTask, boardAdmissionFailed,
  });
  const resetDiscovery = () => {
    capabilitiesObserved = false;
    systemToolsQueried = false;
    memoryQueried = false;
    knowledgeQueried = false;
    pendingConsultations.clear();
    prepared.clear();
  };
  const restoreSelection = async (_event: any, ctx: any) => {
    // Adding discovery never removes a tool explicitly active on a resumed branch.
    enableRareToolDiscovery();
    activeProject = null;
    activeTask = null;
    boardAdmissionFailed = false;
    resetDiscovery();
    const saved = [...ctx.sessionManager.getBranch()].reverse().find(
      (entry: any) => entry.type === 'custom' && entry.customType === 'pi-kanban-selection/v1')?.data;
    if (!saved?.project) return;
    try {
      const value = await callAdapter({ action: 'project_admit', project_root: saved.project.root });
      const result = value.result as any;
      if (result?.project_root !== saved.project.root
          || result?.identity?.project_id !== saved.project.projectId
          || result?.identity?.board_id !== saved.project.boardId) throw new Error('Saved project identity changed');
      activeProject = { root: result.project_root, projectId: result.identity.project_id,
        boardId: result.identity.board_id };
      boardAdmissionFailed = saved.boardAdmissionFailed === true;
      if (saved.task) {
        if (typeof saved.task.taskId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(saved.task.taskId)
            || typeof saved.task.cardId !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(saved.task.cardId))
          throw new Error('Saved task/card identifiers are invalid');
        const card = await callAdapter({ action: 'show', project_root: activeProject.root,
          task_id: saved.task.cardId });
        if ((card.result as any)?.task?.id !== saved.task.cardId) throw new Error('Saved task identity changed');
        activeTask = { taskId: saved.task.taskId, cardId: saved.task.cardId };
      }
    } catch {
      activeTask = null;
      boardAdmissionFailed = true;
      ctx.ui?.notify?.('Saved Kanban selection could not be validated. Admit the project and select its card again.', 'warning');
    }
  };
  pi.on('session_start', restoreSelection);
  pi.on('session_tree', restoreSelection);

  const contextDelivery = registerProjectContext(pi, { project: () => activeProject });
  pi.on('before_agent_start', (event: any) => {
    // Dynamic model context is navigation evidence, never an execution grant.
    // Pi updates this named section only when the selected project/task changes.
    const sections = event?.systemPromptOptions?.sections;
    if (!sections || typeof sections !== 'object') return;
    if (!activeProject) {
      delete sections.pi_kanban_selection;
      return;
    }
    sections.pi_kanban_selection =
      'Kanban selection persists across turns. Reuse the admitted project and current card; ' +
      'select a new card with kanban_select and never treat selection as permission or completion. ' +
      'Inspect current project sources and independent verifier receipts before changing files. ' +
      'For a lifecycle-bound card, claim its implementation or review run through kanban_move before workflow_step; ' +
      'use acceptance_criteria only for the criteria actually checked by that step (omit or use [] for intermediate work). ' +
      'Use kanban_lifecycle_bind to freeze the original captured owner goal, criteria and reopen trigger. ' +
      'A plan change names only affected criteria; it cannot replace the goal. Request review with current receipt evidence, ' +
      'then a separate native session must claim_review and check the outcome before complete. Predicate success alone is not acceptance. ' +
      'For a clean same-card handoff, finish supervised work, then kanban_move handoff with summary, next_action and any retained criterion evidence. ' +
      'Resume the existing card using claim or claim_review and its exact resume_handoff_sha256. Preserve original receipts; never replay effects to recover a missing reply. ' +
      'Current navigation: ' + JSON.stringify({
        project_id: activeProject.projectId,
        board_id: activeProject.boardId,
        card_id: activeTask?.cardId ?? null,
        admission_failed: boardAdmissionFailed,
      });
  });
  let runningChild: string | undefined;
  const intake = registerRequestIntake(pi, {
    child: () => runningChild,
    project: () => activeProject,
    task: () => activeTask?.cardId ?? null,
    select: (id: string) => {
      activeTask = activeTask?.cardId === id ? activeTask : { taskId: id, cardId: id };
      saveSelection();
    },
    failed: () => boardAdmissionFailed,
    call: callAdapter,
    phaseBoundary: (ctx: any) => !!activeProject && !!activeTask
      && phaseBoundaries.has(phaseKey(ctx.sessionManager.getSessionId(), activeProject.root, activeTask.cardId)),
    ownerResume: clearPhaseBoundaries,
  });

  let childController: AbortController | undefined;
  let childEpoch = 0;
  for (const event of ['input', 'session_start', 'session_tree', 'session_shutdown', 'model_select'] as const)
    pi.on(event, async (value: any) => {
      childEpoch++; childController?.abort();
      if (event === 'input' && ['interactive', 'rpc'].includes(value?.source)) clearPhaseBoundaries();
      else lifecycleGeneration++;
    });
  pi.registerTool({
    name: 'task_agent', label: 'Run one managed child',
    description: 'One serial operational child on the CURRENT already source-authorized runnable hierarchy child card. Parent must first select, prepare and load required skills normally. No new approval/card selection, recursive children or root acceptance. Uses the same owned local model and parent guarded tools. Child context is in memory only; inspect retained parent journal/results after interruption, never auto-replay.',
    parameters: Type.Object({ task: Type.String({ minLength: 1, maxLength: 4000 }),
      timeout_seconds: Type.Integer({ minimum: 1, maximum: 86385 }) }, { additionalProperties: false }),
    async execute(id, params, signal, _update, ctx) {
      if (childController) return failure(new Error('One managed child is already active'));
      const controller = new AbortController(); childController = controller; runningChild = id;
      const epoch = childEpoch, abort = () => controller.abort();
      signal?.addEventListener('abort', abort, { once: true });
      try {
        if (signal?.aborted) controller.abort();
        const grant = await intake.childGrant(ctx);
        const { runManagedChild } = await import('./managed-child.ts');
        return await runManagedChild(pi, ctx, id, params, grant, controller.signal, () => {
          if (epoch !== childEpoch) throw new Error('Parent input/model/session changed; child delivery held');
        });
      } catch (error) { return failure(error); }
      finally { signal?.removeEventListener('abort', abort); childController = undefined; runningChild = undefined; }
    },
  });

  pi.registerTool({
    name: 'task_agent_inspect', label: 'Inspect retained child evidence',
    description: 'Read-only bounded current-native-branch child journal data for the admitted original project. Use the summary call_id/record_sha256 and follow next_offset; omit hash first for metadata when a child failed or disappeared. No file selector, execution/progress/approval or replay. Complete_record means one record only, not whole history or task acceptance.',
    parameters: Type.Object({ call_id: Type.String({ minLength: 1, maxLength: 256 }),
      record_sha256: Type.Optional(Type.String({ pattern: '^[a-f0-9]{64}$' })),
      offset: Type.Optional(Type.Integer({ minimum: 0, maximum: Number.MAX_SAFE_INTEGER })),
      max_bytes: Type.Optional(Type.Integer({ minimum: 1024, maximum: 12288 })) }, { additionalProperties: false }),
    async execute(_id, params, signal, _update, ctx) {
      try {
        if (signal?.aborted) throw new Error('Child inspection cancelled');
        const { inspectChildRecord } = await import('./child-reply.mjs');
        const view = inspectChildRecord(ctx.sessionManager.getBranch(), activeProject, ctx.sessionManager.getSessionId(), params);
        if (signal?.aborted) throw new Error('Child inspection cancelled');
        return { content: [{ type: 'text' as const, text: JSON.stringify(view) }], details: { ok: true, schema: view.schema } };
      } catch (error) { return failure(error); }
    },
  });

  const projectRequest = (request: Record<string, unknown>) => {
    if (!activeProject) throw new Error('Admit a project with project_admit before using its board');
    return { ...request, project_root: activeProject.root };
  };
  const lifecycleSettlement = (ctx: any, project: NonNullable<typeof activeProject>,
      task: NonNullable<typeof activeTask>, lifecycle: WorkflowLifecycle) => {
    if (pendingExecutions.size || runningChild || childController)
      throw new Error('Supervised work or its original result audit is still unsettled; retain this native claim');
    const session = ctx.sessionManager.getSessionId(), calls = [], seen = new Set<string>();
    for (const entry of ctx.sessionManager.getBranch()) {
      const binding = entry.type === 'custom' && entry.customType === 'pi-workflow-binding/v1' ? entry.data : undefined;
      if (!binding || binding.session_id !== session || binding.project_root !== project.root
          || binding.card_id !== task.cardId || binding.lifecycle?.native_run_id !== lifecycle.native_run_id) continue;
      const key = canonical([session, binding.tool_call_id]), settled = settledExecutions.get(key);
      if (seen.has(key) || !settled || canonical(settled.binding) !== canonical(binding))
        throw new Error('An original workflow admission has no settled host result in this process; inspect retained evidence without replay');
      seen.add(key);
      if (settled.receipt) calls.push({ ...settled.receipt });
    }
    return { schema: 'pi-lifecycle-settlement/v1', task_id: task.cardId, task_alias: task.taskId,
      project_id: project.projectId, board_id: project.boardId, baseline_sha256: lifecycle.baseline_sha256,
      native_run_id: lifecycle.native_run_id, phase: lifecycle.phase,
      implementation_run_id: lifecycle.implementation_run_id, claim_lock: 'pi:' + session,
      generation: lifecycleGeneration, calls: calls.sort((a, b) => a.tool_call_id.localeCompare(b.tool_call_id)) };
  };
  const checkedTransition = (value: any, params: any, host: NativeHost, lifecycle: WorkflowLifecycle) => {
    const record = value?.original_transition;
    const outcomes: Record<string, string> = { handoff: 'handed_off', request_review: 'review_requested',
      request_changes: 'changes_requested', complete: 'completed' };
    if (!record || record.schema !== 'pi-lifecycle-transition/v1'
        || canonical(Object.keys(record).sort()) !== canonical(['schema', 'task_id', 'baseline_sha256', 'native_run_id',
          'phase', 'actor_session_id', 'tool_call_id', 'outcome', 'native_event_id', 'ended_at',
          'handoff_sha256', 'acceptance_granted'].sort())
        || record.task_id !== params.task_id || record.baseline_sha256 !== lifecycle.baseline_sha256
        || record.native_run_id !== lifecycle.native_run_id || record.phase !== lifecycle.phase
        || record.actor_session_id !== host.session_id || record.tool_call_id !== host.tool_call_id
        || record.outcome !== outcomes[params.transition] || record.acceptance_granted !== false
        || !Number.isSafeInteger(record.native_event_id) || record.native_event_id < 1
        || !Number.isSafeInteger(record.ended_at) || record.ended_at < 1
        || (params.transition === 'handoff' ? !/^[a-f0-9]{64}$/.test(record.handoff_sha256 ?? '') : record.handoff_sha256 !== null))
      throw new Error('Native phase result has no exact original run/event receipt; preserve its current history without replay');
    return structuredClone(record);
  };
  const capturedLifecycleSource = (ctx: any, sourceId: string, taskId: string) => {
    const branch = ctx?.sessionManager?.getBranch?.(), session = ctx?.sessionManager?.getSessionId?.();
    if (!activeProject || !Array.isArray(branch)) throw new Error('Admit the original source project first');
    const matches = branch.filter((entry: any) => entry.type === 'custom'
      && entry.customType === 'pi-request-capture/v1' && entry.data?.id === sourceId);
    if (matches.length !== 1) throw new Error('Exactly one actual native owner capture is required');
    const entry = matches[0], source = entry.data;
    if (typeof entry.id !== 'string' || !entry.id || source.session !== session
        || !['interactive', 'rpc'].includes(source.source) || typeof source.text !== 'string' || !source.text.trim()
        || source.sha256 !== createHash('sha256').update(JSON.stringify(source.text)).digest('hex')
        || canonical(source.project) !== canonical(activeProject)
        || !Number.isSafeInteger(source.at) || source.at < 0 || !Number.isSafeInteger(source.images) || source.images < 0)
      throw new Error('Lifecycle binding requires the current session’s original captured owner source and project');
    const route = [...branch].reverse().find((item: any) => item.type === 'custom'
      && item.customType === 'pi-request-routed/v1' && item.data?.id === sourceId)?.data;
    const index = route?.bound?.findIndex((item: any) => item.kind === 'task' && item.task_id === taskId);
    if (!Number.isInteger(index) || index < 0 || route.bound.filter((item: any) => item.task_id === taskId).length !== 1
        || !route.work?.some((item: any) => item.root === activeProject!.root && item.task === taskId && item.source === sourceId)
        || route.cancel_task_ids?.includes(taskId))
      throw new Error('The captured owner source did not create and authorize this original card');
    return { id: source.id, session: source.session, text: source.text, source: source.source,
      sha256: source.sha256, project: structuredClone(source.project), entry_id: entry.id,
      at: source.at, images: source.images };
  };

  const selectAdmission = (value: Reply) => {
    const result = value.result as any;
    const projectId = result?.identity?.project_id;
    const boardId = result?.identity?.board_id;
    const root = result?.project_root;
    if (typeof root !== 'string' || typeof projectId !== 'string' || typeof boardId !== 'string') throw new Error('project admission returned an incomplete identity');
    const sameProject = activeProject?.root === root && activeProject?.projectId === projectId
      && activeProject?.boardId === boardId;
    activeProject = { root, projectId, boardId };
    if (!sameProject) activeTask = null;
    boardAdmissionFailed = false;
    resetDiscovery();
    saveSelection();
  };
  const clearAdmission = () => {
    if (!activeProject && !activeTask && boardAdmissionFailed) return;
    activeProject = null;
    activeTask = null;
    boardAdmissionFailed = true;
    resetDiscovery();
    saveSelection();
  };
  const failedAdmission = (error: unknown) => { clearAdmission(); return failure(error); };

  pi.registerTool({
    name: 'project_prepare', label: 'Read project preparation context',
    description: 'For an already admitted project, deliver actual callable capabilities, relevant system tools, validated memory, project knowledge and missing instructions in one bounded packet. Supply explicit relevance query. No admission, task selection, permission, skill or execution authority. Follow incomplete sections and remaining_reads; readiness counts only after unchanged result delivery to model context.',
    parameters: Type.Object({ query: Type.String({ minLength: 1, maxLength: 1000 }),
      path: Type.Optional(Type.String({ minLength: 1, maxLength: 4096 })) }, { additionalProperties: false }),
    async execute(id, params, signal, _update, ctx) {
      const project = activeProject;
      if (!project || !params.query.trim()) return failure(new Error('Select an existing project and supply a relevant query first'));
      if (typeof ctx.executeTool !== 'function') return failure(new Error('Native nested tool calls are unavailable'));
      preparing.add(id);
      try {
        const stamp = preparationStamp(), session = ctx.sessionManager.getSessionId();
        const sections: any[] = [], observations: string[] = [], sources: [string, string][] = [];
        let capabilitySnapshot: any;
        let contextChild: { id: string; text: string } | undefined;
        const children = [
          ['project_context', params.path ? { path: params.path } : {}],
          ['agent_capabilities', {}], ['system_tool_query', { terms: params.query, limit: 5 }],
          ['validated_memory_query', { query: params.query, limit: 5 }],
          ['project_knowledge_query', { terms: params.query, limit: 5 }],
        ] as const;
        let used = 4096;
        for (const [name, args] of children) {
          if (signal?.aborted) throw new Error('Preparation cancelled');
          if (!ctx.tools.some(tool => tool.name === name)) {
            // The public search tool may expose a fixed deferred read tool. It does not
            // count as executing that read tool, and cannot widen this fixed child set.
            await ctx.executeTool('tool_search', { query: name, limit: 1 }, { signal });
          }
          const outcome = await ctx.executeTool(name, args, { signal });
          if (signal?.aborted || activeProject !== project || ctx.sessionManager.getSessionId() !== session)
            throw new Error('Preparation identity changed or was cancelled');
          const raw = outcome.result;
          const text = raw?.content?.length === 1 && raw.content[0].type === 'text' ? raw.content[0].text : undefined;
          const size = typeof text === 'string' ? Buffer.byteLength(JSON.stringify(text)) : Infinity;
          if (size > 32768 || used + size > 61440) {
            sections.push({ tool: name, call_id: outcome.toolCall.id, status: 'omitted', reason: 'result_exceeds_packet_bound' });
            continue;
          }
          used += size;
          let value: any;
          try { value = JSON.parse(text); } catch { /* Preserve error text, without success evidence. */ }
          let ok = !outcome.isError && raw?.details?.ok !== false;
          if (name === 'agent_capabilities') {
            const snapshot = raw?.details?.snapshot;
            const summary = snapshot?.schema === 'pi-native-capabilities/v1' && Array.isArray(snapshot.configured_tools)
              ? { schema: 'pi-capability-summary/v1', session_id: snapshot.session_id, observed_at: snapshot.observed_at,
                active_tools: snapshot.configured_tools.filter((tool: any) => tool.active).map((tool: any) => tool.name),
                inactive_tools: snapshot.configured_tools.filter((tool: any) => !tool.active).map((tool: any) => tool.name),
                limits: 'Registry activity only, not health. Full host snapshot retained in result details.' } : undefined;
            const originalContentHash = snapshot && createHash('sha256').update(JSON.stringify([
              { type: 'text', text: JSON.stringify(snapshot) },
            ])).digest('hex');
            const compact = summary && raw.details.model_view === 'compact_registry'
              && raw.details.original_content_sha256 === originalContentHash
              && JSON.stringify(value) === JSON.stringify(summary);
            const full = value?.schema === 'pi-native-capabilities/v1'
              && JSON.stringify(value) === JSON.stringify(snapshot);
            ok &&= raw?.details?.ok === true && summary !== undefined && snapshot.session_id === session && Boolean(compact || full);
            // Preserve final compact model bytes. The original snapshot stays host-only
            // for the existing project-bound observation, never in the enclosing packet.
            if (ok) capabilitySnapshot = structuredClone(snapshot);
          }
          else if (name === 'validated_memory_query') ok &&= value?.schema === 'validated-memory-query/v1'
            && Array.isArray(value.results) && value.reason !== 'sensitive_query';
          else if (name === 'project_context') ok &&= value?.ok === true && value.root === project.root;
          else ok &&= value?.ok === true && (name !== 'system_tool_query' || Array.isArray(value.results));
          sections.push({ tool: name, call_id: outcome.toolCall.id,
            status: !ok ? 'unavailable' : name === 'project_context' && value.remaining_reads?.length ? 'partial' : 'returned',
            content: text, content_sha256: createHash('sha256').update(text).digest('hex') });
          if (!ok) continue;
          if (name === 'project_context') contextChild = { id: outcome.toolCall.id, text };
          else observations.push(name);
          const records = name === 'project_knowledge_query' ? value.result?.results : value.results;
          for (const record of records ?? []) {
            const file = name === 'project_knowledge_query' ? join(project.root, record.path ?? '')
              : record.source_path ?? record.source_file;
            const hash = name === 'project_knowledge_query' ? record.sha256 : record.source_sha256;
            // Palace URIs are verified by the existing validated query, not host file paths.
            if (typeof file === 'string' && (file.startsWith('/') || /^[A-Za-z]:[\\/]/.test(file))
                && /^[a-f0-9]{64}$/.test(hash)) sources.push([file, hash]);
          }
        }
        if (signal?.aborted || activeProject !== project || preparationStamp() !== stamp)
          throw new Error('Preparation source or identity changed');
        const packet = { schema: 'pi-project-preparation/v1', ok: true, project_root: project.root,
          project_id: project.projectId, session_id: session, query: params.query, sections,
          complete: sections.every(section => section.status === 'returned'),
          limits: 'Read-only context delivery, not permission or completion. Omitted/unavailable sections do not count. Memory source freshness is checked by the validated query; helper/registry bindings are rechecked at delivery. Follow project_context remaining_reads and existing skill/intake/board/effect gates.' };
        const text = JSON.stringify(packet);
        if (Buffer.byteLength(text) > 65536) throw new Error('Preparation packet exceeds64KiB');
        if (contextChild) contextDelivery.enclose(contextChild.id, id, contextChild.text, text, () =>
          !signal?.aborted && activeProject === project && ctx.sessionManager.getSessionId() === session
          && preparationStamp() === stamp && sources.every(([file, hash]) => sourceDigest(file) === hash));
        prepared.set(id, { project, session, stamp, sources, observations, text, signal, capabilitySnapshot });
        while (prepared.size > 16) prepared.delete(prepared.keys().next().value!);
        return { content: [{ type: 'text' as const, text }], details: { ok: true, schema: packet.schema, complete: packet.complete } };
      } catch {
        prepared.delete(id);
        return failure(new Error('Project preparation unavailable, cancelled or changed. Inspect incomplete sections with the existing read tools.'));
      } finally { preparing.delete(id); }
    },
  });

  pi.on('context', async (event: any, ctx: any) => {
    for (const message of event.messages) {
      const proof = prepared.get(message.toolCallId);
      if (message.role !== 'toolResult' || !proof) continue;
      prepared.delete(message.toolCallId);
      const current = () => !message.isError && !proof.signal?.aborted
        && message.content?.length === 1 && message.content[0].type === 'text' && message.content[0].text === proof.text
        && activeProject === proof.project && ctx.sessionManager.getSessionId() === proof.session
        && preparationStamp() === proof.stamp && proof.sources.every(([file, hash]) => sourceDigest(file) === hash);
      try {
        if (!current()) continue;
        // Keep the existing project-bound snapshot operation. Only delivered capability
        // bytes can reach it; failure does not unlock planning or execution.
        if (proof.observations.includes('agent_capabilities')) {
          await callAdapter(projectRequest({ action: 'capability_snapshot', snapshot: proof.capabilitySnapshot, session_id: proof.session }));
          // The native write can yield to cancellation, session selection or source
          // changes. Keep any old bound observation, but do not raise readiness.
          if (!current()) continue;
          capabilitiesObserved = true;
        }
        if (proof.observations.includes('system_tool_query')) systemToolsQueried = true;
        if (proof.observations.includes('validated_memory_query')) memoryQueried = true;
        if (proof.observations.includes('project_knowledge_query')) knowledgeQueried = true;
      } catch { /* Drift or unavailable snapshot storage cannot establish readiness. */ }
    }
  });

  pi.registerTool({
    name: 'project_create', label: 'Create managed project',
    description: 'Create a NEW short-named project under this managed home/projects with Git, AGENTS.md, .gitignore and its isolated ICM/board, then select it. Selects no task and grants no execution permission. Existing/external projects use project_admit without initialize.',
    parameters: Type.Object({ name: Type.String({ minLength: 1, maxLength: 80, pattern: '^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$' }) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      try {
        clearAdmission();
        if (Object.keys(params).length !== 1 || !Object.prototype.hasOwnProperty.call(params, 'name')
            || typeof params.name !== 'string' || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$/.test(params.name))
          throw new Error('project_create accepts only one short project name');
        const created = await createManagedProject(params.name, signal);
        const root = join(requiredEnvironment('AGENT_HOME'), 'projects', params.name);
        const result = created.result as any;
        if (result?.project_root !== root) throw new Error('Created managed project root differs');
        if (signal?.aborted) throw new Error('Project creation cancelled before readmission');
        const admitted = await callAdapter({ action: 'project_admit', project_root: root }, signal);
        if (signal?.aborted) throw new Error('Project creation cancelled during readmission');
        const actual = admitted.result as any;
        if (actual?.identity?.project_id !== result?.identity?.project_id || actual?.identity?.board_id !== result?.identity?.board_id)
          throw new Error('Created project identity changed during admission');
        if (signal?.aborted) throw new Error('Project creation cancelled before selection');
        selectAdmission(admitted);
        return response({ ...admitted, action: 'project_create', limits: created.limits });
      } catch (error) {
        const cause = error instanceof Error ? error.message : String(error);
        return failedAdmission(new Error(cause + '. Preserve any partial project; inspect Git, instructions and ICM/board before project_admit without initialize. Do not recreate or reinitialize it.'));
      }
    },
  });

  pi.registerTool({
    name: 'project_admit', label: 'Admit project',
    description: 'Resolve or explicitly initialize one project identity and select its isolated host-local board for this Pi session. Initialization never overwrites an existing identity.',
    parameters: Type.Object({
      project_root: Type.String({ minLength: 1, maxLength: 4096 }),
      initialize: Type.Optional(Type.Boolean()),
      native_authority: Type.Optional(Type.String({ maxLength: 4096 })),
      target: Type.Optional(Type.String({ minLength: 1, maxLength: 1000 })),
      why: Type.Optional(Type.String({ minLength: 1, maxLength: 2000 })),
      system_setup: Type.Optional(Type.Boolean()),
    }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      try {
        const value = await callAdapter({ action: 'project_admit', ...params }, signal);
        selectAdmission(value);
        return response(value);
      } catch (error) { return failedAdmission(error); }
    },
  });

  pi.registerTool({
    name: 'project_recover', label: 'Inspect or recover project provenance',
    description: 'Inspect an existing legacy project identity. Bind only a missing native authority with its exact prior identity hash. Preserve IDs, boards, pauses and evidence.',
    parameters: Type.Object({ project_root: Type.String(),
      expected_identity_sha256: Type.Optional(Type.String()),
      native_authority: Type.Optional(Type.String()) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      try { return response(await callAdapter({ action: 'project_recover', ...params }, signal)); }
      catch (error) { return failure(error); }
    },
  });

  pi.registerTool({
    name: 'kanban_hierarchy', label: 'Read retained task hierarchy',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Read decomposition containment and distinct native prerequisites. A ready card is not completed work or execution authority.',
    parameters: Type.Object({ task_id: Type.String(),
      depth: Type.Optional(Type.Integer({ minimum: 1, maximum: 12 })),
      view: Type.Optional(viewSchema) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      const { view, ...request } = params;
      try { return response(await callAdapter(projectRequest({ action: 'hierarchy', ...request }), signal), view); }
      catch (error) { return failure(error); }
    },
  });

  pi.registerTool({
    name: 'kanban_decompose', label: 'Decompose an unstarted task',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Use native Hermes fan-out on an unstarted triage root. Sibling indices express prerequisites; expandable children remain triage. Keep the original owner outcome.',
    parameters: Type.Object({ task_id: Type.String(), children: Type.Array(Type.Object({
      title: Type.String({ minLength: 1, maxLength: 200 }),
      body: Type.Optional(Type.String({ maxLength: 8000 })),
      parents: Type.Optional(Type.Array(Type.Integer({ minimum: 0, maximum: 11 }))),
      expandable: Type.Optional(Type.Boolean()),
    }, { additionalProperties: false }), { minItems: 1, maxItems: 12 }) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      try { return response(await callAdapter(projectRequest({ action: 'decompose', ...params }), signal)); }
      catch (error) { return failure(error); }
    },
  });

  pi.registerTool({
    name: 'project_knowledge_query', label: 'Query project knowledge',
    description: 'Search the admitted project knowledge index. Results cite source path, source hash, and line range and have retrieval-only authority.',
    parameters: Type.Object({
      terms: Type.String({ minLength: 1, maxLength: 1000 }),
      limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 50 })),
    }, { additionalProperties: false }),
    async execute(_id, params, signal) { try { return response(await callAdapter(projectRequest({ action: 'knowledge_query', ...params }), signal)); } catch (error) { return failure(error); } },
  });

  pi.registerTool({
    name: 'project_knowledge_rebuild', label: 'Rebuild project knowledge',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Rebuild the admitted project retrieval index and hash-bound manifest from its readable source policy. This grants retrieval-only authority.',
    parameters: Type.Object({}, { additionalProperties: false }),
    async execute(_id, _params, signal) { try { return response(await callAdapter(projectRequest({ action: 'knowledge_build' }), signal)); } catch (error) { return failure(error); } },
  });

  pi.registerTool({
    name: 'project_closeout_prepare', label: 'Prepare verified project closeout',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Validate one accepted supervised receipt and its current output bytes, write one immutable project lesson record, rebuild project knowledge, and return a canonical guidance-only memory payload. This does not write durable memory or promote a skill.',
    parameters: Type.Object({
      task_id: Type.String({ minLength: 1, maxLength: 128 }),
      card_id: Type.String({ minLength: 1, maxLength: 128 }),
      receipt_path: Type.String({ minLength: 1, maxLength: 4096 }),
      receipt_sha256: Type.String({ minLength: 64, maxLength: 64 }),
      summary: Type.String({ minLength: 1, maxLength: 4000 }),
      lessons: Type.Array(Type.String({ minLength: 1, maxLength: 2000 }), { minItems: 1, maxItems: 20 }),
    }, { additionalProperties: false }),
    async execute(_id, params, signal) { try { return response(await callAdapter(projectRequest({ action: 'project_closeout_prepare', ...params }), signal)); } catch (error) { return failure(error); } },
  });

  pi.registerTool({
    name: 'project_skill_candidate_compile', label: 'Compile project skill candidate',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Compile one immutable project-local skill candidate from a verified closeout. The result is guidance only. It is not installed, shared, or promoted.',
    parameters: Type.Object({
      name: Type.String({ minLength: 2, maxLength: 64, pattern: '^[a-z0-9][a-z0-9-]+$' }),
      description: Type.String({ minLength: 1, maxLength: 500 }),
      closeout_path: Type.String({ minLength: 1, maxLength: 4096 }),
      closeout_sha256: Type.String({ minLength: 64, maxLength: 64, pattern: '^[a-f0-9]{64}$' }),
      triggers: Type.Array(Type.String({ minLength: 1, maxLength: 300 }), { minItems: 1, maxItems: 12 }),
      steps: Type.Array(Type.String({ minLength: 1, maxLength: 1000 }), { minItems: 1, maxItems: 30 }),
      verification: Type.Array(Type.String({ minLength: 1, maxLength: 1000 }), { minItems: 1, maxItems: 20 }),
      stop_conditions: Type.Array(Type.String({ minLength: 1, maxLength: 1000 }), { minItems: 1, maxItems: 20 }),
    }, { additionalProperties: false }),
    async execute(_id, params, signal) { try { return response(await callAdapter(projectRequest({ action: 'project_skill_candidate_compile', ...params }), signal)); } catch (error) { return failure(error); } },
  });

  pi.registerTool({
    name: 'project_memory_candidate_prepare', label: 'Prepare project memory candidate',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Bind one verified project closeout to one exact MemPalace drawer readback and write an immutable project-local memory claim candidate. It rejects sensitive summaries and grants no shared-memory promotion authority.',
    parameters: Type.Object({
      closeout_path: Type.String({ minLength: 1, maxLength: 4096 }),
      drawer_snapshot_path: Type.String({ minLength: 1, maxLength: 4096 }),
    }, { additionalProperties: false }),
    async execute(_id, params, signal) { try { return response(await callAdapter(projectRequest({ action: 'project_memory_candidate_prepare', ...params }), signal)); } catch (error) { return failure(error); } },
  });

  pi.registerTool({
    name: 'kanban_status', label: 'Kanban status',
    description: 'Read the live host-local Pi Kanban backend identity, runtime, journal mode, task counts, and authority limits.',
    parameters: Type.Object({}, { additionalProperties: false }),
    async execute(_id, _params, signal) { try { return response(await callAdapter(projectRequest({ action: 'status' }), signal)); } catch (error) { return failure(error); } },
  });
  pi.registerTool({
    name: 'kanban_list', label: 'List Kanban work',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'List bounded card summaries. Use view.items_offset and returned paging metadata to recover the fetched list. Backend limit remains at most100. This is work state, not execution or proof authority.',
    parameters: Type.Object({ status: Type.Optional(Type.String()), limit: Type.Optional(Type.Integer({ minimum: 1, maximum: 100 })),
      view: Type.Optional(viewSchema) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      const { view, ...request } = params;
      try { return response(await callAdapter(projectRequest({ action: 'list', ...request }), signal),
        { ...view, selected_task_id: activeTask?.cardId }); } catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_show', label: 'Show Kanban work',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Read a bounded card view with latest comments. Page body via view.body_offset; comments via before_id or comment_id plus offset; any top-level task_field via offset; relations via relation_offset. Reuse expected_reply_sha256 to reject changed-source cursors. Full host evidence remains separate.',
    parameters: Type.Object({ task_id: Type.String(), view: Type.Optional(viewSchema) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      const { view, ...request } = params;
      try { return response(await callAdapter(projectRequest({ action: 'show', ...request }), signal), view); }
      catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_select', label: 'Select existing Kanban work',
    description: 'Select an existing card on the admitted project board. Selection persists on the native session branch. It does not grant execution permission or require planning advice.',
    parameters: Type.Object({ task_id: Type.String({ minLength: 1, maxLength: 128 }) }, { additionalProperties: false }),
    async execute(_id, params, signal) {
      try {
        const project = activeProject;
        const value = await callAdapter(projectRequest({ action: 'show', task_id: params.task_id }), signal);
        if (activeProject !== project || (value.result as any)?.task?.id !== params.task_id) throw new Error('Project or task identity changed during selection');
        activeTask = activeTask?.cardId === params.task_id ? activeTask : { taskId: params.task_id, cardId: params.task_id };
        saveSelection();
        return response(value);
      } catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_create', label: 'Create Kanban work',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Create or idempotently recover one bounded host-local work card. A card never grants execution, evidence, proof, promotion, or submission authority.',
    parameters: Type.Object({
      title: Type.String({ minLength: 1, maxLength: 200 }),
      body: Type.Optional(Type.String({ maxLength: 8000 })),
      priority: Type.Optional(Type.Integer({ minimum: -100, maximum: 100 })),
      parents: Type.Optional(Type.Array(Type.String(), { maxItems: 20 })),
      idempotency_key: Type.Optional(Type.String({ minLength: 1, maxLength: 128 })),
      initial_status: Type.Optional(Type.Union([Type.Literal('triage'), Type.Literal('ready')])),
    }, { additionalProperties: false }),
    async execute(_id, params, signal, _update, ctx) {
      try {
        if ('session_id' in params || 'actor_session_id' in params || 'host' in params)
          throw new Error('Creation session identity is supplied by the native host');
        const host = ctx === undefined ? undefined : nativeHost(_id, ctx);
        return response(await callAdapter(projectRequest({ ...params, action: 'create',
          ...(host ? { session_id: host.session_id } : {}) }), signal, host));
      } catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_lifecycle_bind', label: 'Bind original task acceptance',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Freeze the original captured owner goal, observable criteria and reopen trigger on its existing card. Use its actual kanban_intake source_id; do not invent a source or replace an existing goal. Native binding is structural, not semantic acceptance.',
    parameters: Type.Object({ task_id: Type.String({ minLength: 1, maxLength: 128 }),
      source_id: Type.String({ minLength: 1, maxLength: 128 }), goal: Type.String({ minLength: 1, maxLength: 1000 }),
      criteria: Type.Array(Type.Object({ id: Type.String({ minLength: 1, maxLength: 128 }),
        requirement: Type.String({ minLength: 1, maxLength: 500 }) }, { additionalProperties: false }), { minItems: 1, maxItems: 20 }),
      reopen_trigger: Type.String({ minLength: 1, maxLength: 1000 }) }, { additionalProperties: false }),
    async execute(id, params, signal, _update, ctx) {
      try {
        const project = activeProject, task = activeTask;
        if (!project || task?.cardId !== params.task_id) throw new Error('Select the original card before binding its criteria');
        const requestHash = valueHash(params);
        const source = capturedLifecycleSource(ctx, params.source_id, params.task_id), host = nativeHost(id, ctx, source);
        const shown = (await callAdapter({ action: 'show', project_root: project.root, task_id: params.task_id }, signal)).result as any;
        if (valueHash(params) !== requestHash || activeProject !== project || activeTask !== task || nativeHost(id, ctx).session_id !== host.session_id
            || canonical(capturedLifecycleSource(ctx, params.source_id, params.task_id)) !== canonical(source)
            || shown?.task?.id !== params.task_id || shown.task.tenant !== project.boardId
            || shown.task.session_id !== host.session_id
            || typeof shown.task.body !== 'string'
            || !shown.task.body.startsWith(`Pi request ${source.session}/${source.id}/`)
            || !shown.task.body.split('\n').slice(0, 2).includes('Source SHA256: ' + source.sha256))
          throw new Error('The original native source/card binding changed before lifecycle admission');
        return response(await callAdapter({ ...params, action: 'lifecycle_bind', project_root: project.root }, signal, host));
      } catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_plan_change', label: 'Refine affected acceptance work',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Record new project evidence and the affected steps/criteria under the frozen baseline. This invalidates only named criterion evidence; it cannot weaken or replace the original goal.',
    parameters: Type.Object({ task_id: Type.String({ minLength: 1, maxLength: 128 }),
      change: Type.Object({ baseline_sha256: Type.String({ pattern: '^[a-f0-9]{64}$' }),
        revision_id: Type.String({ minLength: 1, maxLength: 128 }), evidence_path: Type.String({ minLength: 1 }),
        evidence_sha256: Type.String({ pattern: '^[a-f0-9]{64}$' }),
        affected_steps: Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { minItems: 1, maxItems: 30, uniqueItems: true }),
        affected_criteria: Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { maxItems: 20, uniqueItems: true }),
        changed_assumption: Type.String({ minLength: 1, maxLength: 2000 }), next_action: Type.String({ minLength: 1, maxLength: 2000 }),
      }, { additionalProperties: false }) }, { additionalProperties: false }),
    async execute(id, params, signal, _update, ctx) {
      try { return response(await callAdapter(projectRequest({ ...params, action: 'lifecycle_change' }), signal, nativeHost(id, ctx))); }
      catch (error) { return failure(error); }
    },
  });
  pi.registerTool({
    name: 'kanban_move', label: 'Move Kanban work',
    description: 'Apply a native task transition. A lifecycle-bound task requires claim, workflow_step evidence, request_review, then a separate session’s claim_review and complete. For clean continuation, handoff requires settled new verified work, summary and next_action; preserve the same card and original evidence. Resume with claim/claim_review and exact resume_handoff_sha256 from its current continuation. Heartbeat retains only this session’s claim. Evidence names actual receipts and checked criteria; no actor/run override. Unbound completion is board state only.',
    parameters: Type.Object({
      task_id: Type.String(),
      transition: Type.Union(['specify', 'schedule', 'block', 'unblock', 'request_review', 'request_changes', 'reopen_review', 'complete', 'archive', 'claim', 'claim_review', 'heartbeat', 'handoff'].map(Type.Literal)),
      reason: Type.Optional(Type.String({ maxLength: 2000 })),
      summary: Type.Optional(Type.String({ maxLength: 4000 })),
      next_action: Type.Optional(Type.String({ minLength: 1, maxLength: 2000 })),
      resume_handoff_sha256: Type.Optional(Type.String({ pattern: '^[a-f0-9]{64}$' })),
      evidence: Type.Optional(Type.Array(Type.Object({ receipt_path: Type.String({ minLength: 1 }),
        receipt_sha256: Type.String({ pattern: '^[a-f0-9]{64}$' }),
        criteria: Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { minItems: 1, maxItems: 20, uniqueItems: true }),
      }, { additionalProperties: false }), { maxItems: 20 })),
    }, { additionalProperties: false }),
    async execute(_id, params, signal, _update, ctx) {
      let returned: Reply | undefined, attempted = false, ownsBusy = false;
      try {
        if (['host', 'settlement', 'session_id', 'actor_session_id', 'native_run_id', 'claim_lock'].some(key => key in params))
          throw new Error('Native lifecycle identity and settlement are supplied only by the host');
        const host = ctx === undefined ? undefined : nativeHost(_id, ctx);
        if (!host && ['claim', 'claim_review', 'heartbeat', 'handoff'].includes(params.transition))
          throw new Error('Lifecycle transitions require the actual native session');
        if (!host) return response(await callAdapter(projectRequest({ ...params, action: 'move' }), signal));
        const project = activeProject, task = activeTask, generation = lifecycleGeneration, requestHash = valueHash(params);
        if (!project || !task || task.cardId !== params.task_id)
          throw new Error('Select the actual source-authorized card before a native lifecycle transition');
        if (lifecycleBusy || pendingPhaseMoves.size) throw new Error('A native lifecycle transition is still settling');
        const key = canonical([host.session_id, _id]);
        if (seenLifecycleCalls.has(key)) throw new Error('This native lifecycle call was already attempted; inspect its original result without replay');
        seenLifecycleCalls.add(key); lifecycleBusy = _id; ownsBusy = true;
        const current = () => {
          if (signal?.aborted || ctx.signal?.aborted || lifecycleGeneration !== generation
              || nativeHost(_id, ctx).session_id !== host.session_id || activeProject !== project || activeTask !== task
              || valueHash(params) !== requestHash)
            throw new Error('Native input, selection or owner context changed during lifecycle admission');
        };
        current();
        const shown = (await callAdapter({ action: 'show', project_root: project.root, task_id: task.cardId }, signal)).result as any;
        current();
        if (shown?.task?.id !== task.cardId || shown.task.tenant !== project.boardId)
          throw new Error('Original lifecycle card identity changed');
        if (shown.lifecycle == null && !['claim', 'claim_review', 'heartbeat', 'handoff'].includes(params.transition)) {
          attempted = true;
          return response(await callAdapter({ ...params, action: 'move', project_root: project.root }, signal, host));
        }
        if (shown.lifecycle?.status !== 'bound') throw new Error('Original lifecycle is unbound or held');
        if (phaseBoundaries.has(phaseKey(host.session_id, project.root, task.cardId)))
          throw new Error('This native phase already handed off. Preserve its result; a fresh owner turn or another authorized session must resume the existing card');
        const grant = await intake.lifecycleGrant(ctx, task.cardId);
        current(); await grant.verify();
        const claim = ['claim', 'claim_review'].includes(params.transition), continuation = shown.lifecycle.continuation;
        if (claim) {
          if (continuation?.status === 'available') {
            if (params.resume_handoff_sha256 !== continuation.handoff_sha256
                || !/^[a-f0-9]{64}$/.test(continuation.handoff_sha256 ?? '')
                || !/^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(continuation.task_alias ?? ''))
              throw new Error('Acknowledge this exact durable handoff before resuming the original card');
          } else if ('resume_handoff_sha256' in params) throw new Error('No current available handoff matches this resume acknowledgement');
        }
        const lifecycle = claim ? undefined : workflowLifecycle(shown, host.session_id, undefined);
        const settlement = PHASE_ENDS.has(params.transition) ? lifecycleSettlement(ctx, project, task, lifecycle!) : undefined;
        if (params.transition === 'handoff' && !settlement?.calls.length)
          throw new Error('A cooperative handoff requires new settled verified work; preserve a zero-progress claim without yielding again');
        const latest = (await callAdapter({ action: 'show', project_root: project.root, task_id: task.cardId }, signal)).result as any;
        current(); await grant.verify();
        if (canonical(latest.lifecycle) !== canonical(shown.lifecycle)
            || valueHash(taskDefinition(latest)) !== valueHash(taskDefinition(shown))
            || canonical(['status', 'current_run_id', 'claim_lock', 'claim_expires'].map(key => latest.task?.[key]))
              !== canonical(['status', 'current_run_id', 'claim_lock', 'claim_expires'].map(key => shown.task?.[key])))
          throw new Error('Original native claim or continuation changed before its transition');
        if (settlement && canonical(lifecycleSettlement(ctx, project, task, lifecycle!)) !== canonical(settlement))
          throw new Error('Supervised settlement changed before native handoff');
        attempted = true;
        returned = await callAdapter({ ...params, action: 'move', project_root: project.root }, signal,
          { ...host, ...(settlement ? { settlement } : {}) });
        current(); await grant.verify();
        if (PHASE_ENDS.has(params.transition)) {
          const original = checkedTransition(returned.result, params, host, lifecycle!);
          pendingPhaseMoves.set(_id, { session: host.session_id, project: { ...project }, card: task.cardId,
            generation, requestHash, resultHash: valueHash(returned), original });
        }
        if (claim && continuation?.status === 'available') {
          activeTask = { taskId: continuation.task_alias, cardId: task.cardId }; saveSelection();
        }
        return response(returned);
      } catch (error) {
        if (attempted) {
          boardAdmissionFailed = true;
          try { saveSelection(); } catch { /* Preserve original native reply even if the journal fails. */ }
        }
        if (returned) {
          const raw = response(returned), reason = String(error instanceof Error ? error.message : error);
          return { ...raw, isError: true, content: [...raw.content, { type: 'text' as const,
            text: 'Native transition returned but its original phase audit is held: ' + reason + '. Inspect its retained result; do not replay.' }],
            details: { ...returned, phase_audit: { status: 'held', reason } } };
        }
        return failure(attempted ? new Error(String(error) + '; native effect may have committed. Inspect original history; do not replay.') : error);
      } finally { if (ownsBusy) lifecycleBusy = undefined; }
    },
  });
  pi.registerTool({
    name: 'kanban_comment', label: 'Comment on Kanban work',
    exposure: nativeExposure ? 'deferred' : 'direct',
    description: 'Append one audit comment to a Pi Kanban card.',
    parameters: Type.Object({ task_id: Type.String(), comment: Type.String({ minLength: 1, maxLength: 8000 }) }, { additionalProperties: false }),
    async execute(_id, params, signal) { try { return response(await callAdapter(projectRequest({ action: 'comment', ...params }), signal)); } catch (error) { return failure(error); } },
  });

  pi.on('input', async () => {
    // New input does not silently switch projects or discard the selected work.
    pendingConsultations.clear();
    return { action: 'continue' };
  });

  pi.on('tool_call', async (event: any, ctx: any) => {
    if (event.toolName === 'project_create') { clearAdmission(); return; }
    if (event.toolName === 'codex_plan_consult') {
      if (!activeProject) return { block: true, reason: 'Admit the project with project_admit before planning consultation.' };
      if (!capabilitiesObserved) return { block: true, reason: 'Call agent_capabilities before planning so the plan uses the tools actually loaded in this Pi session.' };
      if (!systemToolsQueried) return { block: true, reason: 'Query system_tool_query for relevant capabilities before planning so existing tools and workflows are considered.' };
      if (!memoryQueried) return { block: true, reason: 'Search local Pi MemPalace for relevant validated lessons and recent session history before planning.' };
      if (!knowledgeQueried) return { block: true, reason: 'Query relevant project knowledge before planning so prior verified work is not rediscovered.' };
      const taskId = typeof event.input?.task_id === 'string' ? event.input.task_id : '';
      const cardId = typeof event.input?.card_id === 'string' ? event.input.card_id : undefined;
      const objective = typeof event.input?.objective === 'string' ? event.input.objective : '';
      const draftPlan = typeof event.input?.draft_plan === 'string' ? event.input.draft_plan : '';
      if (taskId && objective && draftPlan) pendingConsultations.set(event.toolCallId, { taskId, cardId, objective, draftPlan });
      return;
    }
    if (!EXECUTION_TOOLS.has(event.toolName)) return;
    if (lifecycleBusy || pendingPhaseMoves.size)
      return { block: true, reason: 'A native lifecycle transition is still settling; no new supervised work may enter its phase.' };
    if (boardAdmissionFailed) return { block: true, reason: 'Kanban admission failed for this task. Preserve the failure and repair board admission before supervised execution.' };
    if (!activeProject || !activeTask) return { block: true, reason: 'Admit the project and select its existing Kanban card before supervised execution. Planning advice is optional.' };
    if (!capabilitiesObserved || !systemToolsQueried || !memoryQueried || !knowledgeQueried) {
      const missing: string[] = [];
      if (!capabilitiesObserved) missing.push('agent_capabilities');
      if (!systemToolsQueried) missing.push('system_tool_query with relevant terms');
      if (!memoryQueried) missing.push('mcp__mempalace__mempalace_search or validated_memory_query with a relevant query');
      if (!knowledgeQueried) missing.push('project_knowledge_query with relevant terms');
      return { block: true, reason: 'Discovery is incomplete. Missing successful calls: ' + missing.join('; ')
        + '. project_prepare with an explicit relevant query can deliver the fixed read-only discovery set together; incomplete sections remain held'
        + '. Use tool_search to discover a missing tool and its actual argument schema, then call it. '
        + 'A search for a tool does not execute that tool. Completed observations remain recorded until project selection or session reload resets them.' };
    }
    const project = activeProject, task = activeTask;
    try {
      const session = ctx.sessionManager.getSessionId(), id = event.toolCallId;
      if (typeof session !== 'string' || !session || typeof id !== 'string' || !id || id.length > 256
          || !event.input || typeof event.input !== 'object' || Array.isArray(event.input))
        throw new Error('Actual native session, tool call ID and input are required');
      const executionKey = canonical([session, id]);
      if (seenExecutions.has(executionKey) || pendingExecutions.has(id)
          || ctx.sessionManager.getBranch().some((entry: any) => entry.type === 'custom'
            && entry.customType === 'pi-workflow-binding/v1' && entry.data?.session_id === session
            && entry.data?.tool_call_id === id))
        throw new Error('This native execution call ID was already admitted or attempted; inspect it without replay');
      seenExecutions.add(executionKey);
      const requestHash = valueHash(event.input);
      const current = () => {
        if (ctx.sessionManager.getSessionId() !== session || activeProject !== project || activeTask !== task
            || ctx.signal?.aborted || valueHash(event.input) !== requestHash || lifecycleBusy || pendingPhaseMoves.size
            || phaseBoundaries.has(phaseKey(session, project.root, task.cardId)))
          throw new Error('Native session, selection or submitted input changed during admission');
      };
      current();
      const showTask = () => callAdapter({ action: 'show', project_root: project.root, task_id: task.cardId });
      const shown = (await showTask()).result as any;
      current();
      if (shown?.task?.id !== task.cardId || shown.task.tenant !== project.boardId
          || !['ready', 'running'].includes(shown.task.status)) {
        return { block: true, reason: 'Selected card is not runnable. Select an authorized ready task.' };
      }
      const definition = taskDefinition(shown), definitionHash = valueHash(definition);
      const budget = event.toolName === 'workflow_step' ? claimBudget(event.input) : undefined;
      const lifecycle = workflowLifecycle(shown, session, event.input.acceptance_criteria, budget);
      if (lifecycle && event.toolName !== 'workflow_step')
        throw new Error('This lifecycle-bound card requires workflow_step with its original native run binding');
      for (const parent of definition.parents) {
        const prerequisite = (await callAdapter({ action: 'show', project_root: project.root, task_id: parent })).result as any;
        current();
        if (prerequisite?.task?.id !== parent || prerequisite.task.tenant !== project.boardId
            || !['done', 'archived'].includes(prerequisite.task.status)) {
          return { block: true, reason: 'Selected card has an unfinished prerequisite: ' + parent };
        }
      }
      // The original definition can change while prerequisite reads are pending.
      const latest = (await showTask()).result as any;
      current();
      if (latest?.task?.id !== task.cardId || latest.task.tenant !== project.boardId
          || !['ready', 'running'].includes(latest.task.status)
          || valueHash(taskDefinition(latest)) !== definitionHash
          || canonical(workflowLifecycle(latest, session, event.input.acceptance_criteria, budget) ?? null) !== canonical(lifecycle ?? null))
        throw new Error('The original task definition changed during admission');
      let binding: WorkflowBinding | undefined;
      if (event.toolName === 'workflow_step') {
        binding = { schema: 'pi-workflow-binding/v1', session_id: session, tool_call_id: id,
          tool_name: 'workflow_step', project_root: project.root, project_id: project.projectId,
          board_id: project.boardId, task_id: task.taskId, card_id: task.cardId,
          task_definition: definition, task_definition_sha256: definitionHash, request_sha256: requestHash,
          ...(lifecycle ? { lifecycle } : {}) };
        // The host adapter reads this native journal entry, never model-supplied labels.
        pi.appendEntry('pi-workflow-binding/v1', binding);
      }
      pendingExecutions.set(id, { session, tool: event.toolName, project: { ...project }, task: { ...task }, requestHash, binding });
    } catch (error) { return { block: true, reason: 'Cannot validate the selected card and its prerequisites: '
      + String(error instanceof Error ? error.message : error).slice(0, 1000) + '. Inspect the original project before execution.' }; }
  });

  pi.on('tool_result', async (event: any, ctx: any) => {
    const phase = pendingPhaseMoves.get(event.toolCallId);
    if (phase) {
      try {
        if (event.toolName !== 'kanban_move' || event.isError || event.details?.ok !== true
            || phase.session !== ctx.sessionManager.getSessionId() || phase.generation !== lifecycleGeneration
            || valueHash(event.input) !== phase.requestHash || valueHash(event.details) !== phase.resultHash
            || pendingExecutions.size || runningChild || childController)
          throw new Error('Original native phase invocation/result or host settlement changed');
        pi.appendEntry('pi-lifecycle-phase-boundary/v1', { ...phase.original,
          project_root: phase.project.root, project_id: phase.project.projectId,
          board_id: phase.project.boardId, generation: phase.generation });
        phaseBoundaries.set(phaseKey(phase.session, phase.project.root, phase.card),
          { generation: phase.generation, original: phase.original });
      } catch (error) {
        boardAdmissionFailed = true;
        try { saveSelection(); } catch { /* Original result is still returned for inspection. */ }
        const reason = String(error instanceof Error ? error.message : error);
        return { isError: true, content: [...(Array.isArray(event.content) ? event.content : []),
          { type: 'text', text: 'Original native phase ended but settlement is held: ' + reason + '. Preserve the result and inspect history; do not replay.' }],
          details: { ...event.details, phase_audit: { status: 'held', reason, original_transition: phase.original } },
          ...(event.structuredContent === undefined ? {} : { structuredContent: event.structuredContent }) };
      } finally { pendingPhaseMoves.delete(event.toolCallId); }
    }
    if (preparing.has(event.parentToolCallId)) return;
    if (event.toolName === 'project_create' && event.isError) { clearAdmission(); return; }
    if (event.toolName === 'agent_capabilities' && !event.isError && event.details?.ok === true) {
      if (!activeProject) return;
      try {
        await callAdapter(projectRequest({
          action: 'capability_snapshot',
          snapshot: event.details.snapshot,
          session_id: ctx.sessionManager.getSessionId(),
        }));
        capabilitiesObserved = true;
      } catch {
        capabilitiesObserved = false;
        return { isError: true, content: [{ type: 'text', text: 'Capability discovery completed, but the project-bound snapshot could not be saved. Stop before planning.' }], details: { ok: false, capability_snapshot: 'failed' } };
      }
      return;
    }
    if (event.toolName === 'project_knowledge_query' && !event.isError && event.details?.ok === true) {
      knowledgeQueried = true;
      return;
    }
    if (event.toolName === 'system_tool_query' && !event.isError && event.details?.ok === true && Array.isArray(event.details?.results)) {
      systemToolsQueried = true;
      return;
    }
    if ((event.toolName === 'mcp__mempalace__mempalace_search'
          && successfulCanonicalMemorySearch(event)
        || event.toolName === 'validated_memory_query'
          && event.details?.schema === 'validated-memory-query/v1'
          && Array.isArray(event.details.results)
          && event.details.reason !== 'sensitive_query') && !event.isError) {
      memoryQueried = true;
      return;
    }
    if (event.toolName === 'kanban_create' && !event.isError && event.details?.ok === true) {
      const cardId = event.details?.result?.task?.id;
      if (activeProject && !activeTask && typeof cardId === 'string' && cardId) {
        activeTask = { taskId: cardId, cardId };
        saveSelection();
      }
      return;
    }
    if (event.toolName === 'codex_plan_consult') {
      const pending = pendingConsultations.get(event.toolCallId);
      pendingConsultations.delete(event.toolCallId);
      if (!pending || event.isError || event.details?.ok !== true || event.details?.task_id !== pending.taskId) {
        activeTask = null;
        return;
      }
      try {
        const requestId = String(event.details.request_id || '');
        const card = await callAdapter(projectRequest({
          action: 'consultation_admit',
          task_id: pending.taskId,
          ...(pending.cardId ? { card_id: pending.cardId } : {}),
          request_id: requestId,
          objective: pending.objective.slice(0, 200),
          draft_plan: pending.draftPlan.slice(0, 6000),
          session_id: ctx.sessionManager.getSessionId(),
        }));
        const cardId = (card.result as any)?.task?.id;
        if (typeof cardId !== 'string' || !cardId) throw new Error('Kanban admission returned no task ID');
        activeTask = { taskId: pending.taskId, cardId };
        boardAdmissionFailed = false;
        saveSelection();
      } catch {
        activeTask = null;
        boardAdmissionFailed = true;
        saveSelection();
        return { isError: true, content: [{ type: 'text', text: 'Planning consultation completed, but mandatory Kanban admission failed. Stop before supervised execution.' }], details: { ok: false, kanban_admission: 'failed' } };
      }
      return;
    }
    if (!EXECUTION_TOOLS.has(event.toolName)) return;
    const pending = pendingExecutions.get(event.toolCallId);
    const outcome = event.isError || event.details?.ok === false ? 'failed' : 'returned successfully';
    let settledReceipt: { tool_call_id: string; binding_sha256: string; receipt_path: string; receipt_sha256: string } | undefined;
    try {
      if (!pending || pending.tool !== event.toolName || pending.session !== ctx.sessionManager.getSessionId()
          || valueHash(event.input) !== pending.requestHash)
        throw new Error('The result has no matching original native execution admission');
      if (pending.binding && outcome !== 'failed') {
        const host = event.details?.host;
        if (event.details?.ok !== true || host?.status !== 'supplied_predicate_passed'
            || canonical(host.binding) !== canonical(pending.binding)
            || host.binding_sha256 !== valueHash(pending.binding))
          throw new Error('The successful workflow result does not bind its original admitted operation');
        const shown = (await callAdapter({ action: 'show', project_root: pending.project.root,
          task_id: pending.task.cardId })).result as any;
        if (pending.session !== ctx.sessionManager.getSessionId()
            || shown?.task?.id !== pending.task.cardId || shown.task.tenant !== pending.project.boardId
            || valueHash(taskDefinition(shown)) !== pending.binding.task_definition_sha256
            || canonical(workflowLifecycle(shown, pending.session, event.input.acceptance_criteria) ?? null)
              !== canonical(pending.binding.lifecycle ?? null))
          throw new Error('The original task definition changed before result attribution');
        if (pending.binding.lifecycle) {
          if (typeof host.receipt !== 'string' || !isAbsolute(host.receipt))
            throw new Error('The successful workflow has no original project receipt path');
          const receipt = realpathSync(host.receipt), within = relative(realpathSync(pending.project.root), receipt);
          if (!within || within === '..' || within.startsWith('..' + (process.platform === 'win32' ? '\\' : '/'))
              || isAbsolute(within) || basename(receipt) !== 'receipt.json' || basename(dirname(dirname(receipt))) !== '.pi-workflow')
            throw new Error('The successful workflow receipt is outside its original project workflow');
          const receiptHash = createHash('sha256').update(readFileSync(host.receipt)).digest('hex');
          await callAdapter({ action: 'lifecycle_observe', project_root: pending.project.root,
            task_id: pending.task.cardId, binding: pending.binding, receipt_path: host.receipt, receipt_sha256: receiptHash },
          undefined, { session_id: pending.session, tool_call_id: event.toolCallId });
          if (pending.session !== ctx.sessionManager.getSessionId() || valueHash(event.input) !== pending.requestHash)
            throw new Error('Native session or input changed while retaining the actual lifecycle observation');
          settledReceipt = { tool_call_id: event.toolCallId, binding_sha256: valueHash(pending.binding),
            receipt_path: host.receipt, receipt_sha256: receiptHash };
        }
      }
      // A selection change during execution must never redirect its audit to a new card.
      await callAdapter({ action: 'comment', project_root: pending.project.root, task_id: pending.task.cardId,
        comment: `${event.toolName} ${pending.binding && outcome !== 'failed' ? 'supplied predicate passed' : outcome}; native tool call ${event.toolCallId}.` });
      if (pending.session !== ctx.sessionManager.getSessionId()) throw new Error('Native session changed during the original project audit');
      if (outcome !== 'failed') await callAdapter({ action: 'knowledge_build', project_root: pending.project.root });
      if (pending.session !== ctx.sessionManager.getSessionId()) throw new Error('Native session changed during the original project knowledge refresh');
      const host = event.details?.host;
      if (pending.binding?.lifecycle && (settledReceipt || (outcome === 'failed' && host?.status === 'failed'
          && canonical(host.binding) === canonical(pending.binding) && host.binding_sha256 === valueHash(pending.binding))))
        settledExecutions.set(canonical([pending.session, event.toolCallId]), {
          binding: structuredClone(pending.binding), ...(settledReceipt ? { receipt: settledReceipt } : {}) });
    } catch (error) {
      boardAdmissionFailed = true;
      const audit = { schema: 'pi-project-execution-audit/v1', status: 'held', tool_call_id: event.toolCallId,
        tool_name: event.toolName, session_id: pending?.session ?? null,
        project_root: pending?.project.root ?? null, project_id: pending?.project.projectId ?? null,
        board_id: pending?.project.boardId ?? null, task_id: pending?.task.taskId ?? null,
        card_id: pending?.task.cardId ?? null,
        binding_sha256: pending?.binding ? valueHash(pending.binding) : null,
        reason: String(error instanceof Error ? error.message : error).slice(0, 1000) };
      try { pi.appendEntry('pi-project-execution-audit/v1', audit); } catch { /* Preserve the original result even if journal recording fails. */ }
      // Earlier result hooks may already have observed the original success.
      // Persist this later audit hold in the navigation record used on reload.
      try { saveSelection(); } catch { /* Delivery still retains the original evidence and its held outcome. */ }
      return { isError: true, content: [...(Array.isArray(event.content) ? event.content : []),
        { type: 'text', text: 'Supervised tool returned, but its original project audit is held: ' + audit.reason
          + '. Preserve and inspect the original result; do not replay the action.' }],
        details: { ...event.details, project_audit: audit },
        ...(event.structuredContent === undefined ? {} : { structuredContent: event.structuredContent }) };
    } finally { pendingExecutions.delete(event.toolCallId); }
  });
}
