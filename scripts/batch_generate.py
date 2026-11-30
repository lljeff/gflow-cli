"""Generate character × pose × optional outfit images with gflow image i2i.

From the repository root, run:
    uv run python scripts/batch_generate.py --char-dir ./assets --dry-run --json

The base directory holds character PNGs, p/ holds pose PNGs and a.txt holds the
UTF-8 prompt. Results and batch_manifest.tsv go in out/. Supply --outfit-dir
to add a third reference. Use --help for file selection and recovery options.
"""

from __future__ import annotations

import argparse
import itertools
import math
import re
import struct
import sys
from pathlib import Path

from gflow_cli.api.client import MAX_IMAGE_BYTES
from gflow_cli.image_batch import ALLOWED_ASPECT_RATIOS, ALLOWED_MODELS, DEFAULT_MODEL

if __package__:
    from . import _batch_runner as runner
else:  # python scripts/<entry>.py
    import _batch_runner as runner


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    for role in ("char", "pose", "outfit"):
        group = p.add_mutually_exclusive_group()
        group.add_argument(f"--{role}-dir", type=Path, help="Directory of PNG files")
        group.add_argument(
            f"--{role}-file", type=Path, action="append", help="One PNG (repeatable)"
        )
    p.add_argument("--prompt-file", type=Path, help="UTF-8 prompt (default: BASE/a.txt)")
    p.add_argument("--output-dir", type=Path, help="Destination (default: BASE/out)")
    p.add_argument("--profile", help="gflow profile")
    p.add_argument(
        "--project",
        help="Existing Flow project ID to reuse across combinations (avoids re-uploading refs)",
    )
    p.add_argument("--model", choices=ALLOWED_MODELS, default=DEFAULT_MODEL)
    p.add_argument(
        "--aspect", choices=ALLOWED_ASPECT_RATIOS, help="Default: nearest character aspect"
    )
    runner.add_resume_options(p)
    return p


def pngs(files: list[Path] | None, directory: Path) -> list[Path]:
    paths = files or sorted(
        p
        for p in directory.iterdir()
        if p.suffix.lower() == ".png" and not p.name.startswith(".") and p.is_file()
    )
    if not paths:
        raise ValueError(f"No PNG files in {directory}")
    return [p.absolute() for p in paths]


def png_ratio(path: Path) -> float:
    if not path.is_file():
        raise ValueError(f"Expected a local PNG file: {path}")
    size = path.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image too large ({size / 1_048_576:.1f} MiB > "
            f"{MAX_IMAGE_BYTES // 1_048_576} MiB limit): {path}"
        )
    with path.open("rb") as f:
        header = f.read(24)
    if len(header) != 24 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise ValueError(f"Invalid PNG header: {path}")
    w, h = struct.unpack(">II", header[16:])
    if not w or not h:
        raise ValueError(f"Invalid PNG dimensions: {path}")
    return w / h


def nearest_aspect(ratio: float) -> str:
    def distance(aspect: str) -> float:
        w, h = map(int, aspect.split(":"))
        return abs(math.log(ratio / (w / h)))

    return min(ALLOWED_ASPECT_RATIOS, key=distance)


def output_name(stem: str, step: int) -> str:
    digits = re.search(r"[0-9]+$", stem)
    if digits:
        number = str(int(digits[0]) + step).zfill(len(digits[0]))
        return f"{stem[: digits.start()]}{number}.png"
    return f"{stem}{step}.png"


def make_jobs(args: argparse.Namespace, base: Path, out: Path) -> list[runner.Job]:
    chars = pngs(args.char_file, base)
    poses = pngs(args.pose_file, args.pose_dir or base / "p")
    outfits = (
        pngs(args.outfit_file, args.outfit_dir or base)
        if args.outfit_file or args.outfit_dir
        else []
    )
    dimensions = {p: png_ratio(p) for p in set(chars + poses + outfits)}
    if any(out in {p.parent.resolve(), p.resolve().parent} for p in dimensions):
        raise ValueError("Choose an output directory separate from the input directories")
    jobs: list[runner.Job] = []
    seen: set[str] = set()
    for char in chars:
        aspect = args.aspect or nearest_aspect(dimensions[char])
        for step, (pose, outfit) in enumerate(itertools.product(poses, outfits or [None]), 1):
            name = output_name(char.stem, step)
            if name.casefold() in seen:
                raise ValueError(f"Output name collision: {name}")
            seen.add(name.casefold())
            jobs.append(
                runner.Job(
                    out / name,
                    aspect,
                    {
                        "character": str(char.resolve()),
                        "pose": str(pose.resolve()),
                        "outfit": str(outfit.resolve()) if outfit else "",
                    },
                    alt_suffixes=(".jpg", ".jpeg", ".webp"),
                )
            )
    return jobs


def command(job: runner.Job, prompt: str, args: argparse.Namespace) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "gflow_cli",
        "image",
        "i2i",
        "--model",
        args.model,
        "--aspect",
        job.aspect,
        "--out-file",
        str(job.output),
    ]
    for path in job.inputs.values():
        if path:
            cmd.extend(["--ref", str(path)])
    for flag, value in (("--profile", args.profile), ("--project", args.project)):
        if value:
            cmd.extend([flag, value])
    cmd.extend(["--", prompt])
    return cmd


def batch(args: argparse.Namespace) -> int:
    base = args.char_file[0].parent if args.char_file else args.char_dir or Path.cwd()
    out = runner.resolve_output_dir(args.output_dir, base / "out")
    jobs = make_jobs(args, base, out)
    return runner.run_batch(args, base, out, jobs, command)


def main(argv: list[str] | None = None) -> int:
    return runner.run_main(parser(), batch, argv)


if __name__ == "__main__":
    raise SystemExit(main())
