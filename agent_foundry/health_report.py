"""Local diagnostics for operators, plus an aggregate view without paths, names or user content."""

from __future__ import annotations

from collections import Counter
from html import escape


def terminal(report, *, details=False):
    lines = [report["status"]]
    if "changes" in report:
        lines.append(f"Design {report['before']:g} → {report['after']:g} / 80    Ready {report['ready']}")
        for change in report["changes"]:
            lines.append(f"  {change['id']}  →  {change['value']}")
        findings = report["remaining"]
    else:
        project = report["project"]
        if project:
            modules = project["modules"]
            lines.append(
                f"{len(project['specifications'])} specifications    {sum(bool(m['test_imports']) for m in modules)}/{len(modules)} modules referenced in Python tests"
            )
        for p in report["plans"]:
            lines.append(
                f"{p['file']}    design {p['design']:g}/80    operation {p['runtime']:g}/20    checked runs {p['checked_runs']}"
            )
            if details:
                for change in p["proposals"]:
                    lines.append(f"  --approve {change['id']}  →  {change['value']}")
        findings = report["findings"]
        e = report["evidence"]
        if e["rejected"] or e["duplicates"]:
            lines.append(f"Ignored {e['rejected']} invalid and {e['duplicates']} duplicate records")
    for f in findings if details else findings[:8]:
        label = " · ".join(v for v in (f["file"], f["agent"], f["rule"]) if v)
        lines.append(f"  [{f['level']}] {label}   {f['action']}")
    if not details and len(findings) > 8:
        lines.append(f"{len(findings) - 8} more findings. Use prescribe for details.")
    return "\n".join(lines)


def overview(report):
    """Construct HTML from computed counts and fixed labels only."""
    project = report["project"] or {}
    plans = report["plans"]
    total = len(plans)
    counts = Counter(x["level"] for x in report["findings"])
    modules = project.get("modules", [])
    referenced = sum(bool(m["test_imports"]) for m in modules)
    summary = [
        ("Plans ready", f"{sum(p['ready'] for p in plans)} / {total}"),
        ("Checked runs", report["evidence"]["accepted"]),
        ("Blocking findings", counts["block"]),
        ("Items to review", counts["review"] + counts["info"]),
        ("Modules imported by tests", f"{referenced} / {len(modules)}"),
        ("Skipped files", len(project.get("skipped", []))),
    ]
    cards = "".join(f"<article><span>{label}</span><b>{value}</b></article>" for label, value in summary)
    scores = ""
    if plans:
        for i, item in enumerate(plans, 1):
            scores += f"<h3>Plan {i} · {'ready' if item['ready'] else 'blocked'}</h3>"
            for key, limit in (("design", 80), ("runtime", 20)):
                value = item[key]
                scores += f'<label>{key.title()}<progress value="{value:g}" max="{limit}"></progress><span>{value:g} / {limit}</span></label>'
    else:
        scores = "<p>No valid plans in this selection. Choose a blueprint to evaluate readiness.</p>"
    issues = Counter(f["rule"] for f in report["findings"])
    titles = {
        "test_link": "Module with no direct test import",
        "identity": "Model and family disagree",
        "secret_hygiene": "Possible embedded credential",
    }
    items = "".join(
        f"<li>{escape(titles.get(key, key.replace('_', ' ').title()))} <b>{num}</b></li>"
        for key, num in issues.most_common()
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline'">
<title>Agent Foundry Advanced · Audit</title>
<style>
*{{box-sizing:border-box}}body{{margin:0 auto;padding:5vw;max-width:920px;background:#f6f8f7;color:#173439;font:16px/1.6 system-ui,sans-serif}}
header{{color:#12654d;font-size:14px;letter-spacing:.05em;font-weight:700}}h1{{margin:12px 0 22px;line-height:1.15}}h2{{font-size:21px;border-top:1px solid #cbd9d6;padding-top:18px}}
section{{display:grid;gap:10px;grid-template-columns:repeat(3,1fr)}}article{{padding:16px;background:white;border:1px solid #d8e4df;border-radius:9px}}article b{{display:block;font-size:26px}}article span{{font-size:14px}}
label{{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:8px}}label span{{text-align:right;min-width:76px}}progress{{flex:1;min-width:30px;accent-color:#127059}}
li{{display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #dce7e4}}ul{{padding:0}}p{{color:#435959}}footer{{font-size:14px;margin-top:2em}}@media(max-width:540px){{section{{grid-template-columns:repeat(2,1fr)}}article{{padding:10px}}}}
</style></head><body><header>AGENT FOUNDRY ADVANCED</header>
<h1>Project audit · {escape(report["status"].title())}</h1><section>{cards}</section>
<h2>Readiness by plan</h2>{scores}
<h2>Findings by rule</h2><ul>{items or "<li>No findings</li>"}</ul>
<footer>Test imports show references only. Check for indirect tests before adding new ones. Checked runs count distinct matching local receipts. This overview omits names, paths, prompts and logs. Review the private JSON for details.</footer></body></html>
"""
