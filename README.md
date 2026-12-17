# Agent Foundry Advanced

[한국어 안내](README.ko.md) · [Command reference](docs/commands.md) · [Quota monitor](docs/quota.md) · [Verification design](DESIGN.md) · [Contributors](CONTRIBUTORS.md)

A Codex-first command line tool for people who sometimes want a second reader, a batch of independent images, or several changes reviewed together. You can preview every route locally. **Quota never selects a provider.** An external run requires explicit permission.

This is a public fork of [Agent Foundry by Dominic-DK](https://github.com/Dominic-DK/agent-foundry). It keeps the original Foundry planner, module compiler, staged execution and cross-family review. The Advanced fork adds prompt routing, isolated integration, checks against the combined result, and a local quota dashboard and widget.

## Try it without an account

Use a clean Python 3.10+ environment. The Python package has no third-party runtime dependencies. The examples below make no model requests.

```sh
git clone https://github.com/rjrlwksp-droid/agent-foundry-advanced.git
cd agent-foundry-advanced
python -m pip install .
afa route "Explain the parser error"
afa route "Create 8 independent poster images"
afa run "[review] Check this proposal for missing assumptions" --dry-run
afa quota --demo --serve
```

The final command prints two local URLs. Open the first for the dashboard or the second for a compact view. Stop it with Ctrl+C. You can also run `python -m agent_foundry` from this checkout or use the `agent-foundry` command after installation. Use a separate environment from the upstream package because both expose the same Python module.

![Foundry Quota dashboard with four simulated profiles, their five-hour and weekly balances, local reset times and a daily pace](docs/images/quota-demo.png)

## Choose a route

| Your request | How it runs |
| --- | --- |
| A question, a single edit or a sequence that depends on earlier steps | **Solo** uses Codex. Workspace edits require `--write`. |
| `[parallel] Compare two independent approaches` | **Parallel** gives Codex and Antigravity separate reading environments. Each returns its own answer. |
| `[review] Challenge the migration plan` | **Review** adds an independent Antigravity reviewer. Carbon is the default reviewer family. A missing reviewer stops the run. |
| `[images] Create 6 unrelated cover images` | **Images** alternates assignments between Codex with GPT Image and Antigravity with Nano Banana 3, requesting one PNG per job. |
| A JSON blueprint or explicit `--owned` paths | **Code candidate** uses Foundry stages, isolated Git copies, independent critics and a trusted check policy. A passing run exports a patch for human review. |

Planning recognizes English and Korean. A prompt tag or `--mode` overrides detection. The default split starts at four independent images. Use a single prompt when character identity, consistent style or the preceding result matters. For an exact batch use `--items` and a [JSON list](examples/briefs.json). The [routing reference](docs/commands.md#prompt-routing) explains the limits of language matching.

## Run a task

Install and sign in to the official [Codex CLI](https://learn.chatgpt.com/docs/non-interactive-mode) first. Add the official [Antigravity CLI](https://antigravity.google/docs/cli/headless/) for cross-provider runs. Check availability with `afa doctor`. The following examples **can consume usage**.

```sh
afa run "Explain how this project loads configuration"
afa run "[parallel] Compare two designs for an offline search index" --allow-external
afa run "[review] Identify regressions in the public parser" --context head --allow-external
afa run "Use a flat two-color print style" --mode images --items examples/briefs.json --allow-external
```

By default, two-reader jobs share just the brief. `--context head` shares the entire clean, tracked snapshot, including files ignored by export attributes. Inspect it before sending it to another provider. A solo run uses the selected working directory. No desktop proxy, account rotation or background agent is installed. Ordinary chats are unchanged. An [optional skill](skills/agent-foundry-advanced/SKILL.md) can guide a compatible host.

## Check changes together

Independent edits may both pass their own tests while violating a shared constraint. The [worked example](DESIGN.md#why-the-combined-tree-matters) reproduces that case without calling a model.

```sh
afa plan "Refactor two components" --owned src/parser --owned src/format --out ../plan.json
afa check ../plan.json --json
afa run ../plan.json --dry-run
```

For a live blueprint supply a separately reviewed [llm-assemble](https://github.com/Dominic-DK/llm-assemble) script and an external, project-specific test policy. See the [complete workflow](docs/commands.md#scoped-code-candidates). This additional dependency is only for blueprint execution. A passing candidate leaves the original branch untouched.

## Monitor usage

```sh
afa quota
afa quota --config examples/settings.json --json
afa quota --widget
afa quota --serve --lang ko
```

Use any of these commands independently. The local server binds to `127.0.0.1` and picks a free port by default. The optional native widget needs Tk and a graphical desktop. Configure your own labels, CLI paths, Codex homes or WSL distributions. [Set up profiles and interpret the estimates](docs/quota.md).

## Understand the results

- `DRY_RUN` means no model ran. A blueprint preview can write local packets.
- `RESPONDED` means Codex returned text. `REVIEW` means there are outputs for a person to compare.
- `CHECKED` means the combined changes passed the configured checks. Review the diff and the checks before applying it.
- `ESCALATE` means stop and inspect the reason. Failed work is never reassigned to another account.

The image adapters request the named tools. The receipt records the requested tools, returned file dimensions and hashes. It cannot attest to the underlying image model or the visual quality. The [test guide](docs/testing.md) distinguishes real CLI reads, synthetic worker responses and actual Git checks.

## Origin and permissions

[Dominic-DK](https://github.com/Dominic-DK) authored the [upstream history](https://github.com/Dominic-DK/agent-foundry/commits/d74584a036e4a63d12c4a27011343138d5f34d9d). See [CONTRIBUTORS.md](CONTRIBUTORS.md) for attribution. The upstream snapshot has no license file. This fork adds no blanket license grant. Provider access, usage and data policies remain subject to the services you choose.
