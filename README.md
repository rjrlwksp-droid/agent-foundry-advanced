# Agent Foundry Advanced

[한국어](README.ko.md) · Fork of [Agent Foundry](https://github.com/Dominic-DK/agent-foundry) by [Dominic-DK](https://github.com/Dominic-DK) · [Contributors](CONTRIBUTORS.md)

Agent Foundry Advanced is a CLI for dividing work among AI agents and checking their results. **Split independent tasks. Test changes together when they have to work together.** You choose the tools for each run.

## What separate tests can miss

An order form defaults to 1 item. The server accepts up to 4. One agent raises the form's default to 3. Another lowers the server's limit to 2 in a different file.

| Change | Default quantity | Order limit | Test result |
| --- | --- | --- | --- |
| Change A | 3 | 4 | Pass |
| Change B | 1 | 2 | Pass |
| Combined | 3 | 2 | Fail (3 > 2) |

Git can merge both edits cleanly. A customer who accepts the default now gets an error at checkout. To catch this, your project needs a test for `default quantity ≤ order limit`.

For a scoped code change, each worker edits a separate copy. Foundry tests the combined changes, gives reviewers the results and repeats the tests before export. **If a check fails, Foundry withholds the patch.** If they all pass, you get a patch and a record of the checks. You decide whether to apply it.

## Preview a task

Try this with Python 3.10 or newer. The preview requires no login or API key.

```bash
git clone https://github.com/rjrlwksp-droid/agent-foundry-advanced.git
cd agent-foundry-advanced
python -m pip install .
afa route "[review] Find cases where the default order quantity exceeds the order limit"
```

Look for `primary` and `peer` under `workers`. One role analyzes the request and the other looks for counterexamples independently. `afa route` shows the plan without sending the request to a service or modifying project files.

## Check a plan offline

```sh
afa audit . --plan examples/parallel_refactor_plan.json
```

This reads the project locally. It shows which Python modules the tests import and scores the plan's design separately from evidence of successful runs. Find a missing limit? [Preview a repair](docs/health.md) and save only the changes you approve to a new file.

## Choosing a mode

Most requests stay with one tool. The planner can suggest splitting an independent review, parallel research or a batch of images. Use a tag to choose explicitly.

| Tag | Behavior |
| --- | --- |
| `[solo]` | Keep the request with one tool |
| `[parallel]` | Gather two independent answers to the same question |
| `[review]` | Pair an analysis with an independent search for counterexamples and missed conditions |
| `[images]` | Divide independent images between tools. Supply a count such as `--count 4` |

For a live `afa run`, choose a tool with `--primary` or load a personal configuration with `--config`. Sending work to an additional service requires `--allow-external`. The usage monitor never changes tools or switches accounts.

In solo mode, `--write` lets the tool edit your workspace directly. To **test combined changes before exporting a patch**, follow the [scoped code workflow](docs/commands.md#scoped-code-candidates). It requires a plan, a verification policy, Git and `llm-assemble`.

[Connect tools](docs/commands.md) · [Host plugins](docs/plugins.md) · [Design and verification](DESIGN.md) · [Quota and widgets](docs/quota.md) · [Testing](docs/testing.md)
