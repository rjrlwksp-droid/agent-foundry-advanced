"""Run-history analysis and reusable evolution proposals."""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _finding_text(finding: dict[str, Any]) -> str:
    """Return the most useful human-readable statement of a critic defect."""
    for key in ("evidence", "description", "title", "fix", "recommendation"):
        value = finding.get(key)
        if value is not None and str(value).strip():
            return " ".join(str(value).split())
    return "반복 발견된 비평 결함"


def _normalized(value: str) -> str:
    return " ".join(value.casefold().split())


def analyze_run_for_evolution(run_dir: str | Path) -> dict[str, Any]:
    """Summarize a run directory and turn recurring critic findings into proposals."""
    root = Path(run_dir)
    summary = _read_json(root / "run_summary.json") or {}
    executions = summary.get("executions") if isinstance(summary.get("executions"), list) else []
    gates = summary.get("gates") if isinstance(summary.get("gates"), list) else []
    retry_count = sum(
        1 for item in executions if isinstance(item, dict) and _as_int(item.get("attempt")) > 0
    )
    retry_count = max(
        retry_count, sum(max(0, _as_int(g.get("attempts"), 1) - 1) for g in gates if isinstance(g, dict))
    )
    failures = [g for g in gates if isinstance(g, dict) and not g.get("passed", False)]
    severity_counts: Counter[str] = Counter()
    category_counts: Counter[str] = Counter()
    finding_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    report_files = sorted(root.glob("runs/*/report.json"))
    for report_path in report_files:
        report = _read_json(report_path)
        if report is None:
            continue
        structured = report.get("structured_output")
        findings = structured.get("findings", []) if isinstance(structured, dict) else []
        if not isinstance(findings, list):
            continue
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            severity = str(finding.get("severity") or "unknown").strip().lower()
            category_value = finding.get("category") or finding.get("type") or "general"
            category = str(category_value).strip().lower() or "general"
            severity_counts[severity] += 1
            category_counts[category] += 1
            defect = _finding_text(finding)
            key = (category, _normalized(defect))
            finding_groups[key].append(
                {
                    **finding,
                    "severity": severity,
                    "category": category,
                    "observed_defect": defect,
                    "report": str(report_path),
                }
            )

    proposals = []
    for (category, defect_key), occurrences in sorted(finding_groups.items()):
        if len(occurrences) < 2:
            continue
        first = occurrences[0]
        defect = first["observed_defect"]
        target = str(first.get("file") or category)
        proposals.append(
            {
                "target": target,
                "observed_defect": defect,
                "generalized_principle": f"{category} 관련 변경은 구현 후 해당 조건을 직접 검증하고, 비평 근거가 재현되지 않도록 회귀 검증을 포함한다.",
                "why": f"동일 유형의 결함이 {len(occurrences)}회 관찰되어 단발성 실수보다 반복 가능한 검증 공백으로 판단했다.",
                "occurrences": len(occurrences),
                "severity": first["severity"],
                "category": category,
            }
        )
    return {
        "run_dir": str(root),
        "status": summary.get("status", "unknown"),
        "trace_id": summary.get("trace_id"),
        "execution_count": len(executions),
        "retry_count": retry_count,
        "failed_gates": failures,
        "finding_count": sum(severity_counts.values()),
        "severity_counts": dict(sorted(severity_counts.items())),
        "category_counts": dict(sorted(category_counts.items())),
        "report_count": len(report_files),
        "proposals": proposals,
    }


def apply_evolution_to_plan(plan_path: str | Path, proposals: list[dict[str, Any]]) -> int:
    """Append unique proposals to a plan's evolution_history and return new entries."""
    path = Path(plan_path)
    plan = _read_json(path)
    if plan is None:
        raise ValueError(f"플랜 JSON을 읽을 수 없습니다: {path}")
    history = plan.get("evolution_history")
    if not isinstance(history, list):
        history = []
    known = {
        json.dumps({k: v for k, v in item.items() if k != "date"}, ensure_ascii=False, sort_keys=True)
        for item in history
        if isinstance(item, dict)
    }
    added = 0
    today = dt.date.today().isoformat()
    for proposal in proposals:
        if not isinstance(proposal, dict):
            continue
        normalized = {k: v for k, v in proposal.items() if k != "date"}
        signature = json.dumps(normalized, ensure_ascii=False, sort_keys=True)
        if signature in known:
            continue
        history.append({"date": today, **normalized})
        known.add(signature)
        added += 1
    plan["evolution_history"] = history
    path.write_text(json.dumps(plan, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return added


def render_evolution_md(report: dict[str, Any]) -> str:
    """Render an analysis report in Korean Markdown."""
    lines = [
        "# 실행 진화 회고",
        "",
        f"- 실행 상태: {report.get('status', 'unknown')}",
        f"- Trace ID: {report.get('trace_id') or '없음'}",
        f"- 실행 수: {report.get('execution_count', 0)}",
        f"- 재시도 수: {report.get('retry_count', 0)}",
        f"- 비평 발견 수: {report.get('finding_count', 0)}",
        "",
        "## 심각도 집계",
    ]
    severities = report.get("severity_counts") or {}
    lines.extend([f"- {key}: {value}" for key, value in sorted(severities.items())] or ["- 발견 없음"])
    lines.extend(["", "## 카테고리 집계"])
    categories = report.get("category_counts") or {}
    lines.extend([f"- {key}: {value}" for key, value in sorted(categories.items())] or ["- 발견 없음"])
    lines.extend(["", "## 실패 게이트"])
    failed = report.get("failed_gates") or []
    lines.extend(
        [
            f"- {g.get('builder', '?')} ← {g.get('critic', '?')} (시도 {g.get('attempts', '?')}회)"
            for g in failed
        ]
        or ["- 실패 게이트 없음"]
    )
    lines.extend(["", "## 진화 제안"])
    proposals = report.get("proposals") or []
    for proposal in proposals:
        lines.extend(
            [
                f"### {proposal.get('target', '대상 미상')}",
                f"관찰 결함: {proposal.get('observed_defect', '')}",
                f"일반 원칙: {proposal.get('generalized_principle', '')}",
                f"이유: {proposal.get('why', '')}",
                "",
            ]
        )
    if not proposals:
        lines.append("반복 결함에서 도출된 제안이 없습니다.")
    return "\n".join(lines).rstrip() + "\n"
