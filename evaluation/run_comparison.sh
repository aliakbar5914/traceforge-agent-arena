#!/usr/bin/env bash
# Model-selection experiment: the same 10 sample tickets on two Gemini models.
# Run from the project root:   bash evaluation/run_comparison.sh
#
# Uses the real Gemini API (about 80-100 small calls in total, a few cents).
# Needs GEMINI_API_KEY in .env. Takes roughly 10-15 minutes because it pauses
# between tickets to stay under the provider's rate limit (HTTP 429).
#
# Output:
#   evaluation/comparison_runs/<model>.json   raw per-ticket data, one file per model
#   evaluation/model_comparison.md            the table for the README
#   evaluation/model_comparison.json          summaries + all runs

set -e
cd "$(dirname "$0")/.."
PY=.venv/bin/python

export COMPARE_PAUSE="${COMPARE_PAUSE:-10}"      # seconds between tickets; raise to 15-20 if you see 429 errors
# export COMPARE_TICKETS=S01,S02,S08             # optional: run fewer tickets (default is all 10)

echo "== Model 1: gemini-3.5-flash-lite =="
$PY evaluation/compare_models.py gemini-3.5-flash-lite

echo "Waiting 60 seconds so the quota can recover..."
sleep 60

echo "== Model 2: gemini-3.5-flash =="
$PY evaluation/compare_models.py gemini-3.5-flash

echo
echo "Done. The table is in evaluation/model_comparison.md"
cat evaluation/model_comparison.md
