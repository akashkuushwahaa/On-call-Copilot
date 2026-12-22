#!/usr/bin/env bash
# End-to-end smoke: for each fault, inject it, wait for a new incident:* hash in Redis,
# print what the copilot concluded, then revert and wait for a healthy rollout.
# Exits 1 if any fault gets no incident or one whose status is not "diagnosed"/"awaiting_approval"
# (a wrong category only prints MISS: that is the eval's job).
# Usage: scripts/smoke.sh [fault ...]   (default: bad_image bad_deploy_crash bad_probe)
#        scripts/smoke.sh --approve     bad_probe -> approve via operator CLI -> expect resolved
set -euo pipefail
cd "$(dirname "$0")/.."
KUBECTL="${KUBECTL:-kubectl}"
TIMEOUT_S="${TIMEOUT_S:-300}"
RECHECK_S="${RECHECK_S:-600}"  # chart recheckTimeoutS
APPROVE=0
[ "${1:-}" = "--approve" ] && { APPROVE=1; shift; set -- bad_probe; }
[ $# -gt 0 ] || set -- bad_image bad_deploy_crash bad_probe

PY=""
for p in python3 python; do "$p" -c '' 2>/dev/null && { PY=$p; break; }; done
[ -n "$PY" ] || { echo "need python3 or python" >&2; exit 1; }

rcli() { $KUBECTL exec -n copilot deploy/oncall-copilot-redis -- redis-cli "$@"; }  # KUBECTL may be two words
incidents() { rcli --scan --pattern 'incident:*' | tr -d '\r' | sort; }
# The alert's startsAt (UTC ISO-8601), so a late incident from the previous fault is not counted.
starts_at() { rcli hget "$1" alert_json | tr -d '\r' | sed -n 's/.*"starts_at":"\([^"]*\)".*/\1/p'; }

failed=0
if [ "$APPROVE" = 1 ]; then
  fault=bad_probe
  REV='{.metadata.annotations.deployment\.kubernetes\.io/revision}'
  # Revert (rollout undo) only if inject ran and the revision is still the injected one. After a successful approve the
  # copilot's rollback is the current revision and `undo` would re-inject the fault. If either lookup fails, revert anyway.
  injected=""
  injected_rev=""
  trap 'if [ -n "$injected" ]; then cur=$($KUBECTL get deploy/orders -n demo -o jsonpath="$REV" 2>/dev/null) || cur=; if [ -z "$cur" ] || [ -z "$injected_rev" ] || [ "$cur" = "$injected_rev" ]; then "$PY" chaos/inject.py "$fault" --revert || true; fi; fi; $KUBECTL rollout status deploy/orders -n demo --timeout=5m || true' EXIT
  echo "=== approve $fault"
  before="$(incidents)"
  since="$(date -u +%Y-%m-%dT%H:%M:%S)"
  "$PY" chaos/inject.py "$fault"
  injected=1
  injected_rev=$($KUBECTL get deploy/orders -n demo -o jsonpath="$REV")
  key=""
  deadline=$(( $(date +%s) + TIMEOUT_S ))
  while [ -z "$key" ] && [ "$(date +%s)" -lt "$deadline" ]; do
    sleep 10
    for k in $(comm -13 <(printf '%s\n' "$before") <(incidents)); do
      if [[ "$(starts_at "$k")" > "$since" && "$(rcli hget "$k" status | tr -d '\r')" = awaiting_approval ]]; then key=$k; break; fi
    done
  done
  [ -n "$key" ] || { echo "FAIL: no awaiting_approval incident within ${TIMEOUT_S}s"; exit 1; }
  id=${key#incident:}
  echo "incident $id awaiting_approval; approving"
  $KUBECTL exec -n copilot deploy/oncall-copilot -- python -m copilot.approve "$id" approve || echo "approve CLI exit $?"
  status=""
  deadline=$(( $(date +%s) + RECHECK_S + 60 ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    status="$(rcli hget "$key" status | tr -d '\r')"
    case "$status" in resolved|still_firing|action_failed|rejected|expired|failed) break ;; esac
    sleep 10
  done
  echo "status=$status"
  rcli lrange audit 0 4  # LPUSH: newest first
  [ "$status" = resolved ] || { echo "FAIL: status=$status"; exit 1; }
  $KUBECTL rollout status deploy/orders -n demo --timeout=2m
  echo "OK approve $fault -> $key"
  exit 0
fi
for fault in "$@"; do
  echo "=== $fault"
  before="$(incidents)"
  since="$(date -u +%Y-%m-%dT%H:%M:%S)"
  "$PY" chaos/inject.py "$fault"
  key=""
  deadline=$(( $(date +%s) + TIMEOUT_S ))
  while [ -z "$key" ] && [ "$(date +%s)" -lt "$deadline" ]; do
    sleep 10
    for k in $(comm -13 <(printf '%s\n' "$before") <(incidents)); do
      if [[ "$(starts_at "$k")" > "$since" ]]; then key=$k; break; fi
    done
  done
  if [ -z "$key" ]; then
    echo "MISS $fault: no new incident within ${TIMEOUT_S}s"
    failed=1
  else
    for f in status category verified action target; do
      printf '%s=%s\n' "$f" "$(rcli hget "$key" "$f" | tr -d '\r')"
    done
    case "$(rcli hget "$key" status | tr -d '\r')" in diagnosed|awaiting_approval) ;; *)
      echo "error=$(rcli hget "$key" error | tr -d '\r' | cut -c1-300)"
      failed=1 ;;
    esac
    category="$(rcli hget "$key" category | tr -d '\r')"
    if [ "$category" = "$fault" ]; then echo "OK $fault -> $key"; else echo "MISS $fault: category=$category ($key)"; fi
  fi
  "$PY" chaos/inject.py "$fault" --revert
  $KUBECTL rollout status deploy/orders -n demo --timeout=5m
done
exit "$failed"
