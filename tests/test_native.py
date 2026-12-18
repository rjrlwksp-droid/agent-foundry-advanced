"""Offline checks for scheduling contracts and the optional external review gate."""

import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry import runner
from agent_foundry.assembler_bridge import compile_assembly_plan, paths_overlap
from agent_foundry.blueprint import normalize_blueprint
from agent_foundry.cli import _resolve_plan_input, build_parser
from agent_foundry.doctor_gate import check_plan_ready
from agent_foundry.planner import _offline_decompose, configured_backends
from agent_foundry.registry import discover_modules

EXE = os.environ.get("ASSEMBLE_FOR_TEST")
real_process = runner._run_subprocess


class Native(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.demo = Path(root.name).resolve() / "demo"
        self.demo.mkdir()
        self.out = self.demo.parent / "out"
        profiles = configured_backends({"primary": "codex", "reviewer": "carbon"})
        plan = _offline_decompose(
            "Change one independent file",
            self.demo,
            discover_modules(self.demo),
            profiles,
            gear="ephemeral",
            owned_hints=["src/api"],
            include_scout=False,
        )
        self.plan, errors = normalize_blueprint(plan)
        self.assertFalse(errors)
        self.writer, self.critic = self.plan["agents"]
        self.gate, self.code = '{"gate":"pass"}', 0
        self.calls = []
        self.overrides = {}
        self.with_report, self.observe, self.use_real_gate = True, True, False

    def simulate(self, cmd, timeout_sec):
        self.calls.append(cmd)
        if cmd[2] == "gate":
            if self.use_real_gate:
                self.assertEqual(Path(cmd[1]), Path(EXE))
                return real_process(cmd, timeout_sec)
            return {"returncode": self.code, "duration_sec": 0, "stdout": self.gate, "stderr": ""}
        self.assertEqual(cmd[2], "run")
        folder = Path(cmd[cmd.index("--output-dir") + 1])
        mode = cmd[cmd.index("--mode") + 1]
        if self.with_report:
            family = self.writer["family"] if mode == "write" else self.critic["family"]
            rep = {
                "status": "completed",
                "mode": mode,
                "workspace": str(self.demo),
                "applied_files": [],
                "model_family": family,
                "fallback_used": False,
                "unauthorized_files": [],
                "outside_workspace_writes": [],
                "workspace_residue": False,
            }
            if mode == "write":
                rep.update(applied_files=["src/api/a.py"])
                rep.update(self.overrides)
            elif "--critic-of" in cmd:
                b = Path(cmd[cmd.index("--critic-of") + 1]) / "report.json"
                rep.update(
                    model_family="google",
                    critic_of=[{"report": str(b.resolve())}],
                    structured_output={
                        "verdict": "pass",
                        "checked_files": ["src/api/a.py"],
                        "findings": [],
                    },
                    observed_files=["src/api/a.py"] if self.observe else [],
                )
                if getattr(self, "review_error", None):
                    rep["structured_output"] = {
                        "verdict": "fail",
                        "findings": [{"severity": "major", "evidence": self.review_error}],
                    }
            (folder / "report.json").write_text(json.dumps(rep), encoding="utf-8")
        return {"returncode": 0, "duration_sec": 0, "stdout": "{}", "stderr": ""}

    def execute(self, **kwargs):
        if EXE:
            kwargs["assemble_script"] = Path(EXE)
        with patch.object(runner, "_run_subprocess", side_effect=self.simulate):
            return runner.execute_plan(self.plan, self.demo, self.out, **kwargs)

    def blocked(self):
        self.assertFalse(check_plan_ready(self.plan)["gate_passed"])
        self.assertEqual(self.execute()["status"], "blocked_by_doctor_gate")
        self.assertEqual(self.calls, [])

    def test_positive(self):
        r = self.execute()
        self.assertEqual((r["status"], len(r["gates"])), ("passed", 1))
        self.assertEqual([c[2] for c in self.calls], ["run", "run", "gate"])
        for c in self.calls[:2]:
            for opt in ["--no-sync-env", "--no-fallback", "--billing", "subscription-only"]:
                self.assertIn(opt, c)
        self.assertIn("--require-observed-coverage", self.calls[-1])
        self.assertNotIn("|| true", " ".join(self.writer["verification_commands"]))

    def test_readonly(self):
        self.plan["stages"] = self.plan["stages"][1:]
        self.plan["agents"] = [self.critic]
        self.critic["critic_of"] = None
        self.assertEqual(self.execute()["status"], "passed")
        self.assertEqual(len(self.calls), 1)

    def test_dry_is_distinct(self):
        self.assertEqual(self.execute(dry_run=True)["status"], "dry-run")
        self.assertEqual(self.calls, [])

    def test_cli_default(self):
        self.assertEqual(build_parser().parse_args(["run", "demo.json"]).max_retries, 0)

    def test_no_plan_is_not_a_prompt(self):
        with self.assertRaises(FileNotFoundError):
            _resolve_plan_input(
                str(self.demo / "missing.json"),
                self.demo,
                offline=False,
                gear="ephemeral",
                owned_hints=[],
                include_scout=False,
            )

    def test_missing_stage(self):
        self.plan["stages"].pop()
        self.blocked()

    def test_duplicate_stage(self):
        self.plan["stages"].append(copy.deepcopy(self.plan["stages"][1]))
        self.blocked()

    def test_reverse(self):
        self.plan["stages"].reverse()
        self.blocked()

    def test_simultaneous_critic(self):
        self.plan["stages"][0]["agent_ids"].append(self.critic["id"])
        self.plan["stages"].pop()
        self.blocked()

    def test_same_family(self):
        self.critic["family"] = self.writer["family"]
        self.blocked()

    def test_scope(self):
        for path in ["../src", ".", ".git/HEAD", "C:/test", "/tmp", r"\\host\path", "src/../x", "x."]:
            with self.subTest(path=path):
                self.writer["owned_paths"] = [path]
                self.assertFalse(check_plan_ready(self.plan)["gate_passed"])

    def test_paths(self):
        self.assertTrue(paths_overlap("Src\\API", "./src/api/file.py"))
        self.assertTrue(paths_overlap("café", "cafe\u0301/README"))
        self.assertFalse(paths_overlap("src/API", "src/api2"))

    def test_malformed(self):
        for n, g in enumerate(
            ["", "other", "{}", "[]", "null", "true", '{"gate":true}', '{"gate":"skip"}']
        ):
            with self.subTest(output=g):
                self.out = self.demo.parent / str(n)
                self.calls.clear()
                self.gate = g
                self.assertEqual(self.execute(max_retries=1)["status"], "failed")
                self.assertEqual(len(self.calls), 3)

    def test_bad_exit(self):
        self.code = 1
        self.assertEqual(self.execute()["status"], "failed")

    def test_no_retry(self):
        self.gate, self.code = '{"gate":"fail"}', 1
        self.assertEqual(self.execute()["status"], "failed")
        self.assertEqual(len(self.calls), 3)

    def test_known_crash_stops_before_retry(self):
        self.gate, self.code, self.review_error = '{"gate":"fail"}', 1, "process stopped with SIGSEGV"
        result = self.execute(max_retries=1)
        self.assertEqual(result["gates"][0]["retry_stopped"], "environment_crash")
        self.assertEqual(len(self.calls), 3)

    def test_empty_failure_evidence_is_not_a_retry_instruction(self):
        report = self.demo / "report.json"
        report.write_text(json.dumps({"structured_output": {"verdict": "fail", "findings": []}}))
        self.assertEqual(runner._retry_blocker(self.demo, {}), "missing_failure_evidence")

    def test_repeated_unchanged_output_stops_before_another_critic(self):
        self.gate, self.code, self.review_error = '{"gate":"fail"}', 1, "unchanged mismatch"
        output = self.demo / "src/api/a.py"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("same contents", encoding="utf8")
        result = self.execute(max_retries=1)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["gates"][0]["retry_stopped"], "no_progress")
        self.assertEqual(len(self.calls), 4)

    def test_no_report(self):
        self.with_report = False
        self.assertEqual(self.execute()["status"], "failed")
        self.assertEqual(len(self.calls), 1)

    def test_bad_reports(self):
        for n, change in enumerate(
            [
                {"status": "skipped"},
                {"status": "timeout"},
                {"mode": "read-only"},
                {"fallback_used": True},
                {"unauthorized_files": [".env"]},
                {"model_family": "google"},
                {"outside_workspace_writes": ["other"]},
                {"workspace_residue": True},
                {"result_excerpt": "  ESCALATE missing evidence"},
            ]
        ):
            with self.subTest(change=change):
                self.out = self.demo.parent / str(n)
                self.calls.clear()
                self.overrides = change
                self.assertEqual(self.execute(max_retries=1)["status"], "failed")
                self.assertEqual(len(self.calls), 1)

    def test_stale_dir(self):
        self.execute()
        self.calls.clear()
        with self.assertRaises(FileExistsError):
            self.execute()
        self.assertFalse(self.calls)

    def test_manifest(self):
        r = compile_assembly_plan(self.plan, self.out)
        body = Path(r["run_script"]).read_text(encoding="utf-8")
        for opt in [
            "--no-sync-env",
            "--no-fallback",
            "--billing subscription-only",
            "--require-observed-coverage",
        ]:
            self.assertIn(opt, body)

    @unittest.skipUnless(EXE, "set ASSEMBLE_FOR_TEST to the reviewed llm-assemble script")
    def test_actual_gate_observed(self):
        self.use_real_gate = True
        r = self.execute()
        self.assertEqual(r["status"], "passed", r["gates"])
        self.assertEqual(r["gates"][0]["detail"]["output"]["coverage"], {"src/api/a.py": "observed"})

    @unittest.skipUnless(EXE, "set ASSEMBLE_FOR_TEST to the reviewed llm-assemble script")
    def test_actual_gate_claim_only(self):
        self.use_real_gate, self.observe = True, False
        r = self.execute()
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["gates"][0]["detail"]["output"]["coverage"], {"src/api/a.py": "self_reported"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
