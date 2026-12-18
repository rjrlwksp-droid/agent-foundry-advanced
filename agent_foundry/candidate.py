"""One controller, isolated Git copies, a checked candidate and no automatic merge."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from .assembler_bridge import DEFAULT_ASSEMBLE_SCRIPT
from .blueprint import infer_family, plan_digest
from .doctor_gate import check_plan_ready
from .providers import model_ids, select_model
from .roles import ADAPTERS, pair, review_model
from .runner import execute_plan
from .runtime import StopRun, json_file, load_object, new_run, program, read_json
from .verify_candidate import check_commands, run_checks, safe_rel, snapshot, verify


def git(repo: Path, *args: str, payload=None) -> bytes:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_NO_LAZY_FETCH="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
    )
    result = subprocess.run(
        [
            "git",
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "core.autocrlf=false",
            "-c",
            "protocol.file.allow=always",
            *args,
        ],
        cwd=repo,
        input=payload,
        capture_output=True,
        env=env,
        timeout=120,
        check=False,
    )
    if result.returncode:
        raise StopRun(f"Git {args[0]} failed ({result.returncode}). Check the repository and branch")
    return result.stdout


def ref(repo: Path, key: str = "HEAD") -> str:
    return git(repo, "rev-parse", "--verify", key).decode().strip()


def clean_source(source: Path) -> tuple[str, str]:
    if Path(git(source, "rev-parse", "--show-toplevel").decode().strip()).resolve() != source:
        raise StopRun("Use the repository root")
    target = git(source, "symbolic-ref", "--short", "HEAD").decode().strip()
    if git(source, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"):
        raise StopRun("The source repository must be clean")
    return target, ref(source)


def replica(source: Path, dest: Path, head: str) -> None:
    """Copy the latest committed tree. No remotes, shared object store, or untracked files."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    git(
        dest.parent,
        "clone",
        "--quiet",
        "--no-local",
        "--depth",
        "1",
        "--no-tags",
        "--no-checkout",
        "--single-branch",
        "--",
        str(source),
        str(dest),
    )
    if ref(dest) != head:
        raise StopRun("Source moved during cloning")
    git(dest, "remote", "remove", "origin")
    git(dest, "config", "core.autocrlf", "false")
    # Use the exact blob contents, including files with export-ignore attributes.
    # No working-tree filter, dependency symlink, .env file, or hook is imported.
    snapshot(lambda *args, **kw: git(dest, *args, **kw), head, dest)
    git(dest, "read-tree", head)
    if git(dest, "status", "--porcelain=v1", "-z", "--untracked-files=all"):
        raise StopRun("Git filters or platform modes changed the snapshot")


def safe_file(root: Path, rel: str) -> Path:
    p = root / safe_rel(rel)
    if p.is_symlink() or p.resolve() != p.absolute() or not p.resolve().is_relative_to(root.resolve()):
        raise StopRun("Unsafe output path")
    if p.exists() and (not p.is_file() or p.stat().st_nlink != 1):
        raise StopRun("Only ordinary, unlinked files can be integrated")
    return p


class Candidate:
    def __init__(self, source: Path, run: Path, plan: dict, policy=None, raw_policy=None):
        self.source, self.run = source, run
        self.policy, self.raw_policy = policy, raw_policy
        self.review_evidence = None
        self.preflight_evidence = None
        self.target, self.base = clean_source(source)
        self.branch = "foundry/candidate-" + self.base[:10]
        if self.target == self.branch:
            raise StopRun("Choose a distinct source branch")
        self.repo = run / "candidate"
        self.slots = {}
        self.owners = {}
        self.policies = {a["id"]: a["owned_paths"] for a in plan["agents"]}
        self.models = {a["id"]: a["model"] for a in plan["agents"]}
        replica(source, self.repo, self.base)
        git(self.repo, "switch", "-q", "-c", self.branch)
        self.tip = self.base
        self.pin()

    def pin(self):
        if clean_source(self.source) != (self.target, self.base) or ref(self.repo) != self.tip:
            raise StopRun("Source or candidate changed during execution")
        if self.policy and self.policy.read_bytes() != self.raw_policy:
            raise StopRun("Policy changed during the run")

    def _checks(self, key, filename):
        self.pin()
        tree = ref(self.repo, self.tip + "^{tree}")
        commands = json.loads(self.raw_policy)[key]
        evidence = {
            "head": self.tip,
            "tree": tree,
            "files": sorted(self.owners),
            "checks": [],
            "status": "failed",
        }
        try:
            with tempfile.TemporaryDirectory(prefix="afa-check-") as tmp:
                dest = Path(tmp) / "subject"
                dest.mkdir()
                snapshot(lambda *args, **kw: git(self.repo, *args, **kw), tree, dest)
                run_checks(commands, dest, tmp, evidence["checks"])
            self.pin()
            evidence["status"] = "passed"
        finally:
            json_file(self.run / filename, evidence)
        return evidence

    def preflight(self):
        if self.raw_policy and "preflight_checks" in json.loads(self.raw_policy):
            self.preflight_evidence = self._checks("preflight_checks", "preflight.json")

    def before_review(self):
        """Check the combined tree once, before any independent reader receives it."""
        if self.review_evidence is None:
            if not self.owners or self.tip == self.base:
                raise StopRun("No integrated changes to review")
            self.review_evidence = self._checks("checks", "review_checks.json")
        self.pin()
        if (
            self.review_evidence["head"] != self.tip
            or read_json(safe_file(self.run, "review_checks.json")) != self.review_evidence
        ):
            raise StopRun("Review evidence changed")
        return self.review_evidence

    def slot(self, agent):
        """Each worker receives exactly the same input within its stage."""
        dest = self.run / "workers" / agent["id"]
        replica(self.repo, dest, self.tip)
        self.slots[agent["id"]] = dest
        return dest

    def integrate(self, results):
        """Called serially after all workers in a stage have returned."""
        self.pin()
        pending = {}
        for result in results:
            aid = result["agent_id"]
            slot = self.slots[aid]
            if ref(slot) != self.tip:
                raise StopRun("Worker moved its checkout")
            evidence = safe_file(self.run, "runs/" + aid + "/report.json")
            report = read_json(evidence)
            if (
                Path(report.get("workspace", "")).resolve() != slot
                or report.get("mode") != result["mode"]
                or report.get("backend") != result["backend"]
                or report.get("model_family") != result["family"]
                or report.get("status") != "completed"
                or report.get("fallback_used") is not False
                or report.get("applied_files") != result["applied_files"]
                or report.get("model_match") == "mismatch"
                or report.get("schema_error")
                or report.get("outside_workspace_writes") != []
                or report.get("unauthorized_files") != []
                or report.get("workspace_residue") is not False
            ):
                raise StopRun("Missing or inconsistent worker evidence")
            name = self.models[aid]
            if name and name != "default" and report.get("requested_model") != name:
                raise StopRun("The requested model differs from the approved plan")
            actual_model = report.get("observed_model")
            if name and name != "default" and actual_model and actual_model != name:
                raise StopRun("The observed model differs from the approved plan")
            changed = git(slot, "diff", "--no-renames", "--name-only", "-z", "HEAD", "--")
            untracked = git(slot, "ls-files", "--others", "-z")
            actual = set((changed + untracked).decode().split("\0")[:-1])
            if actual != set(result["applied_files"]):
                raise StopRun("The worker report does not match the files on disk")
            for rel in sorted(actual):
                if (
                    rel in self.owners
                    or rel in pending
                    or result["mode"] != "write"
                    or not any(rel == s or rel.startswith(s.rstrip("/") + "/") for s in self.policies[aid])
                ):
                    raise StopRun("Duplicate or unauthorized write")
                staged_root = self.run / "runs" / aid / "staged_owned"
                if staged_root.is_symlink() or not staged_root.resolve().is_relative_to(self.run):
                    raise StopRun("Unexpected staged directory")
                staged = safe_file(staged_root, rel)
                file = safe_file(slot, rel)
                if staged.exists() != file.exists() or (
                    file.exists()
                    and (
                        staged.read_bytes() != file.read_bytes()
                        or (staged.stat().st_mode & 0o111) != (file.stat().st_mode & 0o111)
                    )
                ):
                    raise StopRun("The staged file differs from the worker's actual result")
                pending[rel] = (aid, staged)
        if not pending:
            return
        for rel, (aid, staged) in pending.items():
            dest = safe_file(self.repo, rel)
            if staged.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(staged, dest)
                shutil.copymode(staged, dest)
            elif dest.is_file():
                dest.unlink()
            else:
                raise StopRun("A reported deletion had no source file")
            self.owners[rel] = aid
        git(self.repo, "add", "-A", "--", ".")
        git(
            self.repo,
            "-c",
            "user.name=Agent Foundry Advanced",
            "-c",
            "user.email=local-check@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "Local candidate for independent verification",
        )
        self.tip = ref(self.repo)
        self.pin()


def _planned_models(plan: dict, config: dict, dry: bool) -> None:
    available = None
    if not dry:
        for backend in sorted({worker["backend"] for worker in plan["agents"]}):
            name = next((key for key, spec in ADAPTERS.items() if spec.backend == backend), backend)
            program(name, config.get(name, {}).get("executable"))
    for worker in plan["agents"]:
        # Only explicit operator configuration chooses an executable.
        worker.pop("_cli_executable", None)
        adapter = next((key for key, spec in ADAPTERS.items() if spec.backend == worker["backend"]), None)
        if adapter and config[adapter].get("executable") and not dry:
            parts = program(adapter, config[adapter]["executable"])
            if len(parts) != 1:
                raise StopRun("Blueprint executable overrides must be native CLI paths")
            worker["_cli_executable"] = parts[0]
        if adapter and worker["model"] == "default":
            override = review_model(config, adapter) if worker.get("critic_of") else None
            worker["model"] = override or config[adapter].get("model", "default")
        if adapter == "agy":
            model = worker["model"] if worker["model"] != "default" else None
            if not model and dry:
                continue
            if not model:
                raise StopRun("An AGY blueprint needs a model ID or a reviewer alias")
            if not dry:
                if available is None:
                    available = model_ids(config)
                model = select_model(model, available)
            worker["model"] = model
        if worker["family"] != infer_family(worker["backend"], worker["model"]):
            raise StopRun("Model and family disagree. Review the blueprint")


def patch_bytes(repo: Path, base: str, head: str) -> bytes:
    patch = git(
        repo,
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--binary",
        "--full-index",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        base,
        head,
        "--",
    )
    if not patch:
        raise StopRun("No changes to export")
    return patch


def verify_run(location, workspace, policy):
    """Repeat trusted checks and bind the exported patch to the clean source again."""
    root = Path(location).expanduser().resolve(strict=True)
    source = Path(workspace).expanduser().resolve(strict=True)
    rules = Path(policy).expanduser().resolve(strict=True)
    repo = root / "candidate"
    info = safe_file(root, "receipt.json")
    raw = info.read_bytes()
    saved = load_object(raw)
    if saved.get("status") != "CHECKED" or Path(saved["candidate"]) != repo or repo.resolve() != repo:
        raise StopRun("A checked local candidate is required")
    if Path(saved["source"]) != source or rules.is_relative_to(source) or rules.is_relative_to(root):
        raise StopRun("Use the original source and a separate trusted policy")
    summary = safe_file(root, "run_summary.json")
    changes = safe_file(root, "changes.patch")

    def recheck():
        if clean_source(source) != (saved["target"], saved["base"]):
            raise StopRun("Source branch or commit changed")
        if raw != info.read_bytes() or any(
            hashlib.sha256(p.read_bytes()).hexdigest() != saved[k]
            for p, k in ((rules, "policy_sha256"), (summary, "summary_sha256"), (changes, "patch_sha256"))
        ):
            raise StopRun("Policy, receipt, summary or patch changed")
        report = load_object(summary.read_bytes())
        if "plan_sha256" in report or "review_sha256" in saved:
            proof = safe_file(root, "review_checks.json").read_bytes()
            if hashlib.sha256(proof).hexdigest() != saved.get("review_sha256"):
                raise StopRun("Review evidence changed")
            if report.get("plan_sha256") != saved.get("plan_sha256") or report.get(
                "review_checks"
            ) != load_object(proof):
                raise StopRun("Run evidence does not match the receipt")
            if "preflight_checks" in load_object(rules.read_bytes()):
                first = safe_file(root, "preflight.json").read_bytes()
                if hashlib.sha256(first).hexdigest() != saved.get("preflight_sha256"):
                    raise StopRun("Preflight evidence changed")
        if changes.read_bytes() != patch_bytes(repo, saved["base"], saved["head"]):
            raise StopRun("The export differs from the checked candidate")
        git(source, "apply", "--check", "--binary", "--", str(changes))

    recheck()
    check = verify(
        SimpleNamespace(
            repo=repo,
            summary=summary,
            policy=rules,
            **{key: saved[key] for key in ("target", "base", "branch", "head")},
        )
    )
    recheck()
    if any(saved.get(k) != v for k, v in check.items()):
        raise StopRun("Verification differs from the prior receipt")
    return saved


def controlled_run(
    plan: dict,
    config: dict,
    workspace: Path,
    *,
    location=None,
    policy=None,
    allow_external=False,
    dry=False,
    script=None,
    max_retries=0,
) -> dict:
    """Prepare a private candidate. No commit is created in the caller's repository."""
    plan = deepcopy(plan)
    plan_sha = plan_digest(plan)
    if not check_plan_ready(plan)["gate_passed"]:
        raise StopRun("Invalid blueprint. Run check for details")
    writers = [a for a in plan["agents"] if a["mode"] == "write"]
    refs = [(a["id"], p) for a in writers for p in a["owned_paths"]]
    if max_retries:
        raise StopRun("One attempt per isolated run. Review failures before submitting a new run")
    backends = {a["backend"] for a in plan["agents"]}
    primary, _ = pair(config)
    extra = len(backends) > 1 or (primary in ADAPTERS and backends != {ADAPTERS[primary].backend})
    if not dry and extra and not allow_external:
        raise StopRun("Review the committed project and pass --allow-external for other providers")
    workspace = workspace.resolve(strict=True)
    assemble = (
        Path(script or config.get("assemble_script") or DEFAULT_ASSEMBLE_SCRIPT).expanduser().resolve()
    )
    if not dry and not assemble.is_file():
        raise StopRun("Blueprint runs need llm-assemble. Set --assemble-script to a trusted assemble.py")
    if not dry and assemble.is_relative_to(workspace):
        raise StopRun("Use a reviewed llm-assemble installation outside the source project")
    raw_policy = None
    if writers and not dry:
        if not policy:
            raise StopRun(
                "For code changes provide an external --policy file with scope and required checks"
            )
        policy = Path(policy).resolve(strict=True)
        if policy.is_relative_to(workspace):
            raise StopRun("Keep checks outside the project under review")
        raw_policy = policy.read_bytes()
        rules = load_object(raw_policy)
        if not isinstance(rules, dict) or not isinstance(rules.get("checks"), list) or not rules["checks"]:
            raise StopRun("Required checks missing")
        check_commands(rules["checks"])
        if "preflight_checks" in rules:
            check_commands(rules["preflight_checks"])
        if not isinstance(rules.get("scope"), list) or not rules["scope"]:
            raise StopRun("Policy scope missing")
        scopes = [safe_rel(s) for s in rules["scope"]]
        if any(not any(p == s or p.startswith(s + "/") for s in scopes) for _, p in refs):
            raise StopRun("Declared write scope exceeds policy")
    _planned_models(plan, config, dry)
    run = new_run(location, workspace)
    candidate = None if dry else Candidate(workspace, run, plan, policy if raw_policy else None, raw_policy)
    repo = candidate.repo if candidate else workspace
    # Never pass the original absolute working path as an instruction to the workers.
    plan["workspace_root"] = "."
    try:
        if candidate:
            candidate.plan_sha = plan_sha
            candidate.preflight()
        summary = execute_plan(
            plan,
            repo,
            run,
            assemble_script=assemble,
            dry_run=dry,
            isolation=candidate,
            max_workers=config["max_workers"],
            billing=config["billing"],
        )
        if dry:
            return {
                "status": "DRY_RUN",
                "run_dir": str(run),
                "workers": len(plan["agents"]),
                "executed": False,
            }
        common = {
            "run_dir": str(run),
            "source": str(workspace),
            "base": candidate.base,
            "target": candidate.target,
            "head": candidate.tip,
            "candidate": str(repo),
            "branch": candidate.branch,
            "trace_id": summary["trace_id"],
            "plan_sha256": plan_sha,
            "merged": False,
        }
        candidate.pin()
        if summary["status"] != "passed":
            receipt = {**common, "status": "ESCALATE", "reason": "Worker or review did not pass"}
        elif not writers:
            receipt = {**common, "status": "REVIEW"}
        else:
            if policy.read_bytes() != raw_policy:
                raise StopRun("Policy changed during the run")
            receipt = verify(
                SimpleNamespace(
                    repo=repo,
                    target=candidate.target,
                    base=candidate.base,
                    branch=candidate.branch,
                    head=candidate.tip,
                    policy=policy,
                    summary=run / "run_summary.json",
                )
            )
            candidate.pin()
            receipt.update(common)
            proof = candidate.before_review()
            if proof["tree"] != receipt["tree"] or proof != summary.get("review_checks"):
                raise StopRun("Final tree differs from the reviewed tree")
            export = patch_bytes(repo, candidate.base, candidate.tip)
            git(workspace, "apply", "--check", "--binary", "-", payload=export)
            candidate.pin()
            for kind, filename, expected in (
                ("summary", "run_summary.json", summary),
                ("review", "review_checks.json", proof),
                ("preflight", "preflight.json", candidate.preflight_evidence),
            ):
                if expected is None:
                    continue
                payload = safe_file(run, filename).read_bytes()
                key = f"{kind}_sha256"
                sha = hashlib.sha256(payload).hexdigest()
                if load_object(payload) != expected or receipt.get(key, sha) != sha:
                    raise StopRun("Run evidence changed before export")
                receipt[key] = sha
            output = run / "changes.patch"
            with output.open("xb") as handle:
                handle.write(export)
            receipt.update(patch=str(output), patch_sha256=hashlib.sha256(export).hexdigest())
        json_file(run / "receipt.json", receipt)
        return receipt
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError) as exc:
        reason = str(exc) if type(exc) in (StopRun, ValueError) else type(exc).__name__
        receipt = {"status": "ESCALATE", "reason": reason, "run_dir": str(run), "merged": False}
        if not (run / "receipt.json").exists():
            json_file(run / "receipt.json", receipt)
        return receipt
