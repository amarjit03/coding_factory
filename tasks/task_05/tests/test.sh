#!/usr/bin/env bash
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
mkdir -p /logs/verifier

# Pre-seed reward.txt so an unexpected crash never yields a null reward
echo "0.0" > /logs/verifier/reward.txt

python3 "${SCRIPT_DIR}/grade.py" \
  --test-dir "${SCRIPT_DIR}" \
  --repo-dir "/app" \
  --reward-file "/logs/verifier/reward.txt" \
  --details-file "/logs/verifier/details.json" \
  || true

exit 0
