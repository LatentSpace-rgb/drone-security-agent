"""Tests for scripts/preflight.py's pure, cheap-to-test logic only --
parsing dsa subcommands out of README.md's real text, and the secret/
binary filename matchers. The git/pytest/network-touching checks are
exercised for real only by actually running scripts/preflight.py itself
(per Part 12's own final instruction), not mocked here.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import preflight as pf  # noqa: E402 -- must follow the sys.path insert


def test_extract_dsa_subcommands_finds_all_known_ones() -> None:
    text = """
    dsa run data/scenarios/night_patrol.json --db out/demo.db
    dsa query --db out/demo.db --vehicle-type truck
    dsa alerts --db out/demo.db --severity critical
    dsa summary --db out/demo.db
    dsa ask --db out/demo.db "What happened?" --offline
    dsa chat --db out/demo.db --offline
    dsa summarize --db out/demo.db --offline
    """
    assert pf._extract_dsa_subcommands_from_readme(text) == [
        "alerts", "ask", "chat", "query", "run", "summarize", "summary",
    ]


def test_extract_dsa_subcommands_ignores_unknown_words_after_dsa() -> None:
    text = "dsa frobnicate --db out/demo.db\ndsa run data/scenarios/x.json"
    assert pf._extract_dsa_subcommands_from_readme(text) == ["run"]


def test_extract_dsa_subcommands_empty_text() -> None:
    assert pf._extract_dsa_subcommands_from_readme("") == []


def test_extract_dsa_subcommands_deduplicates() -> None:
    text = "dsa run a.json\ndsa run b.json --overwrite"
    assert pf._extract_dsa_subcommands_from_readme(text) == ["run"]


def test_secret_name_patterns_match_expected_names() -> None:
    matching = [".env", ".env.local", "secrets.yaml", "my-secret-key.txt", "credentials.json", "api_key.txt", "apikey.py"]
    for name in matching:
        assert any(p.search(name) for p in pf._SECRET_NAME_PATTERNS), f"{name!r} should match"


def test_secret_name_patterns_do_not_match_normal_files() -> None:
    normal = ["README.md", "config/vocab.yaml", "src/dsa/cli.py", "tests/test_models.py"]
    for name in normal:
        assert not any(p.search(name) for p in pf._SECRET_NAME_PATTERNS), f"{name!r} should NOT match"


def test_binary_extensions_cover_db_and_video() -> None:
    for ext in (".db", ".db-wal", ".db-shm", ".mp4"):
        assert f"file{ext}".endswith(pf._BINARY_EXTENSIONS)
    assert not "file.py".endswith(pf._BINARY_EXTENSIONS)


def test_anthropic_key_pattern_matches_a_realistic_key_shape() -> None:
    import re

    fake_key = "sk-ant-" + "x" * 30  # built at runtime -- never a literal key-shaped string in this file
    assert re.search(pf._ANTHROPIC_KEY_PATTERN, fake_key) is not None


def test_anthropic_key_pattern_does_not_match_prose_mentioning_the_prefix() -> None:
    import re

    prose = "A real Anthropic key always starts with sk-ant- followed by random characters."
    assert re.search(pf._ANTHROPIC_KEY_PATTERN, prose) is None


def test_anthropic_key_pattern_does_not_match_its_own_source_line() -> None:
    """The exact concern that prompted this fix: the stricter pattern
    must not flag preflight.py's own definition of itself."""
    import re

    source_line = f"_ANTHROPIC_KEY_PATTERN = r{pf._ANTHROPIC_KEY_PATTERN!r}"
    assert re.search(pf._ANTHROPIC_KEY_PATTERN, source_line) is None


def test_check_result_holds_name_passed_detail() -> None:
    result = pf.CheckResult("example check", True, "all good")
    assert result.name == "example check"
    assert result.passed is True
    assert result.detail == "all good"
