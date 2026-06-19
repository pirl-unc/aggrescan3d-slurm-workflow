# Aggrescan3D cluster workflow specification

## 1. Document status

```text
Workflow version: 2.0.1 documentation baseline
Schema version:   2
Runtime engine:   Aggrescan3D 0.9.11
Runtime image:    docker://lcbio/a3d_server:latest
Execution mode:   static only
Default chain:    B
Default distance: 10 Å
Default hotspot:  A3D_Score > 0.0
```

This specification describes the implemented and cluster-validated behavior of the Aggrescan3D workflow. It supersedes the earlier plan to construct a custom Aggrescan3D 1.0.2 Python 2 environment.

Normative terms such as **must**, **must not**, **should**, and **may** describe required, prohibited, recommended, and optional behavior.

## 2. Purpose

The workflow must provide reproducible static Aggrescan3D scoring for protein structures on a Slurm cluster while preserving residue-level results. It must support both PDB and mmCIF input, analyze binder chain B by default, process multiple structures concurrently within one persistent allocation, and safely reuse existing outputs only when they match the current input and analysis options.

## 3. Scientific scope

### 3.1 Implemented

The workflow must implement:

- Aggrescan3D static scoring;
- FreeSASA-based solvent accessibility through the bundled runtime;
- one or more explicitly selected chains;
- all-chain analysis when requested;
- residue-level A3D score preservation;
- summary metrics derived from the residue-level output;
- configurable hotspot threshold;
- PDB and mmCIF input;
- host-side chain extraction and mmCIF-to-PDB conversion.

### 3.2 Explicitly excluded

The workflow must not invoke or automate:

- Aggrescan3D dynamic mode;
- CABS-flex;
- FoldX;
- stability calculations;
- mutation design;
- automated solubility-enhancing mutation selection;
- NACCESS;
- the original web-server interface;
- Slurm job arrays;
- database-backed result storage;
- cross-model plotting or ranking.

## 4. Runtime architecture

### 4.1 Scientific container

The SIF must be obtained from:

```text
docker://lcbio/a3d_server:latest
```

The validated runtime contains:

```text
Aggrescan3D package: 0.9.11
Python:               2.7
Executable:           /opt/conda/bin/aggrescan
Architecture:         amd64/x86_64
```

The workflow must invoke the executable with `apptainer exec`. It must not rely on the inherited image runscript because that runscript launches the image's server-oriented command.

### 4.2 Host runtime

Host-side workflow code must run under Python 3 and use Gemmi for structure parsing and writing selected-chain PDB files.

The required host package pin is:

```text
gemmi==0.7.4
```

### 4.3 Separation of responsibilities

The host must perform:

- input validation;
- PDB/mmCIF parsing;
- first-model selection;
- chain selection;
- selected-chain PDB writing;
- automatic bind-path construction;
- Aggrescan3D process launch;
- raw CSV parsing;
- summary calculation;
- metadata writing;
- cache validation;
- output locking and atomic replacement;
- manifest concurrency;
- Slurm submission.

The container must perform only the Aggrescan3D scientific calculation and its bundled plotting/output generation.

## 5. Source files and responsibilities

### 5.1 `build_container.sh`

Must:

- remove any existing target SIF;
- pull the source image as AMD64 with cache disabled;
- validate architecture;
- report container Python version;
- locate and report the installed Aggrescan3D version;
- verify CLI help exits successfully;
- calculate the SIF SHA-256 checksum;
- write `aggrescan3d_image_metadata.json` atomically enough for ordinary use;
- exit nonzero when validation fails.

### 5.2 `aggrescan3d_common.py`

Must define shared constants and functions for:

- default paths and options;
- summary/residue schemas;
- supported extensions;
- path normalization;
- manifest parsing;
- bind-path collapsing;
- atomic JSON/TSV writing;
- existing-output validation;
- failed and reusable summary rows.

### 5.3 `run_aggrescan3d_single.py`

Must implement the single-structure workflow and be independently runnable.

### 5.4 `run_aggrescan3d_manifest.py`

Must process one manifest with a bounded worker pool and write one merged TSV.

### 5.5 `submit_aggrescan3d.py`

Must submit one Slurm job using `sbatch --wrap` and no job array.

### 5.6 `tests/` and `run_tests.sh`

Must test orchestration behavior without requiring a real SIF or Aggrescan3D execution.

## 6. Container acquisition contract

The ordinary command must be:

```bash
./build_container.sh
```

Expected generated artifacts:

```text
aggrescan3d.sif
aggrescan3d_image_metadata.json
```

The metadata JSON must include at least:

```text
source_image
architecture
python_version
aggrescan3d_version
aggrescan3d_executable
sha256
```

The source image tag is mutable. The generated SHA-256 value is therefore part of the deployment record.

## 7. Supported input

### 7.1 Extensions

Accepted extensions, case-normalized:

```text
.pdb
.cif
.mmcif
```

Any other extension must fail before scientific execution.

### 7.2 File existence

The input path and SIF path must exist as regular files before execution.

### 7.3 Structural model selection

Only the first structural model must be analyzed.

### 7.4 Chain selection

Default:

```text
B
```

Supported requests:

```bash
--chains B
--chains A,B
--all-chains
```

`--chains` and `--all-chains` must be mutually exclusive.

Duplicate chain IDs in `--chains` must be rejected.

All requested chains must exist in the first model.

### 7.5 PDB representability

Because the prepared input is written as PDB, each selected chain ID must be exactly one non-whitespace character. Multi-character mmCIF chain IDs must produce a clear failure rather than automatic remapping.

### 7.6 Residue sufficiency

Each selected chain must contain at least one CA-bearing residue. The complete selected structure must contain at least four CA-bearing residues.

## 8. Structure preparation contract

The original structure must never be overwritten.

The wrapper must create:

```text
selected_input.pdb
```

inside the temporary output directory.

The prepared structure must:

- contain only the requested chains;
- preserve coordinates;
- preserve chain IDs;
- preserve residue numbering and insertion codes as far as PDB allows;
- contain only the first input model.

The preparation record must include:

```text
input_format
input_model_count
selected_model_index
available_chains
analyzed_chains
chain_ca_residue_counts
selected_ca_residue_count
conversion_status
```

## 9. Single-structure command interface

Required positional argument:

```text
structure
```

Supported options:

```text
--chains CHAIN[,CHAIN...]
--all-chains
--output-dir PATH
--container PATH
--apptainer COMMAND
--distance {5,10}
--hotspot-threshold FLOAT
--force
--container-checksum
--verbosity {0,1,2,3,4}
```

Internal `--quiet` behavior may be used by the manifest runner but need not be user-facing.

Default output directory:

```text
INPUT_FILENAME.aggrescan3d
```

located beside the input file.

## 10. Scientific execution contract

The wrapper must use an execution command equivalent to:

```bash
apptainer exec \
    --cleanenv \
    <automatic binds> \
    --env OMP_NUM_THREADS=1 \
    --env OPENBLAS_NUM_THREADS=1 \
    --env MKL_NUM_THREADS=1 \
    --env NUMEXPR_NUM_THREADS=1 \
    --env MPLBACKEND=Agg \
    CONTAINER \
    /opt/conda/bin/aggrescan \
        -i SELECTED_PDB \
        -w RAW_OUTPUT_DIRECTORY \
        -D DISTANCE \
        -v VERBOSITY
```

The command must not include:

```text
--dynamic
--foldx
--naccess
```

The selected PDB already contains only requested chains, so `--chain` is not required.

Nonzero Aggrescan3D exit status must be treated as a failed analysis.

## 11. Automatic bindings

Bind candidates must include:

- input structure directory;
- output directory parent;
- container directory.

Bindings must map host paths to identical container paths.

Redundant child binds must be collapsed.

When relevant paths are below:

```text
/work/users/d/b/dbortone/binder_design
```

the project root should be bound once rather than binding many descendants.

The filesystem root must not be introduced as a broad fallback bind.

## 12. Raw output contract

All files created by Aggrescan3D must be retained under:

```text
raw/
```

The required scientific file is:

```text
raw/A3D.csv
```

The validated raw schema is exactly:

```text
protein,chain,residue,residue_name,score
```

The parser must identify columns by name, not by positional assumptions.

The raw output must be nonempty and every `score` value must parse as numeric.

The observed output chain set must exactly match the analyzed chain set.

A difference between the number of A3D rows and the number of CA-bearing selected residues must be recorded as a warning rather than automatically treated as fatal.

## 13. Normalized residue output

File:

```text
aggrescan3d_residues.tsv
```

Required columns in order:

```text
Chain
Residue_Number
Insertion_Code
Residue_Name
A3D_Score
Source_Residue_Field
```

The raw `residue` value must be preserved in `Source_Residue_Field`.

When the raw identifier matches an integer followed by an optional letter, the integer and letter must be separated into `Residue_Number` and `Insertion_Code`.

## 14. Summary metrics

File:

```text
aggrescan3d_summary.tsv
```

It must contain exactly one row for a single-structure output.

Required columns in order:

```text
Structure_Path
Aggrescan3D_Output_Directory
Analyzed_Chains
Residue_Count
Mean_A3D_Score
Median_A3D_Score
Maximum_A3D_Score
Minimum_A3D_Score
Positive_A3D_Residue_Count
Positive_A3D_Residue_Fraction
Sum_Positive_A3D_Score
Hotspot_Threshold
Hotspot_Residue_Count
Hotspot_Residue_Fraction
Maximum_Hotspot_Run_Length
Status
Error
```

Definitions:

```text
Residue_Count
    Number of parsed A3D residue rows.

Mean_A3D_Score
    Arithmetic mean of all A3D scores.

Median_A3D_Score
    Median of all A3D scores.

Maximum_A3D_Score
    Maximum score.

Minimum_A3D_Score
    Minimum score.

Positive_A3D_Residue_Count
    Count where A3D_Score > 0.0.

Positive_A3D_Residue_Fraction
    Positive_A3D_Residue_Count / Residue_Count.

Sum_Positive_A3D_Score
    Sum of scores where A3D_Score > 0.0.

Hotspot_Residue_Count
    Count where A3D_Score > Hotspot_Threshold.

Hotspot_Residue_Fraction
    Hotspot_Residue_Count / Residue_Count.

Maximum_Hotspot_Run_Length
    Longest run of consecutive hotspot rows within a chain.
```

Hotspot comparison must be strictly greater than the threshold, not greater than or equal.

Runs must reset at chain boundaries.

Floating values in TSV summaries should be formatted to approximately eight significant digits.

## 15. Per-structure output layout

A successful output should contain:

```text
INPUT.aggrescan3d/
├── aggrescan3d_residues.tsv
├── aggrescan3d_summary.tsv
├── run_metadata.json
├── selected_input.pdb
├── stdout.txt
├── stderr.txt
└── raw/
    ├── A3D.csv
    ├── config.ini
    ├── input.pdb
    ├── output.pdb
    └── optional plots
```

A failed execution must still contain, at minimum:

```text
aggrescan3d_summary.tsv
run_metadata.json
stdout.txt
stderr.txt
```

when the output directory can be written.

## 16. Metadata contract

File:

```text
run_metadata.json
```

Required top-level fields:

```text
schema_version
status
error
warnings
exit_status
input_structure_path
input_file
requested_chain_selection
analyzed_chains
analysis_mode
distance
hotspot_threshold
hotspot_definition
positive_score_definition
aggrescan3d_version
aggrescan3d_python_version
aggrescan3d_executable
solvent_accessibility_implementation
container
execution_command
start_time_utc
end_time_utc
runtime_seconds
selected_pdb_path
preparation
summary_metrics
raw_output_files
```

`schema_version` must equal the current shared `SCHEMA_VERSION`.

`analysis_mode` must be `static`.

`status` must be `success` or `failed`.

`input_file` must contain size and nanosecond modification time.

`container` must contain path, size, modification time, source image, and a checksum value when available.

## 17. Logging contract

Files:

```text
stdout.txt
stderr.txt
```

The exact Aggrescan3D stdout and stderr streams must be preserved.

Aggrescan3D progress written to stderr during a successful run must not be mistaken for failure. Exit status and output validation determine success.

On workflow-level exceptions, a sanitized `WORKFLOW_ERROR` line should be appended to stderr when possible.

## 18. Existing-output validation

An existing result may be reused only when all checks pass:

1. output directory exists;
2. metadata JSON parses to an object;
3. metadata schema version matches;
4. prior status is successful;
5. prior exit status is zero;
6. recorded input path matches the resolved current input path;
7. analysis mode is static;
8. distance matches;
9. hotspot threshold matches within absolute tolerance `1e-12`;
10. requested chain selection matches;
11. recorded SIF path matches;
12. SIF size matches;
13. SIF nanosecond modification time matches;
14. input size matches;
15. input nanosecond modification time matches;
16. residue TSV exists and is nonempty;
17. summary TSV contains the exact expected columns;
18. required numeric summary values parse and are finite;
19. summary status is `computed` or `existing`;
20. summary input path matches.

A valid reused row must be returned as:

```text
Status = existing
Error  = empty
```

If validation fails, the structure must be recomputed automatically unless execution cannot proceed.

`--force` must bypass reuse and replace the prior output.

## 19. Locking and atomic replacement

A lock file named from the final output directory must be acquired with an exclusive filesystem lock before cache validation and output replacement.

New results must be written to a temporary sibling directory.

When replacing an existing output:

1. existing output may be renamed to a unique backup;
2. temporary output must be renamed to the final path;
3. backup must be removed after successful replacement;
4. backup must be restored if replacement fails before a final directory exists.

The lock file itself may remain after completion and must be safe to reuse.

## 20. Manifest contract

Manifest syntax:

- one structure path per line;
- blank lines ignored;
- comments ignored when the first non-whitespace character is `#`;
- relative paths resolved relative to the manifest directory;
- duplicate resolved paths warned about and ignored;
- first-seen order retained.

An empty effective manifest must fail before worker launch.

## 21. Manifest runner contract

Required command:

```bash
./run_aggrescan3d_manifest.py MANIFEST FINAL_TSV
```

Default concurrency:

```text
4 workers
```

`--cpus` must be at least 1.

The runner must use a bounded worker pool with no more than `--cpus` simultaneous structures.

Each worker must invoke the single-model wrapper as a subprocess.

One failed structure must not cancel remaining structures.

The final TSV must contain one row for every unique manifest entry in manifest order.

Progress format should be:

```text
[COMPLETED/TOTAL] STATUS: PATH
```

Completion summary must include:

```text
computed=N
existing=N
failed=N
final_tsv=/absolute/path/results.tsv
```

The final TSV must be written atomically only after all workers complete.

The runner must return:

```text
0 when failed=0
1 when failed>0
```

## 22. Failure-row contract

A failed row must include:

```text
Structure_Path
Aggrescan3D_Output_Directory
Status = failed
Error
```

Other columns may be empty unless partial valid information exists.

Error text must have tabs, carriage returns, and embedded newlines removed or collapsed.

## 23. Slurm submission contract

Required command shape:

```bash
./submit_aggrescan3d.py MANIFEST SLURM_LOG_DIR FINAL_TSV
```

Defaults:

```text
job name:      aggrescan3d
cpus:          4
memory:        4G
time:          01:00:00
chains:        B
distance:      10
hotspot:       0.0
force:         false
```

Optional suffix must produce:

```text
aggrescan3d_SUFFIX
```

The submitter must construct one `sbatch` command containing:

```text
--job-name
--cpus-per-task
--mem
--time
--output LOG_DIR/%x_%j.out
--error  LOG_DIR/%x_%j.err
--wrap   <manifest runner command>
```

Optional partition and account must be passed only when specified.

`--dry-run` must print the command and return without submission.

The submitter must not use a job array.

## 24. Generated-file policy

The following are deployment or run artifacts and should not be committed by default:

```text
aggrescan3d.sif
aggrescan3d_image_metadata.json
__pycache__/
.pytest_cache/
test_manifest.txt
test_results.tsv
slurm_logs/
*.aggrescan3d/
*.aggrescan3d.lock
```

Source image provenance must remain documented in `SOURCE_IMAGE.txt` and the README.

## 25. Testing requirements

The local test suite must cover at least:

- manifest comments and blank lines;
- relative-path resolution;
- duplicate suppression;
- PDB input;
- mmCIF conversion;
- default chain B extraction;
- parsed A3D schema;
- positive and hotspot metrics;
- PDB/mmCIF equivalent summaries for equivalent structures;
- valid cache reuse;
- input-change invalidation;
- SIF-change invalidation.

Cluster validation must additionally cover:

- successful SIF pull;
- successful real CLI help;
- real PDB scoring;
- real mmCIF scoring;
- merged multi-structure manifest;
- concurrent workers;
- cache reuse;
- Slurm submission;
- final TSV outside the workflow directory when needed.

## 26. Validated acceptance state

As of June 19, 2026, the following acceptance checks have passed:

### Container

- AMD64 image pull succeeded.
- Python 2.7 runtime was available.
- Aggrescan3D 0.9.11 was reported.
- `/opt/conda/bin/aggrescan --help` exited successfully.

### Single structure

- Real PDB input succeeded.
- Chain B was isolated.
- Raw output included `A3D.csv`, plots, configuration, input PDB, and output PDB.
- Raw schema matched the five expected named columns.
- 104 residue scores parsed from the validated PDB example.

### mmCIF and manifest

- Real mmCIF conversion and scoring succeeded.
- 96 residue scores parsed from the validated mmCIF example.
- PDB and mmCIF entries completed in one two-worker manifest.
- Merged TSV was valid.
- Existing-output reuse succeeded.
- Slurm submission succeeded.

## 27. Known limitations

- First model only.
- One-character selected chain IDs only.
- Mutable upstream image tag.
- Legacy Aggrescan3D version.
- Cache validation is primarily metadata-based unless checksum calculation is requested.
- Aggregation scores are computational indicators and require experimental context.

## 28. Deferred extensions

Future work may consider, only after separate validation:

- pinning the source OCI image by immutable digest;
- testing a newer standalone A3D runtime;
- optional stronger input checksums;
- batch-level plotting;
- explicit sequence/residue mapping reports;
- configurable target/binder chain conventions;
- additional developability metrics.

Dynamic mode, CABS-flex, FoldX, and mutation design must remain separate workflows rather than being added casually to this static scoring path.
