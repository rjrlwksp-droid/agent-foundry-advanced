"""Agent Foundry Advanced CLI. Preview routes offline and opt into additional providers."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .blueprint import BlueprintValidationError, load_and_validate_blueprint
from .candidate import controlled_run, verify_run
from .compiler import materialize_modules
from .doctor_gate import check_plan_ready, inspect_workspace_agents
from .evolve import analyze_run_for_evolution, apply_evolution_to_plan, render_evolution_md
from .planner import plan_from_intent
from .providers import inventory
from .registry import discover_modules, promote_module
from .roles import ADAPTERS, pair, review_model
from .routing import MODES, decide
from .runtime import StopRun, json_file, load_settings, read_json, write_private
from .tasks import run_task
from .visualizer import (
    render_plan_mermaid,
    render_plan_tree,
    render_workspace_status,
)


def _resolve_plan_input(
    target: str,
    workspace: Path,
    *,
    offline: bool,
    gear: str,
    owned_hints: list[str] | None,
    include_scout: bool,
    config: dict | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    p = Path(target)
    if p.suffix.lower() == ".json" and p.is_file():
        plan, _ = load_and_validate_blueprint(p, strict=True)
        return plan, {"planner_mode": "file", "source": str(p)}
    if p.suffix.lower() == ".json":
        raise FileNotFoundError(f"Blueprint not found: {p}")
    return plan_from_intent(
        target,
        workspace,
        use_llm=not offline,
        config=config,
        gear=gear,
        owned_hints=owned_hints,
        include_scout=include_scout,
    )


def emit(value: dict, *, pretty=True):
    print(json.dumps(value, ensure_ascii=False, indent=2 if pretty else None))


def cmd_health(args):
    from .health import diagnose, repair
    from .health_report import overview, terminal

    if args.command == "repair":
        result = repair(args.plan, args.recommendations, args.approve, apply=args.apply, out=args.out)
    else:
        result = diagnose(args.target, plans=args.plan, runs=args.run_dir)
        if args.out and args.html and Path(args.out).resolve() == Path(args.html).resolve():
            raise StopRun("Select distinct paths for JSON and HTML")
        if args.out:
            json_file(Path(args.out), result)
        if args.html:
            write_private(Path(args.html), overview(result))
    if args.json:
        emit(result)
    else:
        print(terminal(result, details=args.command != "audit"))
    return 1 if result["status"] == "BLOCKED" else 0


def cmd_plan(args: argparse.Namespace) -> int:
    if not args.owned:
        if args.out or args.with_scout or args.mermaid or args.modular or args.ephemeral:
            raise StopRun("Blueprint planning requires one or more --owned paths")
        return preview(args.intent, args)
    ws = Path(args.workspace).resolve(strict=True)
    gear = "modular" if args.modular else ("ephemeral" if args.ephemeral else "auto")
    plan, _ = plan_from_intent(
        args.intent,
        ws,
        use_llm=False,
        gear=gear,
        owned_hints=args.owned,
        include_scout=args.with_scout,
        config=load_settings(args.config, primary=args.primary),
    )
    audit = check_plan_ready(plan)
    if audit["gate_passed"] and args.out:
        output = Path(args.out).expanduser()
        output.parent.mkdir(parents=True, exist_ok=True)
        json_file(output, plan)
    if args.json:
        emit({"plan": plan, "audit": audit})
    else:
        print(render_plan_tree(plan, audit))
        if args.mermaid:
            print(render_plan_mermaid(plan))
        if audit["gate_passed"] and args.out:
            print(f"Saved {args.out}")
    return 0 if audit["gate_passed"] else 1


def cmd_check(args: argparse.Namespace) -> int:
    plan, errs = load_and_validate_blueprint(args.plan, strict=False)
    audit = check_plan_ready(plan, ledger_path=args.ledger)
    if errs:
        audit["gate_passed"] = False
        audit["schema_errors"] = errs
    if args.json:
        emit(audit)
    else:
        if errs:
            print(f"Invalid blueprint: {errs}")
        print(render_plan_tree(plan, audit))
    return 0 if audit["gate_passed"] else 1


def cmd_materialize(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    if args.promote:
        kind, mod_id = args.promote.split(":", 1) if ":" in args.promote else ("skill", args.promote)
        dst = promote_module(ws, kind, mod_id)
        print(f"공용 모듈 보관소로 승격 완료: {dst}")
        return 0

    if not args.plan:
        print("materialize에는 plan JSON 경로 또는 --promote가 필요합니다.", file=sys.stderr)
        return 2

    plan, _ = load_and_validate_blueprint(args.plan, strict=True)
    audit = check_plan_ready(plan)
    if not audit["gate_passed"]:
        print(render_plan_tree(plan, audit))
        return 1
    res = materialize_modules(plan, ws, force_modular=True)
    print(
        f"모듈 설치 완료: 에이전트 {len(res['agent_files'])}개, 재사용 스킬 {len(res['mounted_skills'])}개, 신규 스킬 {len(res['created_skills'])}개"
    )
    return 0


def preview(request: str, args: argparse.Namespace) -> int:
    return direct(request, args, dry=True)


def direct(request: str, args: argparse.Namespace, *, dry: bool) -> int:
    config = load_settings(args.config, primary=args.primary)
    if request == "-":
        request = sys.stdin.read(1000001)
        if len(request) > 1000000:
            raise StopRun("Prompt exceeds 1 million characters")
    items = read_json(args.items) if getattr(args, "items", None) else None
    count = getattr(args, "count", None)
    route, brief = decide(request, config, mode=getattr(args, "mode", "auto"), count=count, items=items)
    result = run_task(
        route,
        brief,
        config,
        workspace=Path(getattr(args, "workspace", ".")).resolve(),
        location=getattr(args, "run_dir", None),
        items=items,
        batch=count is not None or items is not None,
        allow_external=getattr(args, "allow_external", False),
        write=getattr(args, "write", False),
        context=getattr(args, "context", "prompt"),
        dry_run=dry,
        reviewer=getattr(args, "review_model", None),
    )
    if args.json or "text" not in result:
        emit(result)
    else:
        print(result["text"])
    return 1 if result["status"] == "ESCALATE" else 0


def cmd_run(args: argparse.Namespace) -> int:
    plan_file = args.target.lower().endswith(".json") and not args.prompt
    if not (plan_file or args.owned):
        if args.policy or args.assemble_script or args.with_scout or args.max_retries:
            raise StopRun("Blueprint options require a JSON file or --owned paths")
        return direct(args.target, args, dry=args.dry_run)
    if (
        args.write
        or args.review_model
        or args.context != "prompt"
        or args.items
        or args.count is not None
        or args.mode != "auto"
    ):
        raise StopRun("Set ownership, models and context in the blueprint")
    if plan_file and (args.owned or args.with_scout or args.primary):
        raise StopRun("A saved blueprint declares its own tools. To change them, generate a new plan")
    config = load_settings(args.config, primary=args.primary)
    ws = Path(args.workspace).resolve(strict=True)
    plan, _ = _resolve_plan_input(
        args.target,
        ws,
        offline=True,
        config=config,
        gear="ephemeral",
        owned_hints=args.owned,
        include_scout=args.with_scout,
    )
    result = controlled_run(
        plan,
        config,
        ws,
        location=args.run_dir,
        policy=args.policy,
        allow_external=args.allow_external,
        dry=args.dry_run,
        script=args.assemble_script,
        max_retries=args.max_retries,
    )
    emit(result)
    return 1 if result["status"] == "ESCALATE" else 0


def cmd_doctor(args):
    config = load_settings(args.config, primary=args.primary)
    if args.pair:
        _, peer = pair(config, required=True)
        review_model(config, peer)
    required = list(ADAPTERS) if args.pair or not config.get("primary") else [config["primary"]]
    result = inventory(config, required)
    usable = [
        key
        for key in required
        if result[key]["installed"]
        and not result[key].get("model_error")
        and not (args.pair and result[key].get("reviewer_error"))
    ]
    ready = len(usable) == len(required) if args.pair else bool(usable)
    result["readiness"] = {
        "tools": required,
        "require_both": args.pair,
        "ready": ready,
        "login_verified": False,
    }
    emit(result)
    return 0 if ready else 1


def cmd_quota(args):
    from .monitor import main as monitor

    return monitor(args, load_settings(args.config))


def cmd_verify(args):
    emit(verify_run(args.run_dir, args.workspace, args.policy))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    ws = Path(args.workspace).resolve()
    discovered = discover_modules(ws)
    inspected = inspect_workspace_agents(ws, ledger_path=args.ledger)
    print(render_workspace_status(str(ws), discovered, inspected))
    return 0


def cmd_evolve(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir)
    summary_path = run_dir / "run_summary.json"
    if not run_dir.is_dir():
        print(f"[진화 오류] 실행 폴더가 없습니다: {run_dir}", file=sys.stderr)
        return 2
    if not summary_path.is_file():
        print(f"[진화 오류] run_summary.json이 없습니다: {summary_path}", file=sys.stderr)
        return 2
    report = analyze_run_for_evolution(run_dir)
    if args.apply_to:
        try:
            added = apply_evolution_to_plan(args.apply_to, report["proposals"])
        except (OSError, ValueError) as exc:
            print(f"[진화 오류] 플랜 적용 실패: {exc}", file=sys.stderr)
            return 2
        report["applied_proposals"] = added
    output = (
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
        if args.json
        else render_evolution_md(report)
    )
    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(output, encoding="utf-8")
        except OSError as exc:
            print(f"[진화 오류] 결과 저장 실패: {exc}", file=sys.stderr)
            return 2
    else:
        print(output, end="")
    return 0


def common(p, config=True):
    if config:
        p.add_argument("--config", help="Trusted local JSON configuration")
    p.add_argument("--json", action="store_true", help="Machine-readable result")


def options(p):
    common(p)
    add_primary(p)
    p.add_argument("--mode", choices=MODES, default="auto")
    p.add_argument("--count", type=int, help="Number of independent images")
    p.add_argument("--items", help="JSON array of per-image briefs")
    p.add_argument(
        "--context",
        choices=("prompt", "head"),
        default="prompt",
        help="Choose whether both readers may see the clean, committed snapshot",
    )
    p.add_argument("--review-model", help="Model to request from the independent reviewer")
    p.add_argument("--write", action="store_true", help="Allow workspace edits by one selected tool")


def add_primary(p):
    p.add_argument(
        "--primary", choices=sorted(ADAPTERS), help="Tool to use for solo work and the first role in a pair"
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="afa",
        description="Choose how to split a task and verify the combined changes before applying a patch.",
    )
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("route", help="Preview the route without calling a provider")
    r.add_argument("intent", help="A prompt, or - to read from stdin")
    options(r)
    r.set_defaults(func=lambda args: preview(args.intent, args))

    d = sub.add_parser("doctor", help="Check installed tools and their reported capabilities")
    common(d)
    add_primary(d)
    d.add_argument("--pair", action="store_true", help="Require both tools for a paired review")
    d.set_defaults(func=cmd_doctor)

    for name, help_text in (
        ("audit", "Inspect local plans, roles, test imports and selected run evidence"),
        ("prescribe", "Prioritize findings and list reviewable fixes for a plan"),
    ):
        diag = sub.add_parser(name, help=help_text)
        diag.add_argument("target", nargs="?", default=".", help="Plan JSON or project folder")
        diag.add_argument(
            "--plan", action="append", default=[], help="Additional plan stored outside the project"
        )
        diag.add_argument(
            "--run-dir", action="append", default=[], help="Explicit checked run to match by plan digest"
        )
        diag.add_argument("--out", help="New private JSON report")
        diag.add_argument("--html", help="New offline HTML overview with names and paths omitted")
        diag.add_argument("--json", action="store_true")
        diag.set_defaults(func=cmd_health)

    fix = sub.add_parser("repair", help="Preview or save selected plan changes to a new file")
    fix.add_argument("plan")
    fix.add_argument(
        "--from", required=True, dest="recommendations", help="Reviewed JSON report from prescribe"
    )
    fix.add_argument(
        "--approve",
        action="append",
        default=[],
        metavar="ID",
        help="One proposal ID to approve, repeatable",
    )
    fix.add_argument(
        "--apply", action="store_true", help="Save explicitly approved changes after checking the plan"
    )
    fix.add_argument("--out", help="New plan JSON. The original is preserved")
    fix.add_argument("--json", action="store_true")
    fix.set_defaults(func=cmd_health)

    q = sub.add_parser("quota", help="Read limits, serve a local dashboard, or open the desktop widget")
    common(q)
    mode = q.add_mutually_exclusive_group()
    mode.add_argument(
        "--serve", action="store_true", help="Serve dashboard and compact /widget on IPv4 loopback"
    )
    mode.add_argument("--widget", action="store_true", help="Open a small always-on-top Tk widget")
    q.add_argument("--port", type=int, default=0, help="Dashboard port, 0 selects a free port")
    q.add_argument("--demo", action="store_true", help="Synthetic data only, no account queries")
    q.add_argument("--lang", choices=("en", "ko"), default="en")
    q.set_defaults(func=cmd_quota)

    l = sub.add_parser("plan", help="Preview a prompt, or prepare an offline blueprint with --owned")
    common(l)
    add_primary(l)
    l.add_argument("intent")
    l.add_argument("--workspace", default=".")
    l.add_argument("--out", help="Write a new JSON blueprint")
    l.add_argument("--owned", action="append", default=[], help="Exclusive write path, repeatable")
    l.add_argument("--offline", action="store_true", help=argparse.SUPPRESS)
    gear = l.add_mutually_exclusive_group()
    gear.add_argument("--modular", action="store_true")
    gear.add_argument("--ephemeral", action="store_true")
    l.add_argument("--with-scout", action="store_true")
    l.add_argument("--mermaid", action="store_true")
    l.set_defaults(func=cmd_plan)

    c = sub.add_parser("check", help="Check blueprint invariants without running workers")
    common(c, False)
    c.add_argument("plan")
    c.add_argument("--ledger")
    c.set_defaults(func=cmd_check)

    run = sub.add_parser("run", help="Run a prompt, isolated image jobs or a reviewed code blueprint")
    options(run)
    run.add_argument("target", help="A prompt, - for stdin, or a blueprint.json path")
    run.add_argument("--prompt", action="store_true", help="Interpret a prompt ending in .json literally")
    run.add_argument("--workspace", default=".")
    run.add_argument("--run-dir", help="A new results directory outside the workspace")
    run.add_argument("--owned", action="append", default=[], help="Plan a scoped candidate, repeatable")
    run.add_argument("--with-scout", action="store_true")
    run.add_argument("--policy", help="Trusted file containing required checks and scope")
    run.add_argument("--assemble-script", help="Reviewed external llm-assemble script")
    run.add_argument(
        "--allow-external", action="store_true", help="Permit sharing this request with other providers"
    )
    run.add_argument(
        "--dry-run", action="store_true", help="No model calls or changes to the source project"
    )
    run.add_argument("--offline-plan", action="store_true", help=argparse.SUPPRESS)
    run.add_argument("--max-retries", type=int, choices=[0], default=0, help=argparse.SUPPRESS)
    run.set_defaults(func=cmd_run)

    v = sub.add_parser("verify", help="Repeat a candidate check with the original pinned inputs")
    v.add_argument("run_dir")
    v.add_argument("--workspace", default=".")
    v.add_argument("--policy", required=True)
    v.set_defaults(func=cmd_verify, json=True)

    m = sub.add_parser("materialize", help="Explicitly install or promote reusable project modules")
    m.add_argument("plan", nargs="?")
    m.add_argument("--workspace", default=".")
    m.add_argument("--promote", help="skill:name or agent:name")
    m.set_defaults(func=cmd_materialize)
    status = sub.add_parser("status", help="Inspect installed modules")
    status.add_argument("--workspace", default=".")
    status.add_argument("--ledger")
    status.set_defaults(func=cmd_status)
    e = sub.add_parser("evolve", help="Analyze an existing run for proposals")
    common(e, False)
    e.add_argument("run_dir")
    e.add_argument("--apply-to")
    e.add_argument("--out")
    e.set_defaults(func=cmd_evolve)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (
        BlueprintValidationError,
        ValueError,
        RecursionError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        detail = (
            str(exc)
            if isinstance(exc, (BlueprintValidationError, ValueError, OSError))
            else type(exc).__name__
        )
        if getattr(args, "json", False):
            emit({"status": "ESCALATE", "reason": detail})
        else:
            print("ESCALATE · " + detail, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
