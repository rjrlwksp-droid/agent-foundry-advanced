"""User-selected command locations and bounded, shell-free subprocess execution."""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any


class StopRun(ValueError):
    """An unmet prerequisite. It is never a request to switch accounts."""


def load_object(data: bytes) -> dict:
    """Read a JSON object unambiguously across validation, approval and execution."""

    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise StopRun("Duplicate JSON key")
            obj[key] = value
        return obj

    def number(s):
        n = float(s)
        if not math.isfinite(n):
            raise StopRun("Non-finite JSON number")
        return n

    value = json.loads(
        data.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=number, parse_float=number
    )
    if not isinstance(value, dict):
        raise StopRun("Expected a JSON object")
    return value


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))


def load_settings(path: str | None = None, *, primary: str | None = None) -> dict:
    # Never trust a config file just because it is present in a worker checkout.
    raw = load_object(Path(path).expanduser().read_bytes()) if path else {}
    allowed = {
        "primary",
        "codex",
        "agy",
        "reviewer",
        "image_threshold",
        "max_images",
        "timeout",
        "profiles",
        "poll_seconds",
        "assemble_script",
        "billing",
        "max_workers",
    }
    unknown = raw.keys() - allowed
    if unknown:
        raise StopRun("Unknown configuration keys: " + ", ".join(sorted(unknown)))
    if primary is not None:
        raw["primary"] = primary
    if "primary" in raw and raw["primary"] not in ("agy", "codex"):
        raise StopRun("primary must identify an installed adapter, agy or codex")
    for key, default, low, high in [
        ("image_threshold", 4, 2, 1000),
        ("max_images", 32, 1, 1000),
        ("timeout", 360, 1, 7200),
        ("poll_seconds", 60, 15, 3600),
        ("max_workers", 4, 1, 32),
    ]:
        value = raw.setdefault(key, default)
        if type(value) is not int or not low <= value <= high:
            raise StopRun(f"{key} must be an integer from {low} to {high}")
    if raw.setdefault("billing", "subscription-only") not in (
        "subscription-only",
        "subscription-first",
        "any",
    ):
        raise StopRun("Unsupported billing policy")
    for key in ("codex", "agy"):
        spec = raw.setdefault(key, {})
        if not isinstance(spec, dict) or set(spec) - {"executable", "model"}:
            raise StopRun(f"{key} accepts only executable and model")
        for name, value in spec.items():
            if not isinstance(value, str) or not value.strip() or value.startswith("-"):
                raise StopRun(f"Invalid {key}.{name}")
    for key in ("reviewer", "assemble_script"):
        if key in raw and (not isinstance(raw[key], str) or not raw[key].strip()):
            raise StopRun(f"Invalid {key}")
    return raw


def program(name: str, override: str | None = None) -> list[str]:
    """Resolve the official CLI, including the native/Node variant behind npm on Windows."""
    target = str(Path(override).expanduser()) if override else name
    if not override and os.name == "nt" and name == "codex":
        # Prefer the caller's PATH over a global package or the desktop alias.
        target = shutil.which("codex") or name
    found = shutil.which(target)
    if not found and override and Path(target).is_file():
        found = target
    if not found:
        raise StopRun(f"{name} CLI not found. Install it or set its executable path")
    exe = Path(found).absolute()
    if os.name == "nt" and exe.suffix.lower() in {".cmd", ".bat", ".ps1", ""}:
        entry = exe.parent / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
        if name == "codex" and entry.is_file() and shutil.which("node"):
            return [shutil.which("node"), str(entry)]
        raise StopRun(f"Use the native {name} executable, not a shell shim")
    if name == "codex" and exe.suffix.lower() in (".mjs", ".js"):
        node = shutil.which("node")
        if node:
            return [node, str(exe)]
        raise StopRun("Node.js is required for a JavaScript CLI entry point")
    return [str(exe)]


def child_environment(subscription_only: bool = True) -> dict[str, str]:
    removed = {
        "CODEX_THREAD_ID",
        "CODEX_APP_TOOLS_PIPE_PATH",
        "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
        "CODEX_ACCESS_TOKEN",
        "CODEX_AUTH_JSON",
        "OPENAI_AUTH_TOKEN",
    }
    if subscription_only:
        removed.update(
            {
                "OPENAI_API_KEY",
                "CODEX_API_KEY",
                "GOOGLE_API_KEY",
                "GEMINI_API_KEY",
                "ANTHROPIC_API_KEY",
                "OPENAI_BASE_URL",
                "OPENAI_API_BASE",
                "CODEX_BASE_URL",
                "CHATGPT_BASE_URL",
            }
        )
    return {
        k: v for k, v in os.environ.items() if k.upper() not in removed and not k.upper().startswith("GIT_")
    }


def process_options() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def _end(child: subprocess.Popen) -> None:
    if child.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                [
                    str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                    "/PID",
                    str(child.pid),
                    "/T",
                    "/F",
                ],
                timeout=8,
                capture_output=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    if child.poll() is None:
        child.kill()
    child.wait(timeout=10)


def invoke(
    cmd: list[str],
    *,
    cwd: Path,
    seconds: int,
    stdin: str = "",
    env: dict | None = None,
    limit: int = 4_000_000,
) -> tuple[int, str, str]:
    """Bound the memory retained from subprocesses. Never run a command through a shell."""
    env = child_environment() if env is None else env
    with (
        tempfile.TemporaryFile() as out,
        tempfile.TemporaryFile() as err,
        subprocess.Popen(
            cmd, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=out, stderr=err, **process_options()
        ) as child,
    ):
        try:
            child.communicate(stdin.encode("utf-8"), timeout=seconds)
        except BaseException:
            _end(child)
            raise
        out.seek(0)
        err.seek(0)
        data = out.read(limit + 1)
        if len(data) > limit:
            raise StopRun("CLI response exceeded its size limit")
        return (
            child.returncode,
            data.decode("utf-8", "replace"),
            err.read(2048).decode("utf-8", "replace"),
        )


def write_private(path: Path, content: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)


def json_file(path: Path, value: Any) -> None:
    write_private(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n")


def new_run(location: str | Path | None, workspace: Path | None = None) -> Path:
    if not location:
        if workspace is not None and Path(tempfile.gettempdir()).resolve().is_relative_to(
            workspace.resolve()
        ):
            raise StopRun("Your temporary directory is in the workspace. Set a separate --run-dir")
        path = Path(tempfile.mkdtemp(prefix="foundry-")).resolve()
    else:
        path = Path(location).expanduser().resolve()
        if workspace is not None and path.is_relative_to(workspace.resolve()):
            raise StopRun("Choose a fresh run directory outside the workspace")
        path.mkdir(parents=True, exist_ok=False, mode=0o700)
    return path
