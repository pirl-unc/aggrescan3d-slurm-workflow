# Changelog

All notable changes to this workflow are documented here.

## [2.0.1] - 2026-06-19

### Documentation

- Replaced the README with a complete description of the cluster-validated workflow.
- Added `SPEC.md` as the normative implementation and behavior contract.
- Added `.gitignore` for Python caches, SIF/runtime metadata, test artifacts, Slurm logs, and per-structure outputs.
- Corrected the default container path to the lowercase `scripts/aggrescan3d/` directory used by the code.
- Removed obsolete language about building or vendoring Aggrescan3D 1.0.2.
- Documented that the inherited Docker runscript is unsuitable for CLI use and that `apptainer exec` is required.
- Documented the validated PDB, mmCIF, manifest, cache, and Slurm results.
- Clarified that normal Aggrescan3D progress appears in stderr.
- Clarified generated versus source-controlled files.

### Code

- No workflow-code behavior changed in this documentation release.

## [2.0.0] - 2026-06-19

### Runtime

- Switched the scientific runtime to `docker://lcbio/a3d_server:latest`.
- Validated the image as AMD64/x86-64 with Python 2.7 and Aggrescan3D 0.9.11.
- Standardized CLI execution through:

  ```text
  apptainer exec aggrescan3d.sif /opt/conda/bin/aggrescan
  ```

- Replaced the custom `%post` container build with a direct `apptainer pull`.
- Added generated image metadata containing source image, architecture, versions, executable path, and SIF SHA-256.

### Structure handling

- Moved PDB/mmCIF parsing and selected-chain PDB generation to host Python 3 with Gemmi.
- Added `.pdb`, `.cif`, and `.mmcif` support.
- Added default chain B extraction, explicit multi-chain selection, and all-chain mode.
- Added clear failures for missing chains, multi-character PDB-incompatible chain IDs, and insufficient residues.

### Scientific output

- Confirmed and explicitly parsed the Aggrescan3D 0.9.11 schema:

  ```text
  protein,chain,residue,residue_name,score
  ```

- Preserved all raw Aggrescan3D files under `raw/`.
- Added normalized residue-level TSV output.
- Added per-structure metrics for central tendency, extrema, positive scores, hotspot counts, hotspot fractions, and maximum hotspot run.
- Set the default hotspot threshold to `0.0` with strict `>` comparison.

### Reliability

- Added output locking.
- Added atomic directory replacement.
- Added atomic TSV and JSON writes.
- Added existing-output validation against input metadata, scientific options, chain selection, SIF identity, residue output, and summary schema.
- Added automatic invalid-output recomputation and `--force` replacement.
- Added optional SIF checksum recording.

### Batch and Slurm

- Added manifest parsing with comments, blank lines, relative paths, and duplicate suppression.
- Added bounded concurrent processing within one persistent allocation.
- Added complete failure rows without aborting remaining structures.
- Added an atomic merged final TSV.
- Added `sbatch --wrap` submission with `%x_%j.out` and `%x_%j.err` logging.
- Added dry-run support and common Slurm resource overrides.

### Validation

- Passed local orchestration tests for PDB, mmCIF, chain extraction, parsing, metrics, reuse, and invalidation.
- Validated a real PDB structure with 104 chain-B residue scores.
- Validated a real mmCIF structure with 96 chain-B residue scores.
- Validated a two-worker mixed PDB/mmCIF manifest.
- Validated cache reuse and Slurm submission.

## Pre-2.0 development

- The initial implementation attempted to construct an Aggrescan3D 1.0.2 Python 2 environment from a custom Apptainer definition.
- That approach was abandoned after architecture-specific base-image, fakeroot/glibc, and unavailable legacy Conda package problems.
- No scientific results from the abandoned custom image are part of the validated workflow.
