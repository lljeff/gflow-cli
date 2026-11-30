"""One Flow image generation through the standalone batch script."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image
from pytest_bdd import given, scenarios, then, when

scenarios("../features/batch_generate_script.feature")
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "batch_generate.py"


@given("a batch directory containing a character PNG, a pose PNG and a prompt")
def prepare(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    Image.new("RGB", (128, 128), "navy").save(tmp_path / "c01.png")
    Image.new("RGB", (128, 128), "gold").save(tmp_path / "p" / "p1.png")
    (tmp_path / "a.txt").write_text("Blend both colors into a ceramic tile.", encoding="utf-8")


@when("the batch script submits the combination through gflow")
def run_batch(tmp_path: Path, e2e_env: dict[str, str]) -> None:
    subprocess.run(
        [sys.executable, str(SCRIPT), "--char-dir", str(tmp_path)],
        check=True,
        env=e2e_env,
        timeout=600,
    )


@then("the numbered output is a readable image and a second run plans no submissions")
def check_resume(tmp_path: Path, e2e_env: dict[str, str]) -> None:
    with Image.open(tmp_path / "out" / "c02.png") as image:
        image.load()
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--char-dir", str(tmp_path), "--dry-run", "--json"],
        check=True,
        capture_output=True,
        env=e2e_env,
        timeout=60,
    )
    assert json.loads(result.stdout)["counts"]["planned"] == 0
