#!/usr/bin/env bash
# Local stack: k3d cluster "oncall" + locally built images + install-stack.sh.
set -euo pipefail
cd "$(dirname "$0")/.."

k3d cluster get oncall >/dev/null 2>&1 || k3d cluster create oncall --k3s-arg "--disable=traefik@server:0"
# Always target our cluster, even when it already existed; abort if the switch fails.
k3d kubeconfig merge oncall --kubeconfig-switch-context >/dev/null || { echo "cannot select k3d-oncall context" >&2; exit 1; }
docker build -t oncall-copilot:dev .
docker build -t oncall-demo:dev demo
k3d image import -c oncall oncall-copilot:dev oncall-demo:dev
IMAGE_PREFIX= TAG=dev ENV_FILE="${ENV_FILE:-.env}" scripts/install-stack.sh
