"""Session-only sampling. Quota is observational and never participates in routing."""

from __future__ import annotations

import itertools
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from .quota_sources import WEEK, profiles, query

DAY = 86400


def demo(now):
    """Synthetic fixtures for screenshots, smoke tests and offline use."""
    specs = [
        ("codex", "Studio", "Codex", 84, 72, 4.5, 2.6),
        ("agy", "Sketchbook", "Gemini", 63, 48, 3.2, 1.3),
        ("codex", "Research", "Codex", 55, 16, 1.4, 3.8),
        ("agy", "Sandbox", "Claude", 96, 91, 6.5, 4.7),
    ]
    rows = []
    for n, (kind, label, family, short, week, days, hours) in enumerate(specs):
        groups = [
            {
                "family": family,
                "group": family,
                "windows": [
                    {"minutes": 300, "left": short, "reset": now + round(hours * 3600)},
                    {"minutes": WEEK, "left": week, "reset": now + round(days * DAY)},
                ],
            }
        ]
        rows.append(({"kind": kind, "label": label}, (str(n), groups, None)))
    return rows


class Pace:
    """Restart observation on a different identity, a reset, a gap or an upward revision."""

    def __init__(self, poll):
        self.poll = poll
        self.points = {}

    def sample(self, token, window, now):
        reset = window["reset"]
        left = window["left"]
        if window["minutes"] != WEEK or reset is None or reset <= now:
            return
        window["per_day"] = round(left / max(1, (reset - now) / DAY), 2)
        if not token:
            return
        series = self.points.get(token, [])
        tolerance = max(120, self.poll * 2.5)
        if series:
            prev, value, old = series[-1]
            if now < prev or now - prev > tolerance or abs(reset - old) > 120 or now >= old or left > value:
                series = []
        series = [x for x in series if x[0] >= now - 3600 - tolerance]
        if not series or series[-1][0] < now:
            series.append((now, left, reset))
        self.points[token] = series
        if not series or self.poll > 900:
            return
        previous = next((i for i in range(len(series) - 1, -1, -1) if series[i][0] <= now - 3600), None)
        if previous is None:
            return
        observed = series[previous:]
        if len(observed) < 3 or sum(a[1] > b[1] for a, b in itertools.pairwise(observed)) < 2:
            return
        elapsed = now - observed[0][0]
        speed = (observed[0][1] - left) * 3600 / elapsed
        if speed >= 0.1:
            window["hourly"] = round(speed, 2)
            if left and now + left * 3600 / speed < reset:
                window["at_risk"] = True


class Monitor:
    """One polling loop shared by all connected browser tabs."""

    def __init__(self, config, *, fake=False, reader=query):
        self.interval = config["poll_seconds"]
        self.fake = fake
        self.reader = reader
        self.specs = [] if fake else profiles(config)
        self._secret = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._pace = Pace(self.interval)
        self.latest = None
        self._example = None

    def collect(self, *, now=None):
        with self._lock:
            if self.fake:
                if self._example is None:
                    self._example = demo(int(time.time()) if now is None else now)
                rows = self._example
            else:
                with ThreadPoolExecutor(max_workers=min(6, len(self.specs))) as pool:
                    results = pool.map(lambda spec: self.reader(spec, self._secret), self.specs)
                    rows = list(zip(self.specs, results))
            timestamp = int(time.time()) if now is None else now
            seen = {}
            active = set()
            out = []
            for spec, (key, groups, error) in rows:
                label = spec["label"]
                row = {"kind": spec["kind"], "label": label, "groups": [], "status": error or "ok"}
                out.append(row)
                if error:
                    continue
                if key and key in seen:
                    row.update(status="duplicate", same_as=seen[key])
                    continue
                if key:
                    seen[key] = label
                row["identity_known"] = bool(key)
                for g in groups:
                    windows = []
                    for source in g["windows"]:
                        w = dict(source)
                        if w["reset"] is not None and w["reset"] <= timestamp:
                            w.update(expired=True, left=None)
                        else:
                            token = (key, g["group"], w["minutes"]) if key else None
                            self._pace.sample(token, w, timestamp)
                            if token:
                                active.add(token)
                        windows.append(w)
                    if windows:
                        row["groups"].append(
                            {"family": g["family"], "windows": sorted(windows, key=lambda v: v["minutes"])}
                        )
                if not any(w["left"] is not None for g in row["groups"] for w in g["windows"]):
                    row["status"] = "expired"
            self._pace.points = {k: v for k, v in self._pace.points.items() if k in active}
            connected = sum(1 for r in out if r["status"] in {"ok", "duplicate"})
            self.latest = {
                "demo": self.fake,
                "updated": timestamp,
                "interval": self.interval,
                "connected": connected,
                "total": len(rows),
                "profiles": out,
            }
            return self.latest

    def run(self, done):
        while not done.wait(self.interval):
            self.collect()
