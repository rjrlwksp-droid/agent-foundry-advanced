"""Small adapters for the official interactive-account CLIs. No token handling."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

from .roles import ADAPTERS, pair, review_model
from .runtime import StopRun, child_environment, invoke, program


def cli(provider: str, settings: dict) -> list[str]:
    return program(provider, settings[provider].get("executable"))


def model_ids(config: dict) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="foundry-models-") as wd:
        rc, data, _ = invoke([*cli("agy", config), "models"], cwd=Path(wd), seconds=25)
    ids = []
    if not rc:
        for row in data.splitlines():
            cols = row.strip().split()
            if (
                cols
                and re.fullmatch(r"[a-z0-9][a-z0-9_.:-]*", cols[0])
                and cols[0] not in {"id", "model", "name"}
            ):
                ids.append(cols[0])
    if not ids:
        raise StopRun("No model list from agy models. Check the CLI and its login")
    return list(dict.fromkeys(ids))


def select_model(wanted: str, ids: list[str]) -> str:
    if wanted in ids:
        return wanted
    # A family name is an explicit request for the highest listed non-orchestrator
    # Carbon variant, never a request for a different family.
    if wanted.lower() == "carbon":
        matches = [
            s
            for s in ids
            if re.search(r"(^|[-.])carbon($|[-.])", s, re.IGNORECASE) and "orchestrator" not in s.lower()
        ]
        for effort in ("high", "xhigh", "medium", "low", ""):
            for name in matches:
                if not effort or name.endswith("-" + effort):
                    return name
    raise StopRun(f"Requested AGY model {wanted!r} is unavailable. No substitution was made")


def inventory(config: dict, selected=None) -> dict:
    out = {}
    for name in selected if selected is not None else ADAPTERS:
        try:
            with tempfile.TemporaryDirectory(prefix="foundry-info-") as wd:
                code, version, _ = invoke([*cli(name, config), "--version"], cwd=Path(wd), seconds=15)
            value = re.search(r"\d+\.\d+\.\d+[-0-9.a-z]*", version)
            out[name] = {"installed": code == 0, "version": value[0] if value else None}
        except (StopRun, OSError, subprocess.SubprocessError):
            out[name] = {"installed": False}
    if out.get("agy", {}).get("installed"):
        try:
            ids = model_ids(config)
            out["agy"]["models"] = ids
            if config["agy"].get("model"):
                try:
                    out["agy"]["model"] = select_model(config["agy"]["model"], ids)
                except StopRun as e:
                    out["agy"]["model_error"] = str(e)
            if pair(config)[1] == "agy" and config.get("reviewer"):
                out["agy"]["reviewer"] = select_model(review_model(config, "agy"), ids)
        except StopRun as e:
            out["agy"]["reviewer_error"] = str(e)
        except (OSError, subprocess.SubprocessError):
            out["agy"]["reviewer_error"] = "AGY catalog unavailable"
        if config["agy"].get("model") and "models" not in out["agy"]:
            out["agy"]["model_error"] = "AGY catalog unavailable"
    if out.get("codex", {}).get("installed"):
        try:
            with tempfile.TemporaryDirectory(prefix="foundry-info-") as wd:
                code, flags, _ = invoke(
                    [*cli("codex", config), "features", "list"], cwd=Path(wd), seconds=15
                )
            image = re.search(r"(?m)^image_generation\s+\S+\s+(true|false)\s*$", flags)
            out["codex"]["image_tool_enabled"] = (image[1] == "true") if not code and image else None
        except (StopRun, OSError, subprocess.SubprocessError):
            out["codex"]["image_tool_enabled"] = None
    return out


def _agy_text(events: str, wanted: str | None) -> tuple[str, str | None]:
    result, observed = None, None
    for row in events.splitlines():
        if not row.strip():
            continue
        try:
            record = json.loads(row)
        except ValueError:
            raise StopRun("Unexpected AGY response") from None
        if not isinstance(record, dict):
            raise StopRun("Invalid AGY event")
        if record.get("event") == "init":
            info = record.get("init", {})
            if isinstance(info, dict):
                observed = info.get("model") or info.get("model_id")
        if record.get("event") == "result":
            if result is not None:
                raise StopRun("Multiple terminal AGY responses")
            result = record.get("result")
    if not isinstance(result, dict) or result.get("status") != "SUCCESS":
        raise StopRun("AGY did not complete the request")
    if wanted and isinstance(observed, str) and observed and observed != wanted:
        raise StopRun("AGY reported a different model")
    return result.get("response", ""), observed if isinstance(observed, str) else None


def ask(
    provider: str,
    request: str,
    directory: Path,
    config: dict,
    *,
    model: str | None = None,
    writable: bool = False,
    image: bool = False,
) -> dict:
    """One call, no automatic retry. Prompts go through stdin, not process arguments."""
    if provider not in ADAPTERS:
        raise StopRun("Unknown provider")
    command = cli(provider, config)
    model = model or config[provider].get("model")
    timeout = config["timeout"]
    env = child_environment(config["billing"] == "subscription-only")
    observed = None
    if provider == "codex":
        command += [
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--skip-git-repo-check",
            "--color",
            "never",
            "--sandbox",
            "workspace-write" if writable else "read-only",
        ]
        if image:
            command += ["--enable", "image_generation"]
        if model:
            command += ["--model", model]
        with tempfile.TemporaryDirectory(prefix="foundry-answer-") as wd:
            message = Path(wd) / "reply.txt"
            command += ["--output-last-message", str(message), "-"]
            rc, _, _ = invoke(command, cwd=directory, seconds=timeout, stdin=request + "\n", env=env)
            if rc or not message.is_file() or message.is_symlink() or message.stat().st_size > 2_000_000:
                raise StopRun(f"Codex did not return a final message (exit {rc})")
            text = message.read_text(encoding="utf-8")
    else:
        perms = {
            "allowNonWorkspaceAccess": False,
            "enableTerminalSandbox": True,
            "permissions": {"allow": ["read_file(*)"], "deny": []},
        }
        if not writable:
            perms["permissions"]["deny"] = [
                tool + "(*)"
                for tool in (
                    "write_file",
                    "edit_file",
                    "replace_file_content",
                    "multi_replace_file_content",
                    "sed_file",
                    "notebook_edit",
                    "command",
                    "run_command",
                )
            ]
        command += [
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--disable-slash-commands",
            "--sandbox",
            "--print-timeout",
            f"{timeout}s",
            "--settings",
            json.dumps(perms, separators=(",", ":")),
        ]
        if writable:
            command += ["--mode", "accept-edits"]
        if model:
            command += ["--model", model]
        command += ["--print="]
        prompt = json.dumps({"event": "user", "message": {"content": request}}, ensure_ascii=False) + "\n"
        rc, events, _ = invoke(
            command, cwd=directory, seconds=timeout + 5, stdin=prompt, env=env, limit=16_000_000
        )
        if rc:
            raise StopRun(f"AGY exited with code {rc}")
        text, observed = _agy_text(events, model)
    if not isinstance(text, str) or not text.strip() or text.strip().upper().startswith("ESCALATE"):
        raise StopRun(f"{provider} returned no usable answer or requested escalation")
    return {"text": text.strip(), "requested_model": model, "reported_model": observed}
