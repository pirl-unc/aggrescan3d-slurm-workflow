#!/usr/bin/env python3
"""Submit one persistent Slurm allocation for an Aggrescan3D manifest."""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from aggrescan3d_common import (
    DEFAULT_CHAINS,
    DEFAULT_CONTAINER,
    DEFAULT_DISTANCE,
    DEFAULT_HOTSPOT_THRESHOLD,
    normalize_path,
    parse_chains,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Submit a manifest-driven Aggrescan3D job using one Slurm allocation and "
            "a bounded in-job worker pool."
        )
    )
    parser.add_argument("manifest", help="Manifest containing one structure path per line")
    parser.add_argument("slurm_log_dir", help="Directory for %x_%j.out and %x_%j.err")
    parser.add_argument("final_tsv", help="Merged final TSV path")
    parser.add_argument("--job-suffix", default="", help="Optional Slurm job-name suffix")
    parser.add_argument("--container", default=str(DEFAULT_CONTAINER))
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--memory", default="4G")
    parser.add_argument("--time", default="01:00:00")
    parser.add_argument("--partition")
    parser.add_argument("--account")
    parser.add_argument("--apptainer", default="apptainer")
    chain_group = parser.add_mutually_exclusive_group()
    chain_group.add_argument("--chains", default=",".join(DEFAULT_CHAINS))
    chain_group.add_argument("--all-chains", action="store_true")
    parser.add_argument("--distance", type=int, choices=(5, 10), default=DEFAULT_DISTANCE)
    parser.add_argument(
        "--hotspot-threshold", type=float, default=DEFAULT_HOTSPOT_THRESHOLD
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--container-checksum", action="store_true")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the sbatch command without submitting",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.cpus < 1:
        raise SystemExit("--cpus must be at least 1")

    manifest_path = normalize_path(args.manifest)
    log_dir = normalize_path(args.slurm_log_dir)
    final_tsv = normalize_path(args.final_tsv)
    container_path = normalize_path(args.container)
    requested_chains = None if args.all_chains else parse_chains(args.chains)
    runner = Path(__file__).resolve().with_name("run_aggrescan3d_manifest.py")

    if not manifest_path.is_file():
        raise SystemExit(f"Manifest does not exist: {manifest_path}")
    if not runner.is_file():
        raise SystemExit(f"Manifest runner not found: {runner}")
    if not container_path.is_file():
        raise SystemExit(f"Container does not exist: {container_path}")

    log_dir.mkdir(parents=True, exist_ok=True)
    final_tsv.parent.mkdir(parents=True, exist_ok=True)

    runner_command = [
        sys.executable,
        str(runner),
        str(manifest_path),
        str(final_tsv),
        "--container",
        str(container_path),
        "--cpus",
        str(args.cpus),
        "--distance",
        str(args.distance),
        "--hotspot-threshold",
        str(args.hotspot_threshold),
        "--apptainer",
        args.apptainer,
    ]
    if args.all_chains:
        runner_command.append("--all-chains")
    else:
        runner_command.extend(["--chains", ",".join(requested_chains or ())])
    if args.force:
        runner_command.append("--force")
    if args.container_checksum:
        runner_command.append("--container-checksum")

    suffix = args.job_suffix.strip()
    job_name = "aggrescan3d" + (f"_{suffix}" if suffix else "")
    sbatch_command = [
        "sbatch",
        "--job-name",
        job_name,
        "--cpus-per-task",
        str(args.cpus),
        "--mem",
        args.memory,
        "--time",
        args.time,
        "--output",
        str(log_dir / "%x_%j.out"),
        "--error",
        str(log_dir / "%x_%j.err"),
    ]
    if args.partition:
        sbatch_command.extend(["--partition", args.partition])
    if args.account:
        sbatch_command.extend(["--account", args.account])
    sbatch_command.extend(["--wrap", shlex.join(runner_command)])

    print(shlex.join(sbatch_command))
    if args.dry_run:
        return 0

    if shutil.which("sbatch") is None:
        raise SystemExit("sbatch executable was not found")
    completed = subprocess.run(sbatch_command, check=False)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
