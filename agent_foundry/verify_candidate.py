"""Check a reviewed, combined, fast-forward candidate. No agent, checkout, merge or push."""

import argparse
import hashlib
import json
import os
import re
import subprocess as sp
import sys
import tempfile
import unicodedata
from pathlib import Path


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def safe_rel(path):
    parts = path.split("/")
    require(
        path
        and "\\" not in path
        and all(
            p not in {"", ".", ".."}
            and p.lower() not in {".git", ".env"}
            and not p.lower().startswith(".env.")
            and not p.endswith((" ", "."))
            and not re.search(r'[<>:"|?*\x00-\x1f]', p)
            and not re.fullmatch(r"(?i)(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", p)
            for p in parts
        ),
        "unsafe path, environment file or Windows alias",
    )
    return path


def snapshot(git, tree, dest):
    # Get exact tracked bytes, including export-ignore files. Reject linked files and submodules.
    blobs, names = [], {}
    for row in git("ls-tree", "-rz", tree).split(b"\0")[:-1]:
        meta, raw = row.split(b"\t", 1)
        mode, kind, oid = meta.split()
        require(kind == b"blob" and mode in (b"100644", b"100755"), "linked or non-regular file")
        rel = safe_rel(raw.decode("utf-8"))
        for i in range(1, len(rel.split("/")) + 1):
            part = "/".join(rel.split("/")[:i])
            alias = unicodedata.normalize("NFC", part).casefold()
            require(names.setdefault(alias, part) == part, "ambiguous path")
        blobs.append((oid, rel, mode))
    require(blobs, "empty tree")
    data = git("cat-file", "--batch", payload=b"".join(k + b"\n" for k, _, _ in blobs))
    pos = 0
    for oid, rel, mode in blobs:
        boundary = data.index(b"\n", pos)
        name, kind, size = data[pos:boundary].split()
        require(name == oid and kind == b"blob", "invalid object stream")
        start, pos = boundary + 1, boundary + 2 + int(size)
        require(data[pos - 1 : pos] == b"\n", "incomplete snapshot")
        target = dest / rel
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open("xb") as fh:
            fh.write(data[start : pos - 1])
        if mode == b"100755":
            target.chmod(0o755)


def reviewed_files(summary, repo, run_dir):
    require(
        summary["status"] == "passed"
        and Path(summary["workspace"]).resolve() == repo
        and Path(summary["run_dir"]).resolve() == run_dir
        and re.fullmatch("[a-f0-9]{32}", summary["trace_id"]),
        "wrong run or workspace",
    )
    agents, owners, reviewed = {}, {}, set()
    for item in summary["executions"]:
        aid = item["agent_id"]
        require(
            re.fullmatch("[a-z0-9][a-z0-9_-]{1,48}", aid)
            and aid not in agents
            and item["attempt"] == 0
            and item["status"] == "completed"
            and item["returncode"] == 0
            and Path(item["output_dir"]).resolve() == run_dir / "runs" / aid,
            "failed or repeated run",
        )
        agents[aid] = item
        for rel in item["applied_files"]:
            require(item["mode"] == "write" and rel not in owners, "ambiguous file owner")
            owners[safe_rel(rel)] = aid
    for gate in summary["gates"]:
        b, c, detail = gate["builder"], gate["critic"], gate["detail"]
        out = detail["output"]
        files = set(agents[b]["applied_files"])
        require(
            gate["passed"] is True
            and detail["returncode"] == 0
            and out["gate"] == "pass"
            and agents[b]["mode"] == "write"
            and agents[c]["mode"] == "read-only"
            and agents[b]["family"] != agents[c]["family"]
            and set(out["builder"]["files"]) == files
            and Path(out["builder"]["report"]).resolve() == run_dir / "runs" / b / "report.json"
            and any(
                Path(row["report"]).resolve() == run_dir / "runs" / c / "report.json"
                and row["status"] == "completed"
                and row["verdict"] == "pass"
                for row in out["critics"]
            )
            and all(out["coverage"].get(f) == "observed" for f in files),
            "missing review evidence",
        )
        reviewed.add(b)
    require(
        owners and reviewed == {k for k, a in agents.items() if a["mode"] == "write"},
        "missing review or no changes",
    )
    return owners


def check_commands(items):
    require(isinstance(items, list) and items, "required checks missing")
    for cmd in items:
        require(
            isinstance(cmd, list) and cmd and all(isinstance(s, str) and s and "\0" not in s for s in cmd),
            "use argv lists",
        )
    return items


def run_checks(commands, dest, wd, results):
    """Run trusted argv vectors and collect exit codes only. Never forward environment or logs."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {"PATH", "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC", "LANG", "LC_ALL", "SYSTEMDRIVE"}
    }
    clean.update(HOME=wd, USERPROFILE=wd, TMPDIR=wd, TMP=wd, TEMP=wd, PYTHONUTF8="1", CI="1")
    for i, cmd in enumerate(check_commands(commands), 1):
        row = {"check": i, "exit": None}
        results.append(row)
        try:
            res = sp.run(
                cmd,
                cwd=dest,
                env=clean,
                stdin=sp.DEVNULL,
                stdout=sys.stderr,
                timeout=180,
                shell=False,
                check=False,
            )
        except sp.TimeoutExpired:
            raise ValueError(f"check {i} timed out") from None
        except OSError:
            raise ValueError(f"check {i} could not start") from None
        row["exit"] = res.returncode
        require(res.returncode == 0, f"check {i} failed ({res.returncode})")


def verify(a):
    repo = Path(a.repo).resolve(strict=True)
    summary, policy = (Path(p).resolve(strict=True) for p in (a.summary, a.policy))
    require(
        not policy.is_relative_to(repo) and not summary.is_relative_to(repo),
        "keep the checks and run log outside the worker repository",
    )
    raw_policy, raw_summary = policy.read_bytes(), summary.read_bytes()
    rules, run = json.loads(raw_policy), json.loads(raw_summary)
    owners = reviewed_files(run, repo, summary.parent)
    require(
        isinstance(rules["scope"], list) and isinstance(rules["checks"], list) and rules["checks"],
        "required checks or scope missing",
    )
    scope = [safe_rel(s) for s in rules["scope"]]
    require(all(any(f == s or f.startswith(s + "/") for s in scope) for f in owners), "out of scope")
    check_commands(rules["checks"])
    require(a.target != a.branch and a.base != a.head, "need distinct branches and commits")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"
    )

    def git(*args, payload=None):
        return sp.run(
            ["git", *args], cwd=repo, input=payload, capture_output=True, check=True, timeout=60, env=env
        ).stdout

    def pin():
        require(Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() == repo, "wrong root")
        for branch, sha in [(a.target, a.base), (a.branch, a.head)]:
            ref = "refs/heads/" + branch
            git("check-ref-format", ref)
            require(
                git("rev-parse", "--verify", ref).decode().strip() == sha, "branch moved or SHA mismatch"
            )
        require(git("symbolic-ref", "HEAD").decode().strip() == "refs/heads/" + a.branch, "wrong checkout")
        require(
            not git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"),
            "dirty repository",
        )
        require((raw_policy, raw_summary) == (policy.read_bytes(), summary.read_bytes()), "input changed")

    pin()
    git("merge-base", "--is-ancestor", a.base, a.head)
    tree = git("rev-parse", a.head + "^{tree}").decode().strip()
    require(
        git("merge-tree", "--write-tree", a.base, a.head).decode().strip() == tree,
        "test the final combined commit again",
    )
    actual = (
        git("diff", "--no-renames", "--name-only", "-z", a.base, a.head, "--").decode().split("\0")[:-1]
    )
    require(set(actual) == set(owners), "unreviewed or missing changes")
    with tempfile.TemporaryDirectory(prefix="review-") as wd:
        root = Path(wd)
        dest = root / "candidate"
        dest.mkdir()
        snapshot(git, tree, dest)
        for rel, aid in owners.items():
            staged = summary.parent / "runs" / aid / "staged_owned" / rel
            file = dest / rel
            require(
                not staged.is_symlink()
                and staged.resolve().is_relative_to(summary.parent / "runs" / aid)
                and (
                    (not file.exists() and not staged.exists())
                    or (file.is_file() and staged.is_file() and file.read_bytes() == staged.read_bytes())
                ),
                "candidate differs from the staged worker output",
            )
        # Only a trusted, operator-reviewed test list is supported. This directory is NOT a security sandbox.
        run_checks(rules["checks"], dest, wd, [])
    pin()
    return {
        "status": "CHECKED",
        "run": run["trace_id"],
        "repository": str(repo),
        "target": a.target,
        "base": a.base,
        "branch": a.branch,
        "head": a.head,
        "tree": tree,
        "checks": len(rules["checks"]),
        "policy_sha256": hashlib.sha256(raw_policy).hexdigest(),
        "summary_sha256": hashlib.sha256(raw_summary).hexdigest(),
        "merged": False,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "summary", "policy", "target", "base", "branch", "head"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args), ensure_ascii=False))
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OSError,
        sp.SubprocessError,
    ) as err:
        print(
            json.dumps(
                {
                    "status": "ESCALATE",
                    "merged": False,
                    "reason": str(err) if isinstance(err, ValueError) else type(err).__name__,
                }
            )
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
