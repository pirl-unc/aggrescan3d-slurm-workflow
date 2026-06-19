#!/usr/bin/env python3
"""Process an Aggrescan3D manifest concurrently within one Slurm allocation."""

from __future__ import annotations

import argparse
import concurrent.futures
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from aggrescan3d_common import (
    DEFAULT_CHAINS,
    DEFAULT_CONTAINER,
    DEFAULT_DISTANCE,
    DEFAULT_HOTSPOT_THRESHOLD,
    SUMMARY_COLUMNS,
    SUPPORTED_EXTENSIONS,
    default_output_dir,
    failed_summary_row,
    normalize_path,
    parse_chains,
    parse_manifest,
    read_single_summary,
    reusable_summary_row,
    sanitize_error,
    validate_existing_output,
    write_tsv_atomic,
)


def run_one_structure(
    *,
    structure_path: Path,
    single_script: Path,
    container_path: Path,
    requested_chains: Sequence[str] | None,
    all_chains: bool,
    distance: int,
    hotspot_threshold: float,
    force: bool,
    container_checksum: bool,
    apptainer: str,
) -> dict[str, Any]:
    output_dir = default_output_dir(structure_path)

    if not structure_path.is_file():
        return failed_summary_row(structure_path, output_dir, "Input structure does not exist")
    if structure_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        return failed_summary_row(
            structure_path,
            output_dir,
            f"Unsupported input extension: {structure_path.suffix}",
        )

    if not force:
        valid, _, existing_row = validate_existing_output(
            structure_path=structure_path,
            output_dir=output_dir,
            requested_chains=requested_chains,
            all_chains=all_chains,
            distance=distance,
            hotspot_threshold=hotspot_threshold,
            container_path=container_path,
        )
        if valid and existing_row is not None:
            return reusable_summary_row(existing_row)

    command = [
        sys.executable,
        str(single_script),
        str(structure_path),
        "--container",
        str(container_path),
        "--apptainer",
        apptainer,
        "--distance",
        str(distance),
        "--hotspot-threshold",
        str(hotspot_threshold),
        "--quiet",
    ]
    if all_chains:
        command.append("--all-chains")
    else:
        command.extend(["--chains", ",".join(requested_chains or ())])
    if force:
        command.append("--force")
    if container_checksum:
        command.append("--container-checksum")

    environment = os.environ.copy()
    environment.update(
        {
            "OMP_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
        }
    )
    completed = subprocess.run(
        command,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        error = sanitize_error(completed.stderr or completed.stdout)
        if not error:
            error = f"Single-model wrapper exited with status {completed.returncode}"
        try:
            row = read_single_summary(output_dir / "aggrescan3d_summary.tsv")
            row = {column: row.get(column, "") for column in SUMMARY_COLUMNS}
            row["Status"] = "failed"
            row["Error"] = row.get("Error") or error
            return row
        except Exception:
            return failed_summary_row(structure_path, output_dir, error)

    try:
        row = read_single_summary(output_dir / "aggrescan3d_summary.tsv")
        return {column: row.get(column, "") for column in SUMMARY_COLUMNS}
    except Exception as exc:
        return failed_summary_row(
            structure_path,
            output_dir,
            f"Completed process produced an invalid summary: {sanitize_error(exc)}",
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run Aggrescan3D static scoring for a manifest using a bounded worker pool. "
            "This script is intended to run inside one persistent Slurm allocation."
        )
    )
    parser.add_argument("manifest", help="Text file containing one structure path per line")
    parser.add_argument("final_tsv", help="Merged output TSV path")
    parser.add_argument(
        "--container", default=str(DEFAULT_CONTAINER), help="Aggrescan3D SIF path"
    )
    parser.add_argument(
        "--cpus", type=int, default=4, help="Concurrent one-CPU structure workers (default: 4)"
    )
    chain_group = parser.add_mutually_exclusive_group()
    chain_group.add_argument(
        "--chains",
        default=",".join(DEFAULT_CHAINS),
        help="Comma-separated chains to analyze (default: B)",
    )
    chain_group.add_argument("--all-chains", action="store_true")
    parser.add_argument(
        "--distance", type=int, choices=(5, 10), default=DEFAULT_DISTANCE
    )
    parser.add_argument(
        "--hotspot-threshold", type=float, default=DEFAULT_HOTSPOT_THRESHOLD
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--container-checksum", action="store_true")
    parser.add_argument("--apptainer", default="apptainer")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.cpus < 1:
        raise SystemExit("--cpus must be at least 1")

    manifest_path = normalize_path(args.manifest)
    final_tsv = normalize_path(args.final_tsv)
    container_path = normalize_path(args.container)
    requested_chains = None if args.all_chains else parse_chains(args.chains)
    single_script = Path(__file__).resolve().with_name("run_aggrescan3d_single.py")

    if not manifest_path.is_file():
        raise SystemExit(f"Manifest does not exist: {manifest_path}")
    if not single_script.is_file():
        raise SystemExit(f"Single-model wrapper not found: {single_script}")
    if not container_path.is_file():
        raise SystemExit(f"Container does not exist: {container_path}")

    structure_paths, duplicates = parse_manifest(manifest_path)
    for duplicate in duplicates:
        print(f"WARNING duplicate path ignored: {duplicate}", file=sys.stderr, flush=True)
    if not structure_paths:
        raise SystemExit("Manifest contains no structure paths")

    results_by_path: dict[Path, dict[str, Any]] = {}
    completed_count = 0
    total_count = len(structure_paths)

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.cpus) as executor:
        future_to_path = {
            executor.submit(
                run_one_structure,
                structure_path=structure_path,
                single_script=single_script,
                container_path=container_path,
                requested_chains=requested_chains,
                all_chains=args.all_chains,
                distance=args.distance,
                hotspot_threshold=args.hotspot_threshold,
                force=args.force,
                container_checksum=args.container_checksum,
                apptainer=args.apptainer,
            ): structure_path
            for structure_path in structure_paths
        }
        for future in concurrent.futures.as_completed(future_to_path):
            structure_path = future_to_path[future]
            try:
                row = future.result()
            except Exception as exc:
                row = failed_summary_row(
                    structure_path,
                    default_output_dir(structure_path),
                    f"Unhandled worker exception: {sanitize_error(exc)}",
                )
            results_by_path[structure_path] = row
            completed_count += 1
            print(
                f"[{completed_count}/{total_count}] {row['Status']}: {structure_path}",
                flush=True,
            )

    ordered_rows = [results_by_path[path] for path in structure_paths]
    write_tsv_atomic(final_tsv, ordered_rows, SUMMARY_COLUMNS)

    counts = Counter(str(row["Status"]) for row in ordered_rows)
    print(f"computed={counts.get('computed', 0)}", flush=True)
    print(f"existing={counts.get('existing', 0)}", flush=True)
    print(f"failed={counts.get('failed', 0)}", flush=True)
    print(f"final_tsv={final_tsv}", flush=True)
    return 1 if counts.get("failed", 0) else 0


if __name__ == "__main__":
    raise SystemExit(main())
