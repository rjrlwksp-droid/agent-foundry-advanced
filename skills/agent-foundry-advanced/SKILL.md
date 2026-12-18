---
name: agent-foundry-advanced
description: Use when the user explicitly asks for Agent Foundry Advanced, a Foundry route preview, a project audit or a plan repair, an independent review, independent cross-provider image batches, a checked Foundry code candidate or the Foundry quota monitor. Supports English and Korean selectors.
---

# Agent Foundry Advanced

Use the installed `afa` command. The skill is optional. It does not redirect ordinary host conversations. In a checkout, `python -m agent_foundry` is equivalent.

1. For a prompt, preview `afa route - --json` using the request as stdin. Keep the original language and explicit mode tags. Inspect the selected mode, count, and whether an external provider is involved. An unconfigured preview shows only `primary` and `peer`. Use an explicit `--primary` or the user's trusted `--config` for execution. Do not infer a preferred tool from installed programs, account balances or the host application.
2. For a solo task, prefer the current conversation if it already provides the requested tool. Do not recursively delegate the same request. Direct CLI workspace edits require explicit `--write` and bypass the scoped patch workflow.
3. For `[병렬]` / `[parallel]` or `[외감]` / `[review]`, keep readers independent. Respect the user's authorization and data-sharing rules before passing `--allow-external`. Share only the approved brief unless the user approves the entire clean tracked snapshot for `--context head`. Summarize agreement, counterexamples and uncertainty. A missing reviewer is an escalation.
4. For `[이미지]` / `[images]`, split only independent deliverables. Preview assignments first. Use `--items` for distinct briefs. Inspect the returned images, preserve item numbers and report missing or duplicate outputs. Tool names on a request do not establish which engine ran.
5. For a multi-writer code request, use `afa plan` with the selected tool, exclusive `--owned` paths and an output file outside the repository. Run `afa check` and `afa run --dry-run`. A live run needs a trusted external llm-assemble installation and a separate policy with mandatory checks. Only the Foundry controller owns integration. Run `afa verify` on a checked candidate, review the patch and leave application to the authorized decision-maker.
6. For balance questions, use `afa quota --json`. Keep profile labels private. No rotation, retries based on quota, login changes or proxy setup.
7. For project health, run `afa audit <project>` locally. Add `--plan` or `--run-dir` only for files selected by the user. Treat test links as import references. Keep JSON private. Use `afa prescribe <plan> --out <new-report>` for suggestions, then `afa repair <plan> --from <new-report>` to preview. Only after the user approves specific IDs, repeat with one `--approve ID` per selection and `--apply --out <new-plan>`. Recheck the new file. Never select a model, grant permissions, change scopes or assert passing tests as a repair.
8. Report only the selected route, concise findings, checks actually run, any blockers, and output paths. On `ESCALATE` stop the failed work and explain what is missing. Never pass a tool error or a missing report off as success.
