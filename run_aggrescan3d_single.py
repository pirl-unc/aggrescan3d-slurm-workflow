#!/usr/bin/env python3
"""Run Aggrescan3D static scoring for one PDB or mmCIF structure."""

from __future__ import annotations

import argparse
import contextlib
import csv
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

from aggrescan3d_common import (
    DEFAULT_CHAINS,
    DEFAULT_CONTAINER,
    DEFAULT_DISTANCE,
    DEFAULT_HOTSPOT_THRESHOLD,
    RESIDUE_COLUMNS,
    SCHEMA_VERSION,
    SUMMARY_COLUMNS,
    SUPPORTED_EXTENSIONS,
    build_bind_arguments,
    default_output_dir,
    failed_summary_row,
    normalize_path,
    parse_chains,
    read_single_summary,
    reusable_summary_row,
    sanitize_error,
    validate_existing_output,
    write_json_atomic,
    write_tsv_atomic,
)

A3D_EXECUTABLE = os.environ.get("A3D_EXECUTABLE", "/opt/conda/bin/aggrescan")
A3D_PYTHON = os.environ.get("A3D_PYTHON", "/opt/conda/bin/python")
RESIDUE_PATTERN = re.compile(r"^\s*(-?\d+)([A-Za-z]?)\s*$")


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256_file(path: Path, chunk_size: int = 8 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def get_file_record(path: Path) -> dict[str, Any]:
    stat_result = path.stat()
    return {
        "size_bytes": stat_result.st_size,
        "mtime_ns": stat_result.st_mtime_ns,
    }


@contextlib.contextmanager
def output_lock(output_dir: Path) -> Iterator[None]:
    lock_path = output_dir.parent / f"{output_dir.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)


def atomically_replace_directory(temporary_dir: Path, final_dir: Path) -> None:
    backup_dir: Path | None = None
    try:
        if final_dir.exists():
            backup_dir = final_dir.with_name(
                f"{final_dir.name}.backup.{os.getpid()}.{uuid.uuid4().hex}"
            )
            os.replace(final_dir, backup_dir)
        os.replace(temporary_dir, final_dir)
        if backup_dir is not None:
            shutil.rmtree(backup_dir, ignore_errors=True)
    except Exception:
        if not final_dir.exists() and backup_dir is not None and backup_dir.exists():
            os.replace(backup_dir, final_dir)
        raise


def load_structure_with_gemmi(path: Path):
    try:
        import gemmi
    except ImportError as exc:
        raise RuntimeError(
            "Gemmi is required on the host for PDB/mmCIF conversion. Install with: "
            "python3 -m pip install --user gemmi==0.7.4"
        ) from exc

    try:
        structure = gemmi.read_structure(str(path))
    except Exception as exc:
        raise ValueError(f"Gemmi could not read structure: {path}: {exc}") from exc
    if len(structure) == 0:
        raise ValueError(f"Structure contains no models: {path}")
    return gemmi, structure


def count_protein_ca_atoms(chain: Any) -> int:
    return sum(1 for residue in chain if residue.find_atom("CA", "*") is not None)


def prepare_selected_pdb(
    *,
    input_path: Path,
    output_path: Path,
    requested_chains: Sequence[str] | None,
    all_chains: bool,
) -> dict[str, Any]:
    gemmi, structure = load_structure_with_gemmi(input_path)
    model = structure[0]
    available_chains = [chain.name for chain in model]
    if not available_chains:
        raise ValueError("The first model contains no chains.")

    selected_chains = available_chains if all_chains else list(requested_chains or ())
    missing_chains = [chain for chain in selected_chains if chain not in available_chains]
    if missing_chains:
        raise ValueError(
            f"Requested chain(s) not found: {','.join(missing_chains)}. "
            f"Available chains: {','.join(available_chains)}"
        )

    invalid_chain_ids = [
        chain for chain in selected_chains if len(chain) != 1 or chain.isspace()
    ]
    if invalid_chain_ids:
        raise ValueError(
            "PDB output supports one-character chain identifiers. "
            f"Cannot represent selected mmCIF chain identifiers: {invalid_chain_ids!r}"
        )

    selected_structure = gemmi.Structure()
    selected_structure.name = structure.name
    selected_structure.cell = structure.cell
    selected_structure.spacegroup_hm = structure.spacegroup_hm
    selected_model = gemmi.Model(str(model.num or 1))
    chain_residue_counts: dict[str, int] = {}

    for chain_name in selected_chains:
        chain = model.find_chain(chain_name)
        if chain is None:
            raise ValueError(f"Internal error locating selected chain {chain_name!r}")
        residue_count = count_protein_ca_atoms(chain)
        if residue_count == 0:
            raise ValueError(f"Selected chain {chain_name!r} contains no CA-bearing residues")
        chain_residue_counts[chain_name] = residue_count
        selected_model.add_chain(chain.clone())

    selected_structure.add_model(selected_model)
    selected_residue_count = sum(chain_residue_counts.values())
    if selected_residue_count < 4:
        raise ValueError(
            f"Selected chains contain only {selected_residue_count} CA-bearing residues; "
            "Aggrescan3D requires at least four residues."
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    selected_structure.write_pdb(str(output_path))
    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise RuntimeError("Gemmi did not create the selected-chain PDB")

    return {
        "input_format": input_path.suffix.lower().lstrip("."),
        "input_model_count": len(structure),
        "selected_model_index": 0,
        "available_chains": available_chains,
        "analyzed_chains": selected_chains,
        "chain_ca_residue_counts": chain_residue_counts,
        "selected_ca_residue_count": selected_residue_count,
        "conversion_status": (
            "mmCIF converted to PDB and requested chains extracted"
            if input_path.suffix.lower() in {".cif", ".mmcif"}
            else "PDB parsed and requested chains extracted"
        ),
    }


def parse_residue_identifier(raw_value: str) -> tuple[str, str]:
    match = RESIDUE_PATTERN.match(raw_value)
    if not match:
        return raw_value.strip(), ""
    return match.group(1), match.group(2)


def parse_a3d_csv(raw_csv_path: Path) -> list[dict[str, Any]]:
    with raw_csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        required_columns = {"protein", "chain", "residue", "residue_name", "score"}
        actual_columns = set(reader.fieldnames or ())
        missing_columns = sorted(required_columns - actual_columns)
        if missing_columns:
            raise ValueError(
                f"Aggrescan3D output is missing required columns {missing_columns}; "
                f"found {reader.fieldnames!r}"
            )

        parsed_rows: list[dict[str, Any]] = []
        for line_number, row in enumerate(reader, start=2):
            try:
                score = float(row["score"])
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"Invalid score on line {line_number} of {raw_csv_path}: "
                    f"{row.get('score')!r}"
                ) from exc
            residue_number, insertion_code = parse_residue_identifier(row["residue"])
            parsed_rows.append(
                {
                    "Chain": row["chain"].strip(),
                    "Residue_Number": residue_number,
                    "Insertion_Code": insertion_code,
                    "Residue_Name": row["residue_name"].strip(),
                    "A3D_Score": score,
                    "Source_Residue_Field": row["residue"].strip(),
                }
            )

    if not parsed_rows:
        raise ValueError(f"Aggrescan3D residue output is empty: {raw_csv_path}")
    return parsed_rows


def calculate_summary_metrics(
    residue_rows: Sequence[Mapping[str, Any]], hotspot_threshold: float
) -> dict[str, Any]:
    scores = [float(row["A3D_Score"]) for row in residue_rows]
    residue_count = len(scores)
    positive_scores = [score for score in scores if score > 0.0]
    hotspot_flags = [score > hotspot_threshold for score in scores]

    maximum_run = 0
    current_run = 0
    previous_chain: str | None = None
    for row, is_hotspot in zip(residue_rows, hotspot_flags):
        chain = str(row["Chain"])
        if chain != previous_chain:
            current_run = 0
            previous_chain = chain
        if is_hotspot:
            current_run += 1
            maximum_run = max(maximum_run, current_run)
        else:
            current_run = 0

    hotspot_count = sum(hotspot_flags)
    return {
        "Residue_Count": residue_count,
        "Mean_A3D_Score": statistics.fmean(scores),
        "Median_A3D_Score": statistics.median(scores),
        "Maximum_A3D_Score": max(scores),
        "Minimum_A3D_Score": min(scores),
        "Positive_A3D_Residue_Count": len(positive_scores),
        "Positive_A3D_Residue_Fraction": len(positive_scores) / residue_count,
        "Sum_Positive_A3D_Score": sum(positive_scores),
        "Hotspot_Threshold": hotspot_threshold,
        "Hotspot_Residue_Count": hotspot_count,
        "Hotspot_Residue_Fraction": hotspot_count / residue_count,
        "Maximum_Hotspot_Run_Length": maximum_run,
    }


def format_summary_value(value: Any) -> Any:
    return f"{value:.8g}" if isinstance(value, float) else value


def build_success_summary_row(
    *,
    structure_path: Path,
    output_dir: Path,
    analyzed_chains: Sequence[str],
    metrics: Mapping[str, Any],
) -> dict[str, Any]:
    row = {column: "" for column in SUMMARY_COLUMNS}
    row.update(
        {
            "Structure_Path": str(structure_path),
            "Aggrescan3D_Output_Directory": str(output_dir),
            "Analyzed_Chains": ",".join(analyzed_chains),
            "Status": "computed",
            "Error": "",
        }
    )
    row.update({key: format_summary_value(value) for key, value in metrics.items()})
    return row


def query_container_command(
    apptainer: str, container_path: Path, command: Sequence[str]
) -> str | None:
    try:
        completed = subprocess.run(
            [apptainer, "exec", "--cleanenv", str(container_path), *command],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=30,
        )
        return completed.stdout.strip()
    except Exception:
        return None


def query_a3d_version(apptainer: str, container_path: Path) -> str | None:
    return query_container_command(
        apptainer,
        container_path,
        [
            A3D_PYTHON,
            "-c",
            "import pkg_resources; print(pkg_resources.get_distribution('aggrescan3d').version)",
        ],
    )


def query_a3d_python_version(apptainer: str, container_path: Path) -> str | None:
    return query_container_command(apptainer, container_path, [A3D_PYTHON, "--version"])



def load_image_metadata(container_path: Path) -> dict[str, Any]:
    metadata_path = container_path.with_name("aggrescan3d_image_metadata.json")
    if metadata_path.is_file():
        try:
            with metadata_path.open("r", encoding="utf-8") as handle:
                value = json.load(handle)
            if isinstance(value, dict):
                return value
        except Exception:
            pass
    return {
        "source_image": "docker://lcbio/a3d_server:latest",
        "aggrescan3d_version": "0.9.11",
        "python_version": "Python 2.7",
    }

def run_single(args: argparse.Namespace) -> int:
    input_path = normalize_path(args.structure)
    output_dir = (
        normalize_path(args.output_dir) if args.output_dir else default_output_dir(input_path)
    )
    container_path = normalize_path(args.container)
    requested_chains = None if args.all_chains else parse_chains(args.chains)

    if input_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        print(f"Unsupported input extension: {input_path.suffix}", file=sys.stderr)
        return 2
    if not input_path.is_file():
        print(f"Input structure does not exist: {input_path}", file=sys.stderr)
        return 2
    if not container_path.is_file():
        print(f"Container does not exist: {container_path}", file=sys.stderr)
        return 2

    apptainer = shutil.which(args.apptainer)
    if apptainer is None:
        print(f"Apptainer executable not found: {args.apptainer}", file=sys.stderr)
        return 2

    with output_lock(output_dir):
        if not args.force:
            valid, _, existing_row = validate_existing_output(
                structure_path=input_path,
                output_dir=output_dir,
                requested_chains=requested_chains,
                all_chains=args.all_chains,
                distance=args.distance,
                hotspot_threshold=args.hotspot_threshold,
                container_path=container_path,
            )
            if valid and existing_row is not None:
                row = reusable_summary_row(existing_row)
                if not args.quiet:
                    print(json.dumps(row, sort_keys=True))
                return 0

        output_dir.parent.mkdir(parents=True, exist_ok=True)
        temporary_dir = Path(
            tempfile.mkdtemp(prefix=f".{output_dir.name}.tmp.", dir=str(output_dir.parent))
        )
        raw_dir = temporary_dir / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        selected_pdb = temporary_dir / "selected_input.pdb"
        stdout_path = temporary_dir / "stdout.txt"
        stderr_path = temporary_dir / "stderr.txt"
        start_time = utc_now()
        start_monotonic = time.monotonic()
        command: list[str] = []
        preparation: dict[str, Any] = {}
        exit_status = 1
        error_message = ""
        metrics: dict[str, Any] = {}
        analyzed_chains: list[str] = []
        warnings: list[str] = []

        image_metadata = load_image_metadata(container_path)
        container_record: dict[str, Any] = {
            "path": str(container_path),
            **get_file_record(container_path),
            "sha256": sha256_file(container_path) if args.container_checksum else image_metadata.get("sha256"),
            "source_image": image_metadata.get(
                "source_image", "docker://lcbio/a3d_server:latest"
            ),
        }

        try:
            preparation = prepare_selected_pdb(
                input_path=input_path,
                output_path=selected_pdb,
                requested_chains=requested_chains,
                all_chains=args.all_chains,
            )
            analyzed_chains = list(preparation["analyzed_chains"])

            bind_paths = [input_path.parent, output_dir.parent, container_path.parent]
            command = [apptainer, "exec", "--cleanenv"]
            command.extend(build_bind_arguments(bind_paths))
            for variable_name in (
                "OMP_NUM_THREADS",
                "OPENBLAS_NUM_THREADS",
                "MKL_NUM_THREADS",
                "NUMEXPR_NUM_THREADS",
            ):
                command.extend(["--env", f"{variable_name}=1"])
            command.extend(
                [
                    "--env",
                    "MPLBACKEND=Agg",
                    str(container_path),
                    A3D_EXECUTABLE,
                    "-i",
                    str(selected_pdb),
                    "-w",
                    str(raw_dir),
                    "-D",
                    str(args.distance),
                    "-v",
                    str(args.verbosity),
                ]
            )

            with stdout_path.open("w", encoding="utf-8") as stdout_handle, stderr_path.open(
                "w", encoding="utf-8"
            ) as stderr_handle:
                completed = subprocess.run(
                    command,
                    stdout=stdout_handle,
                    stderr=stderr_handle,
                    text=True,
                    check=False,
                )
            exit_status = completed.returncode
            if exit_status != 0:
                stderr_tail = stderr_path.read_text(
                    encoding="utf-8", errors="replace"
                )[-4000:]
                raise RuntimeError(
                    f"Aggrescan3D exited with status {exit_status}. "
                    f"{sanitize_error(stderr_tail)}"
                )

            raw_csv = raw_dir / "A3D.csv"
            residue_rows = parse_a3d_csv(raw_csv)
            expected_chain_set = set(analyzed_chains)
            observed_chain_set = {str(row["Chain"]) for row in residue_rows}
            if observed_chain_set != expected_chain_set:
                raise ValueError(
                    "Aggrescan3D output chain set differs from the requested chain set: "
                    f"requested={sorted(expected_chain_set)}, observed={sorted(observed_chain_set)}"
                )

            expected_residue_count = int(preparation["selected_ca_residue_count"])
            if len(residue_rows) != expected_residue_count:
                warnings.append(
                    "Scored residue count differs from CA-bearing input residue count: "
                    f"scored={len(residue_rows)}, input={expected_residue_count}"
                )

            metrics = calculate_summary_metrics(residue_rows, args.hotspot_threshold)
            write_tsv_atomic(
                temporary_dir / "aggrescan3d_residues.tsv",
                residue_rows,
                RESIDUE_COLUMNS,
            )
            success_row = build_success_summary_row(
                structure_path=input_path,
                output_dir=output_dir,
                analyzed_chains=analyzed_chains,
                metrics=metrics,
            )
            write_tsv_atomic(
                temporary_dir / "aggrescan3d_summary.tsv",
                [success_row],
                SUMMARY_COLUMNS,
            )
            exit_status = 0
        except Exception as exc:
            error_message = sanitize_error(exc)
            if not stdout_path.exists():
                stdout_path.write_text("", encoding="utf-8")
            if not stderr_path.exists():
                stderr_path.write_text(error_message + "\n", encoding="utf-8")
            elif error_message:
                with stderr_path.open("a", encoding="utf-8") as handle:
                    handle.write("\nWORKFLOW_ERROR: " + error_message + "\n")
            failed_row = failed_summary_row(input_path, output_dir, error_message)
            if analyzed_chains:
                failed_row["Analyzed_Chains"] = ",".join(analyzed_chains)
            write_tsv_atomic(
                temporary_dir / "aggrescan3d_summary.tsv",
                [failed_row],
                SUMMARY_COLUMNS,
            )
        finally:
            metadata = {
                "schema_version": SCHEMA_VERSION,
                "status": "success" if exit_status == 0 else "failed",
                "error": error_message,
                "warnings": warnings,
                "exit_status": exit_status,
                "input_structure_path": str(input_path),
                "input_file": get_file_record(input_path),
                "requested_chain_selection": {
                    "all_chains": bool(args.all_chains),
                    "chains": [] if args.all_chains else list(requested_chains or ()),
                },
                "analyzed_chains": analyzed_chains,
                "analysis_mode": "static",
                "distance": args.distance,
                "hotspot_threshold": args.hotspot_threshold,
                "hotspot_definition": (
                    "Residues with A3D_Score > hotspot_threshold; maximum run is counted "
                    "over consecutive Aggrescan3D output rows within each chain."
                ),
                "positive_score_definition": "A3D_Score > 0.0",
                "aggrescan3d_version": os.environ.get(
                    "A3D_VERSION_RECORD",
                    str(image_metadata.get("aggrescan3d_version", "0.9.11")),
                ),
                "aggrescan3d_python_version": os.environ.get(
                    "A3D_PYTHON_VERSION_RECORD",
                    str(image_metadata.get("python_version", "Python 2.7")),
                ),
                "aggrescan3d_executable": A3D_EXECUTABLE,
                "solvent_accessibility_implementation": (
                    "FreeSASA bundled with Aggrescan3D; --naccess was not used"
                ),
                "container": container_record,
                "execution_command": command,
                "start_time_utc": start_time,
                "end_time_utc": utc_now(),
                "runtime_seconds": round(time.monotonic() - start_monotonic, 6),
                "selected_pdb_path": str(output_dir / "selected_input.pdb"),
                "preparation": preparation,
                "summary_metrics": metrics,
                "raw_output_files": sorted(
                    str(path.relative_to(raw_dir))
                    for path in raw_dir.rglob("*")
                    if path.is_file()
                ),
            }
            write_json_atomic(temporary_dir / "run_metadata.json", metadata)
            atomically_replace_directory(temporary_dir, output_dir)

        final_row = read_single_summary(output_dir / "aggrescan3d_summary.tsv")
        if not args.quiet:
            print(json.dumps(final_row, sort_keys=True))
        return exit_status


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run Aggrescan3D 0.9.11 static scoring from the lcbio/a3d_server SIF. "
            "Chain B is analyzed by default."
        )
    )
    parser.add_argument("structure", help="Input .pdb, .cif, or .mmcif structure")
    chain_group = parser.add_mutually_exclusive_group()
    chain_group.add_argument(
        "--chains",
        default=",".join(DEFAULT_CHAINS),
        help="Comma-separated chain identifiers to analyze (default: B)",
    )
    chain_group.add_argument(
        "--all-chains", action="store_true", help="Analyze all chains in the first model"
    )
    parser.add_argument(
        "--output-dir",
        help="Output directory; default is INPUT.aggrescan3d beside the input",
    )
    parser.add_argument("--container", default=str(DEFAULT_CONTAINER))
    parser.add_argument("--apptainer", default="apptainer")
    parser.add_argument(
        "--distance",
        type=int,
        choices=(5, 10),
        default=DEFAULT_DISTANCE,
        help="Aggrescan3D neighborhood distance in angstroms (default: 10)",
    )
    parser.add_argument(
        "--hotspot-threshold",
        type=float,
        default=DEFAULT_HOTSPOT_THRESHOLD,
        help="Threshold for hotspot metrics; scores must be strictly greater (default: 0.0)",
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--container-checksum", action="store_true")
    parser.add_argument("--verbosity", type=int, choices=range(0, 5), default=3)
    parser.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return run_single(args)
    except ValueError as exc:
        parser.error(str(exc))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
