"""Offline diagnostics, explicit evidence and narrow, reproducible plan changes."""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from pathlib import Path

from .blueprint import SLUG_RE, normalize_blueprint, plan_digest
from .doctor_gate import SECRET_RE, check_plan_ready
from .inspection import ordinary, scan
from .runtime import StopRun, json_file, load_object

VERSION = "afa.audit/1"

# Neither evidence nor suggestions are executable. Only these missing fields have defaults.
DEFAULTS = {
    "bounds.timeout_sec": 300,
    "bounds.max_steps": 8,
    "observability.log_path": "runs/{agent}/report.json",
    "observability.recovery_policy": "Stop and report the failure. Request review before another attempt.",
}
ACTIONS = {
    "io_contract": "Describe the required input and the expected output.",
    "verification": "Specify a check that reports failure. Remove clauses that mask errors.",
    "bounds_rules": "Set positive time and step limits and name the forbidden actions.",
    "sandbox_isolation": "Use disjoint write scopes and a later, independent read-only reviewer.",
    "secret_hygiene": "Remove embedded credentials and use a local secret source.",
    "role_clarity": "Describe the purpose of this role.",
    "observability": "Specify the report path and recovery behavior.",
    "who_how_split": "Connect an existing procedure if this role needs it.",
    "unit_test": "Confirm a relevant test before declaring it in the plan.",
    "schema": "Correct the plan schema. Run afa check locally for details.",
    "schedule": "Check stage order, unique assignments, bounds and path safety.",
    "identity": "Select an explicit tool and a compatible model family.",
    "invalid": "Supply one valid UTF-8 plan object with unique keys.",
    "test_link": "Inspect integration tests or dynamic imports before adding a new test.",
    "role": "Review the role, input and output, limits and completion evidence.",
    "skipped": "Check the input type, encoding, file size or link. The scan is incomplete.",
}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _recorded_run(location):
    """Check internal consistency only. No code execution, home scan or implicit path following."""
    folder = Path(location).expanduser().resolve(strict=True)
    receipt = load_object(ordinary(folder / "receipt.json"))
    if receipt.get("status") != "CHECKED" or receipt.get("merged") is not False:
        raise StopRun("Expected a checked run")
    parts = {}
    for name, key in [
        ("run_summary.json", "summary"),
        ("changes.patch", "patch"),
        ("review_checks.json", "review"),
    ]:
        data = ordinary(folder / name, 32_000_000)
        if digest(data) != receipt.get(key + "_sha256"):
            raise StopRun("Inconsistent run files")
        if key != "patch":
            parts[key] = load_object(data)
    summary, proof = parts["summary"], parts["review"]
    if "preflight_sha256" in receipt:
        data = ordinary(folder / "preflight.json")
        first = load_object(data)
        if (
            digest(data) != receipt["preflight_sha256"]
            or first["status"] != "passed"
            or first["head"] != receipt["base"]
            or not first["checks"]
            or any(c["exit"] != 0 for c in first["checks"])
        ):
            raise StopRun("Inconsistent preflight")
    trace = receipt["trace_id"]
    if not all(
        (
            re.fullmatch(r"[0-9a-f]{32}", trace),
            summary.get("trace_id") == trace == receipt["run"],
            summary["status"] == "passed",
            summary["plan_sha256"] == receipt["plan_sha256"],
            proof == summary["review_checks"],
            proof["status"] == "passed",
            proof["head"] == receipt["head"],
            proof["tree"] == receipt["tree"],
            bool(proof["checks"]),
            len(proof["checks"]) == receipt["checks"],
            all(row["exit"] == 0 for row in proof["checks"]),
            all(
                x["status"] == "completed" and x["returncode"] == 0 and x["attempt"] == 0
                for x in summary["executions"]
            ),
            bool(summary["gates"]),
            all(g["passed"] is True and g["detail"]["output"]["gate"] == "pass" for g in summary["gates"]),
        )
    ):
        raise StopRun("Inconsistent receipt")
    return trace, summary


def run_counts(locations, plans):
    traces = set()
    counts = {}
    rejected = 0
    duplicates = 0
    for path in locations:
        try:
            trace, summary = _recorded_run(path)
            key = summary["plan_sha256"]
            plan = plans[key]
            agents = {a["id"] for a in plan["agents"]}
            reviews = {(a["critic_of"], a["id"]) for a in plan["agents"] if a.get("critic_of")}
            if (
                len(summary["executions"]) != len(agents)
                or {x["agent_id"] for x in summary["executions"]} != agents
                or len(summary["gates"]) != len(reviews)
                or {(g["builder"], g["critic"]) for g in summary["gates"]} != reviews
            ):
                raise StopRun("Mismatched workers")
        except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
            rejected += 1
            continue
        if trace in traces:
            duplicates += 1
            continue
        traces.add(trace)
        counts[key] = counts.get(key, 0) + 1
    return counts, {"accepted": len(traces), "duplicates": duplicates, "rejected": rejected}


def finding(file, rule, agent=None, level="block"):
    return {"file": file, "agent": agent, "rule": rule, "level": level, "action": ACTIONS[rule]}


def changes_for(raw):
    """Index deterministic changes by stable role ID. Never accept edits supplied by a report."""
    actions = []
    for agent in raw["agents"]:
        aid = agent["id"]
        if not SLUG_RE.fullmatch(aid) or SECRET_RE.search(aid):
            continue
        for field, default in DEFAULTS.items():
            section, name = field.split(".")
            obj = agent.get(section, {})
            if not isinstance(obj, dict) or (name in obj and obj[name] not in (None, "")):
                continue
            value = default.format(agent=aid) if isinstance(default, str) else default
            actions.append({"id": f"{aid}.{field}", "agent": aid, "field": field, "value": value})
    return actions


def _analyze(data):
    raw = load_object(data)
    plan, errors = normalize_blueprint(raw)
    key = plan_digest(plan)
    return raw, plan, errors, key


def inspect_plan(label, data, parsed, runs):
    raw, plan, errors, key = parsed
    stats = {
        a["id"]: {"completed_spawns": runs, "gate_passes": runs, "failed_runs": 0} for a in plan["agents"]
    }
    audit = check_plan_ready(plan, verified_stats=stats)
    issues = []
    if errors:
        issues.append(finding(label, "schema"))
    secret = SECRET_RE.search(json.dumps(raw, ensure_ascii=False))
    if "identity" in audit["plan_blockers"]:
        issues.append(finding(label, "identity"))
    if audit["invariants"]["schedule_errors"]:
        issues.append(finding(label, "schedule"))
    if not audit["invariants"]["passed"] and not audit["invariants"]["schedule_errors"]:
        issues.append(finding(label, "sandbox_isolation"))
    rows = []
    for agent in audit["agents"]:
        name = agent["agent_id"]
        if not SLUG_RE.fullmatch(name) or SECRET_RE.search(name):
            name = "invalid-id"
        for axis, detail in agent["axes"].items():
            if axis == "usage":
                continue
            for check in detail["checks"]:
                if check["status"] in ("WARN", "FAIL"):
                    issues.append(
                        finding(
                            label, check["id"], name, "block" if check["status"] == "FAIL" else "review"
                        )
                    )
        rows.append(
            {
                "id": name,
                "design": agent["design_readiness_score"],
                "runtime": agent["runtime_proof_score"],
                "provisional": agent["runtime_locked"],
            }
        )
    if secret and not any(f["rule"] == "secret_hygiene" for f in issues):
        issues.append(finding(label, "secret_hygiene"))
    return {
        "file": label,
        "source_sha256": digest(data),
        "plan_sha256": key,
        "ready": audit["gate_passed"] and not any(f["level"] == "block" for f in issues),
        "agents": rows,
        "design": audit["summary"]["avg_design_readiness"],
        "runtime": audit["summary"]["avg_runtime_proof"],
        "checked_runs": runs,
        "issues": issues,
        "proposals": changes_for(raw) if not errors and not secret else [],
    }


def diagnose(target, *, plans=(), runs=()):
    root = Path(target).expanduser()
    paths, project = scan(root) if root.is_dir() else ([root], None)
    paths = list(dict.fromkeys(p.absolute() for p in [*paths, *(Path(p).expanduser() for p in plans)]))
    prepared = []
    known = {}
    findings = []
    if project:
        for item in project["specifications"]:
            if item["secret_suspect"]:
                findings.append(finding(item["file"], "secret_hygiene"))
            if item["missing"]:
                findings.append(finding(item["file"], "role", level="review"))
        findings.extend(
            finding(m["file"], "test_link", level="info")
            for m in project["modules"]
            if not m["test_imports"]
        )
        findings.extend(finding(f, "skipped", level="review") for f in project["skipped"])
    for path in paths:
        label = (
            path.relative_to(root.absolute()).as_posix()
            if root.is_dir() and path.is_relative_to(root.absolute())
            else path.name
        )
        try:
            data = ordinary(path)
            parsed = _analyze(data)
            if not parsed[2]:
                known[parsed[3]] = parsed[1]
            prepared.append((label, data, parsed))
        except (ValueError, OSError, TypeError, AttributeError, KeyError, RecursionError):
            findings.append(finding(label, "invalid"))
    counts, evidence = run_counts(runs, known)
    reports = []
    for label, data, parsed in prepared:
        try:
            report = inspect_plan(label, data, parsed, counts.get(parsed[3], 0))
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            findings.append(finding(label, "invalid"))
            continue
        reports.append(report)
        findings.extend(report.pop("issues"))
    if evidence["rejected"]:
        findings.append(
            {
                "file": None,
                "agent": None,
                "rule": "evidence",
                "level": "block",
                "action": "Recheck the plan and receipt hashes. Unrelated or incomplete runs were excluded.",
            }
        )
    findings.sort(key=lambda x: ("block", "review", "info").index(x["level"]))
    status = (
        "BLOCKED"
        if any(f["level"] == "block" for f in findings) or any(not p["ready"] for p in reports)
        else "REVIEW"
        if findings or not reports
        else "READY"
    )
    return {
        "schema": VERSION,
        "status": status,
        "plans": reports,
        "project": project,
        "evidence": evidence,
        "findings": findings,
    }


def repair(path, report, approve=(), *, apply=False, out=None):
    """Preview changes or write a separate revalidated JSON plan. Preserve unknown fields."""
    path = Path(path).expanduser()
    raw = ordinary(path)
    source = load_object(raw)
    result = diagnose(path)
    if len(result["plans"]) != 1:
        raise StopRun("Repair requires one parseable plan")
    entry = result["plans"][0]
    saved = load_object(ordinary(Path(report).expanduser(), 16_000_000))
    match = [p for p in saved.get("plans", []) if p["source_sha256"] == digest(raw)]
    if (
        saved.get("schema") != VERSION
        or len(match) != 1
        or match[0]["plan_sha256"] != entry["plan_sha256"]
        or match[0]["proposals"] != entry["proposals"]
        or digest(raw) != entry["source_sha256"]
    ):
        raise StopRun("Stale or edited proposals. Generate a fresh prescription")
    if bool(out) != apply:
        raise StopRun("Use --apply and a fresh --out together")
    if apply and not approve:
        raise StopRun("Select each reviewed change with --approve ID")
    options = {p["id"]: p for p in entry["proposals"]}
    if len(approve) != len(set(approve)) or not set(approve) <= options.keys():
        raise StopRun("Unknown or repeated proposal ID")
    selected = [options[i] for i in (approve or options)]
    if not selected:
        raise StopRun("No automatic changes available. Resolve manual findings first")
    revised = deepcopy(source)
    agents = {a["id"]: a for a in revised["agents"]}
    for change in selected:
        group, field = change["field"].split(".")
        agents[change["agent"]].setdefault(group, {})[field] = change["value"]
    data = (json.dumps(revised, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
    checked = inspect_plan(path.name, data, _analyze(data), 0)
    if apply:
        dest = Path(out).expanduser()
        if not checked["ready"]:
            raise StopRun("The result still fails review. Resolve remaining blockers first")
        if dest.suffix.lower() != ".json" or dest.exists() or dest.is_symlink():
            raise StopRun("Choose a new JSON path")
        if ordinary(path) != raw:
            raise StopRun("Source changed while preparing the revision")
        json_file(dest, revised)
    return {
        "status": "SAVED" if apply else "PREVIEW",
        "ready": checked["ready"],
        "before": entry["design"],
        "after": checked["design"],
        "source_sha256": entry["source_sha256"],
        "result_sha256": digest(data),
        "changes": selected,
        "remaining": checked["issues"],
        "original_modified": False,
    }
