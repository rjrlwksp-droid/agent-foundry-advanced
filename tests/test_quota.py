"""Quota adapters, privacy, local dashboard, identity changes and pace estimation."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_foundry import cli, monitor, usage
from agent_foundry import quota_sources as source
from agent_foundry.runtime import StopRun, load_settings


def windows(remaining=80, reset=900000):
    return [
        {
            "family": "Codex",
            "group": "private-group",
            "windows": [{"left": remaining, "minutes": 10080, "reset": reset}],
        }
    ]


def config(n=1):
    return dict(load_settings(), profiles=[{"kind": "codex", "label": f"Profile {i}"} for i in range(n)])


class QuotaAdapters(unittest.TestCase):
    def test_custom_profiles(self):
        for count in (1, 3, 6):
            specs = source.profiles(config(count))
            self.assertEqual(len(specs), count)
        self.assertEqual(len(source.profiles(load_settings())), 2)

    def test_wsl_and_native(self):
        result = source.profiles(
            {
                "profiles": [
                    {"kind": "codex", "label": "Lab", "home": "~/.example"},
                    {
                        "kind": "agy",
                        "label": "Remote",
                        "executable": "/opt/tools/agy",
                        "wsl": {"distribution": "Example", "user": "runner"},
                    },
                ]
            }
        )
        self.assertEqual(result[1]["wsl"]["distribution"], "Example")

    def test_invalid_config(self):
        for rows in [
            [],
            [{"kind": "agy", "home": "/tmp"}],
            [{"kind": "codex", "label": "x@example.invalid"}],
            [{"kind": "codex", "token": "example"}],
            [{"kind": "unknown"}],
            [{"kind": "agy", "wsl": {"distribution": "-d"}}],
            [{"kind": "codex", "label": "Work"}, {"kind": "agy", "label": "work"}],
        ]:
            with self.assertRaises(StopRun):
                source.profiles({"profiles": rows})

    def test_codex_windows(self):
        q = {
            "limitId": "codex",
            "primary": {"windowDurationMins": 300, "usedPercent": 100, "resetsAt": 1800000000},
            "secondary": {"windowDurationMins": 10080, "usedPercent": 1.2, "resetsAt": 1800000000000},
        }
        result = source.codex_windows(
            {"rateLimitsByLimitId": {"codex": q}, "rateLimits": {"limitId": "other"}}
        )
        self.assertEqual([r["left"] for r in result], [0, 98.8])
        self.assertEqual([r["reset"] for r in result], [1800000000, 1800000000])
        self.assertEqual(
            source.codex_windows({"rateLimits": {"limitId": "other", "primary": q["primary"]}}), []
        )
        q["primary"].update(usedPercent=False)
        q["secondary"].update(usedPercent=120)
        self.assertEqual(source.codex_windows({"rateLimits": q}), [])

    def test_agy_variants(self):
        values = [
            {
                "name": "Claude",
                "buckets": [
                    {"window": "weekly", "remaining_fraction": 0.635, "reset_time": "2030-01-01T00:00:00Z"},
                    {"name": "5 hours", "usedPercentage": 13},
                    {"window": "unknown", "remainingFraction": 0.7},
                ],
            },
            {
                "name": "Other",
                "buckets": [
                    {"name": "주간", "remainingPercentage": 0},
                    {"name": "5h", "remaining_fraction": -1},
                ],
            },
        ]
        result = source.agy_groups({"command": {"data": {"groups": values}}})
        self.assertEqual([r["family"] for r in result], ["Claude", "Antigravity"])
        self.assertEqual([[w["left"] for w in g["windows"]] for g in result], [[63.5, 87], [0]])
        self.assertEqual(result[0]["windows"][0]["reset"], 1893456000)

    def test_invalid_numeric(self):
        for val in [
            True,
            "",
            None,
            "not a date",
            -30,
            float("nan"),
            float("inf"),
            "noon",
            "2026-02-30T00:00:00Z",
        ]:
            self.assertIsNone(source.epoch(val))

    def test_identity_separated_by_workspace(self):
        account = {"type": "chatgpt", "email": "user@example.invalid", "workspaceName": "one"}
        a = source._codex_identity({"account": account})
        b = source._codex_identity({"account": dict(account, workspaceName="two")})
        self.assertNotEqual(a, b)
        self.assertNotEqual(source._identity(b"session-one", a), source._identity(b"session-two", a))

    def test_agy_change_during_poll(self):
        calls = [(0, "a@example.invalid", ""), (0, '{"groups":[]}', ""), (0, "b@example.invalid", "")]
        with (
            patch.object(source, "invoke", side_effect=calls) as fake,
            self.assertRaisesRegex(source.Unavailable, "changed"),
        ):
            source.read_agy(["fake"], {}, Path.cwd(), b"k")
        self.assertEqual(
            [x.args[0][1:] for x in fake.call_args_list],
            [["login", "--status"], ["usage", "--json"], ["login", "--status"]],
        )

    def test_official_rpc_shape(self):
        program = """
import sys,json
methods=['initialize','initialized','account/read','account/rateLimits/read','account/read']
for method in methods:
    msg=json.loads(sys.stdin.readline())
    assert msg['method']==method
    if method=='initialized':
        continue
    if method=='account/read':
        assert msg['params']=={'refreshToken':False}
        result={'account':{'type':'chatgpt','email':'local@example.invalid'}}
    elif method=='account/rateLimits/read':
        result={'rateLimits':{'primary':{'usedPercent':10,'windowDurationMins':60}}}
    else:
        result={}
    print(json.dumps({'id':msg['id'],'result':result}),flush=True)
"""
        from agent_foundry.runtime import child_environment

        with tempfile.TemporaryDirectory() as wd:
            key, groups = source.read_codex(
                [sys.executable, "-I", "-c", program], child_environment(), Path(wd), b"fixture", seconds=8
            )
        self.assertTrue(key)
        self.assertNotIn("example.invalid", str(groups))
        self.assertEqual(groups[0]["windows"][0]["left"], 90)

    def test_unavailable(self):
        with patch.object(source, "_command", side_effect=FileNotFoundError("sensitive-path")):
            self.assertEqual(source.query({}, b"example"), (None, [], "missing"))

    def test_no_leak_in_json(self):
        def reader(spec, secret):
            return "sensitive-id", windows(), None

        setup = config(3)
        setup["profiles"][0]["home"] = "/profile/subfolder"
        data = usage.Monitor(setup, reader=reader).collect(now=50)
        raw = json.dumps(data)
        for item in ["sensitive-id", "private-group", "/profile", "secret", "credential"]:
            self.assertNotIn(item, raw)
        self.assertEqual(data["profiles"][1]["status"], "duplicate")
        self.assertEqual(data["profiles"][1]["same_as"], "Profile 0")
        self.assertFalse(data["profiles"][1]["groups"])

    def test_unknown_not_deduplicated(self):
        m = usage.Monitor(config(2), reader=lambda *_: (None, windows(), None))
        data = m.collect(now=30)
        self.assertTrue(all(p["status"] == "ok" and not p["identity_known"] for p in data["profiles"]))
        self.assertFalse(m._pace.points)

    def test_expired_not_zero(self):
        m = usage.Monitor(config(), reader=lambda *_: ("a", windows(0, 51), None))
        self.assertEqual(m.collect(now=50)["connected"], 1)
        row = m.collect(now=52)["profiles"][0]
        self.assertEqual(row["status"], "expired")
        self.assertIsNone(row["groups"][0]["windows"][0]["left"])

    def test_demo_never_reads_logins(self):
        with (
            patch.object(source, "_command", side_effect=AssertionError("real read")),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            self.assertEqual(cli.main(["quota", "--demo", "--json"]), 0)
        data = json.loads(out.getvalue())
        self.assertTrue(data["demo"])
        self.assertEqual(data["connected"], 4)


class Pace(unittest.TestCase):
    def setUp(self):
        self.pace = usage.Pace(60)

    def sample(self, now, left, reset=600000, token="one"):
        w = windows(left, reset)[0]["windows"][0]
        self.pace.sample(token, w, now)
        return w

    def hour(self):
        for i in range(61):
            result = self.sample(i * 60, 90 - i * 0.1)
        return result

    def test_hour(self):
        w = self.hour()
        self.assertEqual(w["hourly"], 6)
        self.assertTrue(w["at_risk"])

    def test_single_delta(self):
        for i in range(61):
            w = self.sample(i * 60, 90 if i < 30 else 75)
        self.assertNotIn("hourly", w)

    def test_gap_and_reset(self):
        self.hour()
        self.assertNotIn("hourly", self.sample(7200, 30))
        self.hour()
        self.assertNotIn("hourly", self.sample(3660, 80, 950000))
        self.hour()
        self.assertNotIn("hourly", self.sample(3660, 99))
        self.hour()
        self.assertNotIn("hourly", self.sample(3660, 80, token="different"))

    def test_last_day(self):
        self.assertEqual(self.sample(600, 40, 2000)["per_day"], 40)
        self.assertEqual(self.sample(600, 50, 600 + 5 * 86400)["per_day"], 10)
        self.assertNotIn("per_day", self.sample(8000, 20, 600))


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.monitor = usage.Monitor(config(), fake=True)
        self.monitor.collect()
        self.server = monitor.Dashboard(self.monitor)
        self.addCleanup(self.server.server_close)
        self.t = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.t.start()
        self.addCleanup(self.t.join)
        self.addCleanup(self.server.shutdown)

    def request(self, path="/api/usage", method="GET", headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def test_local_static(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path in ["/", "/widget?lang=ko", "/view.js", "/style.css", "/api/usage"]:
            code, headers, payload = self.request(path)
            self.assertEqual(code, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertNotIn("Access-Control-Allow-Origin", headers)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertTrue(payload)

    def test_foreign_rejected(self):
        for h in [
            {"Host": "other.invalid"},
            {"Origin": "https://other.invalid"},
            {"Sec-Fetch-Site": "cross-site"},
        ]:
            self.assertEqual(self.request(headers=h)[0], 403)
        self.assertEqual(self.request("/../files")[0], 404)

    def test_read_only(self):
        for method in ("POST", "DELETE", "OPTIONS", "PUT", "PATCH"):
            self.assertEqual(self.request(method=method)[0], 405)
        with patch.object(self.monitor, "collect", side_effect=AssertionError("Readers must use cache")):
            body = self.request()[2]
            self.assertEqual(json.loads(body), self.monitor.latest)
