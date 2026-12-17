"""Offline checks using synthetic Git repositories. No model calls."""

import json
import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent_foundry import verify_candidate as vc


class Candidate(unittest.TestCase):
    def git(self, *args):
        return (
            sp.run(
                [
                    "git",
                    "-c",
                    "core.autocrlf=false",
                    "-c",
                    "commit.gpgsign=false",
                    "-c",
                    "core.hooksPath=" + str(self.base_dir / "empty"),
                    "-c",
                    "user.email=test@example.invalid",
                    "-c",
                    "user.name=Fixture",
                    *args,
                ],
                cwd=self.repo,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
        )

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf8"))

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base_dir = Path(temp.name).resolve()
        self.repo = self.base_dir / "후보"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "core.autocrlf", "false")
        self.write(self.repo / "default.txt", "1")
        self.write(self.repo / "cap.txt", "4")
        self.write(self.repo / ".gitattributes", "cap.txt export-ignore\n")
        self.base = self.commit()
        self.git("switch", "-q", "-c", "candidate")
        self.log = self.base_dir / "run"
        self.summary = self.log / "run_summary.json"
        self.policy = self.base_dir / "checks.json"
        self.test = [
            sys.executable,
            "-I",
            "-c",
            "from pathlib import Path as P;import sys;sys.exit(int(P('default.txt').read_text())>int(P('cap.txt').read_text()))",
        ]
        self.args = SimpleNamespace(
            repo=self.repo,
            target="main",
            base=self.base,
            branch="candidate",
            summary=self.summary,
            policy=self.policy,
            head=None,
        )
        self.run_info = {
            "status": "passed",
            "trace_id": "0" * 32,
            "workspace": str(self.repo),
            "run_dir": str(self.log),
            "executions": [],
            "gates": [],
        }
        self.rules = {"scope": ["default.txt", "cap.txt"], "checks": [self.test]}

    def files(self, **changes):
        for i, (name, value) in enumerate(changes.items()):
            builder, critic = "writer-" + str(i), "critic-" + str(i)
            folder = self.log / "runs" / builder
            reviewer = self.log / "runs" / critic
            if value is None:
                (self.repo / name).unlink()
            else:
                self.write(self.repo / name, value)
                self.write(folder / "staged_owned" / name, value)
            self.write(folder / "report.json", "{}")
            self.write(reviewer / "report.json", "{}")
            for aid, family, mode, applied in [
                (builder, "openai", "write", [name]),
                (critic, "google", "read-only", []),
            ]:
                self.run_info["executions"].append(
                    {
                        "agent_id": aid,
                        "mode": mode,
                        "status": "completed",
                        "attempt": 0,
                        "output_dir": str(self.log / "runs" / aid),
                        "returncode": 0,
                        "applied_files": applied,
                        "family": family,
                    }
                )
            output = {
                "gate": "pass",
                "builder": {"files": [name], "report": str(folder / "report.json")},
                "critics": [
                    {"report": str(reviewer / "report.json"), "verdict": "pass", "status": "completed"}
                ],
                "coverage": {name: "observed"},
            }
            self.run_info["gates"].append(
                {
                    "builder": builder,
                    "critic": critic,
                    "passed": True,
                    "detail": {"returncode": 0, "output": output},
                }
            )
        self.args.head = self.commit()

    def save(self):
        self.write(self.summary, json.dumps(self.run_info))
        self.write(self.policy, json.dumps(self.rules))

    def verify(self):
        self.save()
        result = vc.verify(self.args)
        self.assertFalse(result["merged"])
        self.assertEqual(result["status"], "CHECKED")
        self.assertEqual(self.git("rev-parse", "main"), self.base)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.args.head)
        self.assertEqual(self.git("status", "--porcelain"), "")
        return result

    def reject(self, msg):
        with self.assertRaisesRegex(ValueError, msg):
            self.verify()

    def test_first_passes(self):
        self.files(**{"default.txt": "3"})
        self.verify()

    def test_second_passes(self):
        self.files(**{"cap.txt": "2"})
        self.verify()

    def test_combined_passes(self):
        self.files(**{"default.txt": "3", "cap.txt": "3"})
        self.assertEqual(self.verify()["checks"], 1)

    def test_combined_fails(self):
        self.files(**{"default.txt": "3", "cap.txt": "2"})
        self.reject("check 1 failed")
        self.assertEqual(self.git("rev-parse", "main"), self.base)

    def test_no_check(self):
        self.files(**{"cap.txt": "2"})
        self.rules["checks"] = []
        self.reject("required checks")

    def test_first_failure_stops(self):
        self.files(**{"cap.txt": "2"})
        marker = self.base_dir / "must-not-exist"
        self.rules["checks"] = [
            [sys.executable, "-I", "-c", "import sys;sys.exit(2)"],
            [sys.executable, "-I", "-c", f"open({str(marker)!r},'w').close()"],
        ]
        self.reject("check 1 failed")
        self.assertFalse(marker.exists())

    def test_scope(self):
        self.files(**{"extra.txt": "5"})
        self.reject("out of scope")

    def test_unreviewed(self):
        self.files(**{"cap.txt": "2"})
        self.write(self.repo / "default.txt", "3")
        self.args.head = self.commit()
        self.reject("unreviewed")

    def test_edited_after_review(self):
        self.files(**{"cap.txt": "2"})
        self.write(self.repo / "cap.txt", "3")
        self.args.head = self.commit()
        self.reject("candidate differs")

    def test_self_report(self):
        self.files(**{"cap.txt": "2"})
        self.run_info["gates"][0]["detail"]["output"]["coverage"]["cap.txt"] = "self_reported"
        self.reject("missing review evidence")

    def test_no_gate(self):
        self.files(**{"cap.txt": "2"})
        self.run_info["gates"] = []
        self.reject("missing review")

    def test_dry_run(self):
        self.files(**{"cap.txt": "2"})
        self.run_info["status"] = "dry-run"
        self.reject("wrong run")

    def test_different_repo(self):
        self.files(**{"cap.txt": "2"})
        self.run_info["workspace"] = str(self.base_dir)
        self.reject("wrong run")

    def test_dirty(self):
        self.files(**{"cap.txt": "2"})
        self.write(self.repo / "local.txt", "uncommitted")
        self.reject("dirty")

    def test_base_moves(self):
        self.files(**{"cap.txt": "2"})
        self.git("branch", "-f", "main", "HEAD")
        self.reject("branch moved")

    def test_change_during_test(self):
        self.files(**{"cap.txt": "2"})
        self.rules["checks"] = [
            [
                sys.executable,
                "-I",
                "-c",
                f"from pathlib import Path; Path({str(self.policy)!r}).write_text('changed')",
            ]
        ]
        self.reject("input changed")

    def test_no_shell(self):
        self.files(**{"cap.txt": "2"})
        self.rules["checks"] = ["false || true"]
        self.reject("argv lists")

    def test_unsafe_paths(self):
        for path in [
            "abc/../../x",
            "C:/x",
            "lib/.env.prod",
            ".git/hooks",
            "/bad",
            "aux.bin",
            "a\\b",
            "a:b",
        ]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                vc.safe_rel(path)

    def test_cli(self):
        self.files(**{"cap.txt": "2"})
        self.save()
        args = [sys.executable, "-X", "utf8", str(Path(vc.__file__).resolve())]
        for k, v in vars(self.args).items():
            args.extend(["--" + k, str(v)])
        for sha, code, status in [(self.args.head, 0, "CHECKED"), (self.base, 1, "ESCALATE")]:
            args[args.index("--head") + 1] = sha
            res = sp.run(args, capture_output=True, timeout=30, encoding="utf-8", check=False)
            self.assertEqual(res.returncode, code, res)
            self.assertEqual(json.loads(res.stdout)["status"], status)


if __name__ == "__main__":
    unittest.main(verbosity=2)
