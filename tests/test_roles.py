"""The task selects roles. Only a deliberate operator choice selects a live tool."""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry import candidate, cli, providers
from agent_foundry.planner import configured_backends
from agent_foundry.roles import ADAPTERS, pair
from agent_foundry.routing import decide
from agent_foundry.runtime import StopRun, load_settings
from agent_foundry.tasks import run_task


def invoke(*args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        rc = cli.main([*args, "--json"])
    return rc, json.loads(output.getvalue())


class ToolChoice(unittest.TestCase):
    def test_binding_is_reversible_and_never_depends_on_catalog_order(self):
        self.assertEqual(pair({}), ("primary", "peer"))
        for key in ADAPTERS:
            selected, peer = pair({"primary": key}, required=True)
            self.assertNotEqual(selected, peer)
            self.assertEqual(pair({"primary": peer}, required=True), (peer, selected))
        with self.assertRaises(StopRun):
            pair({"primary": "missing-tool"}, required=True)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.config = self.root / "choices.json"
        self.config.write_text(json.dumps({"primary": "agy"}), encoding="utf-8")

    def test_preview_needs_no_login_or_default_tool(self):
        with patch.object(providers, "cli", side_effect=AssertionError("unexpected subprocess")):
            for prompt, roles in [
                ("Explain the parser", ["primary"]),
                ("[외감] 기본 수량이 주문 상한을 넘는 경우를 찾아줘", ["primary", "peer"]),
                (
                    "[review] Find cases where the default order quantity exceeds the order limit",
                    ["primary", "peer"],
                ),
            ]:
                code, data = invoke("route", prompt)
                self.assertEqual(code, 0)
                self.assertEqual(data["workers"], roles)
                self.assertFalse(data["primary_configured"])
                self.assertFalse(data["executed"])
                self.assertIsNone(data.get("requested_reviewer"))
            code, data = invoke("run", "Summarize")
            self.assertEqual((code, data["status"]), (2, "ESCALATE"))
            self.assertIn("--primary", data["reason"])

    def test_cli_overrides_config_for_one_call(self):
        for args, expected in [((), "agy"), (("--primary", "codex"), "codex"), ((), "agy")]:
            code, data = invoke("route", "summarize", "--config", str(self.config), *args)
            self.assertEqual((code, data["workers"]), (0, [expected]))
            self.assertTrue(data["primary_configured"])

    def test_selected_tool_is_not_replaced(self):
        with patch.object(providers, "cli", side_effect=StopRun("missing executable")) as program:
            code, info = invoke("run", "Summarize", "--primary", "agy")
            self.assertEqual((code, info["status"]), (2, "ESCALATE"))
            self.assertEqual([c.args[0] for c in program.call_args_list], ["agy"])

    def test_solo_direct_write_with_either_tool(self):
        for tool in ("agy", "codex"):
            settings = load_settings(primary=tool)
            route, brief = decide("[solo] change main", settings)
            with (
                patch.object(providers, "cli") as program,
                patch.object(providers, "ask", return_value={"text": "done"}) as ask,
            ):
                result = run_task(route, brief, settings, workspace=self.root, write=True)
                self.assertEqual(result["status"], "RESPONDED")
                program.assert_called_once_with(tool, settings)
                ask.assert_called_once_with(tool, brief, self.root, settings, writable=True)

    def test_two_tools_need_consent_in_both_orders(self):
        with patch.object(providers, "cli", side_effect=AssertionError("no consent")):
            for tool in ("agy", "codex"):
                for prompt in ("[review] check", "[병렬] 검토", "[images] make 5 cover images"):
                    code, info = invoke("run", prompt, "--primary", tool)
                    self.assertEqual(code, 2)
                    self.assertIn("--allow-external", info["reason"])

    def test_bound_role_cannot_change_before_dispatch(self):
        route, brief = decide("[review] check", load_settings(primary="agy"))
        with self.assertRaisesRegex(StopRun, "selection changed"):
            run_task(route, brief, load_settings(primary="codex"), workspace=self.root, allow_external=True)

    def test_explicit_restrictions_are_symmetric(self):
        for tool, request in [
            ("agy", "Codex only"),
            ("agy", "코덱스만"),
            ("codex", "only AGY"),
            ("codex", "안티그래비티만"),
            ("codex", "no Codex"),
            ("agy", "Don't use AGY"),
        ]:
            with self.subTest(request=request), self.assertRaisesRegex(StopRun, "conflicts"):
                decide(request, load_settings(primary=tool))

    def test_selected_peer_and_override(self):
        code, result = invoke("route", "[review] check", "--primary", "agy", "--review-model", "gpt-test")
        self.assertEqual(code, 0)
        self.assertEqual(result["workers"], ["agy", "codex"])
        self.assertEqual(result["requested_reviewer"], "gpt-test")
        code, result = invoke("route", "카본 외감", "--primary", "agy")
        self.assertEqual((code, result["status"]), (2, "ESCALATE"))

    def test_available_tool_is_enough_for_unbound_doctor(self):
        inventory = {"codex": {"installed": False}, "agy": {"installed": True}}
        with patch.object(cli, "inventory", return_value=inventory):
            self.assertEqual(invoke("doctor")[0], 0)
            self.assertEqual(invoke("doctor", "--primary", "agy")[0], 0)
            self.assertEqual(invoke("doctor", "--primary", "codex")[0], 1)

    def test_scoped_plans_require_an_explicit_tool(self):
        code, result = invoke("plan", "change a setting", "--owned", "src", "--workspace", str(self.root))
        self.assertEqual(code, 2)
        self.assertIn("--primary", result["reason"])
        with self.assertRaisesRegex(StopRun, "different model family"):
            configured_backends({"primary": "codex", "agy": {"model": "gpt-test"}})

    def test_default_critic_model_is_bound_to_the_selected_peer(self):
        agent = {"backend": "codex-exec", "family": "openai", "model": "default", "critic_of": "writer"}
        config = load_settings(primary="agy")
        config["reviewer"] = "gpt-test"
        candidate._planned_models({"agents": [agent]}, config, dry=True)
        self.assertEqual(agent["model"], "gpt-test")

    def test_do_not_reinterpret_saved_plans(self):
        code, result = invoke("run", "example.json", "--primary", "agy", "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("declares its own tools", result["reason"])
