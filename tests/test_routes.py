"""All provider interactions are simulated, including concurrent image generation."""

import contextlib
import io
import json
import struct
import subprocess
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import test_candidate

from agent_foundry import cli, providers, tasks
from agent_foundry.routing import decide
from agent_foundry.runtime import StopRun, child_environment, load_settings, new_run


def png(color):
    def chunk(name, payload):
        return (
            struct.pack(">I", len(payload)) + name + payload + struct.pack(">I", zlib.crc32(name + payload))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">II5B", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes([0, 0, color, 0])))
        + chunk(b"IEND", b"")
    )


class Routes(unittest.TestCase):
    def setUp(self):
        self.config = load_settings(primary="codex")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.repo = self.base / "project"
        self.repo.mkdir()
        self.result = self.base / "out"
        self.calls = []
        mock = patch.object(providers, "cli", side_effect=lambda name, settings: ["fake-" + name])
        self.cli = mock.start()
        self.addCleanup(mock.stop)

    def choose(self, prompt, **kwargs):
        return decide(prompt, self.config, **kwargs)[0]

    def exercise(self, prompt, *, items=None, **opts):
        route, brief = decide(prompt, self.config, items=items)
        return tasks.run_task(
            route, brief, self.config, workspace=self.repo, location=self.result, items=items, **opts
        )

    def test_solo_default_and_dependency(self):
        for task in [
            "Fix the parser",
            "코드 구조 간단히 정리해줘",
            "How do I create 10 images in parallel?",
            "같은 인물의 이미지 8장 만들어줘",
            "이미지 8장 만드는 스크립트 짜줘",
            "앱 아이콘 4개를 만드는 방법 알려줘",
            "Please write a script to generate 8 images",
            "Generate 8 images of the same character",
            "두 작업이 끝나면 병렬로 분석해",
            "병렬 처리하지 마. 병렬로 일할 때의 문제점 검토",
            "외감은 필요 없어. 일반 검토만",
            "[단독] 카본 외감 방안 검토",
        ]:
            with self.subTest(task=task):
                route = self.choose(task)
                self.assertEqual((route.mode, route.count), ("solo", 1))

    def test_modes(self):
        for task, expected in [
            ("Review it independently with Carbon", "review"),
            ("카본으로 외감", "review"),
            ("교차 검토해줘", "review"),
            ("[외감] 잠재적인 결함을 찾아줘", "review"),
            ("[병렬] 비교 조사", "parallel"),
            ("병렬로 조사해줘", "parallel"),
            ("Analyze in parallel", "parallel"),
            ("이미지 8장 만들어줘", "images"),
            ("Create 4 illustrations", "images"),
            ("Create 3 icons", "solo"),
            ("[이미지] 풍경 2장", "images"),
            ("GPT Image와 Nano Banana로 이미지 2장 생성", "images"),
            ("이미지 8장 생성하되 카본 쓰지 마", "solo"),
            ("Don't use AGY. Create 5 images", "solo"),
            ("No external providers. Run in parallel", "solo"),
        ]:
            with self.subTest(task=task):
                self.assertEqual(self.choose(task).mode, expected)

    def test_conflicts(self):
        for prompt, kwargs in [
            ("[images] create one", {}),
            ("[병렬] 외부 금지", {}),
            ("[review] [solo] inspect", {}),
            ("make", {"items": []}),
            ("make", {"items": ["a"], "count": 2}),
            ("make", {"count": 0}),
            ("make", {"count": True}),
            ("make", {"count": 33}),
            ("[외감] reread", {"mode": "parallel"}),
            ("same subject", {"count": 5}),
            ("[images] make", {"items": ["ok", "codex only"]}),
        ]:
            with self.subTest(request=prompt), self.assertRaises(StopRun):
                self.choose(prompt, **kwargs)

    def test_threshold(self):
        self.config["image_threshold"] = 7
        self.assertEqual(self.choose("Generate 6 images").mode, "solo")
        self.assertEqual(self.choose("Generate 7 images").mode, "images")

    def test_single_image_and_continuity(self):
        single = self.exercise("Draw one poster", dry_run=True)
        self.assertEqual(
            single["assignments"], [{"provider": "codex", "number": 1, "file": "image-0001.png"}]
        )
        shared = self.exercise("[단독] 같은 인물의 이미지 8장 만들어줘", dry_run=True)
        self.assertNotIn("assignments", shared)
        self.assertFalse(shared["uses_external_provider"])

    def test_no_external_without_opt_in(self):
        with self.assertRaisesRegex(StopRun, "allow-external"):
            self.exercise("independent review")
        self.cli.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_no_dual_writes(self):
        with self.assertRaisesRegex(StopRun, "solo"):
            self.exercise("[parallel] check", allow_external=True, write=True)
        self.cli.assert_not_called()

    def test_no_secret_in_preview(self):
        result = self.exercise("secret", items=["task-" + str(n) for n in range(5)], dry_run=True)
        self.assertEqual(
            [r["provider"] for r in result["assignments"]], ["codex", "agy", "codex", "agy", "codex"]
        )
        for value in ("secret", "task-"):
            self.assertNotIn(value, json.dumps(result))
        self.assertFalse(result["executed"])
        self.assertFalse(result["uses_quota_to_route"])
        self.cli.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_carbon_missing(self):
        with (
            patch.object(providers, "model_ids", return_value=["unrelated"]),
            self.assertRaisesRegex(StopRun, "unavailable"),
        ):
            self.exercise("Carbon review", allow_external=True)
        self.assertFalse(self.result.exists())

    def test_carbon_specific(self):
        self.config["reviewer"] = "another-model"
        r = self.exercise("카본 외감", dry_run=True)
        self.assertEqual(r["requested_reviewer"], "carbon")
        self.assertEqual(
            providers.select_model("carbon", ["carbon-low", "gemini-carbon-high"]), "gemini-carbon-high"
        )
        with self.assertRaises(StopRun):
            self.exercise("카본 외감", reviewer="another-model", dry_run=True)

    def test_direct_codex(self):
        with patch.object(providers, "ask", return_value={"text": "ok"}) as api:
            r = self.exercise("Summarize")
            self.assertEqual(r["status"], "RESPONDED")
            api.assert_called_once_with("codex", "Summarize", self.repo, self.config, writable=False)
            self.assertEqual((self.result / "codex.md").read_text(), "ok\n")

    def test_no_existing_output(self):
        self.result.mkdir()
        with patch.object(providers, "ask") as api, self.assertRaises(FileExistsError):
            self.exercise("Summarize")
        api.assert_not_called()
        with self.assertRaises(StopRun):
            new_run(self.repo / "subdir", self.repo)

    def image(self, provider, prompt, path, settings, **opts):
        n = int(prompt.split("item ")[1].split(" ")[0])
        self.assertIn("result.png", prompt)
        self.assertTrue(opts["writable"] and opts["image"])
        self.calls.append((provider, n, path))
        (path / "result.png").write_bytes(png(n))
        return {"text": "ok", "reported_model": None}

    def test_actual_parallel_queues(self):
        gate = threading.Barrier(2, timeout=5)

        def concurrent(*args, **opts):
            if "item 1 " in args[1] or "item 2 " in args[1]:
                gate.wait()
            return self.image(*args, **opts)

        with patch.object(providers, "ask", side_effect=concurrent):
            r = self.exercise("Create 5 images", allow_external=True)
        self.assertEqual(r["status"], "REVIEW")
        self.assertEqual(r["generated"], 5)
        self.assertEqual(len({directory for _, _, directory in self.calls}), 5)
        self.assertEqual([i for p, i, _ in self.calls if p == "agy"], [2, 4])
        self.assertFalse(any(row["tool_version_verified"] for row in r["images"]))
        self.assertEqual(list(self.repo.iterdir()), [])
        self.assertEqual(len(list(self.result.glob("*.png"))), 5)

    def test_lane_stops_no_redistribution(self):
        def fail(p, *a, **kw):
            if p == "agy":
                raise subprocess.TimeoutExpired("fake", 1)
            return self.image(p, *a, **kw)

        with patch.object(providers, "ask", side_effect=fail):
            r = self.exercise("이미지 5장 만들어", allow_external=True)
        self.assertEqual(r["status"], "ESCALATE")
        self.assertEqual(
            [row["status"] for row in r["images"]],
            ["produced", "failed", "produced", "not_started", "produced"],
        )
        self.assertEqual([n for _, n, _ in self.calls], [1, 3, 5])

    def test_duplicate_image(self):
        def repeated(p, prompt, *a, **kw):
            return self.image(p, prompt.replace("item 2 ", "item 1 "), *a, **kw)

        with patch.object(providers, "ask", side_effect=repeated):
            r = self.exercise("[이미지] 그림 2장", allow_external=True)
        self.assertEqual((r["status"], r["generated"]), ("ESCALATE", 1))
        self.assertEqual(r["images"][1]["status"], "duplicate")

    def test_reject_non_png_or_broken_crc(self):
        f = self.repo / "result.png"
        for value in [b"pretend" * 40, png(4)[:-5], png(4)[:-1] + b"a"]:
            f.write_bytes(value)
            with self.assertRaises(StopRun):
                tasks._bytes_png(f)

    def test_independent_review(self):
        gate = threading.Barrier(2, timeout=5)
        f = test_candidate.Candidate()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.repo = f.repo

        def inspect(p, prompt, path, config, model=None):
            gate.wait()
            self.assertFalse((path / ".git").exists())
            self.assertEqual((path / "cap.txt").read_text(), "4")
            self.assertIn(f.base, prompt)
            self.assertEqual(model, "carbon-high" if p == "agy" else None)
            return {"text": p}

        with (
            patch.object(providers, "model_ids", return_value=["carbon-high"]),
            patch.object(providers, "ask", side_effect=inspect),
        ):
            r = self.exercise("카본 리뷰", allow_external=True, context="head")
        self.assertEqual(r["status"], "REVIEW")
        self.assertEqual([x["file"] for x in r["readers"]], ["codex.md", "agy.md"])

    def test_prompts_only(self):
        (self.repo / "private.txt").write_text("private")

        def inspect(p, prompt, path, config, model=None):
            self.assertFalse(list(path.iterdir()))
            if p == "agy":
                raise StopRun("no review")
            return {"text": "positive"}

        with patch.object(providers, "ask", side_effect=inspect):
            r = self.exercise("[parallel] compare", allow_external=True)
        self.assertEqual(r["status"], "ESCALATE")

    def test_shell_free_cli_adapters(self):
        def fake(cmd, **kw):
            self.assertNotIn("prompt content", cmd)
            self.assertIn("prompt content", kw["stdin"])
            if cmd[0] == "fake-codex":
                self.assertIn("--ephemeral", cmd)
                self.assertIn("--ignore-user-config", cmd)
                self.assertIn("read-only", cmd)
                Path(cmd[cmd.index("--output-last-message") + 1]).write_text("complete")
                return 0, "", ""
            self.assertEqual(json.loads(kw["stdin"])["event"], "user")
            self.assertIn("--sandbox", cmd)
            self.assertIn("--print=", cmd)
            data = [
                {"event": "init", "init": {"model": "carbon-high"}},
                {"event": "result", "result": {"status": "SUCCESS", "response": "complete"}},
            ]
            return 0, "\n".join(json.dumps(v) for v in data), ""

        with patch.object(providers, "invoke", side_effect=fake):
            for vendor in ("codex", "agy"):
                self.assertEqual(
                    providers.ask(vendor, "prompt content", self.repo, self.config)["text"], "complete"
                )

    def test_fail_bad_result(self):
        valid = '{"event":"result","result":{"status":"SUCCESS","response":"hi"}}'
        for data in [
            "",
            "{}",
            valid + "\n" + valid,
            '{"event":"init","init":{"model":"other"}}' + "\n" + valid,
            '{"event":"result","result":{"status":"FAIL"}}',
        ]:
            with self.assertRaises(StopRun):
                providers._agy_text(data, "carbon")

    def test_env_removed(self):
        with patch(
            "agent_foundry.runtime.os.environ",
            {"GIT_DIR": "demo", "OPENAI_API_KEY": "fixture", "GEMINI_API_KEY": "fixture"},
        ):
            env = child_environment()
        for key in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GIT_DIR"):
            self.assertNotIn(key, env)

    def test_cli_preview(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), patch("sys.stdin", io.StringIO("이미지 8장 만들어줘")):
            self.assertEqual(cli.main(["route", "-", "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["count"], 8)
        self.cli.assert_not_called()

    def test_unknown_blueprint_never_runs(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", str(self.base / "missing.json"), "--json"]), 2)
        self.cli.assert_not_called()
