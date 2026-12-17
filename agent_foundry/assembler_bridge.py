"""Bridge to llm-assemble v3.0: 6-field task packets, disjoint ownership checks, cross-family critique DAG."""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

from .verify_candidate import safe_rel

DEFAULT_ASSEMBLE_SCRIPT = (
    Path(
        os.environ.get("AGENT_FOUNDRY_ASSEMBLE_SCRIPT")
        or Path.home() / ".agents" / "skills" / "llm-assemble" / "scripts" / "assemble.py"
    )
    .expanduser()
    .resolve()
)
PACKET_HEADERS = ("Objective", "Context", "Workspace", "Ownership", "Completion", "Return")
RUN_POLICY = ("--no-sync-env", "--no-fallback", "--billing", "subscription-only")


def _normalize_rel_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    cleaned = posixpath.normpath(cleaned)
    return "" if cleaned == "." else unicodedata.normalize("NFC", cleaned.rstrip("/")).casefold()


def _unsafe_scope(raw: str) -> bool:
    try:
        safe_rel(raw.rstrip("/"))
    except (ValueError, TypeError):
        return True
    path = raw.strip().replace("\\", "/")
    parts = path.split("/")
    return (
        not _normalize_rel_path(raw)
        or path.startswith("/")
        or ":" in path
        or any(
            p == ".." or p.casefold() == ".git" or p.endswith(" ") or (p.endswith(".") and p != ".")
            for p in parts
        )
    )


def paths_overlap(path_a: str, path_b: str) -> bool:
    """Return True if two relative paths are identical or one is an ancestor of the other."""
    a = _normalize_rel_path(path_a)
    b = _normalize_rel_path(path_b)
    if not a or not b:
        return True
    if a == b:
        return True
    return a.startswith(b + "/") or b.startswith(a + "/")


def check_assembly_invariants(blueprint: dict[str, Any]) -> dict[str, Any]:
    """Deterministically verify disjoint write ownership and cross-family critique coverage."""
    agents_by_id = {a["id"]: a for a in blueprint["agents"]}
    ownership_collisions: list[dict[str, Any]] = []
    readonly_path_violations: list[dict[str, Any]] = []
    writer_missing_paths: list[str] = []
    same_family_critics: list[dict[str, Any]] = []
    invalid_critic_modes: list[dict[str, Any]] = []
    uncritiqued_writers: list[str] = []
    schedule_errors: list[str] = []
    scheduled: dict[str, int] = {}
    stage_ids = set()
    if not agents_by_id:
        schedule_errors.append("no agents")
    for index, stage in enumerate(blueprint["stages"]):
        ident = stage["id"]
        if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", ident) or ident in stage_ids or not stage["agent_ids"]:
            schedule_errors.append(f"invalid, empty or duplicate stage: {ident}")
        stage_ids.add(ident)
        for aid in stage["agent_ids"]:
            if aid in scheduled or aid not in agents_by_id:
                schedule_errors.append(f"duplicate or unknown agent: {aid}")
            scheduled[aid] = index
    if any(_unsafe_scope(path) for path in blueprint.get("shared_contracts", [])):
        schedule_errors.append("unsafe shared contract path")
    for aid, agent in agents_by_id.items():
        if not re.fullmatch("[a-z0-9][a-z0-9_-]{1,48}", aid):
            schedule_errors.append(f"invalid agent id: {aid}")
        if not all(
            type(agent["bounds"].get(k)) is int and 0 < agent["bounds"][k] <= limit
            for k, limit in [("timeout_sec", 7200), ("max_steps", 10000)]
        ):
            schedule_errors.append(f"invalid bounds: {aid}")
        if aid not in scheduled:
            schedule_errors.append(f"unscheduled agent: {aid}")
        target = agent.get("critic_of")
        if target and (
            agents_by_id.get(target, {}).get("mode") != "write"
            or scheduled.get(target, -1) >= scheduled.get(aid, -1)
        ):
            schedule_errors.append(f"critic {aid} must follow writer {target} in a later stage")
        if any(_unsafe_scope(p) for p in agent["owned_paths"]):
            schedule_errors.append(f"unsafe write scope: {aid}")

    # 1) Individual agent mode/path contracts
    for ag in blueprint["agents"]:
        if ag["mode"] == "read-only" and ag["owned_paths"]:
            readonly_path_violations.append(
                {
                    "agent_id": ag["id"],
                    "owned_paths": ag["owned_paths"],
                    "reason": "read-only agent must not declare writable owned_paths",
                }
            )
        if ag["mode"] == "write" and not ag["owned_paths"]:
            writer_missing_paths.append(ag["id"])

    # A path has one owner for the lifetime of the candidate, including serial stages.
    writers = [a for a in blueprint["agents"] if a["mode"] == "write"]
    finish = max((scheduled.get(a["id"], -1) for a in writers), default=-1)
    for ag in blueprint["agents"]:
        if ag.get("critic_of") and scheduled.get(ag["id"], -1) <= finish:
            schedule_errors.append(f"reviewer {ag['id']} must follow all writers")
    for i, first in enumerate(writers):
        for second in writers[i + 1 :]:
            for a in first["owned_paths"]:
                for b in second["owned_paths"]:
                    if paths_overlap(a, b):
                        j = scheduled.get(second["id"])
                        stage = blueprint["stages"][j]["id"] if j is not None else "unscheduled"
                        ownership_collisions.append(
                            {
                                "stage_id": stage,
                                "agent_a": first["id"],
                                "agent_b": second["id"],
                                "path_a": a,
                                "path_b": b,
                            }
                        )

    # 3) Cross-family read-only critique coverage for every write worker
    critics_by_target: dict[str, list[dict[str, Any]]] = {}
    for ag in blueprint["agents"]:
        target_id = ag.get("critic_of")
        if not target_id:
            continue
        target = agents_by_id.get(target_id)
        if not target:
            continue
        if ag["mode"] != "read-only":
            invalid_critic_modes.append(
                {
                    "critic_id": ag["id"],
                    "target_id": target_id,
                    "mode": ag["mode"],
                }
            )
        if ag["family"] == target["family"]:
            same_family_critics.append(
                {
                    "critic_id": ag["id"],
                    "critic_family": ag["family"],
                    "target_id": target_id,
                    "target_family": target["family"],
                }
            )
        else:
            critics_by_target.setdefault(target_id, []).append(ag)

    for ag in blueprint["agents"]:
        if ag["mode"] == "write":
            valid_critics = [c for c in critics_by_target.get(ag["id"], []) if c["mode"] == "read-only"]
            if not valid_critics:
                uncritiqued_writers.append(ag["id"])

    passed = not (
        schedule_errors
        or ownership_collisions
        or readonly_path_violations
        or writer_missing_paths
        or same_family_critics
        or invalid_critic_modes
        or uncritiqued_writers
    )
    return {
        "passed": passed,
        "schedule_errors": schedule_errors,
        "ownership_collisions": ownership_collisions,
        "readonly_path_violations": readonly_path_violations,
        "writer_missing_paths": writer_missing_paths,
        "same_family_critics": same_family_critics,
        "invalid_critic_modes": invalid_critic_modes,
        "uncritiqued_writers": uncritiqued_writers,
    }


def _render_six_field_packet(
    blueprint: dict[str, Any], stage: dict[str, Any], agent: dict[str, Any]
) -> str:
    io_c = agent["io_contract"]
    bounds = agent["bounds"]
    obs = agent["observability"]

    ownership_lines = (
        ["- Strict `read-only` mode. Do not create, edit, or delete any file in the workspace."]
        if agent["mode"] == "read-only"
        else [f"- `{p}`" for p in agent["owned_paths"]] or ["- (Missing owned_paths — blocked by gate)"]
    )
    completion_lines = [f"- `{cmd}`" for cmd in agent["verification_commands"]] or [
        "- Verify outputs against sealed contracts and record concrete evidence."
    ]
    if agent["critic_of"]:
        completion_lines = ["- Review the complete combined state. The controller runs the final gate."]
        completion_lines.append(
            f"- Return `review-json` verdict after reading every file modified by `{agent['critic_of']}`."
        )

    context_lines = [
        f"- Project: `{blueprint['project_name']}` ({blueprint['domain']})",
        f"- Stage: `{stage['id']}` ({stage['name']}, mode=`{stage['execution_mode']}`)",
        f"- Assigned Skills: {', '.join(agent['skill_ids']) or 'none'}",
        f"- Shared Sealed Contracts: {', '.join(blueprint['shared_contracts']) or 'none'}",
        f"- Input Schema: {io_c['input_schema'] or 'unspecified'}",
        f"- Output Schema: {io_c['output_schema'] or 'unspecified'}",
        f"- Bounds: timeout={bounds.get('timeout_sec')}s, max_steps={bounds.get('max_steps')}, max_budget_usd={bounds.get('max_budget_usd')}",
        f"- Recovery Policy: {obs['recovery_policy'] or 'escalate on repeated failure'}",
    ]
    for rule in bounds.get("forbidden_actions", []):
        context_lines.append(f"- Forbidden: {rule}")

    return "\n".join(
        [
            "## Objective",
            f"{agent['summary'] or agent['role_title']} (Project goal: {blueprint['goal']})",
            "",
            "## Context",
            *context_lines,
            "",
            "## Workspace",
            f"- Root: `{blueprint['workspace_root']}`",
            "- Return evidence in your final message. The controller writes reports and logs.",
            "",
            "## Ownership",
            *ownership_lines,
            "",
            "## Completion",
            *completion_lines,
            "",
            "## Return",
            "- If a prerequisite is missing or ownership is unclear, stop. For text output start with ESCALATE and the reason. For review JSON return a failing verdict with evidence.",
            "- Briefly report changed paths (or none), checks with exit codes, evidence with file and line, and residual risks. Mark unrun checks SKIPPED.",
            "",
        ]
    )


def probe_assemble_route(
    *,
    backend: str = "auto",
    mode: str = "read-only",
    effort: str = "high",
    different_from: str | None = None,
    assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT,
) -> dict[str, Any]:
    """Optionally invoke `llm-assemble/scripts/assemble.py route` to inspect live subscription routing."""
    if not assemble_script.exists():
        return {"available": False, "reason": f"assemble.py not found at {assemble_script}"}
    cmd = [
        sys.executable,
        str(assemble_script),
        "route",
        "--backend",
        backend,
        "--mode",
        mode,
        "--effort",
        effort,
    ]
    if different_from:
        cmd.extend(["--different-from", different_from])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode != 0:
            return {"available": False, "returncode": proc.returncode, "stderr": proc.stderr.strip()}
        return {"available": True, "route": json.loads(proc.stdout)}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
        return {"available": False, "reason": str(exc)}


def compile_assembly_plan(
    blueprint: dict[str, Any],
    out_dir: str | Path,
    *,
    assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT,
    probe_live: bool = False,
) -> dict[str, Any]:
    """Generate 6-field task packets, dispatch manifest, and runnable shell plan for llm-assemble."""
    out_path = Path(out_dir)
    packets_dir = out_path / "packets"
    dispatch_dir = out_path / "dispatch"
    packets_dir.mkdir(parents=True, exist_ok=True)
    dispatch_dir.mkdir(parents=True, exist_ok=True)

    invariants = check_assembly_invariants(blueprint)
    agents_by_id = {a["id"]: a for a in blueprint["agents"]}
    packet_files: dict[str, str] = {}
    dispatch_nodes: list[dict[str, Any]] = []
    gate_pairs: list[dict[str, str]] = []

    script_lines: list[str] = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "",
        f"ASSEMBLE_PY={shlex.quote(str(assemble_script))}",
        f"WORKSPACE={shlex.quote(blueprint['workspace_root'])}",
        f"RUN_ROOT={shlex.quote(str(out_path / 'runs'))}",
        'LEDGER="$RUN_ROOT/ledger.jsonl"',
        'mkdir -p "$RUN_ROOT"',
        "",
    ]

    for s_idx, stage in enumerate(blueprint["stages"], start=1):
        script_lines.append(f"# --- Stage {s_idx}: {stage['name']} ({stage['id']}) ---")
        stage_cmds: list[str] = []
        for aid in stage["agent_ids"]:
            ag = agents_by_id.get(aid)
            if not ag:
                continue
            packet_path = packets_dir / f"{s_idx:02d}_{aid}.packet.md"
            packet_path.write_text(_render_six_field_packet(blueprint, stage, ag), encoding="utf-8")
            packet_files[aid] = str(packet_path)

            args: list[str] = [
                "python3",
                '"$ASSEMBLE_PY"',
                "run",
                *RUN_POLICY,
                "--backend",
                shlex.quote(ag["backend"]),
            ]
            if ag["model"] and ag["model"] != "default":
                args.extend(["--model", shlex.quote(ag["model"])])
            args.extend(
                [
                    "--effort",
                    shlex.quote(ag["effort"]),
                    "--mode",
                    shlex.quote(ag["mode"]),
                    "--workspace",
                    '"$WORKSPACE"',
                    "--prompt-file",
                    shlex.quote(str(packet_path)),
                    "--output-dir",
                    f'"$RUN_ROOT/{aid}"',
                    "--ledger",
                    '"$LEDGER"',
                ]
            )
            if ag["bounds"].get("timeout_sec"):
                args.extend(["--timeout", str(int(ag["bounds"]["timeout_sec"]))])
            if ag["bounds"].get("max_budget_usd") and ag["backend"] == "claude":
                args.extend(["--max-budget-usd", str(ag["bounds"]["max_budget_usd"])])
            for op in ag["owned_paths"]:
                args.extend(["--owned-path", shlex.quote(op)])
            if ag["critic_of"]:
                args.extend(
                    [
                        "--critic-of",
                        f'"$RUN_ROOT/{ag["critic_of"]}"',
                        "--result-format",
                        "review-json",
                    ]
                )
                gate_pairs.append({"builder": ag["critic_of"], "critic": aid})

            cmd_str = " ".join(args)
            stage_cmds.append(cmd_str)

            node_entry: dict[str, Any] = {
                "stage_index": s_idx,
                "stage_id": stage["id"],
                "stage_name": stage["name"],
                "parallel": stage["parallel"],
                "agent_id": aid,
                "backend": ag["backend"],
                "model": ag["model"],
                "family": ag["family"],
                "effort": ag["effort"],
                "mode": ag["mode"],
                "owned_paths": ag["owned_paths"],
                "critic_of": ag["critic_of"],
                "packet_file": str(packet_path),
                "command": cmd_str,
            }
            if probe_live:
                node_entry["live_route_probe"] = probe_assemble_route(
                    backend=ag["backend"],
                    mode=ag["mode"],
                    effort=ag["effort"],
                    assemble_script=assemble_script,
                )
            dispatch_nodes.append(node_entry)

        if stage["parallel"] and len(stage_cmds) > 1:
            for c in stage_cmds:
                script_lines.append(f"{c} &")
            script_lines.append("wait")
        else:
            script_lines.extend(stage_cmds)
        script_lines.append("")

    if gate_pairs:
        script_lines.append("# --- Deterministic Cross-Family Done Gates ---")
        for pair in gate_pairs:
            script_lines.append(
                f'python3 "$ASSEMBLE_PY" gate --require-observed-coverage --builder "$RUN_ROOT/{pair["builder"]}" --critic "$RUN_ROOT/{pair["critic"]}"'
            )
        script_lines.append("")

    run_script_path = dispatch_dir / "run_assembly.sh"
    run_script_path.write_text("\n".join(script_lines), encoding="utf-8")
    try:
        os.chmod(run_script_path, 0o755)
    except OSError:
        pass

    manifest = {
        "assemble_script": str(assemble_script),
        "invariants": invariants,
        "nodes": dispatch_nodes,
        "gate_pairs": gate_pairs,
        "run_script": str(run_script_path),
    }
    manifest_path = dispatch_dir / "dispatch_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "invariants": invariants,
        "packet_files": packet_files,
        "dispatch_manifest": str(manifest_path),
        "run_script": str(run_script_path),
        "gate_pairs": gate_pairs,
        "nodes": dispatch_nodes,
    }
