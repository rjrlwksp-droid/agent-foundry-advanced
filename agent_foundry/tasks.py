"""Single-tool requests, independent readers, and disjoint image batches."""

from __future__ import annotations

import hashlib
import re
import struct
import subprocess
import tempfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import providers
from .candidate import clean_source
from .candidate import git as git_read
from .roles import ADAPTERS, pair, review_model
from .routing import Route, image_jobs
from .runtime import StopRun, json_file, new_run, write_private
from .verify_candidate import snapshot


def _bytes_png(path: Path) -> tuple[bytes, list[int]]:
    """Check the PNG container, dimensions and CRCs. The image still needs visual review."""
    if (
        not path.is_file()
        or path.is_symlink()
        or path.stat().st_nlink != 1
        or not 60 <= path.stat().st_size <= 64 * 1024 * 1024
    ):
        raise StopRun("No regular PNG artifact")
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise StopRun("Invalid PNG signature")
    pos, dims, has_pixels = 8, None, False
    while pos + 12 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, pos)
        end = pos + 8 + size
        if end + 4 > len(data) or zlib.crc32(data[pos + 4 : end]) != struct.unpack_from(">I", data, end)[0]:
            raise StopRun("Invalid PNG chunk")
        if tag == b"IHDR":
            if dims or size != 13 or pos != 8:
                raise StopRun("Invalid PNG header")
            dims = list(struct.unpack_from(">II", data, pos + 8))
            if min(dims) < 1 or max(dims) > 32768:
                raise StopRun("Unexpected PNG dimensions")
        elif tag == b"IDAT" and size:
            has_pixels = True
        elif tag == b"IEND":
            if size == 0 and end + 4 == len(data) and has_pixels and dims:
                return data, dims
            break
        pos = end + 4
    raise StopRun("Incomplete PNG")


def _image_job(job: dict, output: Path, settings: dict) -> dict:
    provider, number = job["provider"], job["number"]
    tool = ADAPTERS[provider].image_tool
    prompt = (
        f"Produce exactly one original PNG for item {number} with the built-in {tool} image tool. "
        "Use the real image-generation tool only. No downloaded images or programmatic substitutes. "
        "Save it in the current folder as result.png. If the tool is unavailable respond ESCALATE. "
        "Do not touch other paths. This is one independent assignment from a larger request.\n"
        f"Brief:\n{job['brief']}\nReturn a short confirmation for this one item only."
    )
    with tempfile.TemporaryDirectory(prefix="foundry-image-") as wd:
        root = Path(wd)
        answer = providers.ask(provider, prompt, root, settings, image=True, writable=True)
        data, dims = _bytes_png(root / "result.png")
    with (output / job["file"]).open("xb") as stream:
        stream.write(data)
    return {
        "number": number,
        "provider": provider,
        "requested_tool": tool,
        "tool_version_verified": False,
        "host_model": answer["reported_model"],
        "file": job["file"],
        "size": dims,
        "sha256": hashlib.sha256(data).hexdigest(),
        "status": "produced",
    }


def _failure(e: Exception) -> str:
    if isinstance(e, StopRun):
        return str(e)
    if isinstance(e, subprocess.TimeoutExpired):
        return "CLI timeout"
    return type(e).__name__


def generate(route: Route, jobs: list[dict], directory: Path, settings: dict) -> dict:
    def process_lane(provider):
        rows = []
        stopped = False
        for job in jobs:
            if job["provider"] != provider:
                continue
            base = {"number": job["number"], "provider": provider}
            if stopped:
                rows.append(dict(base, status="not_started"))
                continue
            try:
                row = _image_job(job, directory, settings)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                row = dict(base, status="failed", reason=_failure(exc))
                stopped = True
            rows.append(row)
        return rows

    with ThreadPoolExecutor(max_workers=min(settings["max_workers"], len(route.workers))) as pool:
        results = [r for chunk in pool.map(process_lane, route.workers) for r in chunk]
    results.sort(key=lambda r: r["number"])
    hashes = set()
    for row in results:
        digest = row.get("sha256")
        if digest:
            if digest in hashes:
                row["status"] = "duplicate"
            hashes.add(digest)
    return {
        "status": "REVIEW" if all(r["status"] == "produced" for r in results) else "ESCALATE",
        "images": results,
        "generated": len(hashes),
    }


def _read_version(repo: Path) -> str:
    return clean_source(repo)[1]


def readers(
    route: Route, request: str, workspace: Path, run: Path, config: dict, models: dict, context: str
) -> dict:
    base = _read_version(workspace) if context == "head" else None
    if base:

        def git(*args, payload=None):
            return git_read(workspace, *args, payload=payload)

    def read_one(name):
        if route.mode == "review":
            role = (
                "Check the stated behavior against the evidence. Include a falsifiable test."
                if name == route.workers[0]
                else "Act as an independent external reviewer. Seek a counterexample, consequences and missing evidence."
            )
        else:
            role = (
                "Independently assess feasibility and identify concrete implementation steps."
                if name == route.workers[0]
                else "Independently check constraints, alternatives, edge cases and missing evidence."
            )
        context_note = (
            f"Tracked files from {base} are in this folder, without Git metadata."
            if base
            else "Only the user prompt is available. Do not look for local files."
        )
        prompt = (
            f"{role} {context_note} Do not write files, run commands or delegate. "
            "Give concise evidence, limitations and at most three findings. Answer in the user's language.\n"
            + request
        )
        model = models.get(name)
        try:
            with tempfile.TemporaryDirectory(prefix="foundry-read-") as wd:
                if base:
                    snapshot(git, base, Path(wd))
                answer = providers.ask(name, prompt, Path(wd), config, model=model)
            write_private(run / f"{name}.md", answer.pop("text") + "\n")
            return {**answer, "provider": name, "status": "responded", "file": f"{name}.md"}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"provider": name, "status": "failed", "reason": _failure(exc)}

    with ThreadPoolExecutor(max_workers=min(2, config["max_workers"])) as pool:
        rows = list(pool.map(read_one, route.workers))
    current = not base or _read_version(workspace) == base
    ok = current and all(row["status"] == "responded" for row in rows)
    return {"status": "REVIEW" if ok else "ESCALATE", "readers": rows, "head": base, "unchanged": current}


def run_task(
    route: Route,
    request: str,
    config: dict,
    *,
    workspace: Path,
    location: str | None = None,
    items: list[str] | None = None,
    batch=False,
    allow_external=False,
    write=False,
    context="prompt",
    dry_run=False,
    reviewer: str | None = None,
) -> dict:
    result = route.public()
    primary, peer = pair(config, required=not dry_run)
    expected = (primary,) if route.mode == "solo" else (primary, peer)
    if route.workers != expected:
        raise StopRun("Tool selection changed after planning. Preview the request again")
    images = route.image_batch or route.mode == "images" or batch or route.count > 1
    if write and (route.mode != "solo" or images):
        raise StopRun("Direct workspace writes require solo mode. Images have their own output directory")
    if context != "prompt" and route.mode not in ("parallel", "review"):
        raise StopRun("The head context is for two-reader runs")
    if images:
        jobs = image_jobs(route, request, items)
        result["assignments"] = [{k: v for k, v in row.items() if k != "brief"} for row in jobs]
    if route.mode == "review":
        named = bool(re.search(r"카본|carbon", request, re.IGNORECASE))
        chosen = review_model(config, peer, reviewer, carbon=named)
        result["requested_reviewer"] = chosen or config.get(peer, {}).get("model")
    elif reviewer:
        raise StopRun("--review-model requires a review route")
    if dry_run:
        return {**result, "status": "DRY_RUN", "context": context, "workspace_write": write}
    if len(route.workers) > 1 and not allow_external:
        raise StopRun(
            f"This route would share work with {peer}. Use --allow-external or choose --mode solo"
        )
    if not workspace.is_dir():
        raise StopRun("Workspace not found")
    for worker in route.workers:
        providers.cli(worker, config)
    models = {name: config[name].get("model") for name in route.workers}
    if route.mode == "review":
        models[peer] = result["requested_reviewer"]
    if models.get("agy"):
        models["agy"] = providers.select_model(models["agy"], providers.model_ids(config))
    config = {
        **config,
        **{name: {**config[name], "model": model} for name, model in models.items() if model},
    }
    if not images and route.mode == "solo":
        output = new_run(location, workspace) if location else None
        answer = providers.ask(primary, request, workspace, config, writable=write)
        result.update(status="RESPONDED", executed=True, **answer)
        if output:
            write_private(output / f"{primary}.md", answer["text"] + "\n")
            result.update(run_dir=str(output))
        return result
    run = new_run(location, workspace)
    if images:
        detail = generate(route, jobs, run, config)
    else:
        detail = readers(route, request, workspace, run, config, models, context)
    report = {**result, **detail, "executed": True, "run_dir": str(run)}
    json_file(run / "receipt.json", report)
    return report
