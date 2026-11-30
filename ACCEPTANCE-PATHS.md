# Required acceptance paths

A verifier can exit successfully while a required behavior was skipped or
never selected. An optional `path_coverage` object in an existing SSOT stage
makes those required test identities explicit. The original project manifest
remains the source of requirements; this feature does not create a second
requirement registry.

## Add the contract to an existing stage

The following object belongs in the stage alongside its existing `id`,
`requirements`, materials, outputs and independent verifier:

```json
{
  "path_coverage": {
    "schema_version": 1,
    "profile": "result-component",
    "paths": [
      {
        "id": "result-reopen",
        "requirements": ["REQ-001"],
        "expected": "Reopening the saved result returns its required content.",
        "tests": [
          {
            "classname": "test_result.ResultPaths",
            "name": "test_reopen"
          }
        ]
      }
    ]
  }
}
```

Every stage requirement must be represented by at least one declared path.
Every path needs at least one exact JUnit `classname`/`name` pair. Path IDs and
selectors must be unambiguous. The example assumes `REQ-001` is an existing
reviewed stage requirement and `test_result.ResultPaths.test_reopen` is a real
independent test. The controller does not judge whether that test adequately
checks the written expectation; that remains part of reviewing the contract.

## Use existing unittest tests

For a stage named `build`, the existing verifier can use this argument array:

```json
["{python}", "-m", "ssot.unittest_paths", "--stage", "build", "--test-dir", "tests"]
```

Its negative-control argument array uses the same entry point and adds
`--negative-control`. Keep the selected tests and their support files in the
existing verifier's source-file inventory. The stage still needs all normal
SSOT verifier fields, source bindings and independent final acceptance; see
[BLESSED-SSOT.md](BLESSED-SSOT.md) and the existing enforced-task example.

The adapter runs only the exact tests named by the selected stage contract.
Skipped tests, expected failures, unexpected successes, failed subtests and
loader/setup errors do not count as passing required behavior. It does not
silently replace missing tests with a wider discovery run.

The host supplies `SSOT_RUN_ID`, `SSOT_MANIFEST_SHA256`,
`SSOT_COVERAGE_PROFILE` and a fresh `SSOT_PATH_REPORT` destination. The adapter
refuses a mismatched manifest or profile and an existing report path. Do not
set these fields by hand to reuse an old report. Running the adapter outside
the admitted stage is not acceptance.

## Other JUnit producers

An existing independent verifier may write JUnit directly to the supplied
report destination. Include the host's run ID, manifest hash and profile as
JUnit properties under those same names. The report must identify every
declared passing case. Missing, skipped, failed, duplicate or ambiguous
required cases refuse acceptance even if the verifier process exits zero.
Malformed, oversized, deeply nested and DTD-bearing XML is rejected.

The controller creates separate negative and positive report destinations,
captures the positive regular file, and retains its bytes and hash. A changed
or missing retained report invalidates the corresponding live verification.
Producer-written status files cannot substitute for this independent report.

## Reuse a project coverage matrix

If the project already owns a Markdown coverage inventory, the optional
`scripts/project_matrix_paths.py` adapter can validate its marked JSON block
and project one selected profile:

```bash
python scripts/project_matrix_paths.py path/to/project-matrix.md --check
python scripts/project_matrix_paths.py path/to/project-matrix.md --profile result-component
```

The marker pair is `STUAIM-PATH-INVENTORY-V1 BEGIN` and
`STUAIM-PATH-INVENTORY-V1 END`, each inside an HTML comment. The block between
them contains one fenced JSON inventory. Its schema and examples are covered
by `tests/test_project_matrix_paths.py`. Review the projected contract through
the existing manifest workflow. `--check` reports structural validity and
unbound paths; it does not run tests or establish acceptance. A selected
profile with unresolved test bindings cannot be projected as complete.

Stages without `path_coverage` keep their current behavior. The feature checks
declared paths; it cannot prove that the reviewed path inventory is complete
or turn component tests into end-to-end product acceptance.
