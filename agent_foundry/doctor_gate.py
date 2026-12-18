"""Pre-spawn agent-doctor gate & ledger-based workspace health inspector."""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any

from .assembler_bridge import check_assembly_invariants
from .blueprint import infer_family

ARCHETYPE_LABELS: dict[str, str] = {
    "minimalist-loop": "Minimalist Loop",
    "harness-architect": "Harness Architect",
    "swarm-commander": "Swarm Commander",
    "pipeline-operator": "Pipeline Operator",
    "bridge-toolsmith": "Bridge & Toolsmith",
    "multi-channel-bot": "Multi-Channel Bot",
}

DECL_QUALITY_RES: dict[str, re.Pattern[str]] = {
    "has_role_or_goal": re.compile(
        r"(?i)(description\s*=|description\s*:|name\s*=|역할|목표|role|purpose|you are|너는)"
    ),
    "has_io_contract": re.compile(
        r"(?i)(output|schema|json|형식|출력|입력|format|contract|계약|반환|필드)"
    ),
    "has_bounds_or_rules": re.compile(
        r"(?i)(금지|반드시|never|must not|limit|max|상한|원칙|rule|제약|guardrail|조건)"
    ),
    "has_model_or_tools": re.compile(
        r"(?i)(model\s*=|model\s*:|tools\s*=|tools\s*:|allowed_tools|mcp|sandbox|reasoning_effort|effort)"
    ),
    "has_verification": re.compile(r"(?i)(검증|테스트|verify|test|check|증거|근거|eval|critic|pass|fail)"),
}

SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{20,}|gh[pos]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"xox[a-z]-[A-Za-z0-9-]{20,}|xapp-[A-Za-z0-9-]{20,}|AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16})"
)

DESIGN_PASS_THRESHOLD = 72.0
RUNTIME_UNLOCK_THRESHOLD = 8.0


def _axis_score(checks: list[dict[str, Any]], max_points: float = 20.0) -> float:
    applicable = [c for c in checks if c["status"] != "N/A"]
    if not applicable:
        return round(max_points * 0.5, 1)
    total_w = sum(c["weight"] for c in applicable)
    earned = sum(
        c["weight"] * (1.0 if c["status"] == "PASS" else 0.5 if c["status"] == "WARN" else 0.0)
        for c in applicable
    )
    return round((earned / total_w) * max_points, 1) if total_w > 0 else 0.0


def _grade_tier(total_score: float, runtime_proof_score: float) -> tuple[str, bool]:
    runtime_locked = runtime_proof_score < RUNTIME_UNLOCK_THRESHOLD
    if runtime_locked:
        if total_score >= 62.0:
            return "B (Provisional)", True
        if total_score >= 46.0:
            return "C (Provisional)", True
        return "D (Provisional)", True
    if total_score >= 88.0:
        return "S", False
    if total_score >= 76.0:
        return "A", False
    if total_score >= 62.0:
        return "B", False
    if total_score >= 46.0:
        return "C", False
    return "D", False


def load_ledger_stats(ledger_path: str | Path | None) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    if not ledger_path:
        return stats
    lp = Path(ledger_path)
    if not lp.exists():
        return stats
    for line in lp.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        aid = str(rec.get("agent_id") or rec.get("role") or rec.get("task_id") or "").strip()
        if not aid and rec.get("output_dir"):
            aid = Path(str(rec["output_dir"])).name
        if not aid:
            continue
        slot = stats.setdefault(aid, {"completed_spawns": 0, "gate_passes": 0, "failed_runs": 0})
        if rec.get("status") == "completed" and int(rec.get("cli_returncode", 1)) == 0:
            slot["completed_spawns"] += 1
        elif rec.get("status") in ("failed", "error", "ownership_violation"):
            slot["failed_runs"] += 1
        if rec.get("gate_passed") is True or rec.get("verdict") == "pass":
            slot["gate_passes"] += 1
    return stats


def _score_plan_agent(
    agent: dict[str, Any],
    blueprint: dict[str, Any],
    ledger_stats: dict[str, dict[str, int]],
    invariants: dict[str, Any],
) -> dict[str, Any]:
    aid = agent["id"]
    io_c = agent["io_contract"]
    bounds = agent["bounds"]
    obs = agent["observability"]
    warnings: list[str] = []
    secret_hit = bool(SECRET_RE.search(json.dumps(agent, ensure_ascii=False)))

    has_io = bool(io_c.get("input_schema") and io_c.get("output_schema"))
    has_verif = bool(agent.get("verification_commands")) and not any(
        re.search(r"\|\|\s*(?:true\b|exit\s+0\b)", cmd, re.IGNORECASE)
        for cmd in agent.get("verification_commands", [])
    )
    if not has_io:
        warnings.append("입출력 스키마 계약 누락")
    if not has_verif:
        warnings.append("완료 검증 명령이 없거나 오류를 무시하도록 설정됨")

    contract_checks = [
        {"id": "io_contract", "label": "입출력 계약", "weight": 12, "status": "PASS" if has_io else "FAIL"},
        {
            "id": "verification",
            "label": "완료 검증 명령",
            "weight": 8,
            "status": "PASS" if has_verif else "FAIL",
        },
    ]

    bounds_ok = (
        bounds.get("timeout_sec") is not None
        and bounds.get("max_steps") is not None
        and bool(bounds.get("forbidden_actions"))
    )
    if not bounds_ok:
        warnings.append("실행 상한(timeout/max_steps) 또는 금지 규칙 누락")

    in_collision = any(
        c["agent_a"] == aid or c["agent_b"] == aid for c in invariants["ownership_collisions"]
    )
    ro_violation = any(v["agent_id"] == aid for v in invariants["readonly_path_violations"])
    missing_paths = aid in invariants["writer_missing_paths"]
    same_family = any(
        c["critic_id"] == aid or c["target_id"] == aid for c in invariants["same_family_critics"]
    )
    uncritiqued = aid in invariants["uncritiqued_writers"]

    isolation_ok = not (
        in_collision or ro_violation or missing_paths or same_family or uncritiqued
    ) and bool(agent["model"])
    if in_collision:
        warnings.append("병렬 쓰기 워커와 파일 경로(owned_paths) 충돌")
    if ro_violation:
        warnings.append("읽기 전용 에이전트에 쓰기 경로가 선언됨")
    if missing_paths:
        warnings.append("쓰기 에이전트에 배타적 소유 경로(owned_paths)가 비어 있음")
    if same_family:
        warnings.append("빌더와 같은 모델 패밀리가 셀프 리뷰하도록 배선됨")
    if uncritiqued:
        warnings.append("타 모델 패밀리 읽기 전용 비평가가 연결되지 않음")
    if secret_hit:
        warnings.append("하드코딩 시크릿 패턴 탐지")

    control_checks = [
        {
            "id": "bounds_rules",
            "label": "실행 상한·금지 규칙",
            "weight": 8,
            "status": "PASS" if bounds_ok else "FAIL",
        },
        {
            "id": "sandbox_isolation",
            "label": "소유권 격리·교차 패밀리",
            "weight": 8,
            "status": "PASS" if isolation_ok else "FAIL",
        },
        {
            "id": "secret_hygiene",
            "label": "시크릿 무노출",
            "weight": 4,
            "status": "FAIL" if secret_hit else "PASS",
        },
    ]

    has_role = bool(agent.get("role_title") and agent.get("summary"))
    has_obs = bool(obs.get("log_path") and obs.get("recovery_policy"))
    if not has_obs:
        warnings.append("로그 경로 또는 오류 복구 방침 누락")

    obs_checks = [
        {
            "id": "role_clarity",
            "label": "역할·목표 명확성",
            "weight": 10,
            "status": "PASS" if has_role else "FAIL",
        },
        {
            "id": "observability",
            "label": "로그·복구 방침",
            "weight": 10,
            "status": "PASS" if has_obs else "FAIL",
        },
    ]

    has_skills = bool(agent.get("skill_ids"))
    if not has_skills:
        warnings.append("연결된 절차 스킬(How) 없음")
    arch_checks = [
        {
            "id": "who_how_split",
            "label": "역할·스킬 분리",
            "weight": 12,
            "status": "PASS" if has_skills else "WARN",
        },
        {
            "id": "unit_test",
            "label": "테스트·게이트 연결",
            "weight": 8,
            "status": "PASS" if agent.get("has_unit_test") else "WARN",
        },
    ]

    lstat = ledger_stats.get(aid, {"completed_spawns": 0, "gate_passes": 0, "failed_runs": 0})
    spawns = lstat["completed_spawns"]
    evo_count = sum(1 for ev in blueprint["evolution_history"] if ev.get("target") in (aid, "전체", "all"))
    usage_checks = [
        {
            "id": "spawn_proof",
            "label": "실제 스폰 완료",
            "weight": 12,
            "status": "PASS" if spawns >= 3 else ("WARN" if spawns >= 1 else "FAIL"),
        },
        {
            "id": "evolve_history",
            "label": "회고·진화 이력",
            "weight": 8,
            "status": "PASS" if spawns and evo_count >= 1 else ("WARN" if spawns >= 1 else "FAIL"),
        },
    ]

    axes = {
        "contract": {
            "label": "계약·결정성",
            "score": _axis_score(contract_checks),
            "max": 20.0,
            "checks": contract_checks,
        },
        "control": {
            "label": "통제·안전",
            "score": _axis_score(control_checks),
            "max": 20.0,
            "checks": control_checks,
        },
        "observability": {
            "label": "관측·복구",
            "score": _axis_score(obs_checks),
            "max": 20.0,
            "checks": obs_checks,
        },
        "architecture": {
            "label": "하네스 설계",
            "score": _axis_score(arch_checks),
            "max": 20.0,
            "checks": arch_checks,
        },
        "usage": {
            "label": "실사용·완성도",
            "score": _axis_score(usage_checks),
            "max": 20.0,
            "checks": usage_checks,
        },
    }

    design_readiness = round(
        axes["contract"]["score"]
        + axes["control"]["score"]
        + axes["observability"]["score"]
        + axes["architecture"]["score"],
        1,
    )
    runtime_proof = round(axes["usage"]["score"], 1)
    total_score = round(design_readiness + runtime_proof, 1)
    grade, runtime_locked = _grade_tier(total_score, runtime_proof)
    design_fail_count = sum(
        1
        for k in ("contract", "control", "observability", "architecture")
        for c in axes[k]["checks"]
        if c["status"] == "FAIL"
    )
    design_gate_passed = (design_readiness >= DESIGN_PASS_THRESHOLD) and (design_fail_count == 0)

    return {
        "agent_id": aid,
        "role_title": agent["role_title"],
        "archetype": agent["archetype"],
        "backend": agent["backend"],
        "model": agent["model"],
        "family": agent["family"],
        "mode": agent["mode"],
        "owned_paths": agent["owned_paths"],
        "skill_ids": agent["skill_ids"],
        "critic_of": agent["critic_of"],
        "design_readiness_score": design_readiness,
        "runtime_proof_score": runtime_proof,
        "total_score": total_score,
        "grade": grade,
        "runtime_locked": runtime_locked,
        "design_gate_passed": design_gate_passed,
        "ledger_stats": lstat,
        "axes": axes,
        "doctor_warnings": warnings,
    }


def check_plan_ready(
    blueprint: dict[str, Any],
    *,
    ledger_path: str | Path | None = None,
    verified_stats: dict[str, dict[str, int]] | None = None,
) -> dict[str, Any]:
    """Pre-spawn agent-doctor gate: blocks spawning on collisions, self-critique, or missing bounds/contracts."""
    invariants = check_assembly_invariants(blueprint)
    ledger_stats = load_ledger_stats(ledger_path) if verified_stats is None else verified_stats
    agent_reports = [
        _score_plan_agent(ag, blueprint, ledger_stats, invariants) for ag in blueprint["agents"]
    ]

    avg_design = round(
        sum(r["design_readiness_score"] for r in agent_reports) / max(1, len(agent_reports)), 1
    )
    avg_runtime = round(
        sum(r["runtime_proof_score"] for r in agent_reports) / max(1, len(agent_reports)), 1
    )
    # The complete shared brief is sent to workers. A check of each role alone misses the goal.
    blockers = []
    if SECRET_RE.search(json.dumps(blueprint, ensure_ascii=False)):
        blockers.append("secret_hygiene")
    if any(
        a["model"] != "default" and a["family"] != infer_family(a["backend"], a["model"])
        for a in blueprint["agents"]
    ):
        blockers.append("identity")
    gate_passed = bool(
        agent_reports
        and not blockers
        and invariants["passed"]
        and all(r["design_gate_passed"] for r in agent_reports)
    )

    return {
        "checked_at": dt.datetime.now(tz=dt.timezone.utc).isoformat(),
        "project_name": blueprint["project_name"],
        "gate_passed": gate_passed,
        "plan_blockers": blockers,
        "summary": {
            "agent_count": len(agent_reports),
            "skill_count": len(blueprint["skills"]),
            "avg_design_readiness": avg_design,
            "avg_runtime_proof": avg_runtime,
            "unlocked_agents": sum(1 for r in agent_reports if not r["runtime_locked"]),
        },
        "invariants": invariants,
        "agents": agent_reports,
    }


def inspect_workspace_agents(
    workspace_root: str | Path,
    *,
    ledger_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Inspect materialized `.claude/agents/*.md` files on disk using agent-doctor regex signals."""
    ws = Path(workspace_root)
    agents_dir = ws / ".claude" / "agents"
    if not agents_dir.is_dir():
        return []
    lstats = load_ledger_stats(ledger_path)
    out: list[dict[str, Any]] = []
    for p in sorted(agents_dir.glob("*.md")):
        txt = p.read_text(encoding="utf-8", errors="ignore")
        sigs = {k: bool(pat.search(txt)) for k, pat in DECL_QUALITY_RES.items()}
        passed_sigs = sum(1 for v in sigs.values() if v)
        design_score = round((passed_sigs / len(DECL_QUALITY_RES)) * 80.0, 1)
        st = lstats.get(p.stem, {"completed_spawns": 0, "gate_passes": 0, "failed_runs": 0})
        runtime_score = (
            20.0 if st["completed_spawns"] >= 3 else (10.0 if st["completed_spawns"] >= 1 else 0.0)
        )
        grade, locked = _grade_tier(design_score + runtime_score, runtime_score)
        out.append(
            {
                "agent_id": p.stem,
                "path": str(p),
                "lines": txt.count("\n") + 1,
                "signals": sigs,
                "design_readiness_score": design_score,
                "runtime_proof_score": runtime_score,
                "grade": grade,
                "runtime_locked": locked,
                "completed_spawns": st["completed_spawns"],
            }
        )
    return out
