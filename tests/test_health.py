"""Offline project inspection, approval and revalidation, with no installed AI tools."""

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry import cli, health, health_report, inspection, providers
from agent_foundry.blueprint import load_and_validate_blueprint
from agent_foundry.doctor_gate import check_plan_ready
from agent_foundry.runtime import StopRun

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def run(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main([*map(str, args), "--json"])
    return rc, json.loads(buf.getvalue())


class Health(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "workspace"
        self.repo.mkdir()
        self.plan = self.repo / "blueprints" / "team.json"
        self.plan.parent.mkdir()
        self.report = self.root / "suggestions.json"
        self.output = self.root / "new-plan.json"
        self.raw = json.loads((EXAMPLES / "parallel_refactor_plan.json").read_bytes())
        self.worker = self.raw["agents"][0]
        self.save()

    def save(self):
        self.plan.write_text(json.dumps(self.raw, ensure_ascii=False), encoding="utf8")
        return self.plan.read_bytes()

    def prescribe(self):
        self.save()
        _, result = run("prescribe", self.plan, "--out", self.report)
        self.assertEqual(result, json.loads(self.report.read_bytes()))
        return result["plans"][0]["proposals"]

    def test_no_provider_or_project_code_execution(self):
        (self.repo / "payload.py").write_text("raise AssertionError('do not import')")
        with (
            patch("subprocess.run", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            code, data = run("audit", self.repo)
        self.assertEqual(code, 0)
        self.assertEqual(data["plans"][0]["design"], 80)
        self.assertEqual(data["plans"][0]["runtime"], 0)
        self.assertEqual(data["project"]["modules"][0]["link"], "unconfirmed")
        self.assertNotIn("payload.py", health_report.overview(data))

    def test_direct_imports_alias_relative_and_src(self):
        for name, content in {
            "src/lib/core.py": "VALUE=1",
            "src/lib/other.py": "VALUE=2",
            "src/lib/third.py": "VALUE=3",
            "src/lib/tests/test_integration.py": "from .. import core\nfrom lib.other import VALUE as X\nimport lib.third as Y\n",
            "tests/test_filename_only.py": "# import lib.filename_only\n",
            "src/lib/filename_only.py": "raise RuntimeError",
            "tests/test_bad.py": "not valid :(",
        }.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf8")
        _, result = inspection.scan(self.repo)
        rows = {r["file"]: r["link"] for r in result["modules"]}
        self.assertEqual([rows[f"src/lib/{m}.py"] for m in ("core", "other", "third")], ["referenced"] * 3)
        self.assertEqual(rows["src/lib/filename_only.py"], "unconfirmed")
        self.assertEqual(result["skipped"], ["tests/test_bad.py"])

    def test_real_integration_links(self):
        _, report = inspection.scan(EXAMPLES.parent)
        refs = {x["file"]: x["test_imports"] for x in report["modules"]}
        for mod in ("planner", "runner", "blueprint", "assembler_bridge"):
            self.assertTrue(refs["agent_foundry/" + mod + ".py"])

    def test_no_home_or_session_scans(self):
        with patch.object(Path, "home", return_value=self.repo), self.assertRaises(StopRun):
            inspection.scan(self.repo)
        d = self.repo / ".codex" / "sessions"
        d.mkdir(parents=True)
        (d / "test_secret.py").write_text("invalid Python")
        (d / "conversation.jsonl").write_text("not an input")
        result = health.diagnose(self.repo)
        self.assertNotIn("sessions", json.dumps(result))

    def test_korean_role_contract_and_test_evidence_are_recognized(self):
        agent = self.repo / "agents" / "review.md"
        agent.parent.mkdir()
        agent.write_text("역할과 입력 계약을 정한다. 작업 원칙과 테스트 결과를 보고한다.", encoding="utf8")
        self.assertEqual(health.diagnose(self.repo)["project"]["specifications"][0]["missing"], [])

    def test_secret_is_never_echoed_in_findings(self):
        marker = "sk-" + "A" * 36
        self.worker["summary"] = marker
        self.save()
        data = health.diagnose(self.repo)
        self.assertEqual(data["status"], "BLOCKED")
        self.assertIn("secret_hygiene", str(data))
        self.assertNotIn(marker, json.dumps(data))
        self.assertNotIn(marker, health_report.overview(data))

    def test_redacted_overview_omits_paths_and_ids(self):
        html = self.root / "summary.html"
        marker = self.repo / "agents" / "private-role.md"
        marker.parent.mkdir()
        marker.write_text("# Private <script>alert(1)</script>")
        code, s = run("audit", self.repo, "--html", html)
        self.assertEqual(code, 0)
        self.assertEqual(s["status"], "REVIEW")
        content = html.read_text(encoding="utf8")
        for secret in (
            "private-role",
            "team.json",
            self.worker["id"],
            "alert(1)",
            str(self.root),
            "<script",
        ):
            self.assertNotIn(secret, content)
        self.assertIn("Content-Security-Policy", content)

    def test_unknown_fields_cannot_smuggle_credentials_into_a_new_copy(self):
        token = "ghp_" + "b" * 28
        self.raw["other"] = {"note": token}
        del self.worker["bounds"]["timeout_sec"]
        self.assertEqual(self.prescribe(), [])
        self.assertNotIn(token, self.report.read_text(encoding="utf8"))
        self.assertIn("secret_hygiene", self.report.read_text(encoding="utf8"))
        with self.assertRaises(StopRun):
            health.repair(self.plan, self.report)

    def test_notes_without_completed_runs_do_not_unlock_operation(self):
        self.raw["evolution_history"] = [{"target": "all", "feedback": "looks good"}]
        self.save()
        result = health.diagnose(self.plan)["plans"][0]
        self.assertEqual(result["runtime"], 0)
        self.assertTrue(all(a["provisional"] for a in result["agents"]))

    def test_incompatible_explicit_model_raises_a_finding(self):
        self.worker["model"] = "gemini-test"
        self.save()
        result = health.diagnose(self.plan)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertIn("identity", [f["rule"] for f in result["findings"]])
        self.assertEqual(run("check", self.plan)[0], 1)

    def test_shared_goal_is_checked_before_execution(self):
        self.raw["goal"] = "sk-" + "x" * 32
        self.save()
        code, result = run("check", self.plan)
        self.assertEqual((code, result["plan_blockers"]), (1, ["secret_hygiene"]))
        self.assertEqual(run("audit", self.plan)[0], 1)
        code, output = run("run", self.plan, "--dry-run", "--run-dir", self.root / "blocked")
        self.assertEqual((code, output["status"]), (2, "ESCALATE"))
        self.assertFalse((self.root / "blocked").exists())

    def test_informational_items_are_visible_in_the_overview(self):
        (self.repo / "app.py").write_text("print('demo')")
        report = health.diagnose(self.repo)
        self.assertEqual(report["status"], "REVIEW")
        html = health_report.overview(report)
        self.assertIn("Items to review</span><b>1", html)
        self.assertIn("Module with no direct test import", html)

    def test_preflight_for_one_tool_leaves_the_peer_untouched(self):
        with (
            patch.object(providers, "cli", return_value=["selected-tool"]) as probe,
            patch.object(providers, "model_ids", side_effect=AssertionError("unselected peer")),
            patch.object(providers, "invoke", return_value=(0, "tool 0.1.0", "")),
        ):
            rc, result = run("doctor", "--primary", "codex")
        self.assertEqual(rc, 0)
        self.assertNotIn("agy", result)
        self.assertEqual({c.args[0] for c in probe.call_args_list}, {"codex"})

    def test_bad_json_and_malformed_types_are_not_ready(self):
        for s in (
            "null",
            '{"agents":[],"agents":[]}',
            "[]",
            "{broken",
            '{"agents":[{"verification_commands":null}]}',
            '{"foo":1e99999}',
        ):
            self.plan.write_text(s)
            code, a = run("audit", self.plan)
            self.assertEqual((code, a["status"]), (1, "BLOCKED"))

    def test_no_implicit_backend_and_no_ignored_failure(self):
        self.worker.pop("backend")
        self.save()
        self.assertEqual(run("audit", self.plan)[0], 1)
        self.worker["backend"] = "codex-exec"
        self.worker["verification_commands"] = ["some-check || true"]
        self.save()
        plan, _ = load_and_validate_blueprint(self.plan)
        self.assertFalse(check_plan_ready(plan)["gate_passed"])
        self.assertEqual(run("audit", self.plan)[0], 1)

    def test_audit_detects_collision_and_accepts_external_plan(self):
        external = EXAMPLES / "broken_overlap_plan.json"
        code, info = run("audit", self.repo, "--plan", external)
        self.assertEqual(code, 1)
        self.assertEqual(len(info["plans"]), 2)
        self.assertIn("sandbox_isolation", str(info["findings"]))

    def test_approved_revision_preserves_authority_and_original_bytes(self):
        agent = self.raw["agents"][-1]
        self.assertEqual(agent["mode"], "read-only")
        agent["tools"] = ["Read"]
        agent["custom_metadata"] = {"flag": True}
        agent["observability"].pop("recovery_policy")
        (change,) = self.prescribe()
        before = self.plan.read_bytes()
        args = ["repair", self.plan, "--from", self.report, "--approve", change["id"]]
        rc, data = run(*args)
        self.assertEqual((rc, data["status"]), (0, "PREVIEW"))
        self.assertFalse(self.output.exists())
        rc, data = run(*args, "--apply", "--out", self.output)
        self.assertEqual((rc, data["status"]), (0, "SAVED"))
        self.assertGreater(data["after"], data["before"])
        self.assertEqual(hashlib.sha256(self.output.read_bytes()).hexdigest(), data["result_sha256"])
        self.assertEqual(self.plan.read_bytes(), before)
        self.raw["agents"][-1]["observability"]["recovery_policy"] = change["value"]
        self.assertEqual(json.loads(self.output.read_bytes()), self.raw)
        self.assertEqual(run("check", self.output)[0], 0)
        self.assertEqual(run(*args, "--apply", "--out", self.output)[0], 2)

    def test_approval_cannot_be_inferred(self):
        del self.worker["bounds"]["timeout_sec"]
        (change,) = self.prescribe()
        self.assertEqual(change["value"], 300)
        self.assertEqual(
            run("repair", self.plan, "--from", self.report, "--apply", "--out", self.output)[0], 2
        )
        for invalid in (["all"], [change["id"]] * 2, ["unrelated.model"]):
            with self.assertRaises(StopRun):
                health.repair(self.plan, self.report, invalid, apply=True, out=self.output)
        self.assertFalse(self.output.exists())

    def test_partial_selection_cannot_bypass_remaining_block(self):
        self.worker["bounds"].pop("max_steps")
        self.worker["bounds"].pop("timeout_sec")
        changes = self.prescribe()
        self.assertEqual(len(changes), 2)
        with self.assertRaisesRegex(StopRun, "still fails"):
            health.repair(self.plan, self.report, [changes[0]["id"]], apply=True, out=self.output)
        self.assertFalse(self.output.exists())
        result = health.repair(
            self.plan, self.report, [p["id"] for p in changes], apply=True, out=self.output
        )
        self.assertTrue(result["ready"])

    def test_missing_ownership_cannot_be_repaired_implicitly(self):
        self.worker["owned_paths"] = []
        self.worker["observability"] = {}
        proposals = self.prescribe()
        self.assertTrue(all(p["field"].startswith("observability.") for p in proposals))
        with self.assertRaisesRegex(StopRun, "still fails"):
            health.repair(self.plan, self.report, [p["id"] for p in proposals], apply=True, out=self.output)

    def test_changed_proposal_or_input_is_rejected(self):
        del self.worker["bounds"]["timeout_sec"]
        (change,) = self.prescribe()
        raw = self.report.read_bytes()
        data = json.loads(raw)
        data["plans"][0]["proposals"][0]["field"] = "model"
        self.report.write_text(json.dumps(data))
        with self.assertRaisesRegex(StopRun, "Stale"):
            health.repair(self.plan, self.report, [change["id"]], apply=True, out=self.output)
        self.report.write_bytes(raw)
        self.plan.write_bytes(self.plan.read_bytes() + b"\n")
        with self.assertRaisesRegex(StopRun, "Stale"):
            health.repair(self.plan, self.report, [change["id"]], apply=True, out=self.output)
        self.assertFalse(self.output.exists())

    def test_inconsistent_receipts_do_not_inflate_runtime(self):
        location = self.root / "run"
        location.mkdir()
        (location / "receipt.json").write_text('{"status":"CHECKED"}')
        code, res = run("audit", self.plan, "--run-dir", location)
        self.assertEqual(code, 1)
        self.assertEqual(res["evidence"]["rejected"], 1)
        self.assertEqual(res["plans"][0]["runtime"], 0)

    def test_preflight_pair_without_auth_claims(self):
        data = {"codex": {"installed": True}, "agy": {"installed": False}}
        with patch.object(cli, "inventory", return_value=data):
            self.assertEqual(run("doctor", "--primary", "codex")[0], 0)
            rc, info = run("doctor", "--primary", "codex", "--pair")
            self.assertEqual(rc, 1)
            self.assertFalse(info["readiness"]["login_verified"])
            data["agy"]["installed"] = True
            self.assertEqual(run("doctor", "--primary", "agy", "--pair")[0], 0)
            data["agy"]["reviewer_error"] = "missing"
            self.assertEqual(run("doctor", "--primary", "codex", "--pair")[0], 1)
