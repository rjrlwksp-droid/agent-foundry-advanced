# Audit a project and repair a plan

Start with a project directory or one blueprint. The commands in this guide work offline. They never start workers, import the project, run its tests or search the computer for conversations.

```sh
afa audit . --plan examples/parallel_refactor_plan.json --html ../overview.html
afa prescribe examples/parallel_refactor_plan.json --out ../review.json
```

`audit` shows the first eight findings. `prescribe` lists every finding in priority order and prints any selectable change IDs. Both accept `--json`, `--out` and `--html`. Use new output names. Keep JSON and terminal reports private because they include relative file names, role IDs, hashes and proposed values. The offline HTML contains counts, rule names and scores only.

## Read the evidence

- **Project.** The scan reads `blueprints/**/*.json`, role files in `agents/`, skill instructions under `skills/` and Python test imports. Use repeated `--plan` for other locations. Environment directories, hidden history, links and build output are excluded. Only agent and skill definitions are considered under recognized host folders. Select a project root, never an account profile. Large or unreadable inputs can be skipped or stop a scan. Review the skipped count.
- **Test references.** A direct import, alias or relative import can show which test files mention a module. A link does not show execution or coverage. Dynamic loading and indirect integration tests can be missed. Role descriptions are checked for wording about purpose, inputs, outputs, limits and verification. Treat those findings as prompts for manual inspection.
- **Design, up to 80 points.** Check contracts, allowed work, safety, reporting and separation of roles from procedures. Each worker needs at least 72 points and no failed design check. Schedule and isolation rules also have to pass. A generated plan leaves the unit-test declaration unconfirmed. Confirm relevant tests before changing it.
- **Operation, up to 20 points.** Supply one or more `--run-dir` arguments to count checked runs of the same normalized blueprint. Without matching evidence the score stays zero, even if the plan includes retrospective notes. The existing rubric counts completed work and retrospective notes separately. A new design can pass without a run history.

```sh
afa audit ../plan.json --run-dir ../candidate-01 --run-dir ../candidate-02
```

AFA checks each local receipt against the plan digest, trace, participant and reviewer sets, review results, summary and patch. A trace counts once. Unmatched, incomplete and altered records block the audit. Runs made before 0.4 lack this evidence. Local hashes detect inconsistencies, but someone with write access can replace all files. Use [`afa verify`](commands.md#scoped-code-candidates) to repeat the project's actual checks. A test fixture or an offline plan cannot establish live service availability.

`READY` means all selected plans passed these static checks. `REVIEW` leaves findings or a project with no plan for a person to inspect. `BLOCKED` returns exit code 1 and still produces a report. Invalid commands and unusable paths usually return 2. A successful preview can describe a result that still needs work. Check `ready` before relying on it.

## Try one approved change

From the source checkout, create a disposable copy of the example with one missing time limit. The original example stays intact.

```sh
python -c "import json,pathlib; p=json.loads(pathlib.Path('examples/parallel_refactor_plan.json').read_bytes()); del p['agents'][0]['bounds']['timeout_sec']; json.dump(p,open('../incomplete.json','x',encoding='utf-8'))"
afa prescribe ../incomplete.json --out ../changes.json
```

The missing limit produces `BLOCKED`. Review the proposed timeout of 300 seconds and the worker ID. Preview the change first.

```sh
afa repair ../incomplete.json --from ../changes.json
afa repair ../incomplete.json --from ../changes.json --approve core-builder.bounds.timeout_sec --apply --out ../revised.json
afa check ../revised.json --json
```

Repeat `--approve` for each selected ID. Only missing limits (300 seconds or 8 steps), a missing report path (`runs/<role>/report.json`) and a missing stop-and-review policy have automatic suggestions. Existing timeouts, tool choice, models, privileges, allowed files, test claims, verification commands and custom fields are preserved. AFA recomputes the proposals and checks the source digest again before saving. A stale proposal, duplicate selection, remaining blocker or occupied output path stops the write. Inspect the resulting file before using it. No plan is executed or installed by `repair`.

## Three separate decisions

1. Use `afa doctor --primary TOOL` to check an installed executable. Add `--pair` to require the second tool. This inventory can query a provider catalog and does not prove login or billing status.
2. Use `afa audit` for local design and evidence checks. Its score never changes routing or grants permission to share code.
3. For a scoped run, define an external [policy](../examples/policy.json). Optional `preflight_checks` use the same list-of-argument-lists format as `checks` and run on the clean starting commit before workers. Required `checks` run on the combined candidate before review and again before export. They need to be repeatable. All commands in a phase share one fresh directory. A nonzero exit or timeout stops the run. The caller is responsible for trusting test code and for making zero discovered tests a failure.

The [design notes](../DESIGN.md) describe what is pinned. The [test guide](testing.md) describes the offline fixtures.
