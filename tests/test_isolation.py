"""Run the real controller in disposable repositories, with no paid calls."""

import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_candidate

from agent_foundry import candidate, runner
from agent_foundry.planner import plan_from_intent
from agent_foundry.runtime import StopRun, load_settings


class Isolated(unittest.TestCase):
    def setUp(self):
        f = self.fixture = test_candidate.Candidate()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.git("switch", "--quiet", "main")
        self.config = dict(load_settings(primary="codex"), reviewer="carbon")
        self.values = {"default.txt": "3", "cap.txt": "3"}
        self.plan, _ = plan_from_intent(
            "Change independent settings",
            f.repo,
            use_llm=False,
            owned_hints=list(self.values),
            config=self.config,
        )
        f.write(f.policy, json.dumps(f.rules))
        self.options = {
            "script": Path(os.environ.get("ASSEMBLE_FOR_TEST", __file__)).resolve(),
            "location": f.log,
            "allow_external": True,
            "policy": f.policy,
        }
        self.reviewed = []
        self.mistake = None
        self.barrier = threading.Barrier(2, timeout=25)
        self.real = runner._run_subprocess

    def fake(self, cmd, timeout_sec):
        f = self.fixture
        if cmd[2] == "gate":
            if "ASSEMBLE_FOR_TEST" in os.environ:
                return self.real(cmd, timeout_sec)
            builder = Path(cmd[cmd.index("--builder") + 1]) / "report.json"
            critic = Path(cmd[cmd.index("--critic") + 1]) / "report.json"
            files = json.loads(builder.read_text(encoding="utf8"))["applied_files"]
            out = {
                "gate": "pass",
                "builder": {"files": files, "report": str(builder)},
                "critics": [{"report": str(critic), "verdict": "pass", "status": "completed"}],
                "coverage": {rel: "observed" for rel in files},
            }
            return {"returncode": 0, "stdout": json.dumps(out), "stderr": "", "duration_sec": 0}
        self.assertEqual(cmd[2], "run")
        folder = Path(cmd[cmd.index("--output-dir") + 1])
        repo = Path(cmd[cmd.index("--workspace") + 1])
        self.assertTrue(repo.is_relative_to(f.log / "workers"))
        self.assertFalse(candidate.git(repo, "remote"))
        mode = cmd[cmd.index("--mode") + 1]
        detail = {
            "status": "completed",
            "mode": mode,
            "backend": cmd[cmd.index("--backend") + 1],
            "workspace": str(repo),
            "applied_files": [],
            "fallback_used": False,
            "unauthorized_files": [],
            "outside_workspace_writes": [],
            "workspace_residue": False,
        }
        agy = detail["backend"] == "agy"
        self.assertEqual(agy, (self.config["primary"] == "agy") == (mode == "write"))
        detail["model_family"] = "google" if agy else "openai"
        if "--model" in cmd:
            detail["requested_model"] = cmd[cmd.index("--model") + 1]
            detail["observed_model"] = detail["requested_model"]
        if agy:
            self.assertEqual(detail["requested_model"], "carbon-high")
        self.barrier.wait()
        if mode == "write":
            rel = cmd[cmd.index("--owned-path") + 1]
            f.write(repo / rel, self.values[rel])
            f.write(folder / "staged_owned" / rel, self.values[rel])
            if rel == "cap.txt":
                if self.mistake == "extra":
                    f.write(repo / "undeclared.txt", "unexpected")
                elif self.mistake == "staged":
                    f.write(folder / "staged_owned" / rel, "unreviewed")
                elif self.mistake == "source":
                    f.write(f.repo / "new.txt", "concurrent user edit")
                elif self.mistake == "escalate":
                    detail["result_excerpt"] = "ESCALATE: need a decision"
                elif self.mistake == "policy":
                    f.write(f.policy, json.dumps(f.rules) + "\n")
            detail.update(applied_files=[rel], applied_to_workspace=True)
        else:
            if self.mistake == "model":
                detail["observed_model"] = "unapproved-version"
            report = Path(cmd[cmd.index("--critic-of") + 1]) / "report.json"
            rel = json.loads(report.read_text(encoding="utf8"))["applied_files"][0]
            self.assertIn(str(repo / rel), cmd)
            self.reviewed.append({k: (repo / k).read_text() for k in self.values})
            detail.update(
                critic_of=[{"report": str(report.resolve())}],
                structured_output={"verdict": "pass", "checked_files": [rel], "findings": []},
                observed_files=[rel],
            )
        f.write(folder / "report.json", json.dumps(detail))
        return {"returncode": 0, "duration_sec": 0, "stdout": "{}", "stderr": ""}

    def execute(self):
        f = self.fixture
        with (
            patch.object(candidate, "model_ids", return_value=["carbon-high"]),
            patch.object(runner, "_run_subprocess", side_effect=self.fake),
        ):
            result = candidate.controlled_run(self.plan, self.config, f.repo, **self.options)
        self.assertEqual(f.git("rev-parse", "HEAD"), f.base)
        self.assertEqual((f.repo / "default.txt").read_text(), "1")
        self.assertEqual((f.repo / "cap.txt").read_text(), "4")
        self.assertFalse(result["merged"])
        self.assertEqual(json.loads((f.log / "receipt.json").read_text(encoding="utf-8")), result)
        return result

    def reverse_roles(self):
        self.config = load_settings(primary="agy")
        self.config["agy"]["model"] = "carbon-high"
        self.config["reviewer"] = "gpt-test"
        self.plan, _ = plan_from_intent(
            "Change independent settings",
            self.fixture.repo,
            use_llm=False,
            owned_hints=list(self.values),
            config=self.config,
        )

    def test_reverse_roles(self):
        self.reverse_roles()
        self.assertEqual(
            {(a["mode"], a["backend"], a["model"]) for a in self.plan["agents"]},
            {("write", "agy", "carbon-high"), ("read-only", "codex-exec", "gpt-test")},
        )
        receipt = self.execute()
        self.assertEqual(receipt["status"], "CHECKED", receipt)
        self.assertEqual(self.reviewed, [self.values, self.values])

    def test_unapproved_model_for_reversed_critic(self):
        self.reverse_roles()
        self.mistake = "model"
        receipt = self.execute()
        self.assertEqual(receipt["status"], "ESCALATE", receipt)
        self.assertIn("observed model", receipt["reason"])
        self.assertFalse((self.fixture.log / "changes.patch").exists())

    def test_final_tree(self):
        receipt = self.execute()
        self.assertEqual(receipt["status"], "CHECKED", receipt)
        self.assertEqual(self.reviewed, [self.values, self.values])
        self.assertNotEqual(receipt["head"], self.fixture.base)
        f = self.fixture
        self.assertIn(b"diff --git", (f.log / "changes.patch").read_bytes())
        self.assertEqual(receipt, candidate.verify_run(f.log, f.repo, f.policy))
        (f.log / "changes.patch").write_bytes(b"modified")
        with self.assertRaisesRegex(StopRun, "patch changed"):
            candidate.verify_run(f.log, f.repo, f.policy)
        self.assertEqual(f.git("status", "--porcelain"), "")

    def test_branch_moves_after_verification(self):
        self.assertEqual(self.execute()["status"], "CHECKED")
        f = self.fixture
        f.write(f.repo / "other.txt", "user change")
        f.commit()
        with self.assertRaisesRegex(StopRun, "Source branch"):
            candidate.verify_run(f.log, f.repo, f.policy)

    def test_conflict_only_when_combined(self):
        self.values["cap.txt"] = "2"
        receipt = self.execute()
        self.assertEqual(receipt["status"], "ESCALATE")
        self.assertIn("check 1 failed", receipt["reason"])
        self.assertFalse((self.fixture.log / "changes.patch").exists())

    def test_extra_file(self):
        self.mistake = "extra"
        self.assertIn("report", self.execute()["reason"])
        self.assertFalse(self.reviewed)

    def test_changed_policy(self):
        self.mistake = "policy"
        self.assertIn("Policy changed", self.execute()["reason"])

    def test_changed_source(self):
        self.mistake = "source"
        self.assertIn("clean", self.execute()["reason"])
        self.assertEqual((self.fixture.repo / "new.txt").read_text(), "concurrent user edit")

    def test_staged_differs(self):
        self.mistake = "staged"
        self.assertIn("staged", self.execute()["reason"])

    def test_no_retry(self):
        self.mistake = "escalate"
        self.assertEqual(self.execute()["status"], "ESCALATE")
        self.assertFalse(self.reviewed)
        self.assertEqual(len(list((self.fixture.log / "workers").iterdir())), 2)

    def test_external_approval(self):
        self.options["allow_external"] = False
        with self.assertRaisesRegex(StopRun, "allow-external"):
            self.execute()
        self.assertFalse(self.fixture.log.exists())

    def test_policy_required(self):
        self.options["policy"] = None
        with self.assertRaisesRegex(StopRun, "policy"):
            self.execute()

    def test_untrusted_workspace_policy(self):
        self.options["policy"] = self.fixture.repo / "cap.txt"
        with self.assertRaisesRegex(StopRun, "outside"):
            self.execute()

    def test_no_worker_dry_run(self):
        with patch.object(runner, "_run_subprocess", side_effect=AssertionError("Unexpected agent")):
            result = candidate.controlled_run(
                self.plan, self.config, self.fixture.repo, dry=True, location=self.fixture.log
            )
        self.assertEqual(result["status"], "DRY_RUN")
        self.assertFalse((self.fixture.log / "candidate").exists())
