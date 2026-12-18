# Use the same workflow in a host application

The optional [skill](../skills/agent-foundry-advanced/SKILL.md) teaches a host how to use an already installed `afa` command. It does not install dependencies, change a login, start a server, add hooks or choose a provider. Choose the host you already use. The CLI also works on its own.

[Install AFA](commands.md#install) in an environment visible to the host, check `afa --version` and review the skill. Each host reads its own manifest. For an isolated plugin, create a folder named `agent-foundry-advanced` with the matching manifest at the indicated path and `skills/agent-foundry-advanced/SKILL.md`. Keep the leading dots in the directory names.

| Host | Manifest in this checkout | Local discovery |
| --- | --- | --- |
| Antigravity | [.antigravity-plugin/plugin.json](../.antigravity-plugin/plugin.json) | From the plugin folder run `agy plugin validate . --strict`. See [plugin packaging](https://antigravity.google/docs/plugins/). |
| Claude Code | [.claude-plugin/plugin.json](../.claude-plugin/plugin.json) | Use the host's `--plugin-dir` option for one session. See [manifest and directory layout](https://code.claude.com/docs/en/plugins-reference). |
| Codex | [.codex-plugin/plugin.json](../.codex-plugin/plugin.json) | Point a local marketplace entry at the folder. Run `codex plugin list --available --json` to inspect discovery before installation. See [local plugin packaging](https://developers.openai.com/plugins/build/plugins). |
| Gemini CLI | [gemini-extension.json](../gemini-extension.json) | Use the host's local extension tooling and review permissions before enabling. See [extension structure and skills](https://geminicli.com/docs/extensions/reference/). |

Hosting a skill is independent of which tools AFA can run. [Direct execution](commands.md#connecting-tools) currently uses two adapters. Other backends can require a separately reviewed bridge. Adding a manifest does not add an execution adapter. Plugins carry no credentials, model preference or user quota history.

To check the workflow offline, ask the host to preview a plan locally using `afa audit`. Review what your host will receive before sharing project data. AFA's offline audit sends no data to providers. A host conversation can still transit its own service.
