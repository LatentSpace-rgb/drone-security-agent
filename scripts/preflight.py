"""Part 12: a single command that checks the repo is submission-ready.
Prints PASS/FAIL per check and exits 1 if any check fails, 0 otherwise.
Every check is real (subprocess/git/filesystem), never assumed.

Usage:
    python scripts/preflight.py
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_REQUIRED_FILES = [
    "README.md",
    "docs/REPORT.md",
    "docs/ARCHITECTURE.md",
    "docs/TESTING.md",
    "docs/BENCHMARKS.md",
    "docs/EXPERIMENTS.md",
    "docs/AI_USAGE.md",
]

# A detected label is reported, not the literal value -- never echo the
# actual tracked-file contents or a matched key fragment back to the
# terminal, in case this is ever run against a repo that genuinely has one.
_SECRET_NAME_PATTERNS = [
    re.compile(r"\.env(\.|$)", re.IGNORECASE),
    re.compile(r"secret", re.IGNORECASE),
    re.compile(r"credential", re.IGNORECASE),
    re.compile(r"api[_-]?key", re.IGNORECASE),
]
_BINARY_EXTENSIONS = (".db", ".db-wal", ".db-shm", ".mp4")


class CheckResult:
    def __init__(self, name: str, passed: bool, detail: str) -> None:
        self.name = name
        self.passed = passed
        self.detail = detail


def _run_git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True
    )


def check_required_files() -> CheckResult:
    missing = [f for f in _REQUIRED_FILES if not (REPO_ROOT / f).exists()]
    diagrams_dir = REPO_ROOT / "docs" / "diagrams"
    mmd_files = list(diagrams_dir.glob("*.mmd")) if diagrams_dir.exists() else []
    svg_files = list(diagrams_dir.glob("*.svg")) if diagrams_dir.exists() else []
    if not mmd_files:
        missing.append("docs/diagrams/*.mmd (none found)")
    if not svg_files:
        missing.append("docs/diagrams/*.svg (none found)")
    if missing:
        return CheckResult("Required files exist", False, f"missing: {', '.join(missing)}")
    return CheckResult(
        "Required files exist", True,
        f"all {len(_REQUIRED_FILES)} docs present; {len(mmd_files)} .mmd + {len(svg_files)} .svg in docs/diagrams/",
    )


def check_pytest_passes() -> CheckResult:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-m", "not slow", "-q"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    last_line = next((line for line in reversed(proc.stdout.splitlines()) if line.strip()), "")
    if proc.returncode != 0:
        return CheckResult(
            "pytest -m \"not slow\" passes", False,
            f"exit code {proc.returncode}; last line: {last_line!r} -- run it yourself to see the failure(s)",
        )
    return CheckResult("pytest -m \"not slow\" passes", True, last_line)


def check_no_tracked_binaries_or_secrets() -> CheckResult:
    proc = _run_git("ls-files")
    if proc.returncode != 0:
        return CheckResult("No tracked .db/.mp4/secret-looking files", False, "git ls-files failed -- is this a git repo?")
    tracked = proc.stdout.splitlines()
    bad: list[str] = []
    for path in tracked:
        if path.endswith(_BINARY_EXTENSIONS):
            bad.append(path)
            continue
        name = Path(path).name
        if any(pattern.search(name) for pattern in _SECRET_NAME_PATTERNS):
            bad.append(path)
    if bad:
        return CheckResult(
            "No tracked .db/.mp4/secret-looking files", False,
            f"{len(bad)} file(s) tracked that shouldn't be: {', '.join(bad[:5])}{'...' if len(bad) > 5 else ''} "
            f"-- run `git rm --cached <file>` and add a .gitignore rule, then commit",
        )
    return CheckResult("No tracked .db/.mp4/secret-looking files", True, f"{len(tracked)} tracked files checked, none matched")


#: matches a realistic Anthropic API key *shape* -- the "sk-ant-" prefix
#: followed by at least 20 key-charset characters -- not the bare prefix
#: alone. The bare prefix appears as plain prose in this very file, in
#: docs/AI_USAGE.md, and in docs/SUBMISSION_CHECKLIST.md (all describing
#: this check, none containing a real key); a plain substring match
#: wrongly flagged all three. Written as a regex, not 20 literal
#: key-charset characters, so this line itself can never match its own
#: pattern (see test_preflight.py for a direct check of that).
_ANTHROPIC_KEY_PATTERN = r"sk-ant-[A-Za-z0-9_-]{20,}"


def check_no_committed_anthropic_key() -> CheckResult:
    proc = _run_git("grep", "-nE", _ANTHROPIC_KEY_PATTERN)
    if proc.returncode == 1:  # grep's own "no matches" exit code
        return CheckResult("No committed Anthropic API key (sk-ant-...)", True, "git grep found no matches")
    if proc.returncode == 0:
        hits = [":".join(line.split(":", 2)[:2]) for line in proc.stdout.splitlines()]  # file:line, not the matched text
        return CheckResult(
            "No committed Anthropic API key (sk-ant-...)", False,
            f"found in: {', '.join(hits)} -- rotate the key immediately, then remove it and commit "
            f"(consider it compromised even after removal, since it was pushed)",
        )
    return CheckResult("No committed Anthropic API key (sk-ant-...)", False, f"git grep failed (exit {proc.returncode})")


def check_gitignore_covers_videos_and_out() -> CheckResult:
    gitignore_path = REPO_ROOT / ".gitignore"
    if not gitignore_path.exists():
        return CheckResult(".gitignore covers data/videos and out/", False, ".gitignore does not exist -- create one")
    content = gitignore_path.read_text(encoding="utf-8")
    missing = []
    if "data/videos" not in content:
        missing.append("data/videos")
    if "out/" not in content and "out" not in content.split():
        missing.append("out/")
    if missing:
        return CheckResult(
            ".gitignore covers data/videos and out/", False,
            f"missing rule(s) for: {', '.join(missing)} -- add them to .gitignore and commit",
        )
    return CheckResult(".gitignore covers data/videos and out/", True, "both rules present")


def _extract_dsa_subcommands_from_readme(readme_text: str) -> list[str]:
    """Parses `dsa <subcommand>` invocations out of README.md's real text
    (fenced code blocks), rather than hardcoding a duplicate list that
    could silently drift from what the README actually documents."""
    known = {"run", "query", "alerts", "summary", "ask", "chat", "summarize"}
    found: set[str] = set()
    for match in re.finditer(r"\bdsa\s+([a-z]+)\b", readme_text):
        if match.group(1) in known:
            found.add(match.group(1))
    return sorted(found)


def check_dsa_subcommands_help() -> CheckResult:
    readme_path = REPO_ROOT / "README.md"
    if not readme_path.exists():
        return CheckResult("Every `dsa <subcommand> --help` in README works", False, "README.md not found")
    subcommands = _extract_dsa_subcommands_from_readme(readme_path.read_text(encoding="utf-8"))
    if not subcommands:
        return CheckResult("Every `dsa <subcommand> --help` in README works", False, "no `dsa <subcommand>` invocations found in README.md")
    dsa_exe = REPO_ROOT / ".venv" / "Scripts" / "dsa.exe"
    dsa_cmd = str(dsa_exe) if dsa_exe.exists() else "dsa"
    failed = []
    for sub in subcommands:
        proc = subprocess.run([dsa_cmd, sub, "--help"], capture_output=True, text=True)
        if proc.returncode != 0:
            failed.append(sub)
    if failed:
        return CheckResult(
            "Every `dsa <subcommand> --help` in README works", False,
            f"failed: {', '.join(failed)} (of {len(subcommands)} found in README) -- run `dsa <sub> --help` yourself to see the error",
        )
    return CheckResult("Every `dsa <subcommand> --help` in README works", True, f"{len(subcommands)} subcommand(s) checked: {', '.join(subcommands)}")


def check_working_tree_clean() -> CheckResult:
    proc = _run_git("status", "--porcelain")
    if proc.returncode != 0:
        return CheckResult("Working tree is clean", False, "git status failed -- is this a git repo?")
    if proc.stdout.strip():
        n = len(proc.stdout.splitlines())
        return CheckResult(
            "Working tree is clean", False,
            f"{n} uncommitted change(s) -- run `git status` to review, then `git add` + `git commit` before submitting",
        )
    return CheckResult("Working tree is clean", True, "no uncommitted changes")


def check_branch_pushed() -> CheckResult:
    branch_proc = _run_git("rev-parse", "--abbrev-ref", "HEAD")
    if branch_proc.returncode != 0:
        return CheckResult("Branch is pushed", False, "could not determine current branch -- is this a git repo?")
    branch = branch_proc.stdout.strip()

    upstream_proc = _run_git("rev-parse", "@{u}")
    if upstream_proc.returncode != 0:
        return CheckResult(
            "Branch is pushed", False,
            f"'{branch}' has no upstream configured -- run `git push -u origin {branch}` to set one and push",
        )
    local = _run_git("rev-parse", "HEAD").stdout.strip()
    upstream = upstream_proc.stdout.strip()
    if local != upstream:
        return CheckResult(
            "Branch is pushed", False,
            f"local HEAD ({local[:8]}) != upstream ({upstream[:8]}) -- run `git push` to push your latest commits",
        )
    return CheckResult("Branch is pushed", True, f"'{branch}' matches its upstream ({local[:8]})")


def main() -> int:
    checks = [
        check_required_files,
        check_pytest_passes,
        check_no_tracked_binaries_or_secrets,
        check_no_committed_anthropic_key,
        check_gitignore_covers_videos_and_out,
        check_dsa_subcommands_help,
        check_working_tree_clean,
        check_branch_pushed,
    ]
    results = [check() for check in checks]

    print("=== scripts/preflight.py ===\n")
    width = max(len(r.name) for r in results)
    any_failed = False
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        any_failed = any_failed or not r.passed
        print(f"[{status}] {r.name.ljust(width)}  {r.detail}")

    print()
    if any_failed:
        print("Overall: FAIL -- see the FAIL line(s) above for what to do.")
        return 1
    print("Overall: PASS -- repo looks submission-ready by these checks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
