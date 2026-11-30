"""Opt-in end-to-end check using one billed I2V clip."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import av
import pytest
from PIL import Image
from pytest_bdd import given, scenarios, then, when

scenarios("../features/batch_video_i2v.feature")
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "batch_video_i2v.py"


@given("two local frames and a motion prompt", target_fixture="i2v_args")
def inputs(tmp_path: Path) -> list[str]:
    start, end = tmp_path / "blue.png", tmp_path / "gold.png"
    for path, color in [(start, "navy"), (end, "gold")]:
        Image.new("RGB", (256, 144), color).save(path)
    (tmp_path / "a.txt").write_text("Gradually fade from blue to gold.", encoding="utf-8")
    return [
        sys.executable,
        str(SCRIPT),
        "--initial-frame",
        str(start),
        "--end-frame",
        str(end),
        "--aspect",
        "16:9",
    ]


@when("the I2V batch script generates their clip")
def submit(i2v_args: list[str], e2e_env: dict[str, str]) -> None:
    if os.environ.get("GFLOW_CLI_E2E_RUN_VIDEO") != "1":
        pytest.skip("set GFLOW_CLI_E2E_RUN_VIDEO=1 to spend Veo credits")
    subprocess.run(i2v_args, env=e2e_env, check=True, timeout=900)


@then("the MP4 has a decodable frame and the batch reports the clip as done")
def verify(i2v_args: list[str], tmp_path: Path, e2e_env: dict[str, str]) -> None:
    with av.open(str(tmp_path / "out-video/blue.mp4")) as clip:
        assert next(clip.decode(video=0)).width > 0
    status = subprocess.run(
        [*i2v_args, "--status", "--json"], env=e2e_env, capture_output=True, check=True, timeout=30
    )
    counts = json.loads(status.stdout)["counts"]
    assert counts["done"] == 1 and counts["planned"] == 0
