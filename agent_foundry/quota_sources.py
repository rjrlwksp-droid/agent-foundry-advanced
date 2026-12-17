"""Read usage through official CLIs. Never open credential files or switch a login."""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import math
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from . import __version__
from .runtime import StopRun, _end, child_environment, invoke, process_options, program

WEEK = 7 * 24 * 60
WEEKLY = re.compile(r"weekly|7d\b|week\b|주간", re.IGNORECASE)
SHORT = re.compile(r"5h\b|five\s*hour|5\s*hour|5시간", re.IGNORECASE)
EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)


class Unavailable(Exception):
    """Only these stable error codes are visible to the local interface."""


def profiles(config: dict) -> list[dict]:
    raw = config.get(
        "profiles", [{"kind": "codex", "label": "Codex"}, {"kind": "agy", "label": "Antigravity"}]
    )
    if not isinstance(raw, list) or not raw or len(raw) > 64:
        raise StopRun("Choose 1–64 quota profiles")
    seen = set()
    result = []
    for row in raw:
        if not isinstance(row, dict) or set(row) - {"kind", "label", "home", "executable", "wsl"}:
            raise StopRun("Use kind, label, home, executable and optional wsl in each profile")
        name = row.get("kind")
        if name not in ("codex", "agy"):
            raise StopRun("Each profile needs kind codex or agy")
        label = row.get("label", name)
        if (
            not isinstance(label, str)
            or not 1 <= len(label.strip()) <= 56
            or not label.isprintable()
            or EMAIL.search(label)
            or label.strip().casefold() in seen
        ):
            raise StopRun("Use distinct display labels without personal email addresses")
        seen.add(label.strip().casefold())
        spec = dict(row, label=label.strip())
        if "wsl" in spec:
            w = spec["wsl"]
            if (
                not isinstance(w, dict)
                or set(w) - {"distribution", "user"}
                or not w.get("distribution")
                or not all(
                    isinstance(v, str) and v.strip() and v.isprintable() and not v.startswith("-")
                    for v in w.values()
                )
            ):
                raise StopRun("Specify a WSL distribution and optional user")
        elif "executable" not in spec and "executable" in config.get(name, {}):
            spec["executable"] = config[name]["executable"]
        for prop in ("home", "executable"):
            if prop in spec:
                value = spec[prop]
                if (
                    not isinstance(value, str)
                    or not value.strip()
                    or not value.isprintable()
                    or value.startswith("-")
                ):
                    raise StopRun("Invalid profile path")
                if "wsl" in spec and not value.startswith("/"):
                    raise StopRun("Use absolute Linux paths for WSL")
        if "home" in spec and name != "codex":
            raise StopRun("home sets CODEX_HOME only. For AGY use separate official environments")
        result.append(spec)
    return result


def _command(profile: dict) -> tuple[list[str], dict]:
    env = child_environment()
    kind = profile["kind"]
    exe = profile.get("executable")
    if "wsl" in profile:
        if os.name != "nt":
            raise Unavailable("missing")
        wsl = profile["wsl"]
        cmd = [
            str(Path(os.environ["SystemRoot"]) / "System32" / "wsl.exe"),
            "--distribution",
            wsl["distribution"],
        ]
        if wsl.get("user"):
            cmd += ["--user", wsl["user"]]
        cmd += ["--cd", "~", "--exec", "/usr/bin/env"]
        for key in (
            "CODEX_ACCESS_TOKEN",
            "CODEX_AUTH_JSON",
            "CODEX_API_KEY",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "CHATGPT_BASE_URL",
            "GEMINI_API_KEY",
            "GOOGLE_API_KEY",
        ):
            cmd += ["-u", key]
        if "home" in profile:
            cmd += ["CODEX_HOME=" + profile["home"]]
        return [*cmd, exe or kind], env
    if kind == "codex":
        home = Path(profile.get("home") or env.get("CODEX_HOME") or "~/.codex").expanduser().resolve()
        if not home.is_dir():
            raise Unavailable("login")
        env["CODEX_HOME"] = str(home)
    return program(kind, exe), env


def _number(value):
    return type(value) in (float, int) and math.isfinite(value)


def epoch(value):
    try:
        if isinstance(value, str):
            if not value.strip():
                return None
            try:
                value = float(value)
            except ValueError:
                date = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
                if not date.tzinfo:
                    return None
                value = date.timestamp()
        if _number(value) and value > 0:
            secs = value / 1000 if value >= 1e11 else value
            if secs < 253402300800:
                return int(secs)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def _window(minutes, left, reset):
    if type(minutes) is int and 1 <= minutes <= 525600 and _number(left) and 0 <= left <= 100:
        return {"minutes": minutes, "left": round(left, 4), "reset": epoch(reset)}
    return None


def codex_windows(data: dict) -> list[dict]:
    q = (data.get("rateLimitsByLimitId") or {}).get("codex") or data.get("rateLimits") or {}
    if q.get("limitId") not in (None, "codex"):
        return []
    windows = []
    for name in ("primary", "secondary"):
        entry = q.get(name)
        if not isinstance(entry, dict) or not _number(entry.get("usedPercent")):
            continue
        window = _window(entry.get("windowDurationMins"), 100 - entry["usedPercent"], entry.get("resetsAt"))
        if window:
            windows.append(window)
    return windows


def agy_groups(data: dict) -> list[dict]:
    groups = ((data.get("command") or {}).get("data") or {}).get("groups", data.get("groups"))
    if not isinstance(groups, list):
        return []
    result = []
    for g in groups[:32]:
        if not isinstance(g, dict) or not isinstance(g.get("buckets"), list):
            continue
        windows = []
        for b in g["buckets"][:24]:
            if not isinstance(b, dict):
                continue
            label = str(b.get("window", "")) + " " + str(b.get("name", ""))
            minutes = (
                WEEK
                if WEEKLY.search(label)
                else 300
                if SHORT.search(label)
                else b.get("windowDurationMins")
            )
            frac = b.get("remaining_fraction", b.get("remainingFraction"))
            used = b.get("used_percentage", b.get("usedPercentage"))
            left = b.get("remaining_percentage", b.get("remainingPercentage"))
            if _number(frac):
                left = 100 * frac
            elif left is None and _number(used):
                left = 100 - used
            window = _window(minutes, left, b.get("reset_time", b.get("resetTime", b.get("resets_at"))))
            if window:
                windows.append(window)
        if windows:
            title = str(g.get("name") or "Antigravity")
            family = next(
                (s for s in ("Gemini", "Claude", "GPT", "Antigravity") if s.lower() in title.lower()),
                "Antigravity",
            )
            result.append(
                {"family": family, "windows": windows, "group": hashlib.sha256(title.encode()).hexdigest()}
            )
    return result


def _identity(secret: bytes, *parts) -> str:
    return hmac.new(secret, json.dumps(parts, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()


def _classify(error: str) -> str:
    return (
        "login"
        if re.search(
            r"not (signed|logged)|sign in|log.?in|expired token|unauthorized|401\b|authentication required",
            error,
            re.IGNORECASE,
        )
        else "offline"
    )


def _codex_identity(reply: dict):
    account = reply.get("account") or {}
    if account.get("type") != "chatgpt":
        raise Unavailable("login")
    user = reply.get("userId") or account.get("email")
    workspace = (account.get("workspaceRouting") or {}).get("chatgptAccountId") or account.get(
        "workspaceName"
    )
    return (str(user).strip().casefold(), workspace, account.get("planType")) if user else None


def read_codex(base, env, wd, secret, *, seconds=28):
    """Use a dedicated stdio client. The RPC surface is deliberately read-only."""
    command = [*base, "app-server", "-c", 'model_provider="openai"']
    with subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=wd,
        env=env,
        **process_options(),
    ) as proc:
        expired = threading.Event()

        def abort():
            expired.set()
            _end(proc)

        timer = threading.Timer(seconds, abort)
        timer.daemon = True
        timer.start()

        def call(method, seq=None, params=None):
            request = {"method": method}
            if seq is not None:
                request.update(id=seq, params=params or {})
            proc.stdin.write((json.dumps(request) + "\n").encode())
            proc.stdin.flush()
            if seq is None:
                return
            for _ in range(256):
                line = proc.stdout.readline(1_000_001)
                if not line or len(line) > 1_000_000:
                    raise Unavailable("timeout" if expired.is_set() else "offline")
                reply = json.loads(line)
                if "method" in reply or reply.get("id") != seq:
                    continue
                if "error" in reply:
                    raise Unavailable(_classify(str(reply["error"])))
                if isinstance(reply.get("result"), dict):
                    return reply["result"]
                break
            raise Unavailable("empty")

        try:
            call(
                "initialize",
                1,
                {"clientInfo": {"name": "foundry_quota", "title": "Foundry Quota", "version": __version__}},
            )
            call("initialized")
            who = _codex_identity(call("account/read", 2, {"refreshToken": False}))
            windows = codex_windows(call("account/rateLimits/read", 3))
            if who != _codex_identity(call("account/read", 4, {"refreshToken": False})):
                raise Unavailable("changed")
            key = _identity(secret, "codex", who) if who else None
            return key, [{"family": "Codex", "group": "codex", "windows": windows}] if windows else []
        finally:
            timer.cancel()
            timer.join(timeout=2)
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                _end(proc)


def read_agy(base, env, wd, secret):
    def login_name():
        rc, out, err = invoke([*base, "login", "--status"], cwd=wd, env=env, seconds=12, limit=65536)
        match = EMAIL.search(out + "\n" + err)
        return match[0].casefold() if not rc and match else None

    before = login_name()
    rc, out, err = invoke([*base, "usage", "--json"], cwd=wd, env=env, seconds=18, limit=1_000_000)
    if rc:
        raise Unavailable(_classify(err + " " + out))
    data = json.loads(out)
    owner = str((data.get("account") or {}).get("email") or data.get("email") or "").strip().casefold()
    after = owner or login_name()
    if before and after and before != after:
        raise Unavailable("changed")
    known = owner or (before if before and before == after else None)
    return (_identity(secret, "agy", known) if known else None), agy_groups(data)


def query(profile: dict, secret: bytes):
    """Return a process-local fingerprint plus sanitized windows, or a stable error."""
    try:
        base, env = _command(profile)
        reader = read_codex if profile["kind"] == "codex" else read_agy
        if "wsl" in profile:
            # The Windows WSL host can keep its current directory open after its client
            # exits. The Linux process has its own explicit --cd, so use a stable host cwd.
            key, groups = reader(base, env, Path(os.environ["SystemRoot"]) / "System32", secret)
        else:
            with tempfile.TemporaryDirectory(prefix="foundry-usage-") as wd:
                key, groups = reader(base, env, Path(wd), secret)
        if not groups:
            raise Unavailable("empty")
        return key, groups, None
    except Unavailable as exc:
        return None, [], str(exc)
    except (StopRun, FileNotFoundError, PermissionError):
        return None, [], "missing"
    except subprocess.TimeoutExpired:
        return None, [], "timeout"
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return None, [], "empty"
    except (OSError, subprocess.SubprocessError):
        return None, [], "offline"
