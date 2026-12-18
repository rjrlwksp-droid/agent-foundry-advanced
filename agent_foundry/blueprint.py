"""Blueprint schema validation, 2-tier gear normalization, and Who/How separation."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .runtime import load_object

VALID_GEARS = ("ephemeral", "modular")
VALID_EXECUTION_MODES = ("workflow", "persistent", "subagent", "hybrid")
VALID_TEAM_PATTERNS = (
    "pipeline",
    "fanout-fanin",
    "expert-pool",
    "generator-critic",
    "supervisor",
    "hierarchical",
)
VALID_ARCHETYPES = (
    "minimalist-loop",
    "harness-architect",
    "swarm-commander",
    "pipeline-operator",
    "bridge-toolsmith",
    "multi-channel-bot",
)
VALID_AGENT_KINDS = ("active-subagent", "loop-agent", "daemon-agent")
VALID_BACKENDS = ("codex-exec", "claude", "agy", "gemini")
VALID_FAMILIES = ("openai", "anthropic", "google")
VALID_EFFORTS = ("low", "medium", "high", "xhigh")
VALID_MODES = ("read-only", "write")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")


class BlueprintValidationError(ValueError):
    """Raised when a foundry blueprint violates required structural contracts."""


def slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return cleaned or "agent-foundry-project"


def infer_family(backend: str, model: str) -> str:
    low_model = (model or "").lower()
    if any(tok in low_model for tok in ("claude", "opus", "sonnet", "haiku", "fable", "mythos")):
        return "anthropic"
    if any(tok in low_model for tok in ("gpt", "o1", "o3", "o4", "codex", "sol", "astra", "luna")):
        return "openai"
    if any(tok in low_model for tok in ("gemini", "carbon", "neon", "hydrogen")):
        return "google"
    if backend == "codex-exec":
        return "openai"
    if backend == "claude":
        return "anthropic"
    return "google"


def plan_digest(plan: dict) -> str:
    """Identify the normalized plan before runtime overrides or catalog resolution."""
    canonical = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_blueprint(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate and normalize a blueprint dictionary. Returns (normalized, errors)."""
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise BlueprintValidationError("Blueprint root must be a JSON object.")

    project_name = str(raw.get("project_name", "")).strip()
    goal = str(raw.get("goal", "")).strip()
    domain = str(raw.get("domain", "general")).strip() or "general"
    if not project_name or not isinstance(raw.get("project_name"), str):
        errors.append("project_name is required.")
    if not goal or not isinstance(raw.get("goal"), str):
        errors.append("goal is required.")

    gear = str(raw.get("gear", "modular")).strip()
    if gear not in VALID_GEARS:
        errors.append(f"gear must be one of {VALID_GEARS}, got {gear!r}.")

    execution_mode = str(raw.get("execution_mode", "hybrid")).strip()
    if execution_mode not in VALID_EXECUTION_MODES:
        errors.append(f"execution_mode must be one of {VALID_EXECUTION_MODES}, got {execution_mode!r}.")

    team_pattern = str(raw.get("team_pattern", "generator-critic")).strip()
    if team_pattern not in VALID_TEAM_PATTERNS:
        errors.append(f"team_pattern must be one of {VALID_TEAM_PATTERNS}, got {team_pattern!r}.")

    workspace_root = str(raw.get("workspace_root", ".")).strip() or "."
    redaction_terms = [str(t).strip() for t in raw.get("redaction_terms", []) if str(t).strip()]
    shared_contracts = [str(p).strip() for p in raw.get("shared_contracts", []) if str(p).strip()]

    # Validate skills (How)
    raw_skills = raw.get("skills", [])
    if not isinstance(raw_skills, list):
        errors.append("skills must be a list.")
        raw_skills = []
    skills: list[dict[str, Any]] = []
    skill_ids: set[str] = set()
    for idx, sk in enumerate(raw_skills):
        if not isinstance(sk, dict):
            errors.append(f"skills[{idx}] must be an object.")
            continue
        sid = str(sk.get("id", "")).strip()
        if not SLUG_RE.match(sid):
            errors.append(f"skills[{idx}].id must match {SLUG_RE.pattern}, got {sid!r}.")
        elif sid in skill_ids:
            errors.append(f"duplicate skill id: {sid}")
        skill_ids.add(sid)

        desc = str(sk.get("description", "")).strip()
        if len(desc) < 12:
            errors.append(f"skill {sid or idx} description must be at least 12 chars.")

        triggers = sk.get("triggers") if isinstance(sk.get("triggers"), dict) else {}
        should_trigger = [str(x).strip() for x in triggers.get("should_trigger", []) if str(x).strip()]
        near_miss = [str(x).strip() for x in triggers.get("near_miss_do_not_trigger", []) if str(x).strip()]
        principles = []
        for p in sk.get("principles", []):
            if isinstance(p, dict) and str(p.get("rule", "")).strip():
                principles.append(
                    {
                        "rule": str(p.get("rule", "")).strip(),
                        "why": str(p.get("why", "")).strip(),
                    }
                )
        steps = [str(s).strip() for s in sk.get("steps", []) if str(s).strip()]
        references = [str(r).strip() for r in sk.get("references", []) if str(r).strip()]
        skills.append(
            {
                "id": sid,
                "description": desc,
                "triggers": {
                    "should_trigger": should_trigger,
                    "near_miss_do_not_trigger": near_miss,
                },
                "principles": principles,
                "steps": steps,
                "references": references,
            }
        )

    # Validate agents (Who)
    raw_agents = raw.get("agents", [])
    if not isinstance(raw_agents, list) or not raw_agents:
        errors.append("agents must be a non-empty list.")
        raw_agents = []
    agents: list[dict[str, Any]] = []
    agent_ids: set[str] = set()
    for idx, ag in enumerate(raw_agents):
        if not isinstance(ag, dict):
            errors.append(f"agents[{idx}] must be an object.")
            continue
        aid = str(ag.get("id", "")).strip()
        if not isinstance(ag.get("id"), str) or ag["id"] != aid or not SLUG_RE.fullmatch(aid):
            errors.append(f"agents[{idx}].id must match {SLUG_RE.pattern}, got {aid!r}.")
        elif aid in agent_ids:
            errors.append(f"duplicate agent id: {aid}")
        agent_ids.add(aid)

        archetype = str(ag.get("archetype", "swarm-commander")).strip()
        if archetype not in VALID_ARCHETYPES:
            errors.append(f"agent {aid}: invalid archetype {archetype!r}.")

        kind = str(ag.get("kind", "active-subagent")).strip()
        if kind not in VALID_AGENT_KINDS:
            errors.append(f"agent {aid}: invalid kind {kind!r}.")

        backend = str(ag.get("backend", "")).strip()
        if backend not in VALID_BACKENDS:
            errors.append(f"agent {aid}: invalid backend {backend!r}.")

        model = str(ag.get("model", "")).strip()
        family = str(ag.get("family", "")).strip() or infer_family(backend, model)
        if family not in VALID_FAMILIES:
            errors.append(f"agent {aid}: invalid family {family!r}.")

        effort = str(ag.get("effort", "high")).strip()
        if effort not in VALID_EFFORTS:
            errors.append(f"agent {aid}: invalid effort {effort!r}.")

        mode = str(ag.get("mode", "read-only")).strip()
        if mode not in VALID_MODES:
            errors.append(f"agent {aid}: invalid mode {mode!r}.")

        ag_skills = [str(s).strip() for s in ag.get("skill_ids", []) if str(s).strip()]
        for sid in ag_skills:
            if sid not in skill_ids:
                errors.append(f"agent {aid}: references unknown skill_id {sid!r}.")

        owned_paths = [str(p).strip() for p in ag.get("owned_paths", []) if str(p).strip()]
        io_contract = ag.get("io_contract") if isinstance(ag.get("io_contract"), dict) else {}
        bounds = ag.get("bounds") if isinstance(ag.get("bounds"), dict) else {}
        observability = ag.get("observability") if isinstance(ag.get("observability"), dict) else {}
        for field in ("backend", "model", "family", "summary", "mode"):
            if field in ag and not isinstance(ag[field], str):
                errors.append(f"agents[{idx}].{field} must be a string.")
        for obj, fields in (
            (io_contract, ("input_schema", "output_schema")),
            (observability, ("log_path", "recovery_policy")),
        ):
            for field in fields:
                if field in obj and not isinstance(obj[field], str):
                    errors.append(f"agents[{idx}].{field} must be a string.")
        for field, items in (
            ("forbidden_actions", bounds.get("forbidden_actions", [])),
            ("verification_commands", ag.get("verification_commands", [])),
            ("owned_paths", ag.get("owned_paths", [])),
        ):
            if not isinstance(items, list) or any(not isinstance(v, str) for v in items):
                errors.append(f"agents[{idx}].{field} must be a list of strings.")
        verif_cmds = [str(c).strip() for c in ag.get("verification_commands", []) if str(c).strip()]
        critic_of = ag.get("critic_of")
        if critic_of is not None:
            critic_of = str(critic_of).strip() or None

        agents.append(
            {
                "id": aid,
                "role_title": str(ag.get("role_title", aid)).strip() or aid,
                "summary": str(ag.get("summary", "")).strip(),
                "archetype": archetype,
                "kind": kind,
                "backend": backend,
                "model": model,
                "family": family,
                "effort": effort,
                "mode": mode,
                "owned_paths": owned_paths,
                "skill_ids": ag_skills,
                "io_contract": {
                    "input_schema": str(io_contract.get("input_schema", "")).strip(),
                    "output_schema": str(io_contract.get("output_schema", "")).strip(),
                    "artifact_pattern": str(io_contract.get("artifact_pattern", "")).strip(),
                },
                "bounds": {
                    "timeout_sec": bounds.get("timeout_sec"),
                    "max_steps": bounds.get("max_steps"),
                    "max_budget_usd": bounds.get("max_budget_usd"),
                    "forbidden_actions": [
                        str(x).strip() for x in bounds.get("forbidden_actions", []) if str(x).strip()
                    ],
                },
                "observability": {
                    "log_path": str(observability.get("log_path", "")).strip(),
                    "recovery_policy": str(observability.get("recovery_policy", "")).strip(),
                },
                "verification_commands": verif_cmds,
                "critic_of": critic_of,
                "has_unit_test": ag.get("has_unit_test") is True,
            }
        )

    # Validate critic_of references
    for ag in agents:
        if ag["critic_of"] and ag["critic_of"] not in agent_ids:
            errors.append(f"agent {ag['id']}: critic_of references unknown agent {ag['critic_of']!r}.")

    # Validate stages
    raw_stages = raw.get("stages", [])
    if "stages" in raw and not raw_stages:
        errors.append("stages must not be empty when specified.")
    if not isinstance(raw_stages, list) or not raw_stages:
        # Auto-derive single stage if omitted
        raw_stages = [
            {
                "id": "stage-01",
                "name": "Default Stage",
                "execution_mode": execution_mode,
                "parallel": False,
                "agent_ids": [a["id"] for a in agents],
            }
        ]
    stages: list[dict[str, Any]] = []
    for idx, st in enumerate(raw_stages):
        if not isinstance(st, dict):
            errors.append(f"stages[{idx}] must be an object.")
            continue
        st_id = str(st.get("id", f"stage-{idx + 1:02d}")).strip()
        if "parallel" in st and type(st["parallel"]) is not bool:
            errors.append(f"stage {st_id}: parallel must be a boolean.")
        st_agents = [str(a).strip() for a in st.get("agent_ids", []) if str(a).strip()]
        for aid in st_agents:
            if aid not in agent_ids:
                errors.append(f"stage {st_id}: references unknown agent {aid!r}.")
        stages.append(
            {
                "id": st_id,
                "name": str(st.get("name", st_id)).strip(),
                "execution_mode": str(st.get("execution_mode", execution_mode)).strip(),
                "parallel": bool(st.get("parallel", len(st_agents) > 1)),
                "agent_ids": st_agents,
            }
        )

    # Normalize evolution history
    evo_raw = raw.get("evolution_history", [])
    evolution_history: list[dict[str, Any]] = []
    if isinstance(evo_raw, list):
        for item in evo_raw:
            if not isinstance(item, dict):
                continue
            evolution_history.append(
                {
                    "date": str(item.get("date", "")).strip(),
                    "target": str(item.get("target", "")).strip(),
                    "feedback": str(item.get("feedback", "")).strip(),
                    "generalized_principle": str(item.get("generalized_principle", "")).strip(),
                    "why": str(item.get("why", "")).strip(),
                    "score_before": item.get("score_before"),
                    "score_after": item.get("score_after"),
                }
            )

    normalized = {
        "schema_version": "0.1.0",
        "project_name": project_name,
        "project_slug": slugify(project_name),
        "goal": goal,
        "domain": domain,
        "gear": gear,
        "execution_mode": execution_mode,
        "team_pattern": team_pattern,
        "workspace_root": workspace_root,
        "redaction_terms": redaction_terms,
        "shared_contracts": shared_contracts,
        "skills": skills,
        "agents": agents,
        "stages": stages,
        "evolution_history": evolution_history,
    }
    return normalized, errors


def load_and_validate_blueprint(
    path: str | Path, *, strict: bool = True
) -> tuple[dict[str, Any], list[str]]:
    bp_path = Path(path)
    try:
        raw = load_object(bp_path.read_bytes())
    except (OSError, ValueError, RecursionError) as exc:
        raise BlueprintValidationError(f"Failed to read blueprint {bp_path}: {exc}") from exc

    normalized, errors = normalize_blueprint(raw)
    if strict and errors:
        raise BlueprintValidationError("; ".join(errors))
    return normalized, errors


def make_starter_blueprint(project_name: str = "sample-agent-team") -> dict[str, Any]:
    """Return a valid starter modular blueprint with disjoint builders and cross-family critic."""
    return {
        "project_name": project_name,
        "goal": "의도 기반 멀티에이전트 모듈 설계, 격리 빌드, 교차 패밀리 비평, 오프라인 시각화 검증",
        "domain": "software-engineering",
        "gear": "modular",
        "execution_mode": "hybrid",
        "team_pattern": "generator-critic",
        "workspace_root": ".",
        "redaction_terms": [project_name],
        "shared_contracts": ["docs/contracts.md"],
        "skills": [
            {
                "id": "scoped-implementation",
                "description": "배타적 소유 경로 안에서 계약을 지키며 코드와 테스트를 구현한다. 구현·리팩터링 요청에 사용한다.",
                "triggers": {
                    "should_trigger": ["코어 모듈 구현해줘", "배타적 경로에 기능 추가해줘"],
                    "near_miss_do_not_trigger": ["문서 오타만 고쳐줘", "단순 개념 설명해줘"],
                },
                "principles": [
                    {
                        "rule": "소유 경로 밖의 파일은 절대 수정하지 않는다.",
                        "why": "병렬 워커가 같은 파일을 건드리면 워크트리 머지 충돌과 소유권 위반(exit 3)이 발생한다.",
                    }
                ],
                "steps": ["계약 문서 확인", "소유 경로 내 구현", "단위 테스트 실행 및 증거 보고"],
                "references": ["docs/contracts.md"],
            },
            {
                "id": "adversarial-review",
                "description": "빌더와 다른 모델 패밀리로 산출물의 결함과 불변식 위반을 읽기 전용으로 비평한다.",
                "triggers": {
                    "should_trigger": ["구현 결과 적대적 리뷰해줘", "계약 위반과 엣지 케이스 찾아줘"],
                    "near_miss_do_not_trigger": ["직접 코드 수정해줘", "새 기능 구현해줘"],
                },
                "principles": [
                    {
                        "rule": "빌더가 수정한 모든 파일을 직접 읽고 path:line 근거로만 판정한다.",
                        "why": "읽지 않은 파일을 승인하면 assemble.py gate가 실패하고 맹점이 남는다.",
                    }
                ],
                "steps": ["변경 파일 전수 열람", "불변식 대조", "review-json 스키마로 판정 반환"],
                "references": [],
            },
        ],
        "agents": [
            {
                "id": "core-builder",
                "role_title": "Core Module Builder",
                "summary": "핵심 비즈니스 로직과 단위 테스트를 격리 워크트리에서 구현한다.",
                "archetype": "pipeline-operator",
                "kind": "active-subagent",
                "backend": "codex-exec",
                "model": "default",
                "family": "openai",
                "effort": "high",
                "mode": "write",
                "owned_paths": ["src/core", "tests/test_core.py"],
                "skill_ids": ["scoped-implementation"],
                "io_contract": {
                    "input_schema": "SealedSpecMarkdown + docs/contracts.md",
                    "output_schema": "ModifiedFiles + TestPassReportJSON",
                    "artifact_pattern": "_workspace/01_core-builder_report.md",
                },
                "bounds": {
                    "timeout_sec": 600,
                    "max_steps": 24,
                    "max_budget_usd": 4.0,
                    "forbidden_actions": ["owned_paths 외부 파일 수정 금지", "외부 네트워크 업로드 금지"],
                },
                "observability": {
                    "log_path": "_workspace/logs/core-builder.jsonl",
                    "recovery_policy": "테스트 실패 시 최대 1회 원인 분석 후 재시도, 2회 실패 시 리드에게 에스컬레이션",
                },
                "verification_commands": ["python3 -m unittest tests/test_core.py"],
                "critic_of": None,
                "has_unit_test": False,
            },
            {
                "id": "cross-critic",
                "role_title": "Cross-Family Adversarial Critic",
                "summary": "코어 빌더의 변경 사항을 다른 모델 패밀리로 읽기 전용 교차 검증한다.",
                "archetype": "harness-architect",
                "kind": "active-subagent",
                "backend": "claude",
                "model": "default",
                "family": "anthropic",
                "effort": "high",
                "mode": "read-only",
                "owned_paths": [],
                "skill_ids": ["adversarial-review"],
                "io_contract": {
                    "input_schema": "BuilderReportJSON + ModifiedFileList",
                    "output_schema": "ReviewJSON{verdict, findings[{severity, file, line, evidence, fix}]}",
                    "artifact_pattern": "_workspace/02_cross-critic_review.json",
                },
                "bounds": {
                    "timeout_sec": 420,
                    "max_steps": 16,
                    "max_budget_usd": 3.0,
                    "forbidden_actions": ["파일 수정 및 쓰기 도구 사용 금지", "근거 없는 통과 판정 금지"],
                },
                "observability": {
                    "log_path": "_workspace/logs/cross-critic.jsonl",
                    "recovery_policy": "인증·할당량 오류 시 재시도하지 않고 대체 패밀리 라우팅 보고",
                },
                "verification_commands": ["assemble.py gate --builder worker-core --critic critic-core"],
                "critic_of": "core-builder",
                "has_unit_test": False,
            },
        ],
        "stages": [
            {
                "id": "stage-01-build",
                "name": "Isolated Implementation",
                "execution_mode": "workflow",
                "parallel": False,
                "agent_ids": ["core-builder"],
            },
            {
                "id": "stage-02-critique",
                "name": "Cross-Family Critique",
                "execution_mode": "subagent",
                "parallel": False,
                "agent_ids": ["cross-critic"],
            },
        ],
        "evolution_history": [],
    }
