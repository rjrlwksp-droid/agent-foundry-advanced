"""Real orchestrated spawner over llm-assemble (assemble.py run + gate + critique-fix retry loop)."""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import hashlib
import json
import logging
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .assembler_bridge import DEFAULT_ASSEMBLE_SCRIPT, RUN_POLICY, _render_six_field_packet
from .doctor_gate import check_plan_ready
from .registry import DEFAULT_LIBRARY_ROOT, resolve_skill_file
from .runtime import StopRun, child_environment, invoke, load_object
from .telemetry import new_trace_id, record_audit_event
from .verify_candidate import safe_rel

logger = logging.getLogger("agent_foundry.runner")


def _record_run_event(
    audit_log_path: Path,
    trace_id: str,
    event: str,
    **fields: Any,
) -> dict[str, Any]:
    record = record_audit_event(audit_log_path, trace_id, event, **fields)
    logger.info(
        "run event",
        extra={"event": event, "trace_id": trace_id, "telemetry_fields": fields},
    )
    return record


def _load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 8_000_000:
        return None
    try:
        return load_object(path.read_bytes())
    except (OSError, ValueError):
        return None


def _build_run_cmd(
    *,
    assemble_script: Path,
    agent: dict[str, Any],
    workspace: Path,
    packet_file: Path,
    output_dir: Path,
    ledger_file: Path,
    context_files: list[Path],
    critic_of_dir: Path | None = None,
    billing: str = "subscription-only",
) -> list[str]:
    cmd: list[str] = [
        sys.executable,
        str(assemble_script),
        "run",
        *RUN_POLICY[:-1],
        billing,
        "--backend",
        agent["backend"],
    ]
    if agent.get("model") not in (None, "", "default"):
        cmd.extend(["--model", agent["model"]])
    if agent.get("_cli_executable"):
        cmd.extend(["--executable", agent["_cli_executable"]])
    cmd.extend(
        [
            "--effort",
            agent.get("effort", "high"),
            "--mode",
            agent["mode"],
            "--workspace",
            str(workspace),
            "--prompt-file",
            str(packet_file),
            "--output-dir",
            str(output_dir),
            "--ledger",
            str(ledger_file),
        ]
    )
    if agent["bounds"].get("timeout_sec"):
        cmd.extend(["--timeout", str(int(agent["bounds"]["timeout_sec"]))])
    if agent["bounds"].get("max_budget_usd") and agent["backend"] == "claude":
        cmd.extend(["--max-budget-usd", str(agent["bounds"]["max_budget_usd"])])
    for op in agent.get("owned_paths", []):
        cmd.extend(["--owned-path", op])
    for cf in context_files:
        if cf.exists():
            cmd.extend(["--context-file", str(cf)])
    if critic_of_dir is not None:
        cmd.extend(
            [
                "--critic-of",
                str(critic_of_dir),
                "--result-format",
                "review-json",
            ]
        )
    return cmd


def _collect_skill_context_files(
    agent: dict[str, Any],
    workspace: Path,
    library_root: Path,
    shared_contracts: list[str] | None = None,
) -> list[Path]:
    files: list[Path] = []
    for sid in agent.get("skill_ids", []):
        sf = resolve_skill_file(sid, workspace, library_root)
        if sf and sf.exists() and sf not in files:
            files.append(sf)
    for rel in shared_contracts or []:
        cp = workspace / safe_rel(rel)
        if not cp.resolve().is_relative_to(workspace) or not cp.is_file():
            raise StopRun("Missing or unsafe shared contract")
        if cp.exists() and cp.is_file() and cp not in files:
            files.append(cp)
    return files


def _run_subprocess(cmd: list[str], timeout_sec: int) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        policy = cmd[cmd.index("--billing") + 1] if "--billing" in cmd else "subscription-only"
        env = child_environment(policy == "subscription-only")
        env["PYTHONIOENCODING"] = "utf-8"
        rc, output, errors = invoke(cmd, cwd=Path.cwd(), seconds=max(30, timeout_sec + 30), env=env)
        return {
            "returncode": rc,
            "stdout": output,
            "stderr": errors,
            "duration_sec": round(time.monotonic() - t0, 2),
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "returncode": 124,
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stderr": f"timeout after {timeout_sec}s",
            "duration_sec": round(time.monotonic() - t0, 2),
        }


def _extract_critic_findings(critic_dir: Path) -> str:
    rep = _load_json_if_exists(critic_dir / "report.json") or {}
    structured = rep.get("structured_output") if isinstance(rep.get("structured_output"), dict) else {}
    findings = structured.get("findings") or []
    lines: list[str] = ["## Critic Findings to Fix"]
    if structured.get("summary"):
        lines.append(f"- Critic summary: {structured['summary']}")
    for f in findings:
        if isinstance(f, dict):
            lines.append(
                f"- [{f.get('severity', 'major')}] {f.get('file', '?')}:{f.get('line', '?')} — "
                f"{f.get('title', '')}: {f.get('evidence', '')} | "
                f"Fix: {f.get('recommendation', f.get('fix', ''))}"
            )
    if len(lines) == 1:
        lines.append("- Gate failed. Re-check all requirements, verification tests, and edge cases.")
    return "\n".join(lines) + "\n"


def _retry_blocker(critic_dir: Path, gate: dict) -> str | None:
    """Stop before retrying a known environment failure or an invalid review."""
    report = _load_json_if_exists(critic_dir / "report.json") or {}
    data = report.get("structured_output")
    if not isinstance(data, dict) or data.get("verdict") != "fail":
        return "missing_failure_evidence"
    detail = json.dumps([data, gate.get("stderr", "")], ensure_ascii=False)
    if re.search(
        r"\b(?:SIGSEGV|SIGABRT|EXC_BAD_ACCESS|STATUS_ACCESS_VIOLATION)\b|(?:returncode|exit)[\"\s:=]+-11\b",
        detail,
        re.IGNORECASE,
    ):
        return "environment_crash"
    findings = data.get("findings")
    if not isinstance(findings, list) or not any(
        isinstance(item, dict) and isinstance(item.get("evidence"), str) and item["evidence"].strip()
        for item in findings
    ):
        return "missing_failure_evidence"
    return None


def _applied_state(root: Path, paths: list[str]):
    """Fingerprint actual bytes before an optional low-level retry."""
    files = {}
    for rel in paths:
        p = root / safe_rel(rel)
        if p.is_symlink() or p.resolve() != p.absolute() or (p.exists() and not p.is_file()):
            raise StopRun("Cannot retry with a linked or invalid output")
        if p.is_file():
            digest = hashlib.sha256()
            with p.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    digest.update(block)
            files[rel] = digest.hexdigest()
        else:
            files[rel] = None
    return files


def _spawn_one_agent(
    *,
    plan: dict[str, Any],
    stage: dict[str, Any],
    agent: dict[str, Any],
    workspace: Path,
    run_dir: Path,
    attempt: int,
    extra_feedback: str | None,
    builder_dirs: dict[str, Path],
    assemble_script: Path,
    library_root: Path,
    dry_run: bool,
    audit_log_path: Path | None = None,
    trace_id: str | None = None,
    billing: str = "subscription-only",
    review_checks: dict | None = None,
) -> dict[str, Any]:
    aid = agent["id"]
    suffix = f"_retry{attempt}" if attempt > 0 else ""
    out_dir = run_dir / "runs" / f"{aid}{suffix}"
    out_dir.mkdir(parents=True, exist_ok=False)  # never pick up an earlier result
    packets_dir = run_dir / "packets"
    packets_dir.mkdir(parents=True, exist_ok=True)
    ledger_file = run_dir / "ledger.jsonl"

    pkt_text = _render_six_field_packet(plan, stage, agent)
    if review_checks is not None and agent.get("critic_of"):
        pkt_text += "\n\nHost checks on the combined tree. Independently inspect the changes.\n"
        pkt_text += json.dumps(review_checks, ensure_ascii=False, sort_keys=True) + "\n"
    if extra_feedback:
        pkt_text += "\n" + extra_feedback
    pkt_file = packets_dir / f"{stage['id']}_{aid}{suffix}.packet.md"
    pkt_file.write_text(pkt_text, encoding="utf-8")

    context_files = _collect_skill_context_files(
        agent,
        workspace,
        library_root,
        shared_contracts=plan.get("shared_contracts"),
    )
    critic_target_dir: Path | None = None
    if agent.get("critic_of"):
        critic_target_dir = builder_dirs.get(agent["critic_of"])
        # Attach builder's applied files so critic demonstrably observes every modified file
        if critic_target_dir:
            brep = _load_json_if_exists(critic_target_dir / "report.json") or {}
            for rel in brep.get("applied_files") or brep.get("touched_files") or []:
                fp = workspace / rel
                if fp.exists() and fp.is_file() and fp not in context_files:
                    context_files.append(fp)

    cmd = _build_run_cmd(
        assemble_script=assemble_script,
        agent=agent,
        workspace=workspace,
        packet_file=pkt_file,
        output_dir=out_dir,
        ledger_file=ledger_file,
        context_files=context_files,
        critic_of_dir=critic_target_dir,
        billing=billing,
    )

    if dry_run:
        return {
            "agent_id": aid,
            "stage_id": stage["id"],
            "attempt": attempt,
            "mode": agent["mode"],
            "backend": agent["backend"],
            "family": agent["family"],
            "output_dir": str(out_dir),
            "packet_file": str(pkt_file),
            "command": cmd,
            "status": "dry-run",
            "returncode": 0,
            "duration_sec": 0.0,
        }

    timeout_sec = int(agent["bounds"].get("timeout_sec") or 480)
    if audit_log_path is not None and trace_id is not None:
        _record_run_event(
            audit_log_path,
            trace_id,
            "agent_spawned",
            agent_id=aid,
            stage_id=stage["id"],
            attempt=attempt,
            status="started",
            output_dir=str(out_dir),
        )
    try:
        res = _run_subprocess(cmd, timeout_sec)
    except BaseException as exc:
        if audit_log_path is not None and trace_id is not None:
            _record_run_event(
                audit_log_path,
                trace_id,
                "agent_finished",
                agent_id=aid,
                stage_id=stage["id"],
                attempt=attempt,
                status="interrupted",
                error_type=type(exc).__name__,
            )
        raise
    rep = _load_json_if_exists(out_dir / "report.json")
    if not isinstance(rep, dict):
        rep = {}
    escalate = str(rep.get("result_excerpt", "")).lstrip().upper().startswith("ESCALATE")
    changed = rep.get("applied_files", [])
    owns = agent["owned_paths"]
    scope_ok = (
        isinstance(changed, list)
        and all(
            isinstance(p, str) and any(p == root or p.startswith(root.rstrip("/") + "/") for root in owns)
            for p in changed
        )
        and len(set(changed)) == len(changed)
    )
    if scope_ok:
        try:
            for path in changed:
                safe_rel(path)
        except ValueError:
            scope_ok = False
    ok = (
        scope_ok
        and not escalate
        and rep.get("cli_returncode", 0) == 0
        and rep.get("backend", agent["backend"]) == agent["backend"]
        and rep.get("model_family", agent["family"]) == agent["family"]
        and rep.get("status") == "completed"
        and rep.get("mode") == agent["mode"]
        and not any(
            rep.get(key)
            for key in (
                "fallback_used",
                "unauthorized_files",
                "outside_workspace_writes",
                "workspace_residue",
            )
        )
    )
    result = {
        "agent_id": aid,
        "stage_id": stage["id"],
        "attempt": attempt,
        "mode": agent["mode"],
        "backend": agent["backend"],
        "family": agent["family"],
        "output_dir": str(out_dir),
        "packet_file": str(pkt_file),
        "command": cmd,
        "status": "escalated" if escalate else ("completed" if ok and not res["returncode"] else "failed"),
        "returncode": res["returncode"] or (0 if ok else 1),
        "duration_sec": res["duration_sec"],
        "applied_files": changed if ok else [],
        "stderr": res["stderr"].strip()[:400],
    }
    if audit_log_path is not None and trace_id is not None:
        _record_run_event(
            audit_log_path,
            trace_id,
            "agent_finished",
            agent_id=aid,
            stage_id=stage["id"],
            attempt=attempt,
            status=result["status"],
            returncode=result["returncode"],
        )
    return result


def _run_gate(
    assemble_script: Path, builder_dir: Path, critic_dir: Path, *, dry_run: bool
) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(assemble_script),
        "gate",
        "--require-observed-coverage",
        "--builder",
        str(builder_dir),
        "--critic",
        str(critic_dir),
    ]
    if dry_run:
        return {"passed": True, "status": "dry-run", "command": cmd, "output": {}}
    res = _run_subprocess(cmd, 60)
    parsed: dict[str, Any] = {}
    try:
        value = json.loads(res["stdout"] or "")
        parsed = value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        parsed = {"raw_stdout": (res["stdout"] or "").strip()[:400]}
    return {
        "passed": res["returncode"] == 0 and parsed.get("gate") == "pass",
        "returncode": res["returncode"],
        "command": cmd,
        "output": parsed,
        "stderr": res["stderr"].strip()[:300],
    }


def _execute_plan(
    plan: dict[str, Any],
    workspace_root: str | Path,
    run_dir: str | Path,
    *,
    dry_run: bool = False,
    max_retries: int = 0,
    isolation=None,
    max_workers: int = 4,
    billing: str = "subscription-only",
    assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT,
    library_root: Path | None = None,
    _trace_id: str | None = None,
) -> dict[str, Any]:
    """Run pre-spawn doctor gate, execute all stages via assemble.py, and run critique-fix retry loop."""
    ws = Path(workspace_root).resolve()
    rdir = Path(run_dir).resolve()
    rdir.mkdir(parents=True, exist_ok=True)
    trace_id = _trace_id or new_trace_id()
    audit_log_path = rdir / "audit.log"
    lib = library_root or DEFAULT_LIBRARY_ROOT

    _record_run_event(
        audit_log_path,
        trace_id,
        "run_started",
        workspace=str(ws),
        run_dir=str(rdir),
        dry_run=dry_run,
    )

    audit = check_plan_ready(plan)
    _record_run_event(
        audit_log_path,
        trace_id,
        "gate_evaluated",
        gate="doctor",
        passed=bool(audit["gate_passed"]),
    )
    if not audit["gate_passed"]:
        summary = {
            "status": "blocked_by_doctor_gate",
            "started_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
            "workspace": str(ws),
            "run_dir": str(rdir),
            "trace_id": trace_id,
            "audit_log": str(audit_log_path),
            "audit": audit,
            "executions": [],
            "gates": [],
        }
        (rdir / "run_summary.json").write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        _record_run_event(audit_log_path, trace_id, "run_finished", status=summary["status"])
        return summary

    agents_by_id = {a["id"]: a for a in plan["agents"]}
    stage_by_agent: dict[str, dict[str, Any]] = {}
    for st in plan["stages"]:
        for aid in st["agent_ids"]:
            stage_by_agent[aid] = st

    builder_dirs: dict[str, Path] = {}
    builder_changes = {}
    critic_dirs: dict[str, Path] = {}
    executions: list[dict[str, Any]] = []
    stage_failed = False
    review_checks = None

    for st in plan["stages"]:
        if stage_failed:
            break
        st_agents = [agents_by_id[aid] for aid in st["agent_ids"] if aid in agents_by_id]
        if isolation is not None and not dry_run and any(a.get("critic_of") for a in st_agents):
            review_checks = isolation.before_review()

        def dispatch(ag, stage=st, proof=review_checks):
            destination = isolation.slot(ag) if isolation is not None else ws
            return _spawn_one_agent(
                plan=plan,
                stage=stage,
                agent=ag,
                workspace=destination,
                run_dir=rdir,
                attempt=0,
                extra_feedback=None,
                builder_dirs=builder_dirs,
                assemble_script=assemble_script,
                library_root=lib,
                dry_run=dry_run,
                audit_log_path=audit_log_path,
                trace_id=trace_id,
                billing=billing,
                review_checks=proof,
            )

        if st.get("parallel") and len(st_agents) > 1 and not dry_run:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(max_workers, len(st_agents))
            ) as pool:
                stage_results = list(pool.map(dispatch, st_agents))
        else:
            stage_results = []
            for ag in st_agents:
                stage_results.append(dispatch(ag))
                if stage_results[-1]["returncode"]:
                    break
        if isolation is not None and not any(r["returncode"] for r in stage_results):
            isolation.integrate(stage_results)
        for r in stage_results:
            executions.append(r)
            if dry_run:
                _record_run_event(
                    audit_log_path,
                    trace_id,
                    "agent_spawned",
                    agent_id=r["agent_id"],
                    stage_id=r["stage_id"],
                    attempt=r["attempt"],
                    status=r["status"],
                    returncode=r["returncode"],
                )
            ag = agents_by_id[r["agent_id"]]
            if ag["mode"] == "write":
                builder_dirs[ag["id"]] = Path(r["output_dir"])
                builder_changes[ag["id"]] = r.get("applied_files", [])
            if ag.get("critic_of"):
                critic_dirs[ag["id"]] = Path(r["output_dir"])
            if r["returncode"] != 0:
                stage_failed = True

    # Deterministic cross-family gates + automatic critique-fix retry loop
    gates: list[dict[str, Any]] = []
    all_gates_passed = not stage_failed
    for ag in plan["agents"]:
        target_id = ag.get("critic_of")
        if not target_id or target_id not in builder_dirs or ag["id"] not in critic_dirs:
            continue
        b_dir = builder_dirs[target_id]
        c_dir = critic_dirs[ag["id"]]
        g_res = _run_gate(assemble_script, b_dir, c_dir, dry_run=dry_run)
        _record_run_event(
            audit_log_path,
            trace_id,
            "gate_evaluated",
            gate="critic",
            builder=target_id,
            critic=ag["id"],
            passed=bool(g_res["passed"]),
            attempt=0,
        )
        attempt = 0
        stopped = None

        while (
            not dry_run
            and not stage_failed
            and not g_res["passed"]
            and g_res["output"].get("gate") == "fail"
            and attempt < max_retries
        ):
            stopped = _retry_blocker(c_dir, g_res)
            if stopped:
                break
            before = _applied_state(ws, builder_changes[target_id])
            attempt += 1
            _record_run_event(
                audit_log_path,
                trace_id,
                "retry_triggered",
                builder=target_id,
                critic=ag["id"],
                attempt=attempt,
            )
            feedback = _extract_critic_findings(c_dir)
            builder_ag = agents_by_id[target_id]
            b_retry = _spawn_one_agent(
                plan=plan,
                stage=stage_by_agent[target_id],
                agent=builder_ag,
                workspace=ws,
                run_dir=rdir,
                attempt=attempt,
                extra_feedback=feedback,
                builder_dirs=builder_dirs,
                assemble_script=assemble_script,
                library_root=lib,
                dry_run=False,
                audit_log_path=audit_log_path,
                trace_id=trace_id,
                billing=billing,
            )
            executions.append(b_retry)
            b_dir = Path(b_retry["output_dir"])
            builder_dirs[target_id] = b_dir
            if b_retry["returncode"] != 0:
                stopped = "retry_failed"
                break
            if not b_retry["applied_files"] or _applied_state(ws, b_retry["applied_files"]) == before:
                stopped = "no_progress"
                break

            c_retry = _spawn_one_agent(
                plan=plan,
                stage=stage_by_agent[ag["id"]],
                agent=ag,
                workspace=ws,
                run_dir=rdir,
                attempt=attempt,
                extra_feedback=None,
                builder_dirs=builder_dirs,
                assemble_script=assemble_script,
                library_root=lib,
                dry_run=False,
                audit_log_path=audit_log_path,
                trace_id=trace_id,
                billing=billing,
            )
            executions.append(c_retry)
            c_dir = Path(c_retry["output_dir"])
            critic_dirs[ag["id"]] = c_dir
            if c_retry["returncode"] != 0:
                break
            g_res = _run_gate(assemble_script, b_dir, c_dir, dry_run=False)
            _record_run_event(
                audit_log_path,
                trace_id,
                "gate_evaluated",
                gate="critic",
                builder=target_id,
                critic=ag["id"],
                passed=bool(g_res["passed"]),
                attempt=attempt,
            )

        if stopped:
            _record_run_event(
                audit_log_path,
                trace_id,
                "retry_stopped",
                builder=target_id,
                critic=ag["id"],
                reason=stopped,
            )
        gates.append(
            {
                "builder": target_id,
                "critic": ag["id"],
                "attempts": attempt + 1,
                "retry_stopped": stopped,
                "passed": g_res["passed"],
                "detail": g_res,
            }
        )
        if not g_res["passed"]:
            all_gates_passed = False

    expected = {(a["critic_of"], a["id"]) for a in plan["agents"] if a.get("critic_of")}
    if expected != {(g["builder"], g["critic"]) for g in gates}:
        all_gates_passed = False
    final_status = "dry-run" if dry_run else ("passed" if all_gates_passed else "failed")
    summary = {
        "status": final_status,
        "finished_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
        "workspace": str(ws),
        "run_dir": str(rdir),
        "trace_id": trace_id,
        "audit_log": str(audit_log_path),
        "ledger": str(rdir / "ledger.jsonl"),
        "executions": executions,
        "gates": gates,
        "review_checks": review_checks,
        "plan_sha256": getattr(isolation, "plan_sha", None),
    }
    (rdir / "run_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    _record_run_event(audit_log_path, trace_id, "run_finished", status=final_status)
    return summary


def execute_plan(
    plan: dict[str, Any],
    workspace_root: str | Path,
    run_dir: str | Path,
    *,
    dry_run: bool = False,
    max_retries: int = 0,
    isolation=None,
    max_workers: int = 4,
    billing: str = "subscription-only",
    assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Low-level API for a disposable workspace. CLI callers use the isolated controller."""
    if billing not in ("subscription-only", "subscription-first", "any") or not 1 <= max_workers <= 32:
        raise StopRun("Invalid billing policy or concurrency")
    if max_retries < 0 or max_retries > 1 or (isolation is not None and max_retries):
        raise StopRun("Isolated runs do not retry. Start a fresh reviewed run")
    trace_id = new_trace_id()
    audit_log_path = Path(run_dir).resolve() / "audit.log"
    try:
        return _execute_plan(
            plan,
            workspace_root,
            run_dir,
            dry_run=dry_run,
            max_retries=max_retries,
            isolation=isolation,
            max_workers=max_workers,
            billing=billing,
            assemble_script=assemble_script,
            library_root=library_root,
            _trace_id=trace_id,
        )
    except BaseException as exc:
        _record_run_event(
            audit_log_path,
            trace_id,
            "run_finished",
            status="interrupted",
            error_type=type(exc).__name__,
        )
        raise
