"""Build one compact file-work task for the existing portable supervisor."""
import hashlib
import json
import os
import ctypes
import importlib.util
from pathlib import Path
import sys
import signal
import threading
import uuid


def canonical_sha256(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False, allow_nan=False).encode('utf-8')).hexdigest()


def validate_binding(binding, root):
    """Check a host-supplied operation identity, never infer an approval from it."""
    if not isinstance(binding, dict):
        raise ValueError('Native workflow binding must be an object')
    fields = {'schema', 'session_id', 'tool_call_id', 'tool_name', 'project_root',
              'project_id', 'board_id', 'task_id', 'card_id', 'task_definition',
              'task_definition_sha256', 'request_sha256'}
    if not fields <= set(binding) <= fields | {'lifecycle'} or binding['schema'] != 'pi-workflow-binding/v1':
        raise ValueError('Native workflow binding fields differ')
    if binding['tool_name'] != 'workflow_step':
        raise ValueError('Native binding is not for workflow_step')
    for name in ('session_id', 'tool_call_id', 'project_id', 'board_id', 'task_id', 'card_id'):
        value = binding[name]
        if not isinstance(value, str) or not value.strip() or len(value) > 256:
            raise ValueError('Invalid native workflow ' + name)
    for name in ('task_definition_sha256', 'request_sha256'):
        value = binding[name]
        if not isinstance(value, str) or len(value) != 64 or any(ch not in '0123456789abcdef' for ch in value):
            raise ValueError('Invalid native workflow ' + name)
    definition = binding['task_definition']
    if not isinstance(definition, dict) or set(definition) != {'title', 'body', 'completion_contract', 'parents'}:
        raise ValueError('Native task definition fields differ')
    for name in ('title', 'body', 'completion_contract'):
        value = definition[name]
        if value is not None and (not isinstance(value, str) or len(value) > 16000):
            raise ValueError('Invalid native task definition ' + name)
    parents = definition['parents']
    if (not isinstance(parents, list) or len(parents) > 10000
            or any(not isinstance(item, str) or not item for item in parents)
            or parents != sorted(set(parents))):
        raise ValueError('Native task prerequisites must be sorted unique identifiers')
    if canonical_sha256(definition) != binding['task_definition_sha256']:
        raise ValueError('Native task definition hash differs')
    if 'lifecycle' in binding:
        lifecycle = binding['lifecycle']
        if (not isinstance(lifecycle, dict) or set(lifecycle) != {
                'schema', 'baseline_sha256', 'native_run_id', 'phase',
                'implementation_run_id', 'criterion_revisions'}
                or lifecycle['schema'] != 'pi-workflow-lifecycle/v1'):
            raise ValueError('Native lifecycle binding fields differ')
        if type(lifecycle['native_run_id']) is not int or lifecycle['native_run_id'] < 1:
            raise ValueError('Native lifecycle run must be a positive integer')
        implementation = lifecycle['implementation_run_id']
        if lifecycle['phase'] == 'implementation':
            if implementation is not None:
                raise ValueError('Implementation phase cannot name a reviewer handoff')
        elif lifecycle['phase'] == 'review':
            if (type(implementation) is not int or implementation < 1
                    or implementation == lifecycle['native_run_id']):
                raise ValueError('Review must bind a distinct original implementation run')
        else:
            raise ValueError('Native lifecycle phase is invalid')
        revisions = lifecycle['criterion_revisions']
        if (not isinstance(revisions, dict) or len(revisions) > 20
                or any(not isinstance(key, str) or not key.strip() or len(key) > 128
                       for key in revisions)):
            raise ValueError('Native lifecycle criteria must be a bounded revision map')
        for value in [lifecycle['baseline_sha256'], *revisions.values()]:
            if (not isinstance(value, str) or len(value) != 64
                    or any(ch not in '0123456789abcdef' for ch in value)):
                raise ValueError('Native lifecycle source or revision hash is invalid')
    project_root = binding['project_root']
    if not isinstance(project_root, str) or not project_root or len(project_root) > 4096:
        raise ValueError('Native project root must be a path string')
    project = Path(project_root).resolve(strict=True)
    if str(project) != binding['project_root'] or not project.is_dir():
        raise ValueError('Native project root must be canonical')
    if not root.resolve(strict=True).is_relative_to(project):
        raise ValueError('Workflow target is outside the bound project')
    # Return independent bytes so a caller cannot change the accepted snapshot.
    return json.loads(json.dumps(binding, ensure_ascii=False, allow_nan=False))

OWNED = '''import hashlib, json, os, subprocess, sys
from pathlib import Path
config = json.loads(Path(sys.argv[1]).read_text())
def run_owned(cwd=None):
    guard = Path(config['guard'])
    assert hashlib.sha256(guard.read_bytes()).hexdigest() == config['guard_sha256'], 'Guard drift'
    process = subprocess.Popen([sys.executable, str(guard), '--guard', *config['argv']],
        cwd=cwd, stdin=subprocess.PIPE, env={**os.environ, 'PI_TASK_TIMEOUT': str(config['timeout'])})
    owner = process.stdin
    process.stdin = None
    try:
        return process.wait()
    finally:
        owner.close()
'''
WORKER = OWNED + '''raise SystemExit(run_owned())
'''
VERIFIER = OWNED + '''import tempfile
if '--negative-control' in sys.argv:
    with tempfile.TemporaryDirectory(prefix='pi-predicate-negative-') as root:
        code = run_owned(cwd=root)
    # Only the predicate's documented rejection status qualifies. Interpreter,
    # invocation, timeout, cancellation, and unexpected failures are not proof.
    if code != 1:
        print('Negative control did not report predicate rejection: exit ' + str(code), file=sys.stderr)
    raise SystemExit(0 if code == 1 else 1)
raise SystemExit(run_owned())
'''


def timeout_budget(request):
    """One fixed declared action/check budget within the existing core limits."""
    if any(name in request for name in ('_action_timeout', '_check_timeout', '_worker_timeout')):
        raise ValueError('Use action_timeout_seconds/check_timeout_seconds; hidden timeout overrides are not supported')
    action = request.get('action_timeout_seconds', 585)
    check = request.get('check_timeout_seconds', 45)
    for name, value in (('action_timeout_seconds', action), ('check_timeout_seconds', check)):
        if type(value) is not int or not 1 <= value <= 86400 - 15:
            raise ValueError(name + ' must be an integer in 1..86385 (15 seconds reserved inside the core86400 limit)')
    worker, verifier = action + 15, check + 15
    return {'action_timeout_seconds': action, 'check_timeout_seconds': check,
            'worker_timeout_seconds': worker, 'verifier_timeout_seconds': verifier,
            'outer_timeout_seconds': worker + 2 * verifier + 60}


def validate(request):
    if not isinstance(request, dict):
        raise ValueError('Request must be an object')
    timeout_budget(request)
    if not isinstance(request.get('objective'), str) or not request['objective'].strip():
        raise ValueError('A short objective is required')
    root = Path(request['cwd']).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('Target must be a working directory')
    for key in ('action', 'verify', 'outputs'):
        value = request.get(key)
        if not isinstance(value, list) or not value or any(not isinstance(item, str) or not item for item in value):
            raise ValueError(key + ' must be a nonempty string array')
    if len(set(request['outputs'])) != len(request['outputs']):
        raise ValueError('Outputs must be unique')
    for name in request['outputs']:
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or any(part in ('.enforcement', '.pi-workflow') for part in relative.parts):
            raise ValueError('Outputs must be relative project artifacts')
        if not (root / relative).resolve().is_relative_to(root):
            raise ValueError('Output escaped target')
    recovery = request.get('recovery')
    if recovery is not None:
        required = ('source_run_id', 'failure_class', 'changed_assumption',
                    'new_evidence', 'expected_observation', 'stop_condition')
        if not isinstance(recovery, dict) or any(not isinstance(recovery.get(key), str)
                                                or not recovery[key].strip() for key in required):
            raise ValueError('Recovery must bind the prior run and concrete diagnostic evidence')
        if len(recovery['source_run_id']) != 32 or any(ch not in '0123456789abcdef'
                                                       for ch in recovery['source_run_id']):
            raise ValueError('Recovery source_run_id is invalid')
    return root


def prepare(request, runtime=None, *, binding=None):
    root = validate(request)
    if binding is None and 'acceptance_criteria' in request:
        raise ValueError('Acceptance criteria require a native lifecycle binding')
    if binding is not None:
        allowed = {'objective', 'cwd', 'action', 'verify', 'outputs', 'recovery', 'required_skills',
                   'action_timeout_seconds', 'check_timeout_seconds', 'acceptance_criteria'}
        if set(request) - allowed:
            raise ValueError('Native workflow request has unsupported fields')
        skills = request.get('required_skills', [])
        if not isinstance(skills, list) or any(not isinstance(item, str) for item in skills):
            raise ValueError('Native required_skills must be a string array')
        if request.get('recovery') is not None and set(request['recovery']) != {
                'source_run_id', 'failure_class', 'changed_assumption', 'new_evidence',
                'expected_observation', 'stop_condition'}:
            raise ValueError('Native recovery request has unsupported fields')
        binding = validate_binding(binding, root)
        criteria = request.get('acceptance_criteria', [])
        if (not isinstance(criteria, list) or len(criteria) > 20
                or any(not isinstance(item, str) or not item.strip() for item in criteria)
                or len(criteria) != len(set(criteria))):
            raise ValueError('Acceptance criteria must be unique recorded criterion identifiers')
        if 'acceptance_criteria' in request and 'lifecycle' not in binding:
            raise ValueError('Acceptance criteria require a native lifecycle binding')
        if 'lifecycle' in binding and set(criteria) != set(binding['lifecycle']['criterion_revisions']):
            raise ValueError('Acceptance criteria differ from the native lifecycle binding')
        if canonical_sha256(request) != binding['request_sha256']:
            raise ValueError('Native workflow request hash differs')
    budget = timeout_budget(request)
    task_id = 'step-' + uuid.uuid4().hex
    relative = Path('.pi-workflow') / task_id
    directory = root / relative
    if not directory.resolve().is_relative_to(root):
        raise ValueError('Workflow store escaped target')
    directory.mkdir(parents=True, exist_ok=False)
    guard = Path(runtime) / 'pi-task-worker.py' if runtime is not None else None
    def command(argv, timeout):
        return {'argv': argv, 'guard': str(guard),
                'guard_sha256': hashlib.sha256(guard.read_bytes()).hexdigest() if guard else None,
                'timeout': timeout}
    files = {
        'worker.py': WORKER,
        'verifier.py': VERIFIER,
        'action.json': json.dumps(command(request['action'], budget['action_timeout_seconds'])),
        'check.json': json.dumps(command(request['verify'], budget['check_timeout_seconds'])),
        'plan.json': json.dumps({'objective': request['objective'], 'target': str(root),
                                'outputs': request['outputs'], 'retry': 'no automatic replay',
                                'recovery': request.get('recovery'),
                                'binding': binding,
                                'timeout_budget': budget,
                                'authority': 'supplied predicate only'}, indent=2),
    }
    for name, text in files.items():
        (directory / name).write_text(text + '\n', encoding='ascii')
    worker = str(relative / 'worker.py')
    verifier = str(relative / 'verifier.py')
    action = str(relative / 'action.json')
    check = str(relative / 'check.json')
    spec = {
        'schema_version': 1, 'task_id': task_id, 'objective': request['objective'],
        'worker': {'argv': ['{python}', worker, action], 'files': [worker, action, str(relative / 'plan.json')], 'timeout_seconds': budget['worker_timeout_seconds']},
        'outputs': request['outputs'], 'receipt_output': str(relative / 'receipt.json'),
        'retry': {'max_attempts': 1, 'retry_on': ['process_failure'], 'inner_tool_max_attempts': 0},
        'research': {'required': False},
        'verifier': {'argv': ['{python}', verifier, check], 'files': [verifier, check],
                     'timeout_seconds': budget['verifier_timeout_seconds'],
                     'negative_control': {'argv': ['{python}', verifier, check, '--negative-control'],
                                          'files': [verifier, check], 'timeout_seconds': budget['verifier_timeout_seconds']}},
    }
    if binding is not None:
        # The existing supervisor pins this entire contract and plan before
        # effects and rechecks them at acceptance. It owns the process trail.
        spec['project_binding'] = binding
    specification = directory / 'task.json'
    specification.write_text(json.dumps(spec, indent=2) + '\n', encoding='ascii')
    return root, specification


def checked_runtime(runtime, runtime_sha, engine_sha):
    for value, name in ((runtime_sha, 'runtime manifest hash'), (engine_sha, 'engine hash')):
        if not isinstance(value, str) or len(value) != 64 or any(char not in '0123456789abcdef' for char in value):
            raise ValueError(name + ' must be a lowercase SHA-256')
    runtime = Path(runtime).resolve(strict=True)
    manifest = runtime / 'runtime-manifest.json'
    if hashlib.sha256(manifest.read_bytes()).hexdigest() != runtime_sha:
        raise ValueError('Runtime manifest drift')
    for item in json.loads(manifest.read_text())['files']:
        file = (runtime / item['path']).resolve(strict=True)
        if not file.is_relative_to(runtime) or hashlib.sha256(file.read_bytes()).hexdigest() != item['sha256']:
            raise ValueError('Runtime source drift')
    engine = runtime / 'harness' / 'enforcement.py'
    if hashlib.sha256(engine.read_bytes()).hexdigest() != engine_sha:
        raise ValueError('Portable engine changed; no implicit version approval')
    return runtime


def runtime_engine(runtime, runtime_sha, engine_sha):
    """Load the exact already-reviewed supervisor, without a second verifier."""
    runtime = checked_runtime(runtime, runtime_sha, engine_sha)
    source = runtime / 'harness' / 'enforcement.py'
    source_bytes = source.read_bytes()
    if hashlib.sha256(source_bytes).hexdigest() != engine_sha:
        raise ValueError('Workflow engine source changed before loading')
    specification = importlib.util.spec_from_file_location('pi_workflow_bound_engine', source)
    engine = importlib.util.module_from_spec(specification)
    # A timestamp-valid bytecode cache is not the reviewed source. Execute only
    # the exact byte buffer whose hash was checked above, without cache reads.
    exec(compile(source_bytes, str(source), 'exec'), engine.__dict__)
    return runtime, engine


def execute(request, runtime, runtime_sha, engine_sha, *, binding=None):
    runtime, engine = runtime_engine(runtime, runtime_sha, engine_sha)
    root, spec = prepare(request, runtime, binding=binding)
    binding = json.loads(spec.read_bytes()).get('project_binding')
    receipt = engine.run_task(root, spec)
    attribution = {} if binding is None else {
        'binding': binding, 'binding_sha256': canonical_sha256(binding)}
    if receipt['status'] != 'accepted':
        return {'status': 'failed', 'run_id': receipt['run_id'], 'reason': receipt.get('reason'),
                **attribution,
                'timeout_budget': timeout_budget(request),
                'authority': 'none', 'task_root': str(root), 'task_spec': str(spec)}
    checked = engine.verify_receipt(root, spec, spec.parent / 'receipt.json')
    return {'status': 'supplied_predicate_passed', 'run_id': checked['run_id'],
            **attribution,
            'timeout_budget': timeout_budget(request),
            'authority': 'tested', 'task_root': str(root), 'task_spec': str(spec),
            'receipt': str(spec.parent / 'receipt.json'),
            'limits': 'Not semantic goal acceptance, physical authorization, or a shell sandbox'}


if __name__ == '__main__':
    try:
        if len(sys.argv) < 4:
            raise ValueError('runtime path and reviewed runtime hashes are required')
        runtime_sha, engine_sha = sys.argv[2:4]
        runtime = checked_runtime(sys.argv[1], runtime_sha, engine_sha)
        if '--interactive-owner' in sys.argv[4:]:
            # Reuse reviewed ownership cleanup; no second attempt/acceptance core.
            sys.path.insert(0, str(runtime))
            spec = importlib.util.spec_from_file_location('owned_cleanup', runtime / 'pi-task-worker.py')
            cleanup = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(cleanup)
            if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0) != 0:
                raise OSError('Cannot enable child ownership cleanup')
            request = json.loads(sys.stdin.buffer.readline())

            def cancel(*_):
                for pid in cleanup.owned_children(os.getpid()):
                    cleanup.stop_owned_tree(pid)
                print(json.dumps({'status': 'cancelled', 'authority': 'none',
                                  'reason': 'Owner cancelled; partial evidence retained, no replay'}))
                raise SystemExit(130)

            signal.signal(signal.SIGTERM, cancel)
            signal.signal(signal.SIGINT, cancel)

            def watch_owner():
                os.read(0, 1)
                os.kill(os.getpid(), signal.SIGTERM)

            threading.Thread(target=watch_owner, daemon=True).start()
        else:
            request = json.load(sys.stdin)
        binding = None
        if '--native-workflow-request' in sys.argv[4:]:
            if not isinstance(request, dict) or set(request) != {'request', 'binding'}:
                raise ValueError('Native workflow envelope fields differ')
            binding = request['binding']
            request = request['request']
        try:
            result = execute(request, runtime, runtime_sha, engine_sha, binding=binding)
        finally:
            if '--interactive-owner' in sys.argv[4:]:
                for pid in cleanup.owned_children(os.getpid()):
                    cleanup.stop_owned_tree(pid)
        print(json.dumps(result))
        raise SystemExit(0 if result['status'] == 'supplied_predicate_passed' else 1)
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({'status': 'rejected', 'reason': str(error), 'authority': 'none'}))
        raise SystemExit(2)
