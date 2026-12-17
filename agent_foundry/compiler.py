"""Harness module mounter & compiler (revfactory/harness v2 + harnist-style reuse)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .registry import DEFAULT_LIBRARY_ROOT, resolve_skill_file


def _agent_tools_for_mode(mode: str, kind: str) -> list[str]:
    if mode == "read-only":
        return ["Read", "Grep", "Glob", "Bash(read-only)"]
    if kind == "daemon-agent":
        return ["Read", "Edit", "Write", "Bash", "Grep", "Glob"]
    return ["Read", "Edit", "Write", "Grep", "Glob", "Bash"]


def _render_agent_markdown(
    blueprint: dict[str, Any],
    agent: dict[str, Any],
    skills_by_id: dict[str, dict[str, Any]],
) -> str:
    tools = _agent_tools_for_mode(agent["mode"], agent["kind"])
    io_c = agent["io_contract"]
    bounds = agent["bounds"]
    obs = agent["observability"]

    lines: list[str] = [
        "---",
        f"name: {agent['id']}",
        f'description: "{agent["summary"] or agent["role_title"]}"',
    ]
    if agent["model"]:
        lines.append(f"model: {agent['model']}")
    if tools:
        lines.append(f"tools: [{', '.join(tools)}]")
    lines.extend(
        [
            f"archetype: {agent['archetype']}",
            f"execution_mode: {agent['mode']}",
            f"runtime_backend: {agent['backend']}",
            f"model_family: {agent['family']}",
            f"reasoning_effort: {agent['effort']}",
            "---",
            "",
            f"# {agent['role_title']} (`{agent['id']}`)",
            "",
            "## 역할 및 목표",
            f"- 프로젝트: {blueprint['project_name']} ({blueprint['domain']})",
            f"- 책임: {agent['summary'] or agent['role_title']}",
            f"- 실행 런타임: `{agent['backend']}` / `{agent['model'] or 'default'}` ({agent['family']}, effort={agent['effort']})",
            "",
            "## 연결된 스킬 (How)",
        ]
    )
    for sid in agent["skill_ids"] or []:
        sk = skills_by_id.get(sid)
        lines.append(f"- `{sid}`: {sk['description'] if sk else '연결된 작업 절차 스킬'}")

    lines.append("")
    if io_c["input_schema"] or io_c["output_schema"] or io_c["artifact_pattern"]:
        lines.extend(
            [
                "## 입출력 계약",
                f"- 입력: {io_c['input_schema'] or '미지정'}",
                f"- 출력: {io_c['output_schema'] or '미지정'}",
                f"- 산출물 경로: `{io_c['artifact_pattern'] or '_workspace/' + agent['id'] + '.md'}`",
                "",
            ]
        )

    lines.append("## 파일 소유권 및 권한")
    if agent["mode"] == "read-only":
        lines.append("- 읽기 전용(`read-only`). 파일 생성·수정·삭제를 금지한다.")
    elif agent["owned_paths"]:
        lines.append("- 배타적 쓰기 허용 경로 (`--owned-path`):")
        for p in agent["owned_paths"]:
            lines.append(f"  - `{p}`")
    if agent["critic_of"]:
        lines.append(f"- 교차 비평 대상 (`--critic-of`): `{agent['critic_of']}`")

    has_bounds = (
        bounds.get("timeout_sec") is not None
        or bounds.get("max_steps") is not None
        or bool(bounds.get("forbidden_actions"))
    )
    if has_bounds:
        lines.extend(["", "## 실행 상한 및 금지 규칙"])
        if bounds.get("timeout_sec") is not None:
            lines.append(f"- 최대 실행 시간(timeout): {bounds['timeout_sec']}초")
        if bounds.get("max_steps") is not None:
            lines.append(f"- 최대 스텝(max_steps): {bounds['max_steps']}회")
        if bounds.get("max_budget_usd") is not None:
            lines.append(f"- 비용 상한: ${bounds['max_budget_usd']}")
        for rule in bounds.get("forbidden_actions", []):
            lines.append(f"- 금지: {rule}")

    if obs["log_path"] or obs["recovery_policy"]:
        lines.extend(
            [
                "",
                "## 관측 및 복구",
                f"- 로그: `{obs['log_path'] or '미지정'}`",
                f"- 복구 방침: {obs['recovery_policy'] or '미지정'}",
            ]
        )

    if agent["verification_commands"]:
        lines.extend(["", "## 완료 검증"])
        for cmd in agent["verification_commands"]:
            lines.append(f"- `{cmd}`")

    lines.extend(
        [
            "",
            "## 재실행 규칙",
            "- 이전 결과와 피드백이 주어지면 지적된 결함만 정확히 수정하고 근거를 남긴다.",
            "",
        ]
    )
    return "\n".join(lines)


def _render_skill_markdown(skill: dict[str, Any]) -> str:
    lines: list[str] = [
        "---",
        f"name: {skill['id']}",
        f'description: "{skill["description"]}"',
        "---",
        "",
        f"# {skill['id']}",
        "",
        skill["description"],
        "",
        "## 원칙 (Why 중심)",
    ]
    for p in skill.get("principles", []):
        lines.append(f"- 원칙: {p['rule']}")
        if p.get("why"):
            lines.append(f"  - 이유(Why): {p['why']}")
    lines.extend(["", "## 절차"])
    for idx, step in enumerate(skill.get("steps") or ["입력 확인", "작업 실행", "검증 보고"], start=1):
        lines.append(f"{idx}. {step}")
    lines.extend(
        [
            "",
            "## 호출 경계",
            "- 호출 대상: " + ", ".join(skill["triggers"]["should_trigger"] or [skill["id"]]),
        ]
    )
    lines.append(
        "- 제외 대상: " + ", ".join(skill["triggers"]["near_miss_do_not_trigger"] or ["무관한 단순 질의"])
    )
    lines.append("")
    return "\n".join(lines)


def _render_orchestrator_skill(blueprint: dict[str, Any]) -> str:
    orch_id = f"{blueprint['project_slug']}-orchestrator"
    agents_by_id = {a["id"]: a for a in blueprint["agents"]}
    lines: list[str] = [
        "---",
        f"name: {orch_id}",
        f'description: "{blueprint["project_name"]} 멀티에이전트 오케스트레이터. {blueprint["goal"]} 및 재실행·부분 보완 요청에 사용한다."',
        "---",
        "",
        f"# {blueprint['project_name']} Orchestrator",
        "",
        f"- 목표: {blueprint['goal']}",
        f"- 패턴: `{blueprint['team_pattern']}` / 모드: `{blueprint['execution_mode']}`",
        "",
        "## 스테이지 구성",
    ]
    for idx, st in enumerate(blueprint["stages"], start=1):
        lines.append(f"### Stage {idx}: {st['name']} ({'병렬' if st['parallel'] else '순차'})")
        for aid in st["agent_ids"]:
            ag = agents_by_id.get(aid)
            if not ag:
                continue
            extra = f" -> critic_of `{ag['critic_of']}`" if ag["critic_of"] else ""
            lines.append(f"- `{aid}` [{ag['backend']}/{ag['family']}/{ag['mode']}]{extra}")
        lines.append("")
    return "\n".join(lines)


def materialize_modules(
    blueprint: dict[str, Any],
    target_workspace: str | Path,
    *,
    force_modular: bool = False,
    library_root: Path | None = None,
) -> dict[str, Any]:
    """Install/mount reusable skills and agent definitions into `<target_workspace>/.claude/`.

    If `gear == 'ephemeral'` and `force_modular=False`, skips writing `.claude/` files.
    """
    ws = Path(target_workspace)
    lib = library_root or DEFAULT_LIBRARY_ROOT

    if blueprint["gear"] == "ephemeral" and not force_modular:
        return {
            "gear": "ephemeral",
            "materialized": False,
            "mounted_skills": [],
            "created_skills": [],
            "agent_files": {},
            "module_manifest": None,
        }

    claude_dir = ws / ".claude"
    agents_dir = claude_dir / "agents"
    skills_dir = claude_dir / "skills"
    agents_dir.mkdir(parents=True, exist_ok=True)
    skills_dir.mkdir(parents=True, exist_ok=True)

    skills_by_id = {s["id"]: s for s in blueprint["skills"]}
    mounted_skills: list[str] = []
    created_skills: list[str] = []

    for sk in blueprint["skills"]:
        sid = sk["id"]
        dst_skill_md = skills_dir / sid / "SKILL.md"
        if dst_skill_md.exists():
            mounted_skills.append(sid)
            continue
        lib_file = resolve_skill_file(sid, ws, lib)
        dst_skill_md.parent.mkdir(parents=True, exist_ok=True)
        if lib_file and lib_file.exists():
            shutil.copy2(lib_file, dst_skill_md)
            mounted_skills.append(sid)
        else:
            dst_skill_md.write_text(_render_skill_markdown(sk), encoding="utf-8")
            created_skills.append(sid)

    agent_files: dict[str, str] = {}
    for ag in blueprint["agents"]:
        ap = agents_dir / f"{ag['id']}.md"
        ap.write_text(_render_agent_markdown(blueprint, ag, skills_by_id), encoding="utf-8")
        agent_files[ag["id"]] = str(ap)

    orch_id = f"{blueprint['project_slug']}-orchestrator"
    orch_md = skills_dir / orch_id / "SKILL.md"
    orch_md.parent.mkdir(parents=True, exist_ok=True)
    orch_md.write_text(_render_orchestrator_skill(blueprint), encoding="utf-8")

    manifest = {
        "schema": "agent-foundry-module/v1",
        "project_name": blueprint["project_name"],
        "team_pattern": blueprint["team_pattern"],
        "execution_mode": blueprint["execution_mode"],
        "orchestrator_skill": orch_id,
        "mounted_skills": mounted_skills,
        "created_skills": created_skills,
        "agents": [
            {
                "id": a["id"],
                "file": f".claude/agents/{a['id']}.md",
                "backend": a["backend"],
                "model": a["model"],
                "family": a["family"],
                "mode": a["mode"],
                "owned_paths": a["owned_paths"],
                "skill_ids": a["skill_ids"],
                "critic_of": a["critic_of"],
            }
            for a in blueprint["agents"]
        ],
    }
    manifest_path = claude_dir / "harness.module.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return {
        "gear": "modular",
        "materialized": True,
        "mounted_skills": mounted_skills,
        "created_skills": created_skills,
        "agent_files": agent_files,
        "orchestrator_file": str(orch_md),
        "module_manifest": str(manifest_path),
    }


# Backward-compatible alias
compile_harness = materialize_modules
