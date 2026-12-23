#!/usr/bin/env bash
# Copy a fine-tuned GGUF into the in-cluster Ollama and register it (chart: ollama.enabled=true).
# Usage: scripts/load-triage-model.sh finetune/outputs/<name>/gguf/<name>.Q4_K_M.gguf finetune/outputs/<name>/gguf/Modelfile
# Env: KUBECTL (default "kubectl"; may be "k3s kubectl"). MODEL must match the chart's ollama.model.
set -euo pipefail
KUBECTL="${KUBECTL:-kubectl}"
MODEL="${MODEL:-oncall-triage:0.6b}"
export MSYS_NO_PATHCONV=1  # Git Bash would rewrite the in-pod paths
[ $# -eq 2 ] && [ -f "$1" ] && [ -f "$2" ] || { echo "usage: $0 <gguf> <Modelfile>" >&2; exit 2; }

DIR=/root/.ollama/import  # on the PVC
$KUBECTL rollout status deploy/oncall-copilot-ollama -n copilot --timeout=5m
pod=$($KUBECTL get pod -n copilot -l app=oncall-copilot-ollama --field-selector=status.phase=Running -o jsonpath='{.items[0].metadata.name}')
# Also on failure, so GGUFs don't pile up on the PVC. ollama keeps its own copy of the weights.
trap '$KUBECTL exec -n copilot "$pod" -- rm -rf "$DIR" || true' EXIT
$KUBECTL exec -n copilot "$pod" -- mkdir -p "$DIR"
# kubectl cp reads "D:..." as a pod name, so copy by file name from the file's own folder.
# The GGUF keeps its name: the Modelfile's FROM points at it.
(cd "$(dirname "$1")" && $KUBECTL cp "./$(basename "$1")" "copilot/$pod:$DIR/$(basename "$1")")
(cd "$(dirname "$2")" && $KUBECTL cp "./$(basename "$2")" "copilot/$pod:$DIR/Modelfile")
$KUBECTL exec -n copilot "$pod" -- ollama create "$MODEL" -f "$DIR/Modelfile"
