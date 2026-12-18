# Command reference

[Home](../README.md) · [한국어](../README.ko.md) · [Monitoring](quota.md) · [Design](../DESIGN.md)

## Install

Use Python 3.10 or later. For shared code snapshots or candidate verification use Git 2.38+ with `merge-tree --write-tree`. The CLI uses a single Python package with no third-party runtime dependencies. The web dashboard needs a modern browser. The floating widget uses the optional Tk toolkit.

In PowerShell, from the cloned directory, a private environment can be placed beside the checkout.

```powershell
python -m venv ..\afa-env
..\afa-env\Scripts\python.exe -m pip install .
..\afa-env\Scripts\afa.exe route "Explain the error"
```

On Linux or macOS, use `python3 -m venv ../afa-env`, then `../afa-env/bin/python -m pip install .` and `../afa-env/bin/afa`. Use the same OS environment for Python, Git and worker CLIs. A Windows npm shim on a WSL path is not a Linux installation. Monitoring a separate WSL login from Windows is independent of worker execution.

Run `afa doctor` for the adapter inventory, including versions, Codex image feature availability and the AGY model catalog. Add `--primary TOOL` for just one adapter. With `--primary TOOL --pair` both must be available. An explicit model is checked against the AGY catalog when applicable. It cannot confirm that a model will answer, that a subscription covers a request or that an image tool will create a file. Run `afa --help` or a subcommand with `--help` for exact flags.

## Local project checks

```sh
afa audit . --plan examples/parallel_refactor_plan.json
afa prescribe ../plan.json --out ../advice.json
afa repair ../plan.json --from ../advice.json
```

The last command previews a revision. See [project health and approvals](health.md) for applying specific changes to a new file and matching run evidence. [Host plugins](plugins.md) use the same CLI.

## Prompt routing

`afa route` is offline. `afa run --dry-run` shows the same decision for prompts. A prompt starting with a recognized tag selects a route. Alternatively, set `--mode`. Conflicting selectors fail before dispatch.

| Mode | Accepted tags | Output |
| --- | --- | --- |
| `solo` | `[solo]`, `[단독]` | One answer or one image queue on the selected tool |
| `parallel` | `[parallel]`, `[병렬]` | Independent implementation and risk perspectives |
| `review` | `[review]`, `[외감]`, `[교차검토]` | A primary assessment and a separate search for counterexamples |
| `images` | `[images]`, `[이미지]` | Two queues with disjoint numbered PNGs |
| `auto` | `[auto]` or no tag | Local keyword and count matching |

1. Explicit single-provider wording suppresses cross-provider routing. It conflicts with an explicit multi-provider request.
2. Questions about a method or cost normally stay solo. Independent review phrases select review. Dependency and continuity cues keep an automatic image request together.
3. An image creation verb, an image noun and a numeric count trigger image planning. Four or more independent items qualify by default. Naming both tools or asking for parallel execution can split two or more items. A count or JSON array explicitly requests image jobs. Each independent job starts with an empty directory.
4. An explicit request for parallel analysis selects two readers. Other requests stay with the primary tool.

Language detection is a convenience. A request to write a program that creates images can be ambiguous. For sensitive work select `--mode solo` and review the preview. Explicit `--mode images` can override continuity heuristics. For consistent characters avoid a batch entirely and describe the sequence in one solo prompt.

```sh
afa route "Create 7 independent cover images"
afa route "[review] Check the order limit"
afa route "[solo] Generate a test plan"
afa route "Create a matching set" --items examples/briefs.json --mode images
```

Use `-` to read a prompt from standard input. It prevents the prompt from appearing in AFA's arguments. Your shell can still save command history. Use `--prompt` if the last words of a request end in `.json`. A missing blueprint path otherwise causes an error.

## Connecting tools

The two direct adapters are [Antigravity CLI](https://antigravity.google/docs/cli/headless/) (`agy`) and [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode) (`codex`). Choose either for solo work. Install and sign in to both official CLIs if you want to split a request. Each CLI manages its own login.

Without a configuration, `afa route` and `afa run --dry-run` describe the roles `primary` and `peer`. Use `--primary` to see how the same plan maps to installed tools. The following commands are offline and work even when neither tool is installed.

```sh
afa route "[review] Find gaps in the order limits"
afa route "[review] Find gaps in the order limits" --primary agy
afa route "[review] Find gaps in the order limits" --primary codex
```

| Chosen primary | Solo tool or first reader | Second reader or independent critic |
| --- | --- | --- |
| `agy` | Antigravity | Codex |
| `codex` | Codex | Antigravity |

A live prompt needs a selected primary. Save it in a private JSON file and pass `--config PATH`, or use `--primary` for one invocation. A command-line choice takes precedence. For example, these two independent configurations reverse the tool order.

```json
{"primary": "agy"}
```

```json
{"primary": "codex", "reviewer": "carbon"}
```

In the second example, `carbon` requests an available non-orchestrator Carbon variant from the AGY model catalog. The alias is optional. To request one exact model, supply its ID. Without a reviewer setting the peer uses its configured model or CLI default for direct reviews. Changing the primary may require changing a provider-specific reviewer setting as well. There is no automatic fallback.

**Updating from 0.2.** Set `primary` explicitly before a live prompt or before generating a scoped code plan. Add `reviewer` if you previously relied on a particular reviewer. Existing saved plans carry their own backends. Read the plan before reusing it.

## Live requests

The following examples can send your prompt to hosted services. Run only the examples you intend to authorize.

```sh
afa run "[solo] Explain stable sorting" --primary agy
afa run "[review] Check this claim: all sorts are stable" --primary codex --allow-external
```

- **Solo** runs in the selected workspace with read-only controls by default. `--write` permits direct edits. Use version control before enabling it. Only scoped code plans use the candidate checks. The Codex adapter runs `codex exec --ephemeral --ignore-user-config`. The AGY adapter uses headless mode with sandbox settings and requests `accept-edits` for writes.
- **Parallel and review** send the prompt to separate working directories. `--context head` includes every supported regular tracked file from the current commit. A dirty source is refused. Tracked files may contain sensitive information. Check the entire snapshot before sharing it. The original Git metadata and untracked files stay out of the snapshot.
- **Review** accepts `--review-model MODEL_ID` to select a model for the second reader. If a request explicitly asks for a Carbon review, choose the AGY adapter as the peer. Conflicting model choices stop. The AGY adapter checks requested models against `agy models`. AFA records host model IDs only when the CLI reports them.
- **Images** alternate independent jobs between the primary and peer on a split request. Each queue handles one item at a time. The adapters request the built-in GPT Image and [Nano Banana 3](https://antigravity.google/blog/nano-banana-3/) tools. Host models and image tools have separate identities. A failure stops new jobs on that queue and leaves completed results available. Foundry checks PNG structure, dimensions, CRCs and duplicate SHA-256 digests. Visually inspect the results. A PNG alone cannot establish which engine created it.

`--allow-external` permits sending the task to an additional provider for one invocation. Two readers, split images and cross-provider blueprints require this flag. A single primary can also use a hosted service. Provider accounts, installed plugins, trust settings, plan limits, model availability and billing still apply.

The default `subscription-only` policy removes common API key and endpoint overrides from child environments and sets the corresponding policy for llm-assemble. Direct adapters rely on the official CLI login and cannot guarantee its billing source. Check the active login before use. AFA never switches to another account or reassigns work when a limit is reached.

## Scoped code candidates

Use this path for parallel writes that should reach a single integration point. It works best for small, clean Git repositories with a named branch, regular tracked files and self-contained tests. Keep plans, policies, tooling and output directories outside the repository.

1. Obtain and review [llm-assemble](https://github.com/Dominic-DK/llm-assemble/tree/dd9c3e10ddada7e0c78e95108e3ff981c7e8c91f) separately. The adapter was tested against the `gate` interface of that revision. Its full `run` command invokes its own backend CLIs and uses its own isolation. Pass a trusted `--assemble-script`, an `assemble_script` setting or the `AGENT_FOUNDRY_ASSEMBLE_SCRIPT` environment variable. The conventional default location is `~/.agents/skills/llm-assemble/scripts/assemble.py`. No dependency is downloaded automatically.
2. Define a trusted policy file containing disjoint write scope and one or more required checks. Review [this Python example](../examples/policy.json). Adapt the test command and interpreter to the project. Optional `preflight_checks` run once on the starting tree. Mandatory `checks` run before independent review and again before patch export, each phase in a fresh directory. Test discovery that runs zero tests should fail. Use an absolute interpreter when environments differ.
3. Create a plan and review its paths, roles, models, prompts and shared contracts. The CLI plans offline. The two `--owned` arguments below give a different builder to each subtree. `--with-scout` adds a preliminary inspection stage. For this example, save one of the configurations above as `../tools.json` and set `agy.model` to an available ID if AGY is the writer or no explicit AGY reviewer was selected. The offline planner records your choices. Recreate the plan to change its backends. No model runs until the live step.

```sh
afa plan "Refactor tokenizer and renderer" --config ../tools.json --owned src/tokenizer --owned src/renderer --out ../plan.json
afa check ../plan.json --json
afa run ../plan.json --config ../tools.json --dry-run --run-dir ../preview
```

4. From the source repository root, after approval to share the committed snapshot, use a fresh run directory. Use your own trusted paths. An AGY worker in a live blueprint must have a model ID or a supported alias. A saved plan can also use other backends supported by the external bridge. Inspect every one before execution.

```sh
afa run ../plan.json --config ../tools.json --policy ../checks.json --assemble-script ../llm-assemble/scripts/assemble.py --allow-external --run-dir ../candidate-01
```

5. Read `receipt.json`. A `CHECKED` result includes `changes.patch`, the checked commit and its tree hash. Review the patch, then rerun the checks. These commands leave the source untouched.

```sh
git apply --stat ../candidate-01/changes.patch
afa verify ../candidate-01 --workspace . --policy ../checks.json
git apply --check ../candidate-01/changes.patch
```

6. Apply only after human review. If the source or policy changes, start again. `git apply ../candidate-01/changes.patch` edits your working files. It creates no commit. Review with `git diff` and rerun your normal project checks. Changes created by AI agents require the same scrutiny as other contributions.

AFA does not grant a sandbox to arbitrary code. Only use trusted repositories, policies and CLI binaries. Workers, tests and any external dependency run under your local OS permissions. See [verification boundaries](../DESIGN.md).

## Configuration

Pass `--config PATH` to the relevant command. No file is automatically loaded from a repository. Start with [examples/settings.json](../examples/settings.json) outside your checkout. Read-only quota profiles are configured separately from worker identities.

| Field | Default | Purpose |
| --- | --- | --- |
| `codex` and `agy` | `{}` | Optional `executable` and `model` for each CLI. Use a native executable for blueprint overrides. |
| `primary` | Unset | Choose `agy` or `codex` for solo work and the first role in a pair. |
| `reviewer` | Unset | Select an optional model on the peer. Blueprint family declarations must match. |
| `image_threshold` | 4 | Minimum independent image count for an automatic split |
| `max_images` | 32 | Per-request cap, at most 1000 |
| `max_workers` | 4 | Concurrent stage limit, 1–32. Prompt routes use at most two. |
| `timeout` | 360 | Direct call timeout in seconds. Blueprints have separate per-agent bounds. |
| `billing` | `subscription-only` | llm-assemble billing policy. The other accepted values are `subscription-first` and `any`. |
| `assemble_script` | See above | Trusted external entry point for blueprints |
| `profiles` | One Codex and one AGY profile | [Usage readers](quota.md) |
| `poll_seconds` | 60 | Delay between monitor samples, 15–3600 |

## Results and local files

Prompt runs can use `--run-dir PATH` to choose an unused location outside the workspace. Without one, reader and image runs create a private temporary results directory. Copy important outputs before OS cleanup. Solo text prints to stdout. `--json` returns a machine-readable object. Outputs can contain prompts, paths, generated files, CLI logs and model replies. Keep them private.

Successful commands return 0. A failed run, failed check or partial one-shot quota read returns 1. `doctor` returns 1 if a required tool or selected catalog entry is unavailable. With no tool chosen it needs one available adapter. It does not validate login. `audit` and `prescribe` return 1 for `BLOCKED` and 0 for `REVIEW` or `READY`. A completed `repair` preview returns 0, even when it identifies more work. Invalid requests or unmet prerequisites usually return 2. Use the result status alongside the exit code. `REVIEW` always requires human interpretation.

The upstream `status`, `materialize` and `evolve` commands remain available. Materialization writes project modules. Promoting a module copies it into the installed library. Evolution analysis reads local run logs and writes a plan only if explicitly requested. Use them on trusted inputs. They do not automatically execute at startup.
