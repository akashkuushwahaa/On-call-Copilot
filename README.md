# On-call Copilot

An in-cluster incident copilot for k3s/Kubernetes. Alertmanager fires a webhook; the copilot gathers
read-only evidence from the cluster (pod status, events, logs, rollout history), asks Gemini for a diagnosis
that must quote that evidence verbatim, checks the quotes, and posts the result to Discord.

## Quickstart (local k3d)

### Prerequisites

- Docker (Docker Desktop on Windows/macOS), with about 4 GB of memory for the cluster
- [k3d](https://k3d.io) 5.x, `kubectl`, `helm` 3.x
- `bash` (Git Bash on Windows) and Python 3 (stdlib only, for the fault injector)
- A Discord bot token and channel ID, and a Google AI Studio (Gemini) API key

### 1. Secrets

```bash
cp .env.example .env   # .env is gitignored; never commit it
```

Fill in `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID` and `GOOGLE_API_KEY`. The `LANGFUSE_*` keys are optional
(tracing). `scripts/install-stack.sh` reads only these keys from the file (last occurrence wins, surrounding
quotes are stripped) and stores them in Secret `oncall-copilot-secrets` in namespace `copilot`.

### 2. Bring the stack up

```bash
scripts/dev-up.sh
```

This creates the k3d cluster `oncall` (traefik disabled), builds `oncall-copilot:dev` and `oncall-demo:dev`,
imports them into the cluster and runs `scripts/install-stack.sh`, which installs:

| Namespace | Release | What |
|---|---|---|
| `monitoring` | `kube-prometheus-stack` | Prometheus, Alertmanager (webhook to the copilot), kube-state-metrics; values in `deploy/kube-prometheus-values.yaml` |
| `copilot` | `oncall-copilot` | the copilot and its Redis (`charts/oncall-copilot`) |
| `demo` | `demo` | `frontend` → `orders` → `inventory` → `postgres` plus PrometheusRule `demo-alerts` (`charts/demo`) |

First run takes a few minutes (image builds and chart pulls). Check with `kubectl get pods -A`: everything
should be `Running`. `install-stack.sh` is idempotent, so re-running `dev-up.sh` is safe. After rebuilding
an image with the same `dev` tag, restart the Deployment (`kubectl -n copilot rollout restart deploy/oncall-copilot`)
to pick it up.

### 3. Smoke test

```bash
scripts/smoke.sh                 # all three faults
scripts/smoke.sh bad_image       # or just one
```

For each fault (`bad_image`, `bad_deploy_crash`, `bad_probe`, all on Deployment `orders`) it runs
`chaos/inject.py`, waits up to 5 minutes for a new `incident:*` hash in Redis, prints its `status`,
`category`, `verified` (1/0), `action` and `target`, then reverts with `kubectl rollout undo` and waits for the
rollout. Expect a Discord message per fault. A fault takes about 2-3 minutes: alert rules need 1-2 minutes of
`for:` before firing, plus the scrape interval and the LLM call.

You can also inject by hand:

```bash
python chaos/inject.py bad_deploy_crash
python chaos/inject.py bad_deploy_crash --revert
```

All scripts honor `KUBECTL` (for example `KUBECTL="k3s kubectl"` on a k3s node).

### Tear down

```bash
k3d cluster delete oncall
```

## Known gaps

Observed on the local k3d smoke (2026-12-17). Not tuned here; plan 3's eval owns prompt and model quality.

- **`bad_probe` is diagnosed as `bad_deploy_errors`**, not `bad_probe`. The diagnosis itself is right (it
  quotes `Readiness probe failed: HTTP probe failed with statuscode: 404` and `GET /nope ... 404`, and proposes
  rolling back `orders`); only the category label differs.
- **Gemini free tier is the bottleneck.** `gemini-flash-latest` (resolved to `gemini-3.8-flash`) has a
  free-tier quota of 20 requests/day per model, and each incident costs 2 calls (triage + diagnose), so one
  smoke run plus retries used it up (429 `RESOURCE_EXHAUSTED`). `gemini-3.5-flash` answered, but with
  frequent 503/504s and 30-90 s per call, so incidents landed after the 5-minute smoke timeout. The chart
  default is therefore `google_genai:gemini-3.5-flash-lite` (1-2 s per call, full smoke in about 8 minutes).
  Override with `--set llmModel=...`.
- **Alerts are processed one at a time.** Each fault raises two alerts (the specific one plus
  `DemoPodNotReady`). When the LLM is slow, the second one is diagnosed after the fault was reverted and the pod
  is gone, so it comes back `unknown`. Raise `TIMEOUT_S` for `smoke.sh` if your model is slow.
- **`chaos/inject.py --revert` is `kubectl rollout undo`**, which flips between the last two revisions.
  Reverting twice re-applies the fault; check `kubectl -n demo get deploy orders -o yaml` if in doubt.
