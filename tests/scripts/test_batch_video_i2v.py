from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from scripts import batch_video_i2v as video


def frame(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 16), "blue").save(path)
    return path


@pytest.mark.parametrize("paired", [False, True])
def test_run_and_resume(
    tmp_path: Path,
    paired: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    start = frame(tmp_path / "start" / "a.png")
    end = frame(tmp_path / "end" / "a.png")
    (start.parent / "a.txt").write_text("-pan slowly", encoding="utf-8")
    args = ["--initial-frame-dir", str(start.parent), "--max-credits", "0"]
    if paired:
        args.extend(["--end-frame-dir", str(end.parent)])
    assert video.main([*args, "--dry-run", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["model"] == "omni-flash"
    assert report["items"][0]["initial_frame"] == str(start)
    assert report["items"][0]["end_frame"] == (str(end) if paired else "")
    assert report["counts"]["planned"] == report["concurrency"] == 1
    assert not (start.parent / "out-video").exists()
    calls = []

    def run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        assert cmd[3:5] == ["video", "i2v"]
        assert cmd[cmd.index("--initial-frame") + 1] == str(start)
        assert ("--end-frame" in cmd) == paired
        if paired:
            assert cmd[cmd.index("--end-frame") + 1] == str(end)
        assert "--ref" not in cmd
        assert "--json" in cmd
        assert cmd[cmd.index("--max-credits") + 1] == "0"
        assert cmd[-2:] == ["--", "-pan slowly"]
        Path(cmd[cmd.index("--out-file") + 1]).write_bytes(b"test video")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "ok"}\n')

    monkeypatch.setattr(subprocess, "run", run)
    assert video.main(args) == video.main(args) == 0
    assert len(calls) == 1


def test_unmatched_directory_fails_before_submission(tmp_path: Path) -> None:
    start = frame(tmp_path / "start/1.png")
    end = frame(tmp_path / "end/2.png")
    assert (
        video.main(
            [
                "--initial-frame-dir",
                str(start.parent),
                "--end-frame-dir",
                str(end.parent),
                "--status",
            ]
        )
        == 2
    )
    assert not (start.parent / "out-video").exists()


def test_duration_respects_end_frame_and_default_model(tmp_path: Path) -> None:
    start = frame(tmp_path / "first.png")
    args = ["--initial-frame", str(start), "--status"]
    assert video.main([*args, "--duration", "10"]) == 0
    assert video.main([*args, "--duration", "11"]) == 2
    assert video.main([*args, "--model", "veo-lite", "--duration", "10"]) == 2
    assert video.main([*args, "--model", "omni-1.2", "--duration", "15"]) == 0
    assert (
        video.main([*args, "--model", "omni-1.2", "--duration", "11", "--end-frame", str(start)])
        == 2
    )


def test_real_cli_accepts_named_frames(tmp_path: Path) -> None:
    start = frame(tmp_path / "first.png")
    end = frame(tmp_path / "last.jpg")
    (tmp_path / "a.txt").write_text("-pan", encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable,
            video.__file__,
            "--initial-frame",
            str(start),
            "--end-frame",
            str(end),
            "--profile",
            "no-session-i2v-test",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 1
    assert "No session for profile" in result.stdout + result.stderr
    with (tmp_path / "out-video" / "batch_manifest.tsv").open(encoding="utf-8", newline="") as f:
        row = list(csv.DictReader(f, delimiter="\t"))[-1]
    assert (row["status"], row["exit_code"]) == ("FAIL", "2")


def test_uncertain_billed_failures_require_explicit_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = frame(tmp_path / "clip.png")
    (tmp_path / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame", str(start)]
    calls: list[list[str]] = []

    def timeout_after_submit(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        payload = {
            "status": "fail",
            "error": {
                "class": "TransportTimeoutError",
                "charged": "maybe",
                "next_action": "reconcile",
                "exit_code": 9,
            },
        }
        return subprocess.CompletedProcess(cmd, 9, stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", timeout_after_submit)
    assert video.main(args) == 1
    assert len(calls) == 1
    capsys.readouterr()
    assert video.main([*args, "--status", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["counts"]["uncertain_failure"] == 1
    assert report["counts"]["planned"] == 0
    assert report["items"][0]["state"] == "uncertain_failure"
    # Plain resume must not double-bill an uncertain failure.
    assert video.main(args) == 1
    assert len(calls) == 1
    # Explicit opt-in retries once the operator has reconciled.
    assert video.main([*args, "--retry-uncertain"]) == 1
    assert len(calls) == 2


def test_uncharged_failure_retries_automatically_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = frame(tmp_path / "clip.png")
    (tmp_path / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame", str(start), "--max-credits", "5"]
    calls: list[list[str]] = []

    def over_cap(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        payload = {
            "status": "fail",
            "error": {
                "class": "CreditCapExceededError",
                "charged": "no",
                "next_action": "fix_input",
                "exit_code": 45,
            },
        }
        return subprocess.CompletedProcess(cmd, 45, stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", over_cap)
    assert video.main(args) == 1
    assert video.main(args) == 1
    assert len(calls) == 2


def test_post_submit_safety_failure_is_moderation_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = frame(tmp_path / "clip.png")
    (tmp_path / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame", str(start)]
    calls: list[list[str]] = []

    def safety_fail(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        payload = {
            "status": "fail",
            "command": "video i2v",
            "succeeded": False,
            "failure_reasons": ["PUBLIC_ERROR_UNSAFE_GENERATION"],
            "charged": "maybe",
            "next_action": "reconcile",
        }
        return subprocess.CompletedProcess(cmd, 1, stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", safety_fail)
    assert video.main(args) == 1
    capsys.readouterr()
    assert video.main([*args, "--status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["moderation_blocked"] == 1
    assert video.main(args) == 1
    assert video.main([*args, "--retry-uncertain"]) == 1
    assert len(calls) == 1
    assert video.main([*args, "--retry-moderation"]) == 1
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("returncode", "stdout"),
    [
        (1, "not json"),
        (0, '{"status": "ok"}'),  # exited 0 without creating the MP4
    ],
)
def test_unreadable_or_missing_output_fails_closed(
    tmp_path: Path,
    returncode: int,
    stdout: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = frame(tmp_path / "clip.png")
    (tmp_path / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame", str(start)]
    calls: list[list[str]] = []

    def fail_closed(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout)

    monkeypatch.setattr(subprocess, "run", fail_closed)
    assert video.main(args) == 1
    assert video.main(args) == 1
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("returncode", "charged", "first_state"),
    [
        (45, "no", "failed"),
        (37, "no", "failed"),
        (3, "maybe", "uncertain_failure"),
    ],
)
def test_fatal_exit_stops_remaining_clips(
    tmp_path: Path,
    returncode: int,
    charged: str,
    first_state: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("001.png", "002.png"):
        frame(tmp_path / "start" / name)
    (tmp_path / "start" / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame-dir", str(tmp_path / "start")]
    calls: list[list[str]] = []

    def fail_fatal(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        payload = {"status": "fail", "error": {"charged": charged, "exit_code": returncode}}
        return subprocess.CompletedProcess(cmd, returncode, stdout=json.dumps(payload))

    monkeypatch.setattr(subprocess, "run", fail_fatal)
    assert video.main(args) == 1
    assert len(calls) == 1
    err = capsys.readouterr().err
    assert f"exit code {returncode}" in err
    assert video.main([*args, "--status", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [(i["output"], i["state"]) for i in items] == [
        ("001.mp4", first_state),
        ("002.mp4", "pending"),
    ]


def test_per_clip_failure_continues_remaining_clips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("001.png", "002.png"):
        frame(tmp_path / "start" / name)
    (tmp_path / "start" / "a.txt").write_text("slow pan", encoding="utf-8")
    args = ["--initial-frame-dir", str(tmp_path / "start")]
    calls: list[list[str]] = []

    def fail_then_succeed(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if len(calls) == 1:
            return subprocess.CompletedProcess(cmd, 41, stdout='{"status": "fail"}')
        Path(cmd[cmd.index("--out-file") + 1]).write_bytes(b"ok video")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "ok"}')

    monkeypatch.setattr(subprocess, "run", fail_then_succeed)
    assert video.main(args) == 1
    assert len(calls) == 2


def test_resume_and_status_normalize_dotdot_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = frame(tmp_path / "start" / "a.png")
    end = frame(tmp_path / "end" / "a.png")
    (start.parent / "a.txt").write_text("slow pan", encoding="utf-8")
    calls: list[list[str]] = []

    def run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        Path(cmd[cmd.index("--out-file") + 1]).write_bytes(b"ok video")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "ok"}')

    monkeypatch.setattr(subprocess, "run", run)
    assert (
        video.main(["--initial-frame-dir", str(start.parent), "--end-frame-dir", str(end.parent)])
        == 0
    )
    dotdot_args = [
        "--initial-frame-dir",
        str(tmp_path / "end" / ".." / "start"),
        "--end-frame-dir",
        str(tmp_path / "start" / ".." / "end"),
    ]
    capsys.readouterr()
    assert video.main([*dotdot_args, "--status", "--json"]) == 0
    counts = json.loads(capsys.readouterr().out)["counts"]
    assert counts["done"] == 1 and counts["planned"] == 0
    assert video.main(dotdot_args) == 0
    assert len(calls) == 1


def test_preflight_validation_edge_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    start = frame(tmp_path / "start" / "001.png")
    end = frame(tmp_path / "end" / "001.png")
    (start.parent / "a.txt").write_text("slow pan", encoding="utf-8")

    # Mixing single-file and directory flags.
    assert video.main(["--initial-frame", str(start), "--end-frame-dir", str(end.parent)]) == 2
    assert video.main(["--initial-frame-dir", str(start.parent), "--end-frame", str(end)]) == 2

    # Negative --max-credits.
    assert video.main(["--initial-frame", str(start), "--max-credits", "-1", "--dry-run"]) == 2

    # Invalid --project and empty --profile caught during --dry-run.
    assert (
        video.main(
            [
                "--initial-frame",
                str(start),
                "--project",
                "https://flow.google.com/project/abc",
                "--dry-run",
            ]
        )
        == 2
    )
    assert video.main(["--initial-frame", str(start), "--profile", "  ", "--dry-run"]) == 2

    # Dangling symlink --output-dir caught during --dry-run.
    broken_out = tmp_path / "broken-out"
    broken_out.symlink_to(tmp_path / "does-not-exist")
    assert (
        video.main(["--initial-frame", str(start), "--output-dir", str(broken_out), "--dry-run"])
        == 2
    )

    # Human-readable dry-run reports "jobs", not "combinations".
    capsys.readouterr()
    assert video.main(["--initial-frame", str(start), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "1 jobs, 1 planned" in out

    # Stem collision in directory mode fails before creating output dir.
    frame(tmp_path / "start" / "001.jpg")
    assert video.main(["--initial-frame-dir", str(start.parent), "--dry-run"]) == 2
    assert not (start.parent / "out-video").exists()


def test_manifest_rejects_end_frame_change_in_same_output_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = frame(tmp_path / "a.png")
    end = frame(tmp_path / "b.png")
    (tmp_path / "a.txt").write_text("slow pan", encoding="utf-8")

    def run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        Path(cmd[cmd.index("--out-file") + 1]).write_bytes(b"ok video")
        return subprocess.CompletedProcess(cmd, 0, stdout='{"status": "ok"}')

    monkeypatch.setattr(subprocess, "run", run)
    assert video.main(["--initial-frame", str(start)]) == 0
    assert video.main(["--initial-frame", str(start), "--end-frame", str(end), "--status"]) == 2


def test_multi_clip_pairs_and_checks_whole_batch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for folder in ("start", "end"):
        for name in ("002.jpg", "001.png"):
            frame(tmp_path / folder / name)
    args = [
        "--initial-frame-dir",
        str(tmp_path / "start"),
        "--end-frame-dir",
        str(tmp_path / "end"),
    ]
    assert video.main([*args, "--status", "--json"]) == 0
    items = json.loads(capsys.readouterr().out)["items"]
    assert [
        (Path(i["initial_frame"]).name, Path(i["end_frame"]).name, i["output"]) for i in items
    ] == [("001.png", "001.png", "001.mp4"), ("002.jpg", "002.jpg", "002.mp4")]
    (tmp_path / "start/a.txt").write_text("pan", encoding="utf-8")
    (tmp_path / "end/002.jpg").write_bytes(b"broken")
    assert video.main(args) == 2
    assert not (tmp_path / "start/out-video").exists()
