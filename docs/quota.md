# Foundry Quota

[Home](../README.md) · [한국어](../README.ko.md) · [Configuration](commands.md#configuration)

Foundry Quota answers two questions. How much is left in each reported window? When does that window reset? It also shows a suggested daily pace for weekly limits. The router does not read these measurements.

| Command | Use |
| --- | --- |
| `afa quota` | One sample in the terminal |
| `afa quota --json` | A machine-readable snapshot |
| `afa quota --serve` | Local dashboard at `/` and compact view at `/widget` |
| `afa quota --widget` | A small always-on-top desktop window with Tk |
| `afa quota --demo --serve --lang ko` | Offline demo with Korean labels |

The local web server prints both URLs, binds to `127.0.0.1` and selects an available port. Set a fixed port with `--port`. Use the exact printed host. Toggle between English and Korean in the header. The native widget can be moved, resized or closed like an ordinary desktop window. Press Escape to close it. Stop the web process with Ctrl+C.

![Compact Korean web view with simulated data](images/quota-widget.png)

## Multiple environments

Pass a file with `--config PATH` to any quota command. The default is one native Codex reader and one native Antigravity reader. The list can contain 1–64 entries. Each entry needs a distinct non-sensitive label. The following example uses two pre-existing Codex homes and a separate Linux login accessible from Windows. Substitute your own paths and WSL distribution. You can also remove unused entries.

```json
{
  "poll_seconds": 90,
  "profiles": [
    {"label": "Writing", "kind": "codex"},
    {"label": "Workspace", "kind": "codex", "home": "~/.codex-work"},
    {"label": "Illustration", "kind": "agy"},
    {
      "label": "Linux",
      "kind": "agy",
      "wsl": {"distribution": "ExampleLinux", "user": "reader"},
      "executable": "/opt/antigravity/bin/agy"
    }
  ]
}
```

- `kind` is `codex` or `agy`. `executable` is optional for a CLI on the process search path.
- `home` sets `CODEX_HOME` only for that reader. Use an already signed-in Codex profile. The default uses the current Codex home. No credentials are copied.
- `wsl` is optional on Windows. Supply `distribution` and optionally `user`. Executable and home overrides in that environment need absolute Linux paths. WSL uses a direct command, so shell startup aliases are unavailable.
- For another Antigravity login, use a separate officially supported environment. The dashboard has no login, logout, reset, redemption or account switching endpoint. Adding a profile changes only what the monitor reads.
- The native widget and server are separate commands. To share one polling loop, open the main and compact views from the same `--serve` process.

## Where the numbers come from

The Codex reader requests `account/read` with `refreshToken: false` and `account/rateLimits/read` through the [official app server](https://learn.chatgpt.com/docs/app-server). It selects the Codex limit and converts percentage used to percentage left. The AGY reader uses `agy usage --json` and `agy login --status`. It supports remaining fractions, remaining percentages and used percentages. The adapters display only recognized windows. They do not inspect conversation history or open login files.

The CLI can report only a weekly window, several model families, or no estimates at all. A missing or expired reading is shown as unavailable. Zero is a valid reading. Weekly daily pace is measured in percentage points per day. For example, 60% left and three days to reset give 20 percentage points per day. With only half a day left the display shows the full remaining balance.

The hourly indicator needs an hour of samples, at least two downward changes and a minimum measured decline. A long gap, an upward revision, a changed identity or a different reset time starts a new observation period. Estimates are suggestions. They cannot change billing or service limits.

## Data boundary

- A session-specific keyed fingerprint detects profiles that refer to the same account. For Codex it also considers workspace and plan. The same login in two profiles is shown with a reference to the first label. If identification is unavailable, profiles remain separate and no usage history is joined.
- Fingerprints and trends live only in memory. The local endpoint returns chosen labels, provider families, status codes, reset times, balances and estimates. It omits raw login names, account IDs, profile paths, tokens and provider responses. Your chosen labels are visible. Avoid personal details.
- The server serves a fixed set of assets with a same-origin policy, explicit Host validation and no-store responses. Any process on the same machine with access to the port can read it. Do not expose this port through a reverse proxy or shared tunnel.
- Sampling starts once per process. Browser refreshes reuse the most recent sample. The default delay is 60 seconds after a completed poll. Large profile sets take longer. If a sample is stale, the interface hides percentages until a fresh sample arrives.

## If a reading is unavailable

| Status | Meaning and next step |
| --- | --- |
| `missing` | Check CLI location, execution permission and, on Windows, the WSL distribution. |
| `login` | Check the active account using the official client. Codex usage requires a supported ChatGPT login. |
| `changed` | The identity changed during sampling. Wait for a stable reading. |
| `duplicate` | The login is already represented by the referenced label. |
| `expired` | The reported reset time passed. No new balance is assumed. |
| `empty` | The provider returned no supported window or an unrecognized response. |
| `offline` or `timeout` | Check the provider CLI directly. No other account is queried on its behalf. |
