# Verification guide

[Home](../README.md) · [Architecture](../DESIGN.md)

The test suite needs Python 3.10+ and Git with `merge-tree --write-tree`. Run from the repository root. It uses temporary directories and synthetic data.

```sh
python -B -X utf8 -m unittest discover -s tests -v
python -m agent_foundry route "Create 8 independent images"
python -m agent_foundry check examples/parallel_refactor_plan.json --json
python -m agent_foundry quota --demo --json
```

The optional bridge checks use a local copy of [assemble.py at dd9c3e1](https://github.com/Dominic-DK/llm-assemble/blob/dd9c3e10ddada7e0c78e95108e3ff981c7e8c91f/scripts/assemble.py). Obtain and review this independently. The reference file used in testing had SHA-256 `3b47fcb8e80dc80bfbc240b2119e16a3710424801d19fb5b7f6e32d85446a5ce`. Set `ASSEMBLE_FOR_TEST` to its **absolute** path before running the tests. With that variable absent, optional checks are skipped and the isolated controller uses a synthetic gate. A configured script is executable code.

```powershell
$env:ASSEMBLE_FOR_TEST = (Resolve-Path ../llm-assemble/scripts/assemble.py).Path
python -B -X utf8 -m unittest discover -s tests -v
```

```sh
ASSEMBLE_FOR_TEST="$PWD/../llm-assemble/scripts/assemble.py" python3 -B -X utf8 -m unittest discover -s tests -v
```

## What the checks cover

| Layer | Real behavior exercised | Substitute |
| --- | --- | --- |
| Planning and dispatch | Unbound previews, both tool orders, opt-in sharing, independent queues and failure stops | Model calls |
| Artifacts | PNG structure, checksums, duplicate detection, safe paths | Generated test PNGs |
| Quota | Account-bound estimates, duplicate detection, gaps, expiration, response shapes, local HTTP server and a real stdio subprocess | Simulated account and provider data |
| Code | Temporary Git repositories, separate copies, concurrent writers, reversed builder and reviewer roles, model mismatch checks, serialized integration, verified bytes and branch state, patch creation and replay checks | Builder and critic answers |
| Project health | Static import links, bilingual role signals, no home scan, private JSON, aggregate HTML, explicit approvals, stale reports, matching receipts, duplicate traces | Project fixtures and checked runs with simulated workers |
| Review evidence | Optional source preflight, required checks before and after review, failure stops, missing programs and modified evidence | Provider responses |
| Plugins | Four manifest structures, common version and skill, credit and tool-neutral introductions | Host loaders require separate validation |
| Optional bridge | Actual `assemble.py gate --require-observed-coverage` on synthetic reports | Provider invocation and observed-file fixtures |

To exercise the application interface without any login, start `afa quota --demo --serve`. Inspect both URLs at phone and desktop widths, toggle the language and confirm each view displays four labeled examples. Use `afa quota --demo --widget` on a graphical desktop with Tk.

For a live capability check, `afa doctor` reads installed CLI versions, features and the AGY model catalog. `afa quota` requests usage for the configured logins. Both can contact the providers. Neither starts a model turn. Live image generation and a real independent model review require separate, authorized inputs. Passing the offline suite does not prove the availability, cost or quality of those services.

## Local diagnostics

Run [the repair example](health.md#try-one-approved-change) with fresh output paths. Verify that the old plan is byte-for-byte unchanged and the revision differs only at the approved field. Open the HTML overview with the network disabled. It should contain no role IDs, paths, test output or project prompts. See [host validation](plugins.md) before enabling any plugin.

## Distribution check

```sh
python -m pip install build
python -m build
```

Install the resulting wheel in a fresh environment, leave the checkout and run `afa --version`, `afa quota --demo --serve` and `afa plan "Check module discovery" --primary agy --owned src --json`. The package must include the web assets and the three built-in skill documents. Source-only examples stay in the repository.
