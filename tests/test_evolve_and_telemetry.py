from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_foundry.cli import main
from agent_foundry.evolve import (
    analyze_run_for_evolution,
    apply_evolution_to_plan,
    render_evolution_md,
)
from agent_foundry.planner import plan_from_intent
from agent_foundry.runner import execute_plan
from agent_foundry.telemetry import new_trace_id, record_audit_event

REPO_ROOT = Path(__file__).resolve().parent.parent
MOCK_ASSEMBLE = r"""import json, sys
from pathlib import Path
cmd = sys.argv[1]
if cmd == "run":
    args = sys.argv
    out = Path(args[args.index("--output-dir") + 1]); out.mkdir(parents=True, exist_ok=True)
    ws = Path(args[args.index("--workspace") + 1]); owned = args[args.index("--owned-path") + 1]
    target = ws / owned; target.parent.mkdir(parents=True, exist_ok=True); target.write_text("ok")
    (out / "report.json").write_text(json.dumps({"status":"completed", "applied_files":[owned]}))
    Path(args[args.index("--ledger") + 1]).open("a").write("{}\\n")
    raise SystemExit(0)
if cmd == "gate":
    print(json.dumps({"gate":"pass"})); raise SystemExit(0)
"""


class TestEvolveAndTelemetry(unittest.TestCase):
    def test_caller_cannot_replace_the_assigned_trace_with_event_fields(self):
        trace = new_trace_id()
        other = new_trace_id()
        self.assertNotEqual(trace, other)
        self.assertRegex(trace, r"^[a-f0-9]{32}$")
        row = record_audit_event(None, trace, "check", timestamp="not-a-real-time", attempt=0)
        self.assertEqual((row["trace_id"], row["event"], row["attempt"]), (trace, "check", 0))
        self.assertNotEqual(row["timestamp"], "not-a-real-time")

    def test_runner_writes_trace_id_and_audit_log(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = root / "workspace"
            ws.mkdir()
            mock = root / "assemble.py"
            mock.write_text(MOCK_ASSEMBLE, encoding="utf-8")
            plan, _ = plan_from_intent(
                "one file implementation",
                ws,
                use_llm=False,
                gear="ephemeral",
                owned_hints=["result.txt"],
                config={"primary": "codex"},
            )
            summary = execute_plan(plan, ws, root / "run", assemble_script=mock)
            self.assertTrue(summary["trace_id"])
            audit_path = root / "run" / "audit.log"
            records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            self.assertGreaterEqual(len(records), 3)
            self.assertTrue(all(record["trace_id"] == summary["trace_id"] for record in records))
            self.assertEqual(records[0]["event"], "run_started")

    def test_analyze_apply_render_and_corrupt_reports(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "runs" / "critic").mkdir(parents=True)
            (root / "runs" / "critic_retry1").mkdir(parents=True)
            summary = {
                "status": "failed",
                "trace_id": "trace-1",
                "executions": [{"attempt": 0}, {"attempt": 1}],
                "gates": [{"builder": "builder", "critic": "critic", "attempts": 2, "passed": False}],
            }
            (root / "run_summary.json").write_text(json.dumps(summary), encoding="utf-8")
            finding = {
                "severity": "major",
                "category": "verification",
                "file": "src.py",
                "evidence": "missing boundary check",
                "fix": "add boundary test",
            }
            for folder in ("critic", "critic_retry1"):
                (root / "runs" / folder / "report.json").write_text(
                    json.dumps({"structured_output": {"findings": [finding]}}), encoding="utf-8"
                )
            (root / "runs" / "broken").mkdir()
            (root / "runs" / "broken" / "report.json").write_text("{broken", encoding="utf-8")

            report = analyze_run_for_evolution(root)
            self.assertEqual(report["retry_count"], 1)
            self.assertEqual(report["finding_count"], 2)
            self.assertEqual(report["severity_counts"], {"major": 2})
            self.assertEqual(report["category_counts"], {"verification": 2})
            self.assertEqual(len(report["failed_gates"]), 1)
            self.assertEqual(len(report["proposals"]), 1)
            markdown = render_evolution_md(report)
            self.assertIn("실행 진화 회고", markdown)
            self.assertIn("missing boundary check", markdown)

            plan_path = root / "plan.json"
            plan_path.write_text('{"name":"example"}', encoding="utf-8")
            self.assertEqual(apply_evolution_to_plan(plan_path, report["proposals"]), 1)
            self.assertEqual(apply_evolution_to_plan(plan_path, report["proposals"]), 0)
            saved = json.loads(plan_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["evolution_history"]), 1)
            self.assertIn("date", saved["evolution_history"][0])

    def test_cli_success_json_markdown_and_missing_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            run = root / "run"
            (run / "runs" / "critic-a").mkdir(parents=True)
            (run / "runs" / "critic-b").mkdir(parents=True)
            (run / "run_summary.json").write_text(
                json.dumps({"status": "passed", "executions": [], "gates": []}), encoding="utf-8"
            )
            repeated = {
                "severity": "major",
                "category": "verification",
                "file": "src.py",
                "evidence": "boundary check missing",
            }
            for folder in ("critic-a", "critic-b"):
                (run / "runs" / folder / "report.json").write_text(
                    json.dumps({"structured_output": {"findings": [repeated]}}), encoding="utf-8"
                )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(main(["evolve", str(run), "--json"]), 0)
            self.assertEqual(json.loads(out.getvalue())["status"], "passed")
            with contextlib.redirect_stdout(out := io.StringIO()):
                self.assertEqual(main(["evolve", str(run)]), 0)
            self.assertIn("실행 진화 회고", out.getvalue())
            plan_path = root / "plan.json"
            plan_path.write_text("{}", encoding="utf-8")
            report_path = root / "evolution.json"
            self.assertEqual(
                main(
                    ["evolve", str(run), "--apply-to", str(plan_path), "--out", str(report_path), "--json"]
                ),
                0,
            )
            applied = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(applied["applied_proposals"], 1)
            self.assertEqual(len(json.loads(plan_path.read_text(encoding="utf-8"))["evolution_history"]), 1)
            error = io.StringIO()
            with contextlib.redirect_stderr(error):
                self.assertEqual(main(["evolve", str(root / "absent")]), 2)
            self.assertIn("실행 폴더가 없습니다", error.getvalue())
            (root / "empty").mkdir()
            with contextlib.redirect_stderr(error := io.StringIO()):
                self.assertEqual(main(["evolve", str(root / "empty")]), 2)
            self.assertIn("run_summary.json이 없습니다", error.getvalue())


if __name__ == "__main__":
    unittest.main()
