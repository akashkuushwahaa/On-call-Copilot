#!/usr/bin/env bash
# The single install path (local k3d via dev-up.sh, and EC2 user_data).
# Env: IMAGE_PREFIX (e.g. "ghcr.io/owner/" or "" for local images), TAG, ENV_FILE,
#      KUBECTL (default "kubectl"; may be "k3s kubectl"). helm must reach the same cluster (KUBECONFIG).
#      OLLAMA_ENABLED (optional; "false" = no trained GGUF, triage uses the LLM model). Unset keeps the chart default.
#      Setting false on an install that has Ollama deletes its PVC and the loaded weights.
set -euo pipefail

IMAGE_PREFIX="${IMAGE_PREFIX-}"
TAG="${TAG:?set TAG, e.g. dev or latest}"
ENV_FILE="${ENV_FILE:?set ENV_FILE to the secrets env file}"
[ -f "$ENV_FILE" ] || { echo "ENV_FILE not found: $ENV_FILE" >&2; exit 1; }
ENV_FILE="$(cd "$(dirname "$ENV_FILE")" && pwd)/$(basename "$ENV_FILE")"  # absolute, before cd
cd "$(dirname "$0")/.."
KUBECTL="${KUBECTL:-kubectl}"
KPS_VERSION=96.5.0
REQUIRED_KEYS="DISCORD_BOT_TOKEN DISCORD_CHANNEL_ID GOOGLE_API_KEY"
SECRET_KEYS="$REQUIRED_KEYS DISCORD_APPROVER_ROLE_ID LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST"

k() { $KUBECTL "$@"; }  # unquoted on purpose: KUBECTL may be two words

# Keep only the known keys; strip one layer of quotes; last occurrence wins (dotenv semantics);
# blank values are dropped (an empty LANGFUSE_HOST would override the SDK default).
clean_secrets() {
  awk -v keys="$SECRET_KEYS" '
  BEGIN { n = split(keys, a, " "); for (i = 1; i <= n; i++) want[a[i]] = 1 }
  /^[A-Za-z_][A-Za-z0-9_]*=/ {
    k = substr($0, 1, index($0, "=") - 1); v = substr($0, index($0, "=") + 1)
    sub(/\r$/, "", v)
    if (v ~ /^".*"$/ || v ~ /^\047.*\047$/) v = substr(v, 2, length(v) - 2)
    if (k in want) { if (v ~ /^[ \t]*$/) delete val[k]; else val[k] = v }
  }
  END { for (k in val) print k "=" val[k] }' "$ENV_FILE"
}

# Fail before touching the cluster. Print key names only, never values.
present=" $(clean_secrets | cut -d= -f1 | tr '\n' ' ')"
missing=""
for key in $REQUIRED_KEYS; do
  case "$present" in *" $key "*) ;; *) missing="$missing $key" ;; esac
done
[ -z "$missing" ] || { echo "missing or blank in $ENV_FILE:$missing" >&2; exit 1; }

echo "==> secret oncall-copilot-webhook into monitoring"
# Alertmanager's bearer token for the copilot; reused on re-runs. Never echoed or passed as an argument.
k create namespace monitoring --dry-run=client -o yaml | k apply -f -
token="$(k -n monitoring get secret oncall-copilot-webhook --ignore-not-found -o jsonpath='{.data.token}' | base64 -d)"
[ -n "$token" ] || token="$(openssl rand -hex 32)"
clean_env="$(mktemp)"  # mode 0600, outside the repo
trap 'rm -f "$clean_env"' EXIT
printf 'token=%s\n' "$token" > "$clean_env"
k -n monitoring create secret generic oncall-copilot-webhook --from-env-file="$clean_env" \
  --dry-run=client -o yaml | k apply -f -

echo "==> kube-prometheus-stack ${KPS_VERSION} into monitoring"
helm upgrade --install kube-prometheus-stack kube-prometheus-stack \
  --repo https://prometheus-community.github.io/helm-charts --version "$KPS_VERSION" \
  -n monitoring --create-namespace -f deploy/kube-prometheus-values.yaml --wait --timeout 10m
k wait --for=condition=Established crd/prometheusrules.monitoring.coreos.com --timeout=120s

echo "==> secret oncall-copilot-secrets into copilot"
k create namespace copilot --dry-run=client -o yaml | k apply -f -
k create namespace demo --dry-run=client -o yaml | k apply -f -  # write Role lives here; must exist before the copilot chart
clean_secrets > "$clean_env"
printf 'WEBHOOK_TOKEN=%s\n' "$token" >> "$clean_env"
k -n copilot create secret generic oncall-copilot-secrets --from-env-file="$clean_env" \
  --dry-run=client -o yaml | k apply -f -
rm -f "$clean_env"

echo "==> oncall-copilot into copilot"
# Re-run: a changed secret only takes effect on a restart. First install needs none.
existed=0
k -n copilot get deploy/oncall-copilot >/dev/null 2>&1 && existed=1
# One-time migration: Helm 4 server-side apply can't switch a live RollingUpdate Deployment to Recreate. Idempotent.
for d in oncall-copilot oncall-copilot-redis oncall-copilot-ollama; do
  [ -z "$(k -n copilot get deploy "$d" --ignore-not-found -o name)" ] ||
    k -n copilot patch deploy "$d" -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}'
done
helm upgrade --install oncall-copilot charts/oncall-copilot -n copilot \
  --set image.repository="${IMAGE_PREFIX}oncall-copilot" --set image.tag="$TAG" \
  ${OLLAMA_ENABLED:+--set ollama.enabled=$OLLAMA_ENABLED} --wait --timeout 5m
[ "$existed" = 0 ] || k -n copilot rollout restart deploy/oncall-copilot

echo "==> demo into demo"
helm upgrade --install demo charts/demo -n demo --create-namespace \
  --set image.repository="${IMAGE_PREFIX}oncall-demo" --set image.tag="$TAG" --wait --timeout 5m

echo "==> done"
