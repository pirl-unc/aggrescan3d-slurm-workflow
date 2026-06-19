#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cd "$script_dir"

container="aggrescan3d.sif"
source_image="docker://lcbio/a3d_server:latest"
metadata_file="aggrescan3d_image_metadata.json"

rm -f "$container"
apptainer pull \
    --disable-cache \
    --arch amd64 \
    "$container" \
    "$source_image"

architecture=$(apptainer exec "$container" uname -m)
python_version=$(apptainer exec "$container" /opt/conda/bin/python --version 2>&1)
package_line=$(apptainer exec "$container" /opt/conda/bin/conda list | awk '$1 == "aggrescan3d" {print; exit}')
aggrescan3d_version=$(awk '{print $2}' <<<"$package_line")
container_sha256=$(sha256sum "$container" | awk '{print $1}')

if [[ -z "$aggrescan3d_version" ]]; then
    printf 'Aggrescan3D package was not found inside %s\n' "$container" >&2
    exit 1
fi

apptainer exec "$container" /opt/conda/bin/aggrescan --help >/dev/null

python3 - \
    "$metadata_file" \
    "$source_image" \
    "$architecture" \
    "$python_version" \
    "$aggrescan3d_version" \
    "$container_sha256" <<'PY'
import json
import sys
from pathlib import Path

metadata_path, source_image, architecture, python_version, a3d_version, checksum = sys.argv[1:]
metadata = {
    "source_image": source_image,
    "architecture": architecture,
    "python_version": python_version,
    "aggrescan3d_version": a3d_version,
    "aggrescan3d_executable": "/opt/conda/bin/aggrescan",
    "sha256": checksum,
}
Path(metadata_path).write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
PY

printf 'Architecture: %s\n' "$architecture"
printf 'Python: %s\n' "$python_version"
printf 'Aggrescan3D: %s\n' "$aggrescan3d_version"
printf 'CLI help: passed\n'
printf 'SIF SHA-256: %s\n' "$container_sha256"
printf 'Metadata: %s\n' "$metadata_file"
