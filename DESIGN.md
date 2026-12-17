# How work is divided and checked

[Home](README.md) · [Commands](docs/commands.md) · [Tests](docs/testing.md)

Agent Foundry Advanced keeps one scheduler. The planner and staged runner descend from [Dominic-DK's Agent Foundry](https://github.com/Dominic-DK/agent-foundry). Agent Assemble contributed design ideas for isolating writers, identifying exact changes, stopping on incomplete evidence and issuing a short receipt. The final combined tree check is an additional control in this fork.

## Three independent paths

| Path | Owner | Where output goes |
| --- | --- | --- |
| Prompt | Local router and official CLI adapters | One answer, two independent reports or numbered images |
| Scoped code | Foundry stages with an isolated integration controller | Private Git candidate, report, checks and a patch |
| Quota | Read-only monitor | Terminal, loopback dashboard or Tk widget |

There is no quota edge back into execution. A missing model, timeout, denial or exhausted window cannot silently redirect the task. Built-in language routing is deterministic. It does not automatically intercept ordinary Codex chats.

## Why the combined tree matters

A small project has two files. `default.txt` holds a default value, and `cap.txt` sets its maximum. The starting state satisfies `1 ≤ 4`.

| State | Default | Cap | Expected |
| --- | ---: | ---: | --- |
| Worker A alone | 3 | 4 | Pass |
| Worker B alone | 1 | 2 | Pass |
| Both changes | 3 | 2 | Fail |
| Compatible pair | 3 | 3 | Pass |

Disjoint file names prevent a text conflict. They cannot prove this application invariant. [The isolation tests](tests/test_isolation.py) use real temporary Git repositories and synthetic worker responses to reproduce both outcomes. The required comparison runs against the actual combined bytes. A failed comparison blocks patch export even when both critics approve.

## The integration sequence

1. **Validate the blueprint.** Require one assignment per worker, disjoint write paths across all stages, bounded actions and a later read-only critic from a different family for every writer. Check normalised Unicode and case-insensitive path aliases. Reject path traversal, Windows aliases, Git metadata and environment-file names.
2. **Pin inputs.** Require a clean source branch. Record the branch, commit, source root and external policy. Create a fresh results directory outside the source. A candidate clone has its own objects, no remote and no untracked dependencies.
3. **Dispatch.** Each worker sees a separate snapshot of the same stage input. The upstream execution adapter gets one attempt, a pinned backend, `--no-fallback` and `--no-sync-env`. Commands are passed as argument lists without an interpolating shell. The isolated CLI path disables nested retries.
4. **Integrate serially.** Compare the worker report to real Git changes, ownership, staged bytes and modes. One controller applies accepted files to the *private candidate*. The original source and index are never the integration target. Read-only workers cannot contribute files.
5. **Review the combined state.** Critics run only after all writers. Require a matching builder report and a completed independent critic. The llm-assemble gate must report observed coverage for every changed path. Self-reported coverage alone is insufficient. A missing report, invalid result, wrong model family or unreviewed file stops the run.
6. **Run required checks.** Match the commits, named branches and run identity again. The source must be an ancestor of the candidate. `git merge-tree --write-tree` must agree with the candidate tree. Export exact Git blobs into a clean temporary directory and run the trusted argument lists sequentially. There is no checkout hook or export-ignore filtering. Any nonzero exit or timeout stops verification.
7. **Record and export.** Recheck for drift, verify that Git can apply the binary patch without applying it, and write `receipt.json`. A passing run includes tree and commit IDs plus SHA-256 digests for the policy, summary and patch. `afa verify` repeats the checks and compares the export with the candidate. Application remains a human decision.

## Trust boundary and known limits

This workflow reduces accidental overlap and stale results. A clone or a temporary directory does not isolate a hostile process from the host operating system. Use trusted inputs and a disposable OS environment for untrusted code. A policy is executable code. Keep it outside the repository, review its arguments and use trusted executable paths. The controller does not take test commands from a worker reply. A badly chosen test can still pass for the wrong reason.

The snapshot includes every regular tracked file, even files marked `export-ignore`. Committed secrets can occur in arbitrary file names. Review first. Symbolic links, submodules, ambiguous paths, environment files and some Git filters are unsupported. Snapshot import reads tracked data into memory, so large repositories and binary collections can be expensive. The integration workflow is intended for a clean named branch and a fast-forward candidate. Merge conflicts and drifting branches require replanning.

Reports, logs and patches are local evidence. They are neither signed attestations nor a backup of the user's conversations. Protect the run directory against modification. A final check cannot keep a separate application or user from editing the source afterward.

The upstream low-level Python runner and legacy script renderer remain available for compatibility. They do not enforce the high-level controller's source checks by themselves. Use `afa run` for guarded execution and `afa verify` before applying a patch. Historical upstream benchmarks in `benchmarks/` describe the earlier implementation. They make no performance claim about this release.
