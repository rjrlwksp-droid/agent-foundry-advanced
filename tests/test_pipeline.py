"""Real planner, scheduler, review gate, Git and final check, with in-memory worker substitutes."""

import json
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_candidate

from agent_foundry import runner
from agent_foundry.blueprint import normalize_blueprint
from agent_foundry.planner import DEFAULT_BACKEND_PROFILES, _offline_decompose
from agent_foundry.registry import discover_modules


@unittest.skipUnless(os.environ.get("ASSEMBLE_FOR_TEST"), "optional llm-assemble integration")
class Pipeline(unittest.TestCase):
    def exercise(self, cap):
        fixture = test_candidate.Candidate()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        repo, log = fixture.repo, fixture.log
        values = {"default.txt": "3", "cap.txt": str(cap)}
        profiles = [p.copy() for p in DEFAULT_BACKEND_PROFILES if p["backend"] in ("codex-exec", "agy")]
        raw = _offline_decompose(
            "Change independent settings",
            repo,
            discover_modules(repo),
            profiles,
            gear="ephemeral",
            owned_hints=list(values),
            include_scout=False,
        )
        plan, errors = normalize_blueprint(raw)
        self.assertFalse(errors)
        real = runner._run_subprocess
        rendezvous = threading.Barrier(2, timeout=10)

        def simulate(cmd, timeout_sec):
            if cmd[2] == "gate":
                self.assertEqual(Path(cmd[1]).resolve(), Path(os.environ["ASSEMBLE_FOR_TEST"]).resolve())
                return real(cmd, timeout_sec)
            self.assertEqual(cmd[2], "run")
            mode = cmd[cmd.index("--mode") + 1]
            folder = Path(cmd[cmd.index("--output-dir") + 1])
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
            rendezvous.wait()
            if mode == "write":
                rel = cmd[cmd.index("--owned-path") + 1]
                fixture.write(repo / rel, values[rel])
                fixture.write(folder / "staged_owned" / rel, values[rel])
                detail.update(model_family="openai", applied_files=[rel], applied_to_workspace=True)
            else:
                b = Path(cmd[cmd.index("--critic-of") + 1]) / "report.json"
                rel = json.loads(b.read_text(encoding="utf8"))["applied_files"][0]
                self.assertIn(str(repo / rel), cmd)
                detail.update(
                    model_family="google",
                    critic_of=[{"report": str(b.resolve())}],
                    structured_output={"verdict": "pass", "checked_files": [rel], "findings": []},
                    observed_files=[rel],
                )
            fixture.write(folder / "report.json", json.dumps(detail))
            return {"returncode": 0, "duration_sec": 0, "stdout": "{}", "stderr": ""}

        with patch.object(runner, "_run_subprocess", side_effect=simulate):
            res = runner.execute_plan(
                plan, repo, log, assemble_script=Path(os.environ["ASSEMBLE_FOR_TEST"])
            )
        self.assertEqual(res["status"], "passed", res["gates"])
        self.assertEqual(len(res["gates"]), 2)
        fixture.args.head = fixture.commit()
        fixture.write(fixture.policy, json.dumps(fixture.rules))
        return fixture

    def test_compatible(self):
        f = self.exercise(3)
        receipt = test_candidate.vc.verify(f.args)
        self.assertEqual(receipt["status"], "CHECKED")
        self.assertEqual(f.git("rev-parse", "main"), f.base)

    def test_incompatible(self):
        f = self.exercise(2)
        with self.assertRaisesRegex(ValueError, "check 1 failed"):
            test_candidate.vc.verify(f.args)
        self.assertEqual(f.git("rev-parse", "main"), f.base)


if __name__ == "__main__":
    if not os.environ.get("ASSEMBLE_FOR_TEST"):
        sys.exit("Set ASSEMBLE_FOR_TEST to the reviewed llm-assemble script.")
    unittest.main(verbosity=2)
