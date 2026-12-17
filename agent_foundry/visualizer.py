"""Lightweight terminal pipeline/ownership visualizer and optional Mermaid diagram renderer."""

from __future__ import annotations

from typing import Any


def render_plan_tree(plan: dict[str, Any], audit: dict[str, Any]) -> str:
    """Render an immediately readable terminal tree showing stages, models, skills, and owned paths."""
    agents_by_id = {a["id"]: a for a in plan["agents"]}
    audit_by_id = {a["agent_id"]: a for a in audit.get("agents", [])}
    lines: list[str] = [
        f"[팀 구조] {plan['project_name']} ({plan['team_pattern']} · {plan['gear']})",
        f"  목표: {plan['goal']}",
    ]
    for s_idx, st in enumerate(plan["stages"], start=1):
        par = "병렬" if st.get("parallel") else "순차"
        lines.append(f"  Stage {s_idx}: {st['name']} ({par})")
        ids = st.get("agent_ids", [])
        for idx, aid in enumerate(ids):
            ag = agents_by_id.get(aid)
            if not ag:
                continue
            branch = "└─" if idx == len(ids) - 1 else "├─"
            skills_txt = ",".join(ag.get("skill_ids", [])) or "없음"
            if ag.get("critic_of"):
                scope_txt = f"──교차비평──▶ {ag['critic_of']}"
            elif ag["mode"] == "write":
                scope_txt = "경로: " + (", ".join(ag.get("owned_paths", [])) or "미지정")
            else:
                scope_txt = "읽기 전용 탐색"
            a_rep = audit_by_id.get(aid, {})
            score_txt = f"{a_rep.get('design_readiness_score', 0)}/80" if a_rep else "-"
            lines.append(
                f"    {branch} {aid:<18} [{ag['backend']}/{ag['family']}/{ag['mode']}]  "
                f"스킬: {skills_txt}  {scope_txt}  (설계 {score_txt})"
            )

    inv = audit.get("invariants", {})
    status = "PASS" if audit.get("gate_passed") else "BLOCKED"
    s = audit.get("summary", {})
    lines.append(
        f"  닥터 사전 검문: {status} "
        f"(설계 평균 {s.get('avg_design_readiness', 0)}/80 · "
        f"경로충돌 {len(inv.get('ownership_collisions', []))}건 · "
        f"자가비평 {len(inv.get('same_family_critics', []))}건)"
    )

    if not audit.get("gate_passed"):
        for reason in inv.get("schedule_errors", []):
            lines.append(f"    [차단] {reason}")
        for col in inv.get("ownership_collisions", []):
            lines.append(
                f"    [차단] 경로 충돌: {col['agent_a']}({col['path_a']}) <-> {col['agent_b']}({col['path_b']})"
            )
        for sf in inv.get("same_family_critics", []):
            lines.append(
                f"    [차단] 자가 비평: {sf['critic_id']}({sf['critic_family']}) -> {sf['target_id']}({sf['target_family']})"
            )
        for ag in audit.get("agents", []):
            for w in ag.get("doctor_warnings", []):
                lines.append(f"    [경고] {ag['agent_id']}: {w}")
    return "\n".join(lines)


def render_plan_mermaid(plan: dict[str, Any]) -> str:
    """Render a compact Mermaid flowchart for pasting into README or wiki docs."""
    {a["id"]: a for a in plan["agents"]}
    lines = ["```mermaid", "flowchart LR", f'  ORCH["Orchestrator ({plan["project_slug"]})"]']
    for ag in plan["agents"]:
        aid = ag["id"].replace("-", "_")
        label = f"{ag['id']}\\n{ag['backend']} ({ag['family']}) · {ag['mode']}"
        lines.append(f'  {aid}["{label}"]')
    if plan["stages"]:
        for aid in plan["stages"][0].get("agent_ids", []):
            lines.append(f"  ORCH --> {aid.replace('-', '_')}")
    for ag in plan["agents"]:
        if ag.get("critic_of"):
            src = ag["critic_of"].replace("-", "_")
            dst = ag["id"].replace("-", "_")
            lines.append(f"  {src} -. critic_of .-> {dst}")
    lines.append("```")
    return "\n".join(lines)


def render_run_summary(summary: dict[str, Any]) -> str:
    """Render concise terminal output after `agent-foundry run`."""
    lines = [
        f"[실행 결과] status={summary['status']}  run_dir={summary['run_dir']}",
    ]
    for ex in summary.get("executions", []):
        retry_tag = f" (retry #{ex['attempt']})" if ex.get("attempt", 0) > 0 else ""
        files = ", ".join(ex.get("applied_files") or [])
        file_note = f"  수정: {files}" if files else ""
        lines.append(
            f"  - {ex['agent_id']}{retry_tag} [{ex['backend']}/{ex['family']}/{ex['mode']}]: "
            f"{ex['status']} (rc={ex['returncode']}, {ex['duration_sec']}s){file_note}"
        )
    for g in summary.get("gates", []):
        tag = "PASS" if g["passed"] else "FAIL"
        lines.append(f"  [게이트 {tag}] {g['builder']} -> {g['critic']} (시도 {g['attempts']}회)")
    return "\n".join(lines)


def render_workspace_status(
    workspace_root: str,
    discovered: dict[str, Any],
    inspected_agents: list[dict[str, Any]],
) -> str:
    lines = [f"[워크스페이스 모듈 현황] {workspace_root}"]
    ws_skills = [s for s in discovered["skills"] if s["source"] == "workspace"]
    lib_skills = [s for s in discovered["skills"] if s["source"] == "library"]
    lines.append(f"  설치된 스킬: {len(ws_skills)}개 ({', '.join(s['id'] for s in ws_skills) or '없음'})")
    lines.append(
        f"  재사용 가능 공용 스킬: {len(lib_skills)}개 ({', '.join(s['id'] for s in lib_skills) or '없음'})"
    )
    if not inspected_agents:
        lines.append("  설치된 에이전트: 없음 (단발 작업은 파일 박제 없이 바로 run 가능)")
    else:
        lines.append(f"  설치된 에이전트: {len(inspected_agents)}명")
        for ag in inspected_agents:
            lock = " [미실증]" if ag["runtime_locked"] else ""
            lines.append(
                f"    - {ag['agent_id']:<18} 설계 {ag['design_readiness_score']}/80 · "
                f"실사용 {ag['runtime_proof_score']}/20 · 등급 {ag['grade']}{lock} (스폰 {ag['completed_spawns']}회)"
            )
    return "\n".join(lines)
