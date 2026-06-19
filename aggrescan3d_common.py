#!/usr/bin/env python3
"""Shared utilities for the Aggrescan3D cluster workflow."""

from __future__ import annotations

import csv
import json
import math
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_VERSION = 2
DEFAULT_CONTAINER = Path(
    "/work/users/d/b/dbortone/binder_design/scripts/aggrescan3d/aggrescan3d.sif"
)
DEFAULT_CHAINS = ("B",)
DEFAULT_DISTANCE = 10
DEFAULT_HOTSPOT_THRESHOLD = 0.0
PROJECT_BIND_ROOT = Path("/work/users/d/b/dbortone/binder_design")

SUMMARY_COLUMNS = [
    "Structure_Path",
    "Aggrescan3D_Output_Directory",
    "Analyzed_Chains",
    "Residue_Count",
    "Mean_A3D_Score",
    "Median_A3D_Score",
    "Maximum_A3D_Score",
    "Minimum_A3D_Score",
    "Positive_A3D_Residue_Count",
    "Positive_A3D_Residue_Fraction",
    "Sum_Positive_A3D_Score",
    "Hotspot_Threshold",
    "Hotspot_Residue_Count",
    "Hotspot_Residue_Fraction",
    "Maximum_Hotspot_Run_Length",
    "Status",
    "Error",
]

NUMERIC_SUMMARY_COLUMNS = {
    "Residue_Count": int,
    "Mean_A3D_Score": float,
    "Median_A3D_Score": float,
    "Maximum_A3D_Score": float,
    "Minimum_A3D_Score": float,
    "Positive_A3D_Residue_Count": int,
    "Positive_A3D_Residue_Fraction": float,
    "Sum_Positive_A3D_Score": float,
    "Hotspot_Threshold": float,
    "Hotspot_Residue_Count": int,
    "Hotspot_Residue_Fraction": float,
    "Maximum_Hotspot_Run_Length": int,
}

RESIDUE_COLUMNS = [
    "Chain",
    "Residue_Number",
    "Insertion_Code",
    "Residue_Name",
    "A3D_Score",
    "Source_Residue_Field",
]

SUPPORTED_EXTENSIONS = {".pdb", ".cif", ".mmcif"}


def normalize_path(path: str | os.PathLike[str], *, base_dir: Path | None = None) -> Path:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = (base_dir or Path.cwd()) / candidate
    return candidate.resolve(strict=False)


def default_output_dir(structure_path: Path) -> Path:
    return structure_path.with_name(structure_path.name + ".aggrescan3d")


def parse_chains(value: str | Sequence[str]) -> tuple[str, ...]:
    if isinstance(value, str):
        raw_chains = value.split(",")
    else:
        raw_chains = list(value)
    chains = tuple(chain.strip() for chain in raw_chains if chain.strip())
    if not chains:
        raise ValueError("At least one chain must be specified.")
    if len(set(chains)) != len(chains):
        raise ValueError("Duplicate chain identifiers were provided.")
    return chains


def chains_label(chains: Sequence[str] | None, all_chains: bool) -> str:
    return "ALL" if all_chains else ",".join(chains or ())


def sanitize_error(value: Any) -> str:
    return " ".join(str(value).replace("\t", " ").replace("\r", " ").splitlines()).strip()


def parse_manifest(manifest_path: Path) -> tuple[list[Path], list[Path]]:
    """Return unique paths and duplicates, preserving first-seen order."""
    manifest_path = normalize_path(manifest_path)
    base_dir = manifest_path.parent
    unique_paths: list[Path] = []
    duplicate_paths: list[Path] = []
    seen: set[str] = set()

    with manifest_path.open("r", encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            resolved = normalize_path(stripped, base_dir=base_dir)
            key = os.path.normcase(str(resolved))
            if key in seen:
                duplicate_paths.append(resolved)
                continue
            seen.add(key)
            unique_paths.append(resolved)

    return unique_paths, duplicate_paths


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def collapse_bind_paths(paths: Iterable[Path]) -> list[Path]:
    """Collapse redundant bind directories without ever broadening to filesystem root."""
    existing_dirs: list[Path] = []
    for path in paths:
        resolved = normalize_path(path)
        directory = resolved if resolved.is_dir() else resolved.parent
        if directory == Path("/"):
            continue
        if directory not in existing_dirs:
            existing_dirs.append(directory)

    under_project = [path for path in existing_dirs if is_relative_to(path, PROJECT_BIND_ROOT)]
    if under_project:
        existing_dirs = [
            path for path in existing_dirs if not is_relative_to(path, PROJECT_BIND_ROOT)
        ]
        existing_dirs.append(PROJECT_BIND_ROOT)

    collapsed: list[Path] = []
    for path in sorted(existing_dirs, key=lambda item: (len(item.parts), str(item))):
        if any(is_relative_to(path, parent) for parent in collapsed):
            continue
        collapsed.append(path)
    return collapsed


def build_bind_arguments(paths: Iterable[Path]) -> list[str]:
    arguments: list[str] = []
    for path in collapse_bind_paths(paths):
        arguments.extend(["--bind", f"{path}:{path}"])
    return arguments


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def write_tsv_atomic(path: Path, rows: Sequence[Mapping[str, Any]], columns: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(columns), delimiter="\t", lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({column: row.get(column, "") for column in columns})
        os.replace(temporary_name, path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise


def read_single_summary(summary_path: Path) -> dict[str, str]:
    with summary_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if reader.fieldnames != SUMMARY_COLUMNS:
            raise ValueError(
                f"Unexpected summary columns in {summary_path}: {reader.fieldnames!r}"
            )
        rows = list(reader)
    if len(rows) != 1:
        raise ValueError(f"Expected exactly one summary row in {summary_path}; found {len(rows)}")
    return rows[0]


def _validate_numeric_summary(row: Mapping[str, str]) -> None:
    for column, converter in NUMERIC_SUMMARY_COLUMNS.items():
        value = row.get(column, "")
        if value == "":
            raise ValueError(f"Missing numeric field {column}")
        converted = converter(value)
        if isinstance(converted, float) and not math.isfinite(converted):
            raise ValueError(f"Non-finite numeric field {column}: {value}")


def validate_existing_output(
    *,
    structure_path: Path,
    output_dir: Path,
    requested_chains: Sequence[str] | None,
    all_chains: bool,
    distance: int,
    hotspot_threshold: float,
    container_path: Path | None = None,
) -> tuple[bool, str, dict[str, str] | None]:
    """Validate an output directory against the current input and important options."""
    try:
        if not output_dir.is_dir():
            return False, "output directory does not exist", None

        metadata_path = output_dir / "run_metadata.json"
        residues_path = output_dir / "aggrescan3d_residues.tsv"
        summary_path = output_dir / "aggrescan3d_summary.tsv"
        metadata = read_json(metadata_path)

        resolved_input = str(normalize_path(structure_path))
        if metadata.get("schema_version") != SCHEMA_VERSION:
            return False, "metadata schema version differs", None
        if metadata.get("status") != "success" or metadata.get("exit_status") != 0:
            return False, "prior run was not successful", None
        if metadata.get("input_structure_path") != resolved_input:
            return False, "recorded input path differs", None
        if metadata.get("analysis_mode") != "static":
            return False, "analysis mode differs", None
        if int(metadata.get("distance", -1)) != int(distance):
            return False, "distance option differs", None
        if not math.isclose(
            float(metadata.get("hotspot_threshold", float("nan"))),
            float(hotspot_threshold),
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            return False, "hotspot threshold differs", None

        expected_request = {
            "all_chains": bool(all_chains),
            "chains": [] if all_chains else list(requested_chains or ()),
        }
        if metadata.get("requested_chain_selection") != expected_request:
            return False, "requested chains differ", None

        if container_path is not None:
            resolved_container = normalize_path(container_path)
            recorded_container = metadata.get("container", {})
            if normalize_path(recorded_container.get("path", "")) != resolved_container:
                return False, "container path differs", None
            container_stat = resolved_container.stat()
            if int(recorded_container.get("size_bytes", -1)) != container_stat.st_size:
                return False, "container size differs", None
            if int(recorded_container.get("mtime_ns", -1)) != container_stat.st_mtime_ns:
                return False, "container modification time differs", None

        stat_result = structure_path.stat()
        recorded_input = metadata.get("input_file", {})
        if int(recorded_input.get("size_bytes", -1)) != stat_result.st_size:
            return False, "input size differs", None
        if int(recorded_input.get("mtime_ns", -1)) != stat_result.st_mtime_ns:
            return False, "input modification time differs", None

        if not residues_path.is_file() or residues_path.stat().st_size <= 0:
            return False, "residue-level results are missing or empty", None
        row = read_single_summary(summary_path)
        _validate_numeric_summary(row)
        if row.get("Status") not in {"computed", "existing"}:
            return False, "summary status is not reusable", None
        if normalize_path(row["Structure_Path"]) != normalize_path(structure_path):
            return False, "summary input path differs", None
        return True, "valid", row
    except Exception as exc:
        return False, sanitize_error(exc), None


def failed_summary_row(structure_path: Path, output_dir: Path, error: Any) -> dict[str, Any]:
    row: dict[str, Any] = {column: "" for column in SUMMARY_COLUMNS}
    row.update(
        {
            "Structure_Path": str(normalize_path(structure_path)),
            "Aggrescan3D_Output_Directory": str(normalize_path(output_dir)),
            "Status": "failed",
            "Error": sanitize_error(error),
        }
    )
    return row


def reusable_summary_row(row: Mapping[str, Any]) -> dict[str, Any]:
    output = {column: row.get(column, "") for column in SUMMARY_COLUMNS}
    output["Status"] = "existing"
    output["Error"] = ""
    return output
