#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python3 briefing.py digest --send --api-prefix >> logs/digest.log 2>&1
