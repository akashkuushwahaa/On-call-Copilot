#!/usr/bin/env bash
# End-to-end smoke: for each fault, inject it, wait for a new incident:* hash in Redis,
# print what the copilot concluded, then revert and wait for a healthy rollout.
# Exits 1 if any fault gets no incident or one whose status is not "diagnosed"
# (a wrong category only prints MISS: that is the eval's job).
# Usage: scripts/smoke.sh [fault ...]   (default: bad_image bad_deploy_crash bad_probe)
set -euo pipefail
cd "$(dirname "$0")/.."
KUBECTL="${KUBECTL:-kubectl}"
TIMEOUT_S="${TIMEOUT_S:-300}"
[ $# -gt 0 ] || set -- bad_image bad_deploy_crash bad_probe

PY=""
for p in python3 python; do "$p" -c '' 2>/dev/null && { PY=$p; break; }; done
[ -n "$PY" ] || { echo "need python3 or python" >&2; exit 1; }

rcli() { $KUBECTL exec -n copilot deploy/oncall-copilot-redis -- redis-cli "$@"; }  # KUBECTL may be two words
incidents() { rcli --scan --pattern 'incident:*' | tr -d '\r' | sort; }
# The alert's startsAt (UTC ISO-8601), so a late incident from the previous fault is not counted.
starts_at() { rcli hget "$1" alert_json | tr -d '\r' | sed -n 's/.*"starts_at":"\([^"]*\)".*/\1/p'; }

failed=0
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
    if [ "$(rcli hget "$key" status | tr -d '\r')" != diagnosed ]; then
      echo "error=$(rcli hget "$key" error | tr -d '\r' | cut -c1-300)"
      failed=1
    fi
    category="$(rcli hget "$key" category | tr -d '\r')"
    if [ "$category" = "$fault" ]; then echo "OK $fault -> $key"; else echo "MISS $fault: category=$category ($key)"; fi
  fi
  "$PY" chaos/inject.py "$fault" --revert
  $KUBECTL rollout status deploy/orders -n demo --timeout=5m
done
exit "$failed"
