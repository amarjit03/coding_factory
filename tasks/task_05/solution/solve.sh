#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd /app

git apply --whitespace=nowarn "${SCRIPT_DIR}/patch.diff"
