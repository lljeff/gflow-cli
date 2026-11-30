"""Generate character × pose × optional outfit images with gflow image i2i.

From the repository root, run:
    uv run python scripts/batch_generate.py --char-dir ./assets --dry-run --json

The base directory holds character PNGs, p/ holds pose PNGs and a.txt holds the
UTF-8 prompt. Results and batch_manifest.tsv go in out/. Supply --outfit-dir
to add a third reference. Use --help for file selection and recovery options.
"""

from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import os
import re
import struct
import subprocess
import sys
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from gflow_cli.errors import GFlowError
from gflow_cli.image_batch import ALLOWED_ASPECT_RATIOS, ALLOWED_MODELS, DEFAULT_MODEL
from gflow_cli.profile_lease import ProfileLease

FIELDS = ("output", "character", "pose", "outfit", "aspect", "status", "exit_code")
RESULTS = {"STARTED", "OK", "FAIL", "FAIL_MODERATION"}


@dataclass(frozen=True)
class Job:
    output: Path
    character: Path
    pose: Path
    outfit: Path | None
    aspect: str

    def mapping(self) -> dict[str, str]:
        return {
            "output": self.output.name,
            "character": str(self.character),
            "pose": str(self.pose),
            "outfit": str(self.outfit or ""),
            "aspect": self.aspect,
        }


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
    p.add_argument("--project", help="Existing Flow project ID for every combination")
    p.add_argument("--model", choices=ALLOWED_MODELS, default=DEFAULT_MODEL)
    p.add_argument(
        "--aspect", choices=ALLOWED_ASPECT_RATIOS, help="Default: nearest character aspect"
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--status", action="store_true", help="Report disk and manifest state")
    mode.add_argument("--dry-run", action="store_true", help="Validate and preview the batch")
    p.add_argument("--json", action="store_true", help="Machine-readable status or preview")
    p.add_argument(
        "--rerun-missing", action="store_true", help="Regenerate missing successful outputs"
    )
    p.add_argument("--retry-moderation", action="store_true", help="Retry previously refused jobs")
    p.add_argument(
        "--retry-interrupted", action="store_true", help="Resubmit unfinished jobs with no output"
    )
    return p


def pngs(files: list[Path] | None, directory: Path) -> list[Path]:
    paths = files or sorted(
        p
        for p in directory.iterdir()
        if p.suffix == ".png" and not p.name.startswith(".") and p.is_file()
    )
    if not paths:
        raise ValueError(f"No PNG files in {directory}")
    return [p.absolute() for p in paths]


def png_ratio(path: Path) -> float:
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


def make_jobs(args: argparse.Namespace, base: Path, out: Path) -> list[Job]:
    chars = pngs(args.char_file, base)
    poses = pngs(args.pose_file, args.pose_dir or base / "p")
    outfits = (
        pngs(args.outfit_file, args.outfit_dir or base)
        if args.outfit_file or args.outfit_dir
        else []
    )
    dimensions = {p: png_ratio(p) for p in set(chars + poses + outfits)}
    if any(p.parent.resolve() == out for p in dimensions):
        raise ValueError("Choose an output directory separate from the input directories")
    jobs: list[Job] = []
    seen: set[str] = set()
    for char in chars:
        aspect = args.aspect or nearest_aspect(dimensions[char])
        for step, (pose, outfit) in enumerate(itertools.product(poses, outfits or [None]), 1):
            name = output_name(char.stem, step)
            if name.casefold() in seen:
                raise ValueError(f"Output name collision: {name}")
            seen.add(name.casefold())
            jobs.append(Job(out / name, char, pose, outfit, aspect))
    return jobs


def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        rows = csv.DictReader(f, delimiter="\t", strict=True)
        if tuple(rows.fieldnames or ()) != FIELDS:
            raise ValueError(f"Unrecognized manifest: {path}")
        history = {}
        for row in rows:
            if None in row or None in row.values() or row["status"] not in RESULTS:
                raise ValueError(f"Incomplete manifest row at line {rows.line_num}: {path}")
            history[row["output"]] = row
    return history


def state(job: Job, row: dict[str, str]) -> str:
    if row and any(row[k] != v for k, v in job.mapping().items() if k != "aspect"):
        raise ValueError(
            f"{job.output.name} already maps to different inputs. Use a separate output directory."
        )
    if job.output.is_symlink() or (job.output.exists() and not job.output.is_file()):
        raise ValueError(f"Expected a regular output file: {job.output}")
    if row.get("status") == "STARTED":
        return "interrupted"
    if job.output.is_file():
        if job.output.stat().st_size == 0:
            return "empty_file"
        return "done" if row.get("status") in (None, "OK") else "failed_with_file"
    return {
        "OK": "ok_missing_on_disk",
        "FAIL_MODERATION": "moderation_blocked",
        "FAIL": "failed",
    }.get(row.get("status"), "pending")


def should_run(job: Job, status: str, args: argparse.Namespace) -> bool:
    return (
        status in {"pending", "failed"}
        or (status == "ok_missing_on_disk" and args.rerun_missing)
        or (status == "moderation_blocked" and args.retry_moderation)
        or (status == "interrupted" and args.retry_interrupted and not job.output.exists())
    )


def record(f: TextIO, job: Job, result: str, code: int | None) -> None:
    writer = csv.DictWriter(f, fieldnames=FIELDS, delimiter="\t")
    if f.tell() == 0:
        writer.writeheader()
    writer.writerow({**job.mapping(), "status": result, "exit_code": code})
    f.flush()
    os.fsync(f.fileno())


def generate(job: Job, prompt: str, args: argparse.Namespace, manifest: TextIO) -> bool:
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
    for path in (job.character, job.pose, job.outfit):
        if path:
            cmd.extend(["--ref", str(path)])
    for flag, value in (("--profile", args.profile), ("--project", args.project)):
        if value:
            cmd.extend([flag, value])
    cmd.extend(["--", prompt])
    record(manifest, job, "STARTED", None)
    code = subprocess.run(cmd, check=False).returncode  # noqa: S603 - fixed module, argv only
    if code < 0 or code == 130:
        # The child may have submitted the request before it was interrupted.
        raise KeyboardInterrupt
    success = code == 0 and job.output.is_file() and job.output.stat().st_size > 0
    result = "OK" if success else "FAIL"
    if code in (5, 41):  # ContentPolicyError in legacy and v2 exit-code modes
        result = "FAIL_MODERATION"
    record(manifest, job, result, code)
    print(f"{result} {job.output}", file=sys.stderr)
    return success


def batch(args: argparse.Namespace) -> int:
    base = args.char_file[0].parent if args.char_file else args.char_dir or Path.cwd()
    out = (args.output_dir or base / "out").resolve()
    manifest = out / "batch_manifest.tsv"
    jobs = make_jobs(args, base, out)
    prompt = ""
    if not args.status:
        prompt = (args.prompt_file or base / "a.txt").read_text(encoding="utf-8-sig").strip()
        if not prompt or "\0" in prompt:
            raise ValueError("Expected a nonempty prompt without NUL characters")
    readonly = args.status or args.dry_run
    if out.exists() and not out.is_dir():
        raise ValueError(f"Expected output directory: {out}")
    with nullcontext() if readonly else ProfileLease(out):
        history = load_manifest(manifest)
        items = []
        pending = []
        counts: Counter[str] = Counter()
        unresolved = False
        for job in jobs:
            status = state(job, history.get(job.output.name, {}))
            run = should_run(job, status, args)
            items.append({**job.mapping(), "state": status, "action": "run" if run else "skip"})
            counts[status] += 1
            if run:
                pending.append(job)
            elif status not in {"done", "ok_missing_on_disk"}:
                unresolved = True
        counts.update(total=len(jobs), planned=len(pending), skipped=len(jobs) - len(pending))
        if readonly:
            if args.json:
                report = {
                    "mode": "status" if args.status else "dry-run",
                    "output_dir": str(out),
                    "model": args.model,
                    "profile": args.profile,
                    "project": args.project,
                    "counts": counts,
                    "items": items,
                }
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                for item in items:
                    print(
                        f"{item['action']:4} {item['state']:20} {item['output']}  {item['aspect']}"
                    )
                print(f"{len(jobs)} combinations, {len(pending)} planned, output: {out}")
            return 0
        if not pending:
            print(f"No jobs to run. Use --status to inspect {out}", file=sys.stderr)
            return int(unresolved)
        out.mkdir(parents=True, exist_ok=True)
        with manifest.open("a", encoding="utf-8", newline="") as f:
            for job in pending:
                if not generate(job, prompt, args, f):
                    unresolved = True
        return int(unresolved)


def main(argv: list[str] | None = None) -> int:
    p = parser()
    args = p.parse_args(argv)
    if args.json and not (args.status or args.dry_run):
        p.error("--json requires --status or --dry-run")
    try:
        return batch(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, csv.Error, GFlowError) as exc:
        print(f"batch_generate: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
