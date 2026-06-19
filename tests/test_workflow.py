from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import gemmi

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aggrescan3d_common import (  # noqa: E402
    default_output_dir,
    parse_manifest,
    read_single_summary,
    validate_existing_output,
)


def write_test_pdb(path: Path) -> None:
    lines = []
    atom_serial = 1
    coordinates = {
        "A": [(0.0, 0.0, 0.0), (1.5, 0.0, 0.0), (3.0, 0.0, 0.0), (4.5, 0.0, 0.0)],
        "B": [(0.0, 5.0, 0.0), (1.5, 5.0, 0.0), (3.0, 5.0, 0.0), (4.5, 5.0, 0.0)],
    }
    residue_names = ["ALA", "GLY", "LYS", "LEU"]
    for chain_name, chain_coordinates in coordinates.items():
        for residue_number, (residue_name, (x, y, z)) in enumerate(
            zip(residue_names, chain_coordinates), start=1
        ):
            lines.append(
                f"ATOM  {atom_serial:5d}  CA  {residue_name:>3s} {chain_name}{residue_number:4d}    "
                f"{x:8.3f}{y:8.3f}{z:8.3f}  1.00 20.00           C\n"
            )
            atom_serial += 1
        lines.append(
            f"TER   {atom_serial:5d}      {residue_names[-1]:>3s} {chain_name}{4:4d}\n"
        )
        atom_serial += 1
    lines.append("END\n")
    path.write_text("".join(lines), encoding="utf-8")


def write_test_cif(pdb_path: Path, cif_path: Path) -> None:
    structure = gemmi.read_structure(str(pdb_path))
    structure.make_mmcif_document().write_file(str(cif_path))


def write_fake_aggrescan(path: Path) -> None:
    path.write_text(
        """#!/bin/sh
set -eu
input_pdb=''
work_dir=''
distance=''
while [ "$#" -gt 0 ]; do
    case "$1" in
        -i) input_pdb=$2; shift 2 ;;
        -w) work_dir=$2; shift 2 ;;
        -D) distance=$2; shift 2 ;;
        -v) shift 2 ;;
        *) echo "unexpected argument: $1" >&2; exit 2 ;;
    esac
done
mkdir -p "$work_dir"
printf 'protein,chain,residue,residue_name,score\\n' > "$work_dir/A3D.csv"
awk '
BEGIN { split("-1.0 0.5 1.2 -0.2", scores, " ") }
substr($0,1,4) == "ATOM" && substr($0,13,4) ~ /CA/ {
    chain = substr($0,22,1)
    residue = substr($0,23,5)
    gsub(/^ +| +$/, "", residue)
    key = chain ":" residue
    if (!(key in seen)) {
        seen[key] = 1
        index_by_chain[chain] += 1
        score_index = ((index_by_chain[chain] - 1) % 4) + 1
        residue_name = substr($0,18,3)
        gsub(/^ +| +$/, "", residue_name)
        printf "folded,%s,%s,%s,%s\\n", chain, residue, substr(residue_name,1,1), scores[score_index]
    }
}' "$input_pdb" >> "$work_dir/A3D.csv"
cp "$input_pdb" "$work_dir/output.pdb"
cp "$input_pdb" "$work_dir/input.pdb"
printf 'distance: %s\\n' "$distance" > "$work_dir/config.ini"
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


def write_fake_apptainer(path: Path) -> None:
    path.write_text(
        """#!/bin/sh
set -eu
[ "$1" = "exec" ] || { echo "fake apptainer supports only exec" >&2; exit 2; }
shift
while [ "$#" -gt 0 ]; do
    case "$1" in
        --cleanenv)
            shift
            ;;
        --bind|--pwd|--home)
            shift 2
            ;;
        --env)
            export "$2"
            shift 2
            ;;
        --*)
            echo "unsupported fake option: $1" >&2
            exit 2
            ;;
        *)
            break
            ;;
    esac
done
[ "$#" -gt 0 ] || { echo "missing container" >&2; exit 2; }
shift
[ "$#" -gt 0 ] || { echo "missing command" >&2; exit 2; }
exec "$@"
""",
        encoding="utf-8",
    )
    path.chmod(0o755)


def run_single(
    input_path: Path,
    fake_aggrescan: Path,
    fake_apptainer: Path,
    fake_container: Path,
    *extra_args: str,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment.update(
        {
            "A3D_EXECUTABLE": str(fake_aggrescan),
            "A3D_PYTHON": sys.executable,
        }
    )
    command = [
        sys.executable,
        str(ROOT / "run_aggrescan3d_single.py"),
        str(input_path),
        "--container",
        str(fake_container),
        "--apptainer",
        str(fake_apptainer),
        "--chains",
        "B",
        *extra_args,
    ]
    return subprocess.run(command, env=environment, text=True, capture_output=True, check=False)


def create_fake_runtime(tmp_path: Path) -> tuple[Path, Path, Path]:
    fake_aggrescan = tmp_path / "fake_aggrescan"
    fake_apptainer = tmp_path / "apptainer"
    fake_container = tmp_path / "aggrescan3d.sif"
    write_fake_aggrescan(fake_aggrescan)
    write_fake_apptainer(fake_apptainer)
    fake_container.write_text("fake sif\n", encoding="utf-8")
    return fake_aggrescan, fake_apptainer, fake_container


def test_manifest_parsing_comments_relative_and_duplicates(tmp_path: Path) -> None:
    first = tmp_path / "a.pdb"
    second = tmp_path / "b.cif"
    manifest = tmp_path / "manifest.txt"
    manifest.write_text("\n# comment\na.pdb\n  b.cif  \n./a.pdb\n", encoding="utf-8")
    unique, duplicates = parse_manifest(manifest)
    assert unique == [first.resolve(), second.resolve()]
    assert duplicates == [first.resolve()]


def test_single_pdb_chain_extraction_metrics_and_reuse(tmp_path: Path) -> None:
    pdb_path = tmp_path / "model.pdb"
    write_test_pdb(pdb_path)
    fake_aggrescan, fake_apptainer, fake_container = create_fake_runtime(tmp_path)

    first = run_single(pdb_path, fake_aggrescan, fake_apptainer, fake_container)
    assert first.returncode == 0, first.stderr

    output_dir = default_output_dir(pdb_path)
    summary = read_single_summary(output_dir / "aggrescan3d_summary.tsv")
    assert summary["Analyzed_Chains"] == "B"
    assert summary["Residue_Count"] == "4"
    assert summary["Positive_A3D_Residue_Count"] == "2"
    assert summary["Positive_A3D_Residue_Fraction"] == "0.5"
    assert summary["Maximum_Hotspot_Run_Length"] == "2"
    assert (output_dir / "raw" / "A3D.csv").is_file()
    assert (output_dir / "aggrescan3d_residues.tsv").is_file()

    metadata = json.loads((output_dir / "run_metadata.json").read_text())
    assert metadata["status"] == "success"
    assert metadata["analyzed_chains"] == ["B"]
    assert metadata["preparation"]["available_chains"] == ["A", "B"]
    assert metadata["container"]["path"] == str(fake_container.resolve())

    valid, reason, _ = validate_existing_output(
        structure_path=pdb_path,
        output_dir=output_dir,
        requested_chains=("B",),
        all_chains=False,
        distance=10,
        hotspot_threshold=0.0,
        container_path=fake_container,
    )
    assert valid, reason

    metadata_mtime = (output_dir / "run_metadata.json").stat().st_mtime_ns
    second = run_single(pdb_path, fake_aggrescan, fake_apptainer, fake_container)
    assert second.returncode == 0, second.stderr
    assert (output_dir / "run_metadata.json").stat().st_mtime_ns == metadata_mtime


def test_mmcif_conversion_matches_pdb_summary(tmp_path: Path) -> None:
    pdb_path = tmp_path / "model.pdb"
    cif_path = tmp_path / "model.cif"
    write_test_pdb(pdb_path)
    write_test_cif(pdb_path, cif_path)
    fake_aggrescan, fake_apptainer, fake_container = create_fake_runtime(tmp_path)

    pdb_result = run_single(pdb_path, fake_aggrescan, fake_apptainer, fake_container)
    cif_result = run_single(cif_path, fake_aggrescan, fake_apptainer, fake_container)
    assert pdb_result.returncode == 0, pdb_result.stderr
    assert cif_result.returncode == 0, cif_result.stderr

    pdb_summary = read_single_summary(default_output_dir(pdb_path) / "aggrescan3d_summary.tsv")
    cif_summary = read_single_summary(default_output_dir(cif_path) / "aggrescan3d_summary.tsv")
    metric_columns = [
        "Residue_Count",
        "Mean_A3D_Score",
        "Median_A3D_Score",
        "Maximum_A3D_Score",
        "Minimum_A3D_Score",
        "Positive_A3D_Residue_Count",
        "Positive_A3D_Residue_Fraction",
        "Sum_Positive_A3D_Score",
        "Maximum_Hotspot_Run_Length",
    ]
    assert {column: pdb_summary[column] for column in metric_columns} == {
        column: cif_summary[column] for column in metric_columns
    }


def test_changed_input_or_container_invalidates_existing_output(tmp_path: Path) -> None:
    pdb_path = tmp_path / "model.pdb"
    write_test_pdb(pdb_path)
    fake_aggrescan, fake_apptainer, fake_container = create_fake_runtime(tmp_path)
    result = run_single(pdb_path, fake_aggrescan, fake_apptainer, fake_container)
    assert result.returncode == 0

    pdb_path.write_text(pdb_path.read_text() + "REMARK changed\n", encoding="utf-8")
    valid, reason, _ = validate_existing_output(
        structure_path=pdb_path,
        output_dir=default_output_dir(pdb_path),
        requested_chains=("B",),
        all_chains=False,
        distance=10,
        hotspot_threshold=0.0,
        container_path=fake_container,
    )
    assert not valid
    assert "input" in reason

    # Restore the input metadata mismatch by rerunning, then alter the SIF.
    rerun = run_single(
        pdb_path,
        fake_aggrescan,
        fake_apptainer,
        fake_container,
        "--force",
    )
    assert rerun.returncode == 0
    fake_container.write_text("changed fake sif\n", encoding="utf-8")
    valid, reason, _ = validate_existing_output(
        structure_path=pdb_path,
        output_dir=default_output_dir(pdb_path),
        requested_chains=("B",),
        all_chains=False,
        distance=10,
        hotspot_threshold=0.0,
        container_path=fake_container,
    )
    assert not valid
    assert "container" in reason
