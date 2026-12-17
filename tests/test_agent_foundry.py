"""Unit & integration tests for the streamlined agent-foundry core engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent_foundry.blueprint import load_and_validate_blueprint
from agent_foundry.compiler import materialize_modules
from agent_foundry.doctor_gate import check_plan_ready, inspect_workspace_agents
from agent_foundry.planner import plan_from_intent
from agent_foundry.registry import discover_modules, promote_module
from agent_foundry.runner import execute_plan
from agent_foundry.visualizer import render_plan_mermaid, render_plan_tree

REPO_ROOT = Path(__file__).resolve().parent.parent
BROKEN_PLAN = REPO_ROOT / "examples" / "broken_overlap_plan.json"
PARALLEL_PLAN = REPO_ROOT / "examples" / "parallel_refactor_plan.json"

MOCK_ASSEMBLE_PY = r"""#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

cmd = sys.argv[1]
if cmd == "run":
    p = argparse.ArgumentParser()
    p.add_argument("--backend")
    p.add_argument("--no-sync-env", action="store_true", required=True)
    p.add_argument("--no-fallback", action="store_true", required=True)
    p.add_argument("--billing", choices=["subscription-only"], required=True)
    p.add_argument("--model", default="")
    p.add_argument("--effort", default="high")
    p.add_argument("--mode")
    p.add_argument("--workspace")
    p.add_argument("--prompt-file")
    p.add_argument("--output-dir")
    p.add_argument("--ledger")
    p.add_argument("--timeout", default="300")
    p.add_argument("--max-budget-usd", default=None)
    p.add_argument("--owned-path", action="append", default=[])
    p.add_argument("--context-file", action="append", default=[])
    p.add_argument("--critic-of", default=None)
    p.add_argument("--result-format", default="text")
    args = p.parse_args(sys.argv[2:])

    out = Path(args.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    pkt = Path(args.prompt_file).read_text(encoding="utf-8")
    is_retry = "Critic Findings to Fix" in pkt

    if args.mode == "write":
        ws = Path(args.workspace)
        target = ws / (args.owned_path[0] if args.owned_path else "out.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# fixed\n" if is_retry else "# draft\n", encoding="utf-8")
        rep = {
            "status": "completed",
            "mode": "write",
            "backend": args.backend,
            "model_family": "openai",
            "applied_files": [str(target.relative_to(ws))],
            "cli_returncode": 0,
        }
    else:
        # Critic fails on first builder draft, passes after retry fix
        brep = json.loads((Path(args.critic_of) / "report.json").read_text(encoding="utf-8"))
        bfile = Path(args.workspace) / brep["applied_files"][0]
        fixed = "# fixed" in bfile.read_text(encoding="utf-8")
        rep = {
            "status": "completed",
            "mode": "read-only",
            "backend": args.backend,
            "model_family": "google" if args.backend == "agy" else "anthropic",
            "critic_of": [{"report": str(Path(args.critic_of) / "report.json")}],
            "observed_files": list(brep["applied_files"]),
            "structured_output": {
                "verdict": "pass" if fixed else "fail",
                "summary": "Fixed verified" if fixed else "Needs fix header",
                "findings": [] if fixed else [{
                    "severity": "major",
                    "file": brep["applied_files"][0],
                    "line": 1,
                    "evidence": "draft placeholder found",
                    "fix": "replace with # fixed",
                }],
            },
            "cli_returncode": 0,
        }
    (out / "report.json").write_text(json.dumps(rep), encoding="utf-8")
    with open(args.ledger, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"output_dir": str(out), "status": "completed", "cli_returncode": 0}) + "\n")
    sys.exit(0)

if cmd == "gate":
    p = argparse.ArgumentParser()
    p.add_argument("--builder")
    p.add_argument("--critic")
    p.add_argument("--require-observed-coverage", action="store_true", required=True)
    args = p.parse_args(sys.argv[2:])
    crep = json.loads((Path(args.critic) / "report.json").read_text(encoding="utf-8"))
    verdict = crep["structured_output"]["verdict"]
    print(json.dumps({"gate": verdict}))
    sys.exit(0 if verdict == "pass" else 1)
"""


class TestAgentFoundryCore(unittest.TestCase):
    def test_read_only_dashboard_replaces_legacy_artifacts(self) -> None:
        pkg = REPO_ROOT / "agent_foundry"
        self.assertFalse((pkg / "atlas_renderer.py").exists())
        self.assertFalse((pkg / "nda.py").exists())
        self.assertFalse((pkg / "verify_gate.py").exists())
        self.assertTrue((pkg / "web" / "index.html").is_file())

    def test_broken_plan_blocked_before_spawn(self) -> None:
        plan, _ = load_and_validate_blueprint(BROKEN_PLAN, strict=False)
        audit = check_plan_ready(plan)
        self.assertFalse(audit["gate_passed"])
        self.assertEqual(len(audit["invariants"]["ownership_collisions"]), 1)
        self.assertEqual(len(audit["invariants"]["same_family_critics"]), 1)

        with tempfile.TemporaryDirectory(prefix="af_blk_") as td:
            summary = execute_plan(plan, td, Path(td) / "run", dry_run=True)
            self.assertEqual(summary["status"], "blocked_by_doctor_gate")
            self.assertEqual(summary["executions"], [])

    def test_intent_planner_reuses_library_skills_and_renders_tree(self) -> None:
        with tempfile.TemporaryDirectory(prefix="af_plan_") as td:
            plan, meta = plan_from_intent(
                "계산기 모듈과 테스트를 병렬로 분리 구현하고 교차 리뷰해줘",
                td,
                use_llm=False,
                config={"primary": "codex"},
                owned_hints=["calc.py", "test_calc.py"],
            )
            self.assertEqual(meta["planner_mode"], "offline")
            self.assertEqual(plan["team_pattern"], "fanout-fanin")
            audit = check_plan_ready(plan)
            self.assertTrue(audit["gate_passed"])

            # Verify reusable skills from modules/ library were matched
            skill_ids = {s["id"] for s in plan["skills"]}
            self.assertIn("scoped-builder", skill_ids)
            self.assertIn("cross-critic", skill_ids)

            tree = render_plan_tree(plan, audit)
            self.assertIn("닥터 사전 검문: PASS", tree)
            mermaid = render_plan_mermaid(plan)
            self.assertIn("flowchart LR", mermaid)

    def test_materialize_and_promote_modules(self) -> None:
        plan, _ = load_and_validate_blueprint(PARALLEL_PLAN, strict=True)
        with tempfile.TemporaryDirectory(prefix="af_mat_") as td:
            ws = Path(td) / "ws"
            lib = Path(td) / "lib"
            ws.mkdir()
            lib.mkdir()

            res = materialize_modules(plan, ws, force_modular=True)
            self.assertTrue(res["materialized"])
            self.assertTrue((ws / ".claude" / "harness.module.json").exists())
            self.assertIn("scoped-builder", res["mounted_skills"])

            discovered = discover_modules(ws, lib)
            self.assertGreaterEqual(len(discovered["agents"]), 4)
            inspected = inspect_workspace_agents(ws)
            self.assertEqual(len(inspected), 4)

            promoted = promote_module(ws, "agent", "core-builder", lib)
            self.assertTrue(promoted.exists())

    def test_runner_executes_and_retries_on_critic_failure(self) -> None:
        with tempfile.TemporaryDirectory(prefix="af_run_") as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            mock_asm = Path(td) / "mock_assemble.py"
            mock_asm.write_text(MOCK_ASSEMBLE_PY, encoding="utf-8")

            plan, _ = plan_from_intent(
                "calc.py 모듈 작성 및 교차 검증",
                ws,
                use_llm=False,
                config={"primary": "codex"},
                gear="ephemeral",
                owned_hints=["calc.py"],
            )
            summary = execute_plan(
                plan,
                ws,
                Path(td) / "run_out",
                dry_run=False,
                max_retries=1,
                assemble_script=mock_asm,
            )
            self.assertEqual(summary["status"], "passed")
            self.assertEqual(len(summary["gates"]), 1)
            self.assertTrue(summary["gates"][0]["passed"])
            # Attempt 1 failed critic -> automatic builder retry + critic re-check -> Attempt 2 passed!
            self.assertEqual(summary["gates"][0]["attempts"], 2)
            self.assertIn("# fixed", (ws / "calc.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
