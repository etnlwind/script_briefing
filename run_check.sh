#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python3 briefing.py check --send --api-prefix >> logs/check.log 2>&1
