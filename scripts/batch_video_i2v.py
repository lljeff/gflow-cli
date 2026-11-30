"""Generate MP4 clips sequentially from an initial frame and an optional end frame.

Pass --initial-frame FILE [--end-frame FILE] for one job, or --initial-frame-dir
DIR [--end-frame-dir DIR] for a batch paired by exact filename. Use --dry-run
--json for an offline preview. Each submitted clip may spend Flow credits.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from gflow_cli.api.client import validate_image_file
from gflow_cli.api.video import VideoModel, validate_duration_for_model
from gflow_cli.cli_models import build_catalog

if __package__:
    from . import _batch_runner as runner
else:
    import _batch_runner as runner

DEFAULT_MODEL = "omni-flash"
EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    for role in ("initial", "end"):
        group = p.add_mutually_exclusive_group(required=role == "initial")
        group.add_argument(f"--{role}-frame", type=Path, help="One local frame")
        group.add_argument(f"--{role}-frame-dir", type=Path, help="Directory of local frames")
    p.add_argument(
        "--prompt-file",
        type=Path,
        help="UTF-8 motion prompt (default: initial frame directory/a.txt)",
    )
    p.add_argument(
        "--output-dir", type=Path, help="Default: out-video/ in the initial frame directory"
    )
    p.add_argument("--aspect", choices=("9:16", "16:9"), default="9:16")
    p.add_argument(
        "--model",
        choices=[alias for m in build_catalog()["video"]["models"] for alias in m["aliases"]],
        default=DEFAULT_MODEL,
    )
    p.add_argument("--duration", type=int, help="Clip length in seconds (model-specific)")
    p.add_argument(
        "--max-credits",
        type=int,
        help="Maximum quoted cost per clip; gflow applies its configured default when omitted",
    )
    p.add_argument("--profile", help="gflow profile")
    p.add_argument("--project", help="Existing Flow project ID")
    runner.add_resume_options(p, allow_uncertain=True)
    return p


def frames(directory: Path) -> dict[str, Path]:
    files = {
        p.name: p
        for p in sorted(directory.iterdir())
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in EXTENSIONS
    }
    if not files:
        raise ValueError(f"No frame images in {directory}")
    return files


def frame_pairs(args: argparse.Namespace) -> list[tuple[Path, Path | None]]:
    if args.initial_frame:
        if args.end_frame_dir:
            raise ValueError("--initial-frame takes --end-frame FILE for a paired clip")
        return [(args.initial_frame, args.end_frame)]
    if args.end_frame:
        raise ValueError("--initial-frame-dir takes --end-frame-dir DIR for paired clips")
    starts = frames(args.initial_frame_dir)
    ends = frames(args.end_frame_dir) if args.end_frame_dir else {}
    if args.end_frame_dir and starts.keys() != ends.keys():
        raise ValueError(f"Unpaired filenames: {', '.join(sorted(starts.keys() ^ ends.keys()))}")
    return [(path, ends.get(name)) for name, path in starts.items()]


async def make_jobs(args: argparse.Namespace, out: Path) -> list[runner.Job]:
    jobs = []
    seen: set[str] = set()
    for start, end in frame_pairs(args):
        for path in (start, end):
            if path is not None:
                if not path.is_file():
                    raise ValueError(f"Expected a local image file: {path}")
                await validate_image_file(path)
        inputs = {
            "initial_frame": str(start.resolve()),
            "end_frame": str(end.resolve()) if end else "",
        }
        output = out / (start.stem + ".mp4")
        if output.name.casefold() in seen:
            raise ValueError(f"Output name collision: {output.name}")
        seen.add(output.name.casefold())
        jobs.append(runner.Job(output, args.aspect, inputs))
    return jobs


def command(job: runner.Job, prompt: str, args: argparse.Namespace) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "gflow_cli",
        "video",
        "i2v",
        "--initial-frame",
        job.inputs["initial_frame"],
        "--out-file",
        str(job.output),
        "--aspect",
        job.aspect,
        "--model",
        args.model,
        "--json",
    ]
    if job.inputs["end_frame"]:
        cmd.extend(["--end-frame", job.inputs["end_frame"]])
    for flag, value in (
        ("--duration", args.duration),
        ("--max-credits", args.max_credits),
        ("--profile", args.profile),
        ("--project", args.project),
    ):
        if value is not None:
            cmd.extend([flag, str(value)])
    return [*cmd, "--", prompt]


def batch(args: argparse.Namespace) -> int:
    validate_duration_for_model(
        VideoModel.from_cli(args.model or DEFAULT_MODEL),
        args.duration,
        end_frame=bool(args.end_frame or args.end_frame_dir),
    )
    if args.max_credits is not None and args.max_credits < 0:
        raise ValueError("--max-credits must be nonnegative")
    base = args.initial_frame.parent if args.initial_frame else args.initial_frame_dir
    out = runner.resolve_output_dir(args.output_dir, base / "out-video")
    jobs = asyncio.run(make_jobs(args, out))
    return runner.run_batch(
        args,
        base,
        out,
        jobs,
        command,
        {
            "media": "video",
            "concurrency": 1,
            "duration": args.duration,
            "max_credits": args.max_credits,
        },
        check_charged=True,
    )


def main(argv: list[str] | None = None) -> int:
    return runner.run_main(parser(), batch, argv)


if __name__ == "__main__":
    raise SystemExit(main())
