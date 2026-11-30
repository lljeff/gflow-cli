from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

from scripts import batch_generate as batch


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    for filename in ("c01.png", "p/p1.png", "p/p2.png", "o/look.png"):
        path = tmp_path / filename
        path.parent.mkdir(exist_ok=True)
        Image.new("RGB", (9, 16)).save(path)
    (tmp_path / "a.txt").write_text("-keep subject\nmatch pose", encoding="utf-8")
    return tmp_path


def test_dry_run_and_resume(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--char-dir", str(workspace), "--outfit-dir", str(workspace / "o")]
    assert batch.main([*args, "--dry-run", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["planned"] == 2
    assert not (workspace / "out").exists()
    calls: list[list[str]] = []

    def generate(cmd: list[str], *, check: bool) -> subprocess.CompletedProcess[bytes]:
        calls.append(cmd)
        output = Path(cmd[cmd.index("--out-file") + 1])
        output.write_bytes((workspace / "c01.png").read_bytes())
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", generate)
    assert batch.main(args) == 0
    refs = [calls[0][i + 1] for i, token in enumerate(calls[0]) if token == "--ref"]
    assert refs == [str(workspace / f) for f in ("c01.png", "p/p1.png", "o/look.png")]
    assert calls[0][-2:] == ["--", "-keep subject\nmatch pose"]
    assert calls[0][calls[0].index("--aspect") + 1] == "9:16"
    (workspace / "out" / "c02.png").unlink()
    assert batch.main(args) == 0
    assert len(calls) == 2
    assert batch.main([*args, "--rerun-missing"]) == 0
    assert len(calls) == 3
    assert batch.main([*args, "--pose-file", str(workspace / "p/p2.png")]) == 2
    assert len(calls) == 3
    (workspace / "a.txt").unlink()
    capsys.readouterr()
    assert batch.main([*args, "--status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["done"] == 2


def test_policy_failure_and_retry(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["--char-dir", str(workspace), "--pose-file", str(workspace / "p/p1.png")]
    codes = []

    def refuse(cmd: list[str], *, check: bool) -> subprocess.CompletedProcess[bytes]:
        codes.append(41)
        return subprocess.CompletedProcess(cmd, 41)

    monkeypatch.setattr(subprocess, "run", refuse)
    assert batch.main(args) == 1
    batch.main(args)
    assert len(codes) == 1
    assert batch.main([*args, "--retry-moderation"]) == 1
    assert len(codes) == 2


def test_interrupt_is_not_replayed(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = ["--char-dir", str(workspace), "--pose-file", str(workspace / "p/p1.png")]

    def interrupt(cmd: list[str], *, check: bool) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess, "run", interrupt)
    assert batch.main(args) == 130
    assert batch.main(args) == 1
    assert batch.main([*args, "--retry-interrupted"]) == 130


def test_preflight_collision_before_output(workspace: Path) -> None:
    (workspace / "c02.png").write_bytes((workspace / "c01.png").read_bytes())
    assert batch.main(["--char-dir", str(workspace)]) == 2
    assert not (workspace / "out").exists()


def test_script_reaches_installed_cli_in_empty_home(workspace: Path) -> None:
    # The test suite isolates GFLOW_CLI_HOME. This exercises both process entry
    # points and Click's parsing of the leading "-" prompt without contacting Flow.
    proc = subprocess.run(
        [
            sys.executable,
            batch.__file__,
            "--char-dir",
            str(workspace),
            "--pose-file",
            str(workspace / "p/p1.png"),
            "--profile",
            "no-session-batch-test",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 1
    assert "No session for profile" in proc.stdout + proc.stderr
    with (workspace / "out" / "batch_manifest.tsv").open(encoding="utf-8", newline="") as f:
        row = list(csv.DictReader(f, delimiter="\t"))[-1]
    assert (row["status"], row["exit_code"]) == ("FAIL", "2")


def test_resume_normalizes_dotdot_paths(
    workspace: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def generate(cmd: list[str], *, check: bool) -> subprocess.CompletedProcess[bytes]:
        Path(cmd[cmd.index("--out-file") + 1]).write_bytes((workspace / "c01.png").read_bytes())
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(subprocess, "run", generate)
    assert (
        batch.main(["--char-dir", str(workspace), "--pose-file", str(workspace / "p/p1.png")]) == 0
    )
    capsys.readouterr()
    assert (
        batch.main(
            [
                "--char-dir",
                str(workspace / "p" / ".."),
                "--pose-file",
                str(workspace / "o" / ".." / "p" / "p1.png"),
                "--status",
                "--json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["counts"]["done"] == 1
