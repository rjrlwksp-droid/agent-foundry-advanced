"""Read explicitly selected projects without importing their code or walking a user profile."""

from __future__ import annotations

import ast
import os
import stat
from pathlib import Path

from .doctor_gate import DECL_QUALITY_RES, SECRET_RE
from .runtime import StopRun

IGNORE = {
    ".git",
    ".hg",
    ".svn",
    ".venv",
    "venv",
    "env",
    "dist",
    "build",
    "node_modules",
    "__pycache__",
    "site-packages",
    "_workspace",
    "vendor",
    "artifacts",
    "coverage",
    "target",
    "__pypackages__",
}
HOSTS = {".agents", ".agent", ".claude", ".codex", ".gemini", ".antigravity"}
MAX_FILE = 2_000_000


def linked(path: Path) -> bool:
    # Python 3.10 lacks Path.is_junction on Windows.
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def ordinary(path: Path, limit=MAX_FILE) -> bytes:
    if linked(path) or not path.is_file() or path.stat().st_size > limit:
        raise StopRun("Expected a bounded regular input file")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise StopRun("Input exceeds the size limit")
    return data


def _walk(root):
    def fail(err):
        raise StopRun("Project scan incomplete. A directory is inaccessible") from err

    seen = 0
    for directory, subdirs, files in os.walk(root, followlinks=False, onerror=fail):
        parent = Path(directory)
        rel = parent.relative_to(root)
        seen += len(subdirs) + len(files)
        if seen > 60000 or len(rel.parts) > 48:
            raise StopRun("Project is too large. Choose a smaller directory")
        if not rel.parts and any(x in subdirs for x in ("bin", "Scripts")) and "pyvenv.cfg" in files:
            raise StopRun("Choose a project outside a virtual environment")
        allowed = []
        for name in sorted(subdirs):
            path = parent / name
            if name.casefold() in IGNORE or (name.startswith(".") and name not in HOSTS):
                continue
            if (
                rel.parts
                and rel.parts[0] in HOSTS
                and (len(rel.parts) == 1 and name not in ("agents", "skills"))
            ):
                continue
            if name in HOSTS and rel.parts:
                continue
            if not linked(path) and not (path / "pyvenv.cfg").is_file():
                allowed.append(name)
        subdirs[:] = allowed
        for name in sorted(files):
            if name.startswith(".") or (rel.parts and rel.parts[0] in HOSTS and len(rel.parts) < 2):
                continue
            yield rel / name


def _imports(tree: ast.AST, module: str):
    """Resolve module references, including from-package imports and relatives."""
    for item in ast.walk(tree):
        if isinstance(item, ast.Import):
            for alias in item.names:
                yield alias.name
        elif isinstance(item, ast.ImportFrom):
            path = module.split(".")[: -item.level] if item.level else []
            if item.module:
                path.extend(item.module.split("."))
            yield ".".join(path)
            for alias in item.names:
                yield ".".join([*path, alias.name])


def _mod(rel):
    parts = list(rel.with_suffix("").parts)
    if parts[0] == "src" and len(parts) > 1:
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _test(rel):
    return (
        bool({"test", "tests"} & set(rel.parts[:-1]))
        or rel.stem.startswith("test_")
        or rel.stem.endswith("_test")
    )


def scan(root: Path):
    """Find local plans, agent specifications and direct test imports. Never imply coverage."""
    root = root.resolve(strict=True)
    if not root.is_dir() or root == root.parent or root == Path.home().resolve():
        raise StopRun("Choose a project directory, not a home directory or filesystem root")
    plans = []
    declarations = []
    modules = []
    references = {}
    skipped = []
    used = 0
    for rel in _walk(root):
        parts = rel.parts
        spec = (
            rel.parent.name == "agents"
            and rel.suffix in {".md", ".toml"}
            and rel.name.lower() != "readme.md"
        ) or (rel.name == "SKILL.md" and "skills" in parts)
        plan = parts[0] == "blueprints" and rel.suffix == ".json"
        source = rel.suffix == ".py" and parts[0] not in HOSTS
        if not (plan or spec or source):
            continue
        label = rel.as_posix()
        path = root / rel
        if linked(path) or not path.is_file() or not path.resolve().is_relative_to(root):
            skipped.append(label)
            continue
        size = path.stat().st_size
        used += size
        if used > 64 * 1024 * 1024:
            raise StopRun("Scan limit reached. Choose a smaller project")
        if plan:
            plans.append(path)
            continue
        if not spec and not _test(rel):
            if rel.name not in ("__init__.py", "__main__.py"):
                modules.append(rel)
            continue
        try:
            text = ordinary(path).decode("utf-8-sig")
            if spec:
                signals = {
                    name: bool(p.search(text))
                    for name, p in DECL_QUALITY_RES.items()
                    if name != "has_model_or_tools"
                }
                declarations.append(
                    {
                        "file": label,
                        "missing": [k for k, v in signals.items() if not v],
                        "secret_suspect": bool(SECRET_RE.search(text)),
                    }
                )
            else:
                imports = set(_imports(ast.parse(text), _mod(rel)))
                for name in imports:
                    references.setdefault(name, set()).add(label)
        except (ValueError, OSError, SyntaxError, RecursionError):
            skipped.append(label)
    links = []
    for path in sorted(modules):
        refs = sorted(references.get(_mod(path), set()))
        links.append(
            {"file": path.as_posix(), "test_imports": refs, "link": "referenced" if refs else "unconfirmed"}
        )
    return plans, {"modules": links, "specifications": declarations, "skipped": skipped}
