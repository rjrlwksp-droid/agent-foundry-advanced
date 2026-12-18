"""Intent-driven agent team planner (LLM decomposition via assemble.py call + deterministic offline mode)."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from .assembler_bridge import DEFAULT_ASSEMBLE_SCRIPT, RUN_POLICY
from .blueprint import infer_family, normalize_blueprint, slugify
from .registry import DEFAULT_LIBRARY_ROOT, discover_modules, match_reusable_skill
from .roles import ADAPTERS, pair, review_model
from .runtime import StopRun
from .telemetry import new_trace_id

logger = logging.getLogger("agent_foundry.planner")

SKIP_TREE_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "build",
    ".next",
    ".nuxt",
    ".idea",
    ".vscode",
    "_workspace",
}

PLAN_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["project_name", "gear", "team_pattern", "agents"],
    "properties": {
        "project_name": {"type": "string"},
        "gear": {"type": "string", "enum": ["ephemeral", "modular"]},
        "team_pattern": {"type": "string"},
        "agents": {
            "type": "array",
            "minItems": 2,
            "items": {
                "type": "object",
                "required": ["id", "role_title", "summary", "mode", "owned_paths"],
                "properties": {
                    "id": {"type": "string"},
                    "role_title": {"type": "string"},
                    "summary": {"type": "string"},
                    "archetype": {"type": "string"},
                    "mode": {"type": "string", "enum": ["read-only", "write"]},
                    "owned_paths": {"type": "array", "items": {"type": "string"}},
                    "critic_of": {"type": ["string", "null"]},
                    "verification_commands": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
    },
}


def inspect_workspace_tree(workspace_root: str | Path, limit: int = 60) -> list[str]:
    """Return up to `limit` relative paths in workspace_root for planning context."""
    root = Path(workspace_root)
    if not root.exists():
        return []
    out: list[str] = []
    for p in sorted(root.rglob("*")):
        if len(out) >= limit:
            break
        rel_parts = p.relative_to(root).parts
        if any(part in SKIP_TREE_DIRS or part.startswith(".") for part in rel_parts):
            continue
        rel = "/".join(rel_parts)
        out.append(rel + ("/" if p.is_dir() else ""))
    return out


def detect_available_backends(assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT) -> list[dict[str, str]]:
    """Query `assemble.py doctor` for currently authenticated subscription backends."""
    if not assemble_script.exists():
        return []
    try:
        proc = subprocess.run(
            [sys.executable, str(assemble_script), "doctor"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            return []
        doc = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return []

    subs = doc.get("subscription_backends") or []
    codex_listed = doc.get("codex_listed_models") or []
    codex_default = (doc.get("codex_config_defaults") or {}).get("model") or ""
    codex_model = (
        codex_default
        if (codex_default and (not codex_listed or codex_default in codex_listed))
        else (codex_listed[0] if codex_listed else "default")
    )
    profiles: list[dict[str, str]] = []
    if "codex-exec" in subs:
        profiles.append({"backend": "codex-exec", "model": codex_model, "family": "openai"})
    if "claude" in subs:
        profiles.append({"backend": "claude", "model": "default", "family": "anthropic"})
    if "agy" in subs:
        profiles.append({"backend": "agy", "model": "default", "family": "google"})
    return profiles


def configured_backends(config: dict) -> list[dict[str, str]]:
    """Build an ordered writer / critic pair from explicit operator choices."""
    primary, peer = pair(config, required=True)
    profiles = []
    for name in (primary, peer):
        model = config.get(name, {}).get("model", "default")
        if name == peer:
            model = review_model(config, peer) or model
        backend = ADAPTERS[name].backend
        profiles.append({"backend": backend, "model": model, "family": infer_family(backend, model)})
    if profiles[0]["family"] == profiles[1]["family"]:
        raise StopRun("Choose a critic from a different model family")
    return profiles


def _pick_runtime(
    available: list[dict[str, str]], *, mode: str, exclude_family: str | None = None
) -> dict[str, str]:
    """Honor the order supplied by the caller. Do not silently add other tools."""
    for profile in available:
        if profile["family"] != exclude_family:
            return profile
    raise StopRun(f"No eligible {mode} adapter in this plan")


def _extract_json_block(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except json.JSONDecodeError:
        return None


def _build_skill_stub(skill_id: str, discovered: dict[str, Any]) -> dict[str, Any]:
    existing = discovered.get("skills_by_id", {}).get(skill_id)
    if existing:
        return {
            "id": skill_id,
            "description": existing["description"] or f"기존 {skill_id} 스킬을 재사용한다.",
            "source_action": "reuse",
            "source_origin": existing["source"],
            "triggers": {
                "should_trigger": [f"{skill_id} 절차 실행"],
                "near_miss_do_not_trigger": ["단순 질의응답"],
            },
            "principles": [
                {
                    "rule": "기존 검증된 모듈 절차를 준수한다.",
                    "why": "검증된 규칙을 재사용해 드리프트를 줄인다.",
                }
            ],
            "steps": ["계약 확인", "역할 수행", "검증 증거 보고"],
            "references": [],
        }
    return {
        "id": skill_id,
        "description": f"{skill_id} 역할을 수행하기 위한 작업 절차와 검증 규칙을 정의한다.",
        "source_action": "create",
        "source_origin": "new",
        "triggers": {
            "should_trigger": [f"{skill_id} 작업 실행"],
            "near_miss_do_not_trigger": ["단순 개념 질문"],
        },
        "principles": [
            {
                "rule": "배정된 경계와 입출력 계약을 엄격히 지킨다.",
                "why": "역할 경계가 무너지면 병렬 협업이 실패한다.",
            }
        ],
        "steps": ["입력 확인", "작업 수행", "검증 명령 실행 및 결과 보고"],
        "references": [],
    }


def _offline_decompose(
    intent: str,
    workspace_root: Path,
    discovered: dict[str, Any],
    available: list[dict[str, str]],
    *,
    gear: str,
    owned_hints: list[str] | None,
    include_scout: bool,
) -> dict[str, Any]:
    project_name = slugify(workspace_root.name or "agent-task")
    builder_rt = _pick_runtime(available, mode="write")
    critic_rt = _pick_runtime(available, mode="read-only", exclude_family=builder_rt["family"])
    scout_rt = _pick_runtime(available, mode="read-only")

    hints = [h.strip() for h in (owned_hints or []) if h.strip()]
    if not hints:
        # Derive safe default targets from top-level workspace entries or single target
        hints = ["."]

    agents: list[dict[str, Any]] = []
    stages: list[dict[str, Any]] = []
    used_skill_ids: list[str] = []

    def _register_skill(mode: str, is_critic: bool) -> str:
        sid, _ = match_reusable_skill(mode, is_critic, discovered)
        if sid not in used_skill_ids:
            used_skill_ids.append(sid)
        return sid

    if include_scout:
        scout_skill = _register_skill("read-only", False)
        agents.append(
            {
                "id": "repo-scout",
                "role_title": "Repository Scout",
                "summary": f"구현 전 작업 폴더의 기존 구조와 계약을 읽기 전용으로 파악한다. ({intent[:80]})",
                "archetype": "harness-architect",
                "kind": "active-subagent",
                "backend": scout_rt["backend"],
                "model": scout_rt["model"],
                "family": scout_rt["family"],
                "effort": "high",
                "mode": "read-only",
                "owned_paths": [],
                "skill_ids": [scout_skill],
                "io_contract": {
                    "input_schema": "UserIntent + WorkspaceFiles",
                    "output_schema": "SealedContextSummaryMarkdown",
                    "artifact_pattern": "_workspace/01_repo-scout_context.md",
                },
                "bounds": {
                    "timeout_sec": 240,
                    "max_steps": 12,
                    "max_budget_usd": 2.0,
                    "forbidden_actions": ["파일 수정 및 삭제 금지", "미확인 경로 추측 금지"],
                },
                "observability": {
                    "log_path": "_workspace/logs/repo-scout.jsonl",
                    "recovery_policy": "읽기 실패 경로는 미확인 경계로 기록하고 중단",
                },
                "verification_commands": ["git status --short"],
                "critic_of": None,
                "has_unit_test": False,
            }
        )
        stages.append(
            {
                "id": "stage-01-scout",
                "name": "사전 탐색 및 계약 파악",
                "execution_mode": "subagent",
                "parallel": False,
                "agent_ids": ["repo-scout"],
            }
        )

    builder_skill = _register_skill("write", False)
    critic_skill = _register_skill("read-only", True)
    builder_ids: list[str] = []
    critic_ids: list[str] = []

    for idx, target_path in enumerate(hints, start=1):
        suffix = slugify(Path(target_path).stem or f"part-{idx}")
        b_id = f"builder-{suffix}" if len(hints) > 1 else "primary-builder"
        if b_id in builder_ids:
            b_id = f"builder-{idx}"
        c_id = f"critic-{suffix}" if len(hints) > 1 else "cross-critic"
        if c_id in critic_ids:
            c_id = f"critic-{idx}"

        builder_ids.append(b_id)
        critic_ids.append(c_id)

        agents.append(
            {
                "id": b_id,
                "role_title": f"Scoped Builder ({target_path})",
                "summary": f"배정 경로({target_path}) 안에서 의도된 작업을 구현하고 테스트한다: {intent}",
                "archetype": "pipeline-operator",
                "kind": "active-subagent",
                "backend": builder_rt["backend"],
                "model": builder_rt["model"],
                "family": builder_rt["family"],
                "effort": "high",
                "mode": "write",
                "owned_paths": [target_path],
                "skill_ids": [builder_skill],
                "io_contract": {
                    "input_schema": "UserIntent + ScopedOwnedPaths",
                    "output_schema": "ModifiedOwnedFiles + VerificationOutput",
                    "artifact_pattern": f"_workspace/build_{b_id}.md",
                },
                "bounds": {
                    "timeout_sec": 480,
                    "max_steps": 24,
                    "max_budget_usd": 4.0,
                    "forbidden_actions": [f"{target_path} 외부 파일 수정 금지", "시크릿 하드코딩 금지"],
                },
                "observability": {
                    "log_path": f"_workspace/logs/{b_id}.jsonl",
                    "recovery_policy": "검사 실패 시 원인과 근거를 남기고 ESCALATE",
                },
                "verification_commands": ["git diff --check"],
                "critic_of": None,
                "has_unit_test": False,
            }
        )

        agents.append(
            {
                "id": c_id,
                "role_title": f"Cross-Family Critic ({b_id})",
                "summary": f"{b_id}가 수정한 모든 파일을 다른 모델 패밀리로 읽기 전용 교차 검증한다.",
                "archetype": "harness-architect",
                "kind": "active-subagent",
                "backend": critic_rt["backend"],
                "model": critic_rt["model"],
                "family": critic_rt["family"],
                "effort": "high",
                "mode": "read-only",
                "owned_paths": [],
                "skill_ids": [critic_skill],
                "io_contract": {
                    "input_schema": "BuilderReport + ModifiedFilesList",
                    "output_schema": "ReviewJSON{verdict, findings[{severity, file, line, evidence, fix}]}",
                    "artifact_pattern": f"_workspace/critique_{c_id}.json",
                },
                "bounds": {
                    "timeout_sec": 360,
                    "max_steps": 16,
                    "max_budget_usd": 3.0,
                    "forbidden_actions": ["파일 수정 및 쓰기 도구 사용 금지", "미열람 파일 통과 판정 금지"],
                },
                "observability": {
                    "log_path": f"_workspace/logs/{c_id}.jsonl",
                    "recovery_policy": "한도나 인증 오류 시 작업을 중단하고 원인을 보고",
                },
                "verification_commands": [f"assemble.py gate --builder runs/{b_id} --critic runs/{c_id}"],
                "critic_of": b_id,
                "has_unit_test": False,
            }
        )

    stages.append(
        {
            "id": f"stage-{len(stages) + 1:02d}-build",
            "name": "병렬 격리 구현" if len(builder_ids) > 1 else "격리 구현",
            "execution_mode": "workflow",
            "parallel": len(builder_ids) > 1,
            "agent_ids": builder_ids,
        }
    )
    stages.append(
        {
            "id": f"stage-{len(stages) + 1:02d}-critique",
            "name": "타 패밀리 교차 비평",
            "execution_mode": "workflow",
            "parallel": len(critic_ids) > 1,
            "agent_ids": critic_ids,
        }
    )

    resolved_gear = (
        gear if gear in ("ephemeral", "modular") else ("modular" if len(builder_ids) >= 2 else "ephemeral")
    )
    skills = [_build_skill_stub(sid, discovered) for sid in used_skill_ids]

    return {
        "project_name": project_name,
        "goal": intent,
        "domain": "software-engineering",
        "gear": resolved_gear,
        "execution_mode": "hybrid",
        "team_pattern": "fanout-fanin" if len(builder_ids) > 1 else "generator-critic",
        "workspace_root": ".",
        "redaction_terms": [],
        "shared_contracts": [],
        "skills": skills,
        "agents": agents,
        "stages": stages,
        "evolution_history": [],
    }


def _auto_heal_plan(
    raw_plan: dict[str, Any],
    intent: str,
    workspace_root: Path,
    discovered: dict[str, Any],
    available: list[dict[str, str]],
) -> dict[str, Any]:
    """Ensure LLM-drafted plans always satisfy cross-family, skill-reuse, and default bounds contracts."""
    plan = dict(raw_plan)
    plan.setdefault("project_name", slugify(workspace_root.name or "agent-task"))
    plan["goal"] = str(plan.get("goal") or intent)
    plan["workspace_root"] = "."
    plan.setdefault("domain", "software-engineering")
    plan.setdefault("gear", "ephemeral")
    plan.setdefault("execution_mode", "hybrid")
    plan.setdefault("team_pattern", "generator-critic")

    agents = plan.get("agents") or []
    skills_by_id: dict[str, dict[str, Any]] = {
        s["id"]: s for s in plan.get("skills", []) if isinstance(s, dict) and s.get("id")
    }
    agents_by_id: dict[str, dict[str, Any]] = {}

    for ag in agents:
        mode = ag.get("mode", "read-only")
        is_critic = bool(ag.get("critic_of"))
        if not ag.get("backend") or not ag.get("model"):
            rt = _pick_runtime(available, mode=mode)
            ag["backend"] = rt["backend"]
            ag["model"] = rt["model"]
            ag["family"] = rt["family"]
        else:
            ag["family"] = ag.get("family") or infer_family(ag["backend"], ag["model"])
        ag.setdefault("effort", "high")
        ag.setdefault("kind", "active-subagent")
        ag.setdefault(
            "archetype",
            "harness-architect"
            if is_critic
            else ("pipeline-operator" if mode == "write" else "harness-architect"),
        )

        if not ag.get("skill_ids"):
            sid, _ = match_reusable_skill(mode, is_critic, discovered)
            ag["skill_ids"] = [sid]
        for sid in ag["skill_ids"]:
            if sid not in skills_by_id:
                skills_by_id[sid] = _build_skill_stub(sid, discovered)

        ag.setdefault("io_contract", {})
        ag["io_contract"].setdefault("input_schema", "UserIntent + WorkspaceContext")
        ag["io_contract"].setdefault(
            "output_schema", "ReviewJSON" if is_critic else "ModifiedFiles + Evidence"
        )
        ag["io_contract"].setdefault("artifact_pattern", f"_workspace/{ag['id']}_out.md")

        ag.setdefault("bounds", {})
        if ag["bounds"].get("timeout_sec") is None:
            ag["bounds"]["timeout_sec"] = 480 if mode == "write" else 360
        if ag["bounds"].get("max_steps") is None:
            ag["bounds"]["max_steps"] = 24 if mode == "write" else 16
        if not ag["bounds"].get("forbidden_actions"):
            ag["bounds"]["forbidden_actions"] = (
                ["파일 수정 금지", "미열람 파일 승인 금지"]
                if mode == "read-only"
                else ["owned_paths 외부 파일 수정 금지", "시크릿 하드코딩 금지"]
            )

        ag.setdefault("observability", {})
        ag["observability"].setdefault("log_path", f"_workspace/logs/{ag['id']}.jsonl")
        ag["observability"].setdefault("recovery_policy", "실패 시 원인과 근거를 남기고 ESCALATE")
        if not ag.get("verification_commands"):
            ag["verification_commands"] = ["git status --short"]
        ag.setdefault("has_unit_test", False)
        agents_by_id[ag["id"]] = ag

    # Enforce cross-family critique on any critic pointing at same-family builder
    for ag in agents:
        target_id = ag.get("critic_of")
        if target_id and target_id in agents_by_id:
            target = agents_by_id[target_id]
            ag["mode"] = "read-only"
            ag["owned_paths"] = []
            if ag["family"] == target["family"]:
                alt = _pick_runtime(available, mode="read-only", exclude_family=target["family"])
                ag["backend"] = alt["backend"]
                ag["model"] = alt["model"]
                ag["family"] = alt["family"]

    # Ensure every write builder has at least one cross-family critic
    critiqued = {a["critic_of"] for a in agents if a.get("critic_of")}
    for ag in list(agents):
        if ag["mode"] == "write" and ag["id"] not in critiqued:
            alt = _pick_runtime(available, mode="read-only", exclude_family=ag["family"])
            csid, _ = match_reusable_skill("read-only", True, discovered)
            if csid not in skills_by_id:
                skills_by_id[csid] = _build_skill_stub(csid, discovered)
            critic_id = f"critic-{ag['id']}"
            agents.append(
                {
                    "id": critic_id,
                    "role_title": f"Cross-Family Critic ({ag['id']})",
                    "summary": f"{ag['id']}의 변경 사항을 다른 모델 패밀리로 읽기 전용 검증한다.",
                    "archetype": "harness-architect",
                    "kind": "active-subagent",
                    "backend": alt["backend"],
                    "model": alt["model"],
                    "family": alt["family"],
                    "effort": "high",
                    "mode": "read-only",
                    "owned_paths": [],
                    "skill_ids": [csid],
                    "io_contract": {
                        "input_schema": "BuilderReport + ModifiedFiles",
                        "output_schema": "ReviewJSON",
                        "artifact_pattern": f"_workspace/{critic_id}_review.json",
                    },
                    "bounds": {
                        "timeout_sec": 360,
                        "max_steps": 16,
                        "max_budget_usd": 3.0,
                        "forbidden_actions": ["파일 수정 금지", "미열람 파일 승인 금지"],
                    },
                    "observability": {
                        "log_path": f"_workspace/logs/{critic_id}.jsonl",
                        "recovery_policy": "오류 시 중단 보고",
                    },
                    "verification_commands": [
                        f"assemble.py gate --builder runs/{ag['id']} --critic runs/{critic_id}"
                    ],
                    "critic_of": ag["id"],
                    "has_unit_test": False,
                }
            )

    plan["skills"] = list(skills_by_id.values())
    plan["agents"] = agents

    if not plan.get("stages"):
        scouts = [a["id"] for a in agents if a["mode"] == "read-only" and not a.get("critic_of")]
        writers = [a["id"] for a in agents if a["mode"] == "write"]
        critics = [a["id"] for a in agents if a.get("critic_of")]
        stages = []
        if scouts:
            stages.append(
                {
                    "id": "stage-01-scout",
                    "name": "사전 탐색",
                    "execution_mode": "subagent",
                    "parallel": len(scouts) > 1,
                    "agent_ids": scouts,
                }
            )
        if writers:
            stages.append(
                {
                    "id": f"stage-{len(stages) + 1:02d}-build",
                    "name": "격리 구현",
                    "execution_mode": "workflow",
                    "parallel": len(writers) > 1,
                    "agent_ids": writers,
                }
            )
        if critics:
            stages.append(
                {
                    "id": f"stage-{len(stages) + 1:02d}-critique",
                    "name": "타 패밀리 교차 비평",
                    "execution_mode": "workflow",
                    "parallel": len(critics) > 1,
                    "agent_ids": critics,
                }
            )
        plan["stages"] = stages

    normalized, _ = normalize_blueprint(plan)
    return normalized


def plan_from_intent(
    intent: str,
    workspace_root: str | Path,
    *,
    use_llm: bool = False,
    config: dict | None = None,
    gear: str = "auto",
    owned_hints: list[str] | None = None,
    include_scout: bool = False,
    assemble_script: Path = DEFAULT_ASSEMBLE_SCRIPT,
    library_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Decompose a natural-language user intent into a verified multi-agent plan."""
    ws = Path(workspace_root).resolve()
    trace_id = new_trace_id()
    discovered = discover_modules(ws, library_root or DEFAULT_LIBRARY_ROOT)
    available = configured_backends(config or {})

    meta: dict[str, Any] = {
        "planner_mode": "offline",
        "trace_id": trace_id,
        "available_backends": [p["backend"] for p in available],
        "reused_skills": [s["id"] for s in discovered["skills"]],
    }

    if use_llm and assemble_script.exists():
        tree = inspect_workspace_tree(ws, limit=50)
        prompt = (
            "너는 멀티에이전트 팀 설계자다. 아래 사용자 의도와 작업 폴더 구조를 보고, "
            "역할을 최소한의 독립 에이전트(Who)로 분리해 JSON만 출력하라.\n"
            "규칙:\n"
            "1) 단순 작업이면 write 빌더 1명 + read-only 비평가 1명으로 최소 구성하고 gear='ephemeral'.\n"
            "2) 독립 모듈을 병렬로 구현할 수 있으면 write 빌더들의 owned_paths가 절대 겹치지 않게 배정하라.\n"
            "3) 모든 write 빌더에는 반드시 critic_of로 연결된 read-only 비평가를 붙여라.\n\n"
            f"사용자 의도: {intent}\n"
            f"사용자 지정 경로 힌트: {owned_hints or []}\n"
            f"작업 폴더 파일 목록(최대 50개): {tree}\n"
            f"기존 재사용 가능 스킬: {[s['id'] for s in discovered['skills']]}\n"
        )
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    str(assemble_script),
                    "call",
                    *RUN_POLICY,
                    "--backend",
                    available[0]["backend"],
                    *(["--model", available[0]["model"]] if available[0]["model"] != "default" else []),
                    "--mode",
                    "read-only",
                    "--effort",
                    "medium",
                    "--workspace",
                    str(ws),
                    "--json-schema",
                    json.dumps(PLAN_JSON_SCHEMA),
                    "--prompt",
                    prompt,
                    "--timeout",
                    "90",
                ],
                capture_output=True,
                text=True,
                timeout=100,
                check=False,
            )
            if proc.returncode == 0:
                parsed = _extract_json_block(proc.stdout)
                if parsed and isinstance(parsed.get("agents"), list) and parsed["agents"]:
                    if gear in ("ephemeral", "modular"):
                        parsed["gear"] = gear
                    healed = _auto_heal_plan(parsed, intent, ws, discovered, available)
                    meta["planner_mode"] = "llm"
                    logger.info(
                        "planning completed",
                        extra={
                            "event": "planning_completed",
                            "trace_id": trace_id,
                            "planner_mode": meta["planner_mode"],
                            "project_name": healed.get("project_name"),
                            "agent_count": len(healed.get("agents", [])),
                        },
                    )
                    return healed, meta
            meta["llm_fallback_reason"] = (proc.stderr or proc.stdout).strip()[:200]
        except (OSError, subprocess.TimeoutExpired) as exc:
            meta["llm_fallback_reason"] = str(exc)

    raw_plan = _offline_decompose(
        intent,
        ws,
        discovered,
        available,
        gear=gear,
        owned_hints=owned_hints,
        include_scout=include_scout,
    )
    normalized, _ = normalize_blueprint(raw_plan)
    logger.info(
        "planning completed",
        extra={
            "event": "planning_completed",
            "trace_id": trace_id,
            "planner_mode": meta["planner_mode"],
            "project_name": normalized.get("project_name"),
            "agent_count": len(normalized.get("agents", [])),
        },
    )
    return normalized, meta
