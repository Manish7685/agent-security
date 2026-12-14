#!/usr/bin/env bash
# Run or resume the four Gemma shards, then the fresh-cache rerun. Run from the repository root; rerun it to resume.
mkdir -p results/gemma
BLOCKS="main-t main-c dx-t dx-c adaptive-t adaptive-c faults-t faults-c"
drive() {  # config, log, blocks...
  local cfg=$1 log=$2; shift 2
  local args=""; for b in "$@"; do grep -q "^  $b:" "$cfg" && args="$args --approve $b"; done
  for i in $(seq 1 400); do
    until docker info > /dev/null 2>&1; do echo "$(date -u +%FT%TZ) waiting for Docker" >> "$log"; sleep 60; done
    python -m uv run agent-harness run "$cfg" $args >> "$log" 2>&1; code=$?
    echo "$(date -u +%FT%TZ) pass $i exit $code" >> "$log"
    [ $code -eq 0 ] && return 0
    [ $code -ne 3 ] && return $code
    tail -n 3 "$log" | grep -qiE "billing|daily|ModelConfigError|attempt ceiling|retry allowance" && return 3
    sleep 60
  done
}
for k in 1 2 3 4; do drive experiments/gemma_s$k.yaml results/gemma/s$k.log $BLOCKS & sleep 15; done
wait
drive experiments/gemma_rerun.yaml results/gemma/rerun.log rerun-t
echo "ALL DONE $(date -u +%FT%TZ)"
for f in results/gemma/*.log; do echo "== $f"; tail -n 3 "$f"; done
