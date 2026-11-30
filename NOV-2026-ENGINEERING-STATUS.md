# November 2026 engineering status

**Reviewed:** 30 November 2026
**Current update parent:** `e14cd253215caa31887d3b402b090e3f7a82b0a7`
(merged PR #101).
**Earlier reconciliation baseline:** `c8eb2878f4fbe3daf2c5a3e2addaa98788496fbc`
(9 November 2026).
**Scope:** reconcile portable source with work since the previous public
update. A source port, a package test and adoption by an installed home are
different milestones.

## Same-card handoff and continuation — 30 November

The portable adapter now lets a Pi session hand off its settled work and another session
continue on the original card. It extends the existing lifecycle adapter and
the pinned Hermes transaction, run and event primitives. It does not import
the private dispatcher or add a new scheduling service.

A handoff retains the original baseline, phase, claim and run, a concrete next
action, and verified evidence with its original provenance. Resumption uses
the existing claim operation and acknowledges the exact handoff hash. Receipt
and output bytes are rechecked; old work is not relabelled as a new session's
execution. Selective criterion revisions still invalidate only affected
coverage. Independent review excludes every contributing implementation
session in the accepted handoff lineage.

The host must finish auditing admitted work before ending its phase. An
unresolved effect, pending owner input, pause or cancellation retains the
existing hold. A cooperative handoff needs at least one newly observed
successful operation in the current run; that structural progress check does
not establish useful semantic progress. Its current native transition receipt
suppresses immediate automatic continuation by the old session. Historical
transcript text cannot recreate that process-local boundary or release a
successor's claim.
Only actual owner input or explicit resume clears the established boundary;
extension-generated input and model/session lifecycle events retain it.

Later private source recovery distinguishes an installed phase-exit repair
from subsequent held recovery attempts. A successful module install or a
diagnostic snapshot does not establish that an original blocked task resumed
or completed. The private dispatcher differs from the public Hermes pin even
where the database modules match. This portable slice keeps Hermes866 and
leaves automatic worker dispatch, evaluator-outage retries, process-exit
reconciliation and real-use adoption as separate work.

## Frozen criteria and native review — 30 November (PR #101)

PR #101 connects the original task binding to the existing Hermes
claim and review APIs. An opt-in lifecycle contract retains the captured owner
request, full card definition, goal, criteria and reopen trigger. Plan changes
are appended to the same card and invalidate the named criterion revisions.
They cannot replace the original goal or weaken the frozen requirements.

Supervised work on these cards requires the actual session's live native claim.
Its receipt binds that native run, implementation/review phase and selected
criterion revisions. Review handoff requires observed, verified receipts that
cover the current criteria. Completion requires a separate native review
session and current reviewer evidence; implementation receipts cannot double
as review evidence. Changed source, expired or superseded claims, missing
coverage and uncertain transitions are held without replaying the work.

This is a portable structural acceptance contract for the existing Pi route.
The supplied checks and reviewer still determine whether the result satisfies
the user's intent. A different session does not establish an independent
human or model family. The feature does not add a dispatcher, change installed
Hermes source, or establish continuous useful work in an adopted home.

Source recovery corrected an earlier dependency assumption: the newer local
checkpoint was a private rig source revision, not an upstream Hermes release.
The relevant native database modules match the current public Hermes pin.
The lifecycle port therefore keeps `866332bfb52c46e543143b2620a9aeee8bce9c77`.

## Original task binding and closeout — 30 November

PR #100 extends the existing Pi coordinator and
supervisor. Admission captures the actual session/call, original project and
card, submitted input and full current task definition. The supervisor pins
that binding in its existing contract and plan. A delayed result is audited
against its original card, and changed or unmatched evidence is held with
the original result preserved.

Closeout now reuses the pinned supervisor's receipt verification and checks
the live original card and definition. A sibling card cannot consume the
receipt, and a changed requirement cannot inherit its earlier closeout.
Historical unbound receipts remain readable; replaying their effects is not
a migration procedure. Closeout is still verified-operation guidance, with
no independent-review or board-completion authority.

This closes one concrete gap in the lifecycle row below. It does not establish
the complete definition-of-done workflow. The local finish/handoff repair and
the native Hermes artifact-review/continuation work are separate source
tracks. Later native review attempts in the original lifecycle
track still refused independent Done, even where an assessment document said
accepted. The public port preserves that distinction.

## Earlier source update — 29 November

The source review found four bounded changes that can be reproduced without
the original machine, its services or private project data. They extend the
existing research, managed-child, SSOT and model-service components.

| Component | Previous failure | Updated behavior |
| --- | --- | --- |
| Research mining | A returned mining result did not retain enough evidence to reconstruct the effective SDK call and its termination. | Bounded per-call observations record the effective request, transport outcome, provider terminal event and SDK response. Final results and consensus inputs are rebuilt from immutable call and settlement records. Missing or altered evidence cannot gain complete observed coverage. |
| Managed child | Text from a length-limited or otherwise unfinished child could be reported as a successful return. The provider request was not checked at the final payload hook. | A return requires a normal `stop` and nonempty, well-typed final text. The effective provider payload must match the admitted model, system instructions, delegated prompt and tool scope before it is sent. |
| Required acceptance paths | A verifier's zero exit status could leave a declared behavior untested. | An optional required-path contract binds passing JUnit cases to the current run, manifest and profile. Missing, skipped, failed, duplicated, stale or changed evidence refuses acceptance. The matrix adapter projects the contract; the unittest adapter emits its bound JUnit evidence. |
| Model-service lease inspection | A descriptor disappearing while `/proc/<pid>/fd` was being inspected could abort otherwise valid startup. | Ignore only that individual vanished descriptor. The exact inherited lease is still required; process loss, permission failures and directory failures retain the existing refusal and owned-child cleanup. |

The research and managed-child changes preserve the selected model,
existing provider transport, project identity and parent ownership. They do
not introduce another model router, task database, verification authority or
background service. Required-path coverage is opt-in; existing manifests
without that contract retain their existing behavior.

The runtime files, focused tests and exact starting revision are listed in
[UPGRADES.md](UPGRADES.md). The existing
[release workflow](.github/workflows/offline-release.yml) checks the package
on Linux and Windows. Native Pi fixtures use the pinned SDK and controlled
responses; they do not measure the quality of a real model.

## What was already public

The 8 November work had already added source-pinned bounded tool replies,
stable Pi prompt sections, context redelivery, answer-first task
continuation, a read-only session catalogue, optional context telemetry,
read-only multi-GPU/GGUF discovery, and reviewed memory/Dream evidence
conversion. These should be extended in place.

The source comparison tool remains
[`scripts/pi_source_parity.py`](scripts/pi_source_parity.py). It takes an
explicit component mapping and reports hashes, sizes and differences without
copying source. Different bytes require semantic review: the public version
can contain stronger controls or deliberately different runtime bindings.

## Local work that still needs a portable integration

The following work exists at different stages in the original development
environment. It is not installed by this public update.

| Workstream | Evidence and useful behavior to retain | Remaining public integration |
| --- | --- | --- |
| Task lifecycle and definition of done | Original operation/card/definition binding, frozen criteria, selective revisions, native run ownership and separate-session review are adapted to the portable workflow. Closeout remains verified guidance. | Qualify useful work and adoption in the intended installed home. Preserve uncertain claims without replaying an effect. Native structural evidence does not prove the completeness of the criteria or the semantic quality of a reviewer. |
| Continuous native work | The portable Pi adapter now carries explicit same-card handoffs and original receipt lineage across native claims. Private source also contains dispatcher budget yields, evaluator-outage retries and phase-exit repairs; those dispatcher bytes differ from public Hermes866. | Qualify real use and any later scheduling integration through the existing route. Keep owner pause/cancel and uncertain effects held. Controlled native transitions do not establish worker-process exit parity, semantic progress or autonomous completion. |
| Research freshness | Local intake work preserves original observation dates, recovers indexing and acknowledgement failures, and avoids duplicate research jobs. | Adapt the existing public research request/outcome path and test stale evidence, delayed indexing and recovery without a second generation or rewritten receipt. |
| Model and GPU planning | Model-specific KV accounting, context slots, model settings and GPU/RAM offload have been investigated and exercised locally. | Publish reproducible capability and measurement contracts. Reservation, drain, swap and resume must use the selected owner's resource manager. Loaded weights alone do not establish an active request; low sampled utilization alone does not grant permission to evict a model. |
| Research synthesis and lessons | The observed-call repair makes execution reconstructable. | Candidate comparison, critique, assessment, synthesis and lesson applicability at the point of use remain separate integration work. Observations do not establish factual truth or independent model families. |
| Long-session and memory continuity | Context, source-bound capture and reviewed memory components already exist. | Qualify real model-generated compaction and later task recovery. Historical conversation summaries must not become new task authority or stand in for complete source archives. |
| Optional preview host | An isolated versioned preview-lifecycle proof exists. | Keep it separate until the public host integration, installation and user-facing workflow are accepted. It is not part of the default home. |

Model-specific throughput, private hardware placement and active service state
are not portable package guarantees. Private sessions, customer documents,
credentials, machine paths, model files and runtime receipts remain outside
this repository.

## Validation and adoption

Run the existing package checks from a clean checkout:

```bash
python -m pip install ruff==0.16.10
python -m ruff check .
python scripts/verify_ssot_release.py
```

Use the focused tests documented with each component. Native fixtures need
their exact runtime packages; a skipped native fixture is not a pass. The
research observation fixture uses controlled provider responses, and the
managed-child fixture tests delivery and cleanup without a real model.

### 30 November same-card continuation qualification

Thirty-three focused lifecycle tests pass with a transactional SQLite protocol
fixture and real supervisor receipts. They cover implementation and review
handoffs, selective criterion changes, original aliases, contributor exclusion,
owner races, a retried commit, failed rollback and postcommit uncertainty.
The host fixtures pass 61 lifecycle controls and 26 projection controls. The
16-test conversation/intake suite and existing workflow-binding regressions
also pass. Repository Ruff, whitespace checks and all seven offline self-tests
pass.

The actual Pi1.4/Hermes866 continuation journey passes 31 controls on the frozen
executable source. One original card crosses six native runs and five distinct
SDK sessions, with four actual supervisor receipts and four workflow admissions.
Implementation and review both hand off and resume using exact acknowledgements.
The final review run completes with the earlier review's original receipt and
does not execute another workflow action. The fixture makes no model or network
calls; its predicates and memory-readiness event are explicit controlled inputs.

Independent read-only verification checks the native SQLite history, session
journals, receipt/spec/plan bindings and both continuation edges. All 156
installed manifest entries match their pinned bytes. The original definition,
baseline and receipt attribution remain intact. Actual owner pause prevents an
otherwise eligible resume. The terminal cancellation control specifically proves
that intake exclusion preserves completed history; focused intake cases cover
eligible-scope cancellation.

Earlier fixture attempts are retained. The first passed 25 implementation
continuation controls. The second exposed a test assumption that a review
session would reuse the implementation's navigation label. The native review
handoff correctly kept its own original binding. The final fixture derives
each phase's expected alias from that actual binding; production code did not
change between these native attempts.

Complete Linux and Windows release gates qualify the published head through the
existing workflow. These controlled results establish structural continuation;
real-model quality, automatic worker-process exit and installed-home adoption
remain separate.

### 30 November native lifecycle and review qualification (PR #101)

Nineteen lifecycle tests pass with a transactional SQLite board protocol double
and real supervisor receipts. They cover original-source refusal, frozen
criteria, current claims, exact criterion coverage, separate review, source
and database races, and preservation of committed effects after an error.
One regression retains the unaffected part of a receipt covering two criteria
after only one criterion changes. Captures containing image attachments refuse
before mutation because the current capture has no image-content custody.

Seventeen operation-binding tests pass. The complete coordinator fixtures
cover 41 lifecycle controls and the earlier 40 operation-binding controls;
the workflow host has 30 controls and the bounded board projector has 23.

The actual Pi 1.4/Hermes866 journey passes 14 checks on the final executable
source bytes. One original card passes through implementation, requested
review, changes, corrected implementation and a separate review to native
Done. Three distinct Pi sessions create three real supervisor receipts and
three host observations. Four native runs retain their individual outcomes.
There are zero provider calls and zero network requests; the literal fixture
checks and explicit memory-readiness fixture do not establish model quality,
natural autonomous compliance or installed-home adoption.

The final runtime manifest and its home pin match. The only source difference
introduced while that fixture ran was a README clarification of the attachment
boundary; its executable source hashes match PR #101. Both complete release
gates subsequently passed for its reviewed head in
[run 46422502976](https://github.com/scruge1/stuaim/actions/runs/46422502976).

The full local gate ran 1,156 Python tests and all seven offline self-tests.
Its result was failed. One wrapper still expected 21 projector controls after
the suite grew to 23; that expectation was corrected and the focused wrapper
passed. The remaining five failures are four process-tree checks requiring
the missing procfs children interface and the local-CPU bootstrap's 20 GiB
free-space requirement. The larger workspace volume was used for this run.
The process and capacity guards remained unchanged; the independent CI gates
qualified that final commit on their supported hosts.

### 30 November original-operation qualification (PR #100)

The focused coordinator fixture passes 40 controls. The complete host
extension fixture passes 23 controls, including missing/changed admission,
inherited fork entries, incorrect returned bindings and standalone-session
compatibility. Fourteen Python workflow-binding tests include real action,
negative-control and verifier subprocesses, source drift during closeout,
cross-task receipt reuse and portable control-path spelling. The existing
project-workflow, budget, recovery, predicate and enforcement suites remain
part of the focused qualification.

The actual Pi 1.4/Hermes fixture passes all 23 binding checks through a managed
child, supervised operation and original-card closeout. It uses synthetic SSE
responses and an explicit memory observation, with no actual model inference
or network requests. The root remains `todo`; closeout remains guidance. The
last portable control-path comparison is additionally checked against the
retained native operation without replaying its action. This is fixture
qualification, not adoption by an existing installed home.

The initial complete local command ran 1,129 Python tests and all seven
offline self-tests. Its overall result was **failed**: four process-guard
tests require a procfs children interface absent from this executor, and two
bootstrap checks met the temporary volume's 8 GiB refusal. Rechecking the
bootstrap tests on the larger workspace volume passed the general plan; the
local-CPU plan correctly retained its separate 20 GiB requirement. No
process-ownership or capacity check was relaxed. The complete Linux/Windows
CI gates must qualify the published commit independently of these local
environment limitations.

### 29 November candidate results

The local source candidate passed Ruff 0.16.10 and the focused Python suites:
78 research tests, 16 home tests, 5 managed-child tests, 60 required-path and
controller tests, 23 model-service tests, 9 download/retry tests and 10 workflow
media tests. The actual Pi 1.4 research fixture passed 37 controls; the actual
Pi 1.4/Hermes managed-child delivery fixture passed 23. Both native fixtures
used synthetic responses with no network requests or model inference. The
delivery-only run did not repeat the parent-loss process-kill qualification.

The initial complete local release command ran 1,110 Python tests, with 46 skips, and all
seven offline self-tests. It returned **failed**, with eight failing/erroring
tests in its two unit-test groups. One was the published demo's controller
source pin: the real capture workflow regenerated its evidence against the
changed controller, and the subsequent 10-test media suite passed. Existing
visual assets remain pinned to their original capture; their rendered fields
were unchanged.

The other seven failures have these recorded causes:

| Affected checks | Finding | Release implication |
| --- | --- | --- |
| Four process-guard cleanup tests | This host exposes pidfds and process status but omits `/proc/<pid>/task/<tid>/children`. The existing descendant-discovery probe does not detect that restriction. A representative owned-descendant failure reproduces on both the unchanged public baseline and this candidate; the relevant source and tests are byte-identical. | Qualify on a host with the required interface, and separately repair the incomplete capability probe. Do not count this host as proof of process-tree cleanup. |
| Two native session-owner tests | This Node 24.22.3 binary reports its process name as `MainThread`, while the previous owner recogniser required a smaller set of Node/Pi names. Both tests failed identically on the unchanged baseline. | A follow-up admits `MainThread` to candidate inspection while retaining the actual Node executable, CLI, UID and session checks. Explicit foreign/missing-executable controls and the existing real-Node cases qualify that repair. |
| One local-CPU bootstrap test | The selected volume's total capacity is below the bootstrap's required 20 GiB free space. | Repeat on a sufficiently provisioned volume. The resource admission check remains enforced. |

The first public CI run on commit `41b32e1` passed the complete Windows release
gate and reproduced only the two session-owner failures on Linux. That finding
led to the follow-up above. Public requalification is tracked in
[PR #99](https://github.com/scruge1/stuaim/pull/99); the initial local release
result remains failed. Baseline comparisons do not waive checks. No installed
home or real-model workload was upgraded or qualified by these package tests.

Existing homes retain source and helper pins. Review their selected source
revision, stage the normal runtime update, and verify the installed home
after activation. Do not replace private installed files wholesale or infer
target adoption from a successful repository build. Keep the prior revision
available for rollback and retain task, session and acceptance evidence.

## Remaining release work

Continue the existing [parity issue](https://github.com/scruge1/stuaim/issues/79)
for unported runtime behavior. Review the existing memory-observer and full
profile drafts against the current source instead of opening duplicates.
Branding and optional preview work are independent of these runtime repairs.

The known long session-bucket filename failure also needs its own portable
reproduction and repair. Passing a test from a short temporary directory does
not resolve a path that exceeds the target filesystem's component limit.

The earlier audit and merge history are retained in
[PI-HARNESS-PARITY-2026-11.md](PI-HARNESS-PARITY-2026-11.md) and Git history.
Use this dated reconciliation for current scope; do not use an old planning
table as evidence that every item is still missing or has been completed.
