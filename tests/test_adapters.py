"""Run actual subprocess adapters with local script fixtures and no network calls."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_routes import png

from agent_foundry import cli, providers


class SubprocessAdapters(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.root = home / "workspace"
        self.root.mkdir()
        self.output = home / "outputs"
        self.binary = home / "fake cli.py"
        self.binary.write_text(
            """
from pathlib import Path
import sys,json
role=sys.argv[1]
args=sys.argv[2:]
if args==['models']:
    assert role=='agy'
    print('gemini-carbon-high\\tExample')
    raise SystemExit(0)
incoming=sys.stdin.buffer.read().decode('utf-8')
if role=='codex':
    assert args[0]=='exec' and args[-1]=='-'
    assert '--ephemeral' in args and '--ignore-user-config' in args
    prompt=incoming
else:
    assert role=='agy' and '--print=' in args
    prompt=json.loads(incoming)['message']['content']
assert 'approved brief' in prompt
assert not (Path.cwd()/'private.txt').exists()
if 'result.png' in prompt:
    sample=Path(__file__).parent/(role+'.png')
    Path('result.png').write_bytes(sample.read_bytes())
if role=='codex':
    Path(args[args.index('--output-last-message')+1]).write_text('codex reply',encoding='utf-8')
else:
    print(json.dumps({'event':'init','init':{'model':'gemini-carbon-high'}}))
    print(json.dumps({'event':'result','result':{'status':'SUCCESS','response':'agy reply'}}))
""",
            encoding="utf-8",
        )
        for i, name in enumerate(["codex", "agy"]):
            (home / (name + ".png")).write_bytes(png(i + 1))
        (self.root / "private.txt").write_text("Private local test input", encoding="utf-8")

    def exercise(self, task, primary="codex"):
        output = io.StringIO()

        def adapter(name, settings):
            return [sys.executable, "-I", str(self.binary), name]

        with patch.object(providers, "cli", side_effect=adapter), contextlib.redirect_stdout(output):
            code = cli.main(
                [
                    "run",
                    task,
                    "--primary",
                    primary,
                    "--workspace",
                    str(self.root),
                    "--run-dir",
                    str(self.output),
                    "--allow-external",
                    "--json",
                ]
            )
        self.assertEqual(code, 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "REVIEW")
        self.assertEqual(result, json.loads((self.output / "receipt.json").read_text(encoding="utf-8")))
        return result

    def test_two_cli_protocols(self):
        data = self.exercise("[review] approved brief")
        self.assertEqual(data["readers"][1]["reported_model"], "gemini-carbon-high")
        for name in ("codex", "agy"):
            self.assertEqual((self.output / (name + ".md")).read_text().strip(), name + " reply")

    def test_reverse_review_via_two_programs(self):
        data = self.exercise("[review] approved brief", primary="agy")
        self.assertEqual([r["provider"] for r in data["readers"]], ["agy", "codex"])
        self.assertEqual(data["readers"][0]["reported_model"], "gemini-carbon-high")
        self.assertIsNone(data["requested_reviewer"])

    def test_reverse_image_order(self):
        data = self.exercise("[images] Create 2 icons for an approved brief", primary="agy")
        self.assertEqual([row["requested_tool"] for row in data["images"]], ["Nano Banana 3", "GPT Image"])
        self.assertEqual((self.output / "image-0001.png").read_bytes(), png(2))
        self.assertEqual((self.output / "image-0002.png").read_bytes(), png(1))

    def test_images_via_two_programs(self):
        result = self.exercise("[images] Create 2 icons for an approved brief")
        self.assertEqual(result["generated"], 2)
        self.assertEqual([r["requested_tool"] for r in result["images"]], ["GPT Image", "Nano Banana 3"])
        self.assertEqual((self.output / "image-0001.png").read_bytes(), png(1))
        self.assertEqual((self.output / "image-0002.png").read_bytes(), png(2))
