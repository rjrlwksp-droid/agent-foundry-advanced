"""Host metadata stays opt-in. A shared skill has no hooks, installer or provider default."""

import json
import re
import unittest
from pathlib import Path

from agent_foundry import __version__

ROOT = Path(__file__).resolve().parents[1]


class Manifests(unittest.TestCase):
    def test_shared_skill_and_version(self):
        kinds = {
            ".antigravity-plugin/plugin.json": {"$schema", "displayName"},
            ".claude-plugin/plugin.json": {"author", "homepage"},
            ".codex-plugin/plugin.json": {"author", "homepage", "skills"},
            "gemini-extension.json": set(),
        }
        name = "agent-foundry-advanced"
        text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf8")
        self.assertRegex(text, rf"^---\nname: {name}\ndescription: .+\n---\n")
        for item in ("afa route", "afa audit", "afa prescribe", "afa repair", "afa verify", "--approve"):
            self.assertIn(item, text)
        for path, allowed in kinds.items():
            with self.subTest(host=path):
                data = json.loads((ROOT / path).read_bytes())
                self.assertEqual(set(data), {"name", "version", "description"} | allowed)
                self.assertEqual(data["name"], name)
                self.assertEqual(data["version"], __version__)
                self.assertEqual(data.get("skills", "./skills/"), "./skills/")
                self.assertTrue(data["description"].strip())
        package = (ROOT / "pyproject.toml").read_text(encoding="utf8")
        self.assertIn(f'version = "{__version__}"', package)

    def test_introductions_credit_upstream_and_leave_the_tool_open(self):
        for name in ("README.md", "README.ko.md"):
            text = (ROOT / name).read_text(encoding="utf8")
            self.assertIn("https://github.com/Dominic-DK/agent-foundry", text)
            self.assertIn("https://github.com/Dominic-DK)", text)
            self.assertIn("afa audit", text)
            self.assertNotRegex(
                text, re.compile(r"\b(codex|antigravity|agy|claude|gemini|carbon|gpt)\b", re.IGNORECASE)
            )
