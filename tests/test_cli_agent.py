"""Tests for the `dsa ask`/`dsa chat`/`dsa summarize` CLI commands
(Part 8). Forces ANTHROPIC_API_KEY unset via an autouse fixture, so these
can never reach a real LLM regardless of host shell state.
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest

from dsa import cli

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"


@pytest.fixture(autouse=True)
def _no_real_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(scope="module")
def db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp = tmp_path_factory.mktemp("cli_agent_db")
    path = tmp / "run.db"
    assert cli.main(["run", str(NIGHT_PATROL), "--db", str(path), "--log", str(tmp / "events.log")]) == 0
    return path


def test_ask_one_shot(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["ask", "--db", str(db_path), "--offline", "show all truck events"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "12:00:00" in out and "16:30:00" in out


def test_summarize_shortcut(db_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["summarize", "--db", str(db_path), "--offline"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Blue Ford F150" in out


def test_ask_missing_db_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["ask", "--db", str(tmp_path / "nope.db"), "--offline", "anything"])
    assert rc == 1
    assert "database not found" in capsys.readouterr().out


def test_chat_multiturn_followup_resolution(db_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Proves follow-up resolution works end to end through the CLI, not
    just the Agent class directly: a scripted multi-line stdin drives one
    `dsa chat` session, and the second answer must resolve "it" to the
    truck queried in the first turn."""
    scripted_input = "show all truck events\nwhen did it leave?\nexit\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(scripted_input))

    rc = cli.main(["chat", "--db", str(db_path), "--offline"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "12:00:00" in out  # from the first turn's answer
    assert "12:02:00" in out and "frame 32" in out  # from the follow-up's answer
