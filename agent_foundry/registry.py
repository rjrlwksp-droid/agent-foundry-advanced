"""Module registry: discover, reuse, and promote modular agents (Who) and skills (How)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

DEFAULT_LIBRARY_ROOT = Path(__file__).resolve().parent / "modules"
if not DEFAULT_LIBRARY_ROOT.is_dir():
    DEFAULT_LIBRARY_ROOT = Path(__file__).resolve().parent.parent / "modules"

FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def _parse_frontmatter(text: str) -> dict[str, str]:
    m = FRONTMATTER_RE.match(text)
    if not m:
        return {}
    out: dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip().strip("\"'")
    return out


def _scan_dir(base_dir: Path, source_label: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    agents: list[dict[str, Any]] = []
    skills: list[dict[str, Any]] = []

    agents_dir = base_dir / "agents"
    if agents_dir.is_dir():
        for p in sorted(agents_dir.glob("*.md")):
            if p.name.lower() in ("readme.md", "index.md"):
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            fm = _parse_frontmatter(txt)
            agents.append(
                {
                    "id": fm.get("name") or p.stem,
                    "description": fm.get("description", ""),
                    "model": fm.get("model", ""),
                    "tools": fm.get("tools", ""),
                    "source": source_label,
                    "path": str(p),
                }
            )

    skills_dir = base_dir / "skills"
    if skills_dir.is_dir():
        for p in sorted(skills_dir.glob("*/SKILL.md")):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            fm = _parse_frontmatter(txt)
            skills.append(
                {
                    "id": fm.get("name") or p.parent.name,
                    "description": fm.get("description", ""),
                    "source": source_label,
                    "path": str(p),
                }
            )

    return agents, skills


def discover_modules(
    workspace_root: str | Path,
    library_root: str | Path | None = None,
) -> dict[str, Any]:
    """Scan workspace `.claude/{agents,skills}` and shared `modules/` library for reusable blocks."""
    ws = Path(workspace_root)
    lib = Path(library_root) if library_root else DEFAULT_LIBRARY_ROOT

    ws_agents, ws_skills = _scan_dir(ws / ".claude", "workspace")
    lib_agents, lib_skills = _scan_dir(lib, "library")

    # Workspace definitions take precedence over shared library blocks with the same ID
    agents_by_id: dict[str, dict[str, Any]] = {a["id"]: a for a in lib_agents}
    for a in ws_agents:
        agents_by_id[a["id"]] = a

    skills_by_id: dict[str, dict[str, Any]] = {s["id"]: s for s in lib_skills}
    for s in ws_skills:
        skills_by_id[s["id"]] = s

    return {
        "workspace_root": str(ws),
        "library_root": str(lib),
        "agents": list(agents_by_id.values()),
        "skills": list(skills_by_id.values()),
        "agents_by_id": agents_by_id,
        "skills_by_id": skills_by_id,
    }


def match_reusable_skill(
    role_mode: str,
    is_critic: bool,
    discovered: dict[str, Any],
) -> tuple[str, str]:
    """Pick an existing reusable skill ID if available; returns (skill_id, 'reuse'|'create')."""
    skills_by_id = discovered.get("skills_by_id", {})
    if is_critic:
        for cand in ("cross-critic", "adversarial-review", "code-review"):
            if cand in skills_by_id:
                return cand, "reuse"
        return "cross-critic", "create"
    if role_mode == "write":
        for cand in ("scoped-builder", "scoped-implementation", "isolated-module-build"):
            if cand in skills_by_id:
                return cand, "reuse"
        return "scoped-builder", "create"
    for cand in ("repo-scout", "repo-ground-truth"):
        if cand in skills_by_id:
            return cand, "reuse"
    return "repo-scout", "create"


def resolve_skill_file(
    skill_id: str, workspace_root: str | Path, library_root: str | Path | None = None
) -> Path | None:
    """Locate the SKILL.md file for a skill in workspace or shared library."""
    ws_file = Path(workspace_root) / ".claude" / "skills" / skill_id / "SKILL.md"
    if ws_file.exists():
        return ws_file
    lib = Path(library_root) if library_root else DEFAULT_LIBRARY_ROOT
    lib_file = lib / "skills" / skill_id / "SKILL.md"
    if lib_file.exists():
        return lib_file
    return None


def promote_module(
    workspace_root: str | Path,
    kind: str,
    module_id: str,
    library_root: str | Path | None = None,
) -> Path:
    """Promote a workspace agent or skill into the shared library so other projects can reuse it."""
    ws = Path(workspace_root)
    lib = Path(library_root) if library_root else DEFAULT_LIBRARY_ROOT
    if not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", module_id):
        raise ValueError("Invalid module name")
    if kind == "agent":
        src = ws / ".claude" / "agents" / f"{module_id}.md"
        if not src.exists():
            raise FileNotFoundError(f"Workspace agent not found: {src}")
        dst = lib / "agents" / f"{module_id}.md"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists() or dst.is_symlink():
            raise FileExistsError("A module with this name already exists")
        shutil.copy2(src, dst)
        return dst
    if kind == "skill":
        src_dir = ws / ".claude" / "skills" / module_id
        if not (src_dir / "SKILL.md").exists():
            raise FileNotFoundError(f"Workspace skill not found: {src_dir / 'SKILL.md'}")
        dst_dir = lib / "skills" / module_id
        if dst_dir.exists() or dst_dir.is_symlink():
            raise FileExistsError("A module with this name already exists")
        dst_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src_dir, dst_dir)
        return dst_dir / "SKILL.md"
    raise ValueError(f"Unsupported module kind: {kind!r} (expected 'agent' or 'skill')")
