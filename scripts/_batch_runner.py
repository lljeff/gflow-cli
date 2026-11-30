"""Local batch execution, read-only previews and durable resume records."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from gflow_cli.errors import CONTENT_SAFETY_REASONS, GFlowError
from gflow_cli.profile_lease import ProfileLease


@dataclass(frozen=True)
class Job:
    output: Path
    aspect: str
    inputs: dict[str, str]
    alt_suffixes: tuple[str, ...] = ()

    def mapping(self) -> dict[str, str]:
        return {"output": self.output.name, **self.inputs, "aspect": self.aspect}

    def output_candidates(self) -> tuple[Path, ...]:
        seen = {self.output.suffix.lower()}
        candidates = [self.output]
        for suffix in self.alt_suffixes:
            if suffix.lower() not in seen:
                seen.add(suffix.lower())
                candidates.append(self.output.with_suffix(suffix))
        return tuple(candidates)


def existing_output(job: Job) -> Path | None:
    found: Path | None = None
    for candidate in job.output_candidates():
        if candidate.is_symlink() or (candidate.exists() and not candidate.is_file()):
            raise ValueError(f"Expected a regular output file: {candidate}")
        if candidate.is_file() and found is None:
            found = candidate
    return found


RESULTS = {"STARTED", "OK", "FAIL", "FAIL_MODERATION", "FAIL_UNCERTAIN"}
# Batch-wide terminal exit codes (CLI usage, auth, config/lock, model/host, credits/cap):
# continuing the loop with the same flags and account would only repeat the failure.
FATAL_EXIT_CODES = frozenset({2, 3, 8, 11, 12, 13, 14, 17, 18, 24, 36, 37, 38, 39, 45})
PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,128}$")


def resolve_output_dir(output_dir: Path | None, default: Path) -> Path:
    raw = output_dir or default
    if raw.is_symlink() and not raw.is_dir():
        raise ValueError(f"Expected output directory: {raw}")
    out = raw.resolve()
    if out.exists() and not out.is_dir():
        raise ValueError(f"Expected output directory: {out}")
    return out


def add_resume_options(p: argparse.ArgumentParser, *, allow_uncertain: bool = False) -> None:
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
    if allow_uncertain:
        p.add_argument(
            "--retry-uncertain",
            action="store_true",
            help="Resubmit failed jobs whose billing status was uncertain",
        )


def load_manifest(path: Path, fields: tuple[str, ...]) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        rows = csv.DictReader(f, delimiter="\t", strict=True)
        if tuple(rows.fieldnames or ()) != fields:
            raise ValueError(
                f"Unexpected manifest format at {path}. Use a separate output directory."
            )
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
    actual = existing_output(job)
    if row.get("status") == "STARTED":
        return "interrupted"
    if actual is not None:
        if actual.stat().st_size == 0:
            return "empty_file"
        return "done" if row.get("status") in (None, "OK") else "failed_with_file"
    return {
        "OK": "ok_missing_on_disk",
        "FAIL_MODERATION": "moderation_blocked",
        "FAIL_UNCERTAIN": "uncertain_failure",
        "FAIL": "failed",
    }.get(row.get("status", ""), "pending")


def should_run(job: Job, status: str, args: argparse.Namespace) -> bool:
    has_output = existing_output(job) is not None
    return (
        status in {"pending", "failed"}
        or (status == "ok_missing_on_disk" and args.rerun_missing)
        or (status == "moderation_blocked" and args.retry_moderation)
        or (status == "interrupted" and args.retry_interrupted and not has_output)
        or (
            status == "uncertain_failure"
            and bool(getattr(args, "retry_uncertain", False))
            and not has_output
        )
    )


def record(f: TextIO, job: Job, result: str, code: int | None) -> None:
    writer = csv.DictWriter(f, fieldnames=(*job.mapping(), "status", "exit_code"), delimiter="\t")
    if f.tell() == 0:
        writer.writeheader()
    writer.writerow({**job.mapping(), "status": result, "exit_code": code})
    f.flush()
    os.fsync(f.fileno())


def _parse_json(text: str | None) -> dict[str, object] | None:
    if not text:
        return None
    try:
        data: object = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _classify_failure(code: int, stdout: str | None, *, check_charged: bool) -> str:
    if code in (5, 41):  # ContentPolicyError in legacy and v2 exit-code modes
        return "FAIL_MODERATION"
    if not check_charged:
        return "FAIL"
    payload = _parse_json(stdout)
    if payload is None:
        return "FAIL_UNCERTAIN"
    reasons = payload.get("failure_reasons")
    if isinstance(reasons, list) and any(
        isinstance(reason, str) and reason in CONTENT_SAFETY_REASONS for reason in reasons
    ):
        return "FAIL_MODERATION"
    error = payload.get("error")
    charged = error.get("charged") if isinstance(error, dict) else payload.get("charged")
    return "FAIL" if charged == "no" else "FAIL_UNCERTAIN"


def generate(
    job: Job, cmd: list[str], manifest: TextIO, *, check_charged: bool = False
) -> tuple[bool, int]:
    record(manifest, job, "STARTED", None)
    if check_charged:
        proc = subprocess.run(  # noqa: S603 - fixed module, argv only
            cmd,
            check=False,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.stdout:
            sys.stdout.write(proc.stdout)
            sys.stdout.flush()
        stdout: str | None = proc.stdout
    else:
        proc = subprocess.run(cmd, check=False)  # noqa: S603 - fixed module, argv only
        stdout = None
    code = proc.returncode
    if code < 0 or code == 130:
        # The child may have submitted the request before it was interrupted.
        raise KeyboardInterrupt
    actual = existing_output(job)
    success = code == 0 and actual is not None and actual.stat().st_size > 0
    result = "OK" if success else _classify_failure(code, stdout, check_charged=check_charged)
    record(manifest, job, result, code)
    print(f"{result} {actual or job.output}", file=sys.stderr)
    return success, code


def run_batch(
    args: argparse.Namespace,
    base: Path,
    out: Path,
    jobs: list[Job],
    command: Callable[[Job, str, argparse.Namespace], list[str]],
    metadata: dict[str, object] | None = None,
    *,
    check_charged: bool = False,
) -> int:
    if args.profile is not None and not args.profile.strip():
        raise ValueError("--profile must be nonempty")
    if args.project is not None and not PROJECT_ID_RE.fullmatch(args.project):
        raise ValueError("--project must be 1-128 chars of letters, digits, or hyphens")
    manifest = out / "batch_manifest.tsv"
    fields = (*jobs[0].mapping(), "status", "exit_code")
    prompt = ""
    if not args.status:
        prompt = (args.prompt_file or base / "a.txt").read_text(encoding="utf-8-sig").strip()
        if not prompt or "\0" in prompt:
            raise ValueError("Expected a nonempty prompt without NUL characters")
    readonly = args.status or args.dry_run
    if out.exists() and not out.is_dir():
        raise ValueError(f"Expected output directory: {out}")
    with nullcontext() if readonly else ProfileLease(out):
        history = load_manifest(manifest, fields)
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
                    **(metadata or {}),
                    "counts": counts,
                    "items": items,
                }
                print(json.dumps(report, ensure_ascii=False, indent=2))
            else:
                for item in items:
                    print(
                        f"{item['action']:4} {item['state']:20} {item['output']}  {item['aspect']}"
                    )
                print(f"{len(jobs)} jobs, {len(pending)} planned, output: {out}")
            return 0
        if not pending:
            print(f"No jobs to run. Use --status to inspect {out}", file=sys.stderr)
            return int(unresolved)
        out.mkdir(parents=True, exist_ok=True)
        with manifest.open("a", encoding="utf-8", newline="") as f:
            for index, job in enumerate(pending, 1):
                success, code = generate(
                    job, command(job, prompt, args), f, check_charged=check_charged
                )
                if not success:
                    unresolved = True
                    if code in FATAL_EXIT_CODES:
                        remaining = len(pending) - index
                        if remaining:
                            print(
                                f"Stopping batch after exit code {code}; "
                                f"{remaining} remaining job(s) not submitted.",
                                file=sys.stderr,
                            )
                        break
        return int(unresolved)


def run_main(
    p: argparse.ArgumentParser, batch: Callable[[argparse.Namespace], int], argv: list[str] | None
) -> int:
    args = p.parse_args(argv)
    if args.json and not (args.status or args.dry_run):
        p.error("--json requires --status or --dry-run")
    try:
        return batch(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, csv.Error, GFlowError) as exc:
        print(f"{p.prog}: {exc}", file=sys.stderr)
        return 2
