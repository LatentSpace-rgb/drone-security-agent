"""Tests for src/dsa/cli.py."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from dsa import cli

REPO_ROOT = Path(__file__).resolve().parents[1]
NIGHT_PATROL = REPO_ROOT / "data" / "scenarios" / "night_patrol.json"


def test_run_then_query_alerts_summary(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "run.db"

    assert cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "Run complete" in out
    assert "62 frames" in out

    assert cli.main(["query", "--db", str(db_path), "--vehicle-type", "truck"]) == 0
    out = capsys.readouterr().out
    assert "12:00:00" in out and "16:30:00" in out

    assert cli.main(["query", "--db", str(db_path), "--label", "truck"]) == 0
    out = capsys.readouterr().out
    assert "12:00:00" in out and "16:30:00" in out

    assert cli.main(["query", "--db", str(db_path), "--label", "van"]) == 0
    out = capsys.readouterr().out
    assert "12:45:00" in out

    assert cli.main(["query", "--db", str(db_path), "--from", "00:00:00", "--to", "01:00:00"]) == 0
    out = capsys.readouterr().out
    assert "00:01:00" in out

    assert cli.main(["query", "--db", str(db_path), "--activity", "loitering"]) == 0
    out = capsys.readouterr().out
    assert "loitering" in out

    assert cli.main(["query", "--db", str(db_path), "--text", "truck"]) == 0
    out = capsys.readouterr().out
    assert "12:00:00" in out

    assert cli.main(["alerts", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "repeat_vehicle_entry" in out

    assert cli.main(["alerts", "--db", str(db_path), "--severity", "critical"]) == 0
    out = capsys.readouterr().out
    assert "person_in_restricted_zone" in out
    assert "repeat_vehicle_entry" not in out

    assert cli.main(["summary", "--db", str(db_path)]) == 0
    out = capsys.readouterr().out
    assert "Context Memory summary" in out
    assert "Blue Ford F150" in out


def test_run_refuses_existing_db_without_overwrite(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "run.db"
    assert cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path)]) == 0
    capsys.readouterr()

    rc = cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path)])
    assert rc == 1
    assert "already exists" in capsys.readouterr().out


def test_run_overwrite_replaces_existing_db(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "run.db"
    assert cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path)]) == 0
    capsys.readouterr()

    rc = cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path), "--overwrite"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "deleted existing database" in out
    assert "Run complete" in out


def test_run_missing_scenario_file_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["run", str(tmp_path / "does_not_exist.json"), "--db", str(tmp_path / "run.db")])
    assert rc == 1
    assert "scenario file not found" in capsys.readouterr().out


def test_run_neither_scenario_nor_video_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["run", "--db", str(tmp_path / "run.db")])
    assert rc == 1
    assert "give either a scenario file or --video" in capsys.readouterr().out


def test_run_both_scenario_and_video_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(
        ["run", str(NIGHT_PATROL), "--video", str(tmp_path / "clip.mp4"), "--db", str(tmp_path / "run.db")]
    )
    assert rc == 1
    assert "not both" in capsys.readouterr().out


def test_run_missing_video_file_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["run", "--video", str(tmp_path / "does_not_exist.mp4"), "--db", str(tmp_path / "run.db")])
    assert rc == 1
    assert "video file not found" in capsys.readouterr().out


def test_query_missing_db_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["query", "--db", str(tmp_path / "nope.db"), "--label", "person"])
    assert rc == 1
    assert "database not found" in capsys.readouterr().out


def test_query_no_filters_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "run.db"
    cli.main(["run", str(NIGHT_PATROL), "--db", str(db_path)])
    capsys.readouterr()

    rc = cli.main(["query", "--db", str(db_path)])
    assert rc == 1
    assert "specify at least one of" in capsys.readouterr().out


def test_alerts_bad_severity_is_an_argparse_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main(["alerts", "--db", str(tmp_path / "x.db"), "--severity", "nonsense"])
    assert exc_info.value.code == 2


def test_summary_missing_db_gives_clear_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["summary", "--db", str(tmp_path / "nope.db")])
    assert rc == 1
    assert "database not found" in capsys.readouterr().out


def test_dsa_console_script_runs_end_to_end(tmp_path: Path) -> None:
    dsa_exe = shutil.which("dsa")
    if dsa_exe is None:
        pytest.skip("`dsa` console script not on PATH -- run `pip install -e .` first")
    db_path = tmp_path / "run.db"
    result = subprocess.run(
        [dsa_exe, "run", str(NIGHT_PATROL), "--db", str(db_path)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert "Run complete" in result.stdout
    assert db_path.exists()


def test_cli_module_runs_via_python_dash_m(tmp_path: Path) -> None:
    db_path = tmp_path / "run.db"
    result = subprocess.run(
        [sys.executable, "-m", "dsa.cli", "run", str(NIGHT_PATROL), "--db", str(db_path)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, result.stderr
    assert "Run complete" in result.stdout
