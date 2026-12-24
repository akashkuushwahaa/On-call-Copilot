# Eval report

env: k3d · model: google_genai:gemini-3.5-flash-lite · date: 2026-12-23 · runs: 3

Triage step alone, fine-tuned model against Gemini: [TRIAGE.md](TRIAGE.md).

## Environment

- **Cluster:** k3d on a laptop, demo app (`frontend → orders → inventory → postgres`).
- **Model:** `google_genai:gemini-3.5-flash-lite`, Gemini free tier. Temperature 0 is requested, but this model
  uses fixed sampling defaults and appears to ignore it (observed run-to-run variance at temperature 0).
- **Size:** 10 faults × 3 runs = 30 incidents.
- **Approvals:** the harness approves proposed actions itself, through the operator CLI (`copilot.approve`).
- **Date:** 2026-12-23, collected over 4 resumes because the laptop ran low on memory. Each run is independent: the
  harness resets the demo and sweeps approvals before every run, and skips recordings that already exist.
- **Raw data:** `eval/runs/2026-12-23/` and `eval/recordings/`.
- `ttd_*` is alert start to diagnosis; `e2e_*` is fault injection to diagnosis (includes the alert rule's wait).
  `diagnosed_at` includes verification and the Discord post.
- **Scored incident:** the first expected-alert incident the copilot diagnoses (single worker), so the scored pod
  can vary between runs (for example frontend vs orders).
- The DemoPodEvicted rule gained `for: 1m` and a Job-pod exclusion after the published run (spurious evictions from
  completed pods); published numbers were collected with the earlier rule.
- **Cost per incident:** n/a; Gemini free tier, $0 billed.

## Live run

| metric | value |
|---|---|
| n | 30 |
| failures | 0 |
| provider_failures | 0 |
| category_accuracy | 0.933 |
| evidence_precision | 1.000 |
| no_quote_incidents | 0 |
| action_accuracy | 0.800 |
| fix_resolution_rate | 1.000 |
| ttd_p50_s | 16.703 |
| ttd_p95_s | 26.430 |
| e2e_p50_s | 127.442 |
| e2e_p95_s | 351.512 |
| cost_per_incident_usd | n/a |

| fault | n | category_ok | action_ok |
|---|---|---|---|
| oom | 3 | 3 | 3 |
| bad_deploy_crash | 3 | 3 | 3 |
| bad_image | 3 | 3 | 3 |
| bad_deploy_errors | 3 | 3 | 3 |
| bad_probe | 3 | 3 | 3 |
| dependency_down | 3 | 3 | 0 |
| cpu_saturation | 3 | 3 | 3 |
| resource_exhaustion | 3 | 2 | 0 |
| slow_dependency | 3 | 3 | 3 |
| disk_pressure | 3 | 2 | 3 |

## Baseline vs published

Baseline: `eval/runs/2026-12-22-baseline/`, run before the fixes below (commits `c6fc30c`, `e84f941`).
Baseline numbers are recomputed with the current scorer.

| metric | baseline | published |
|---|---|---|
| category_accuracy | 0.633 | 0.933 |
| evidence_precision | 0.848 | 1.000 |
| action_accuracy | 0.400 | 0.800 |
| fix_resolution_rate | 1.000 | 1.000 |
| failures | 8 | 0 |
| provider_failures | 6 | 0 |
| ttd_p50_s | 15.3 | 16.7 |

**`evidence_precision` is not comparable across the two runs:** quotes from the alert's annotations now count as
evidence. The baseline's `metrics.json` records 0.788, from the scorer of that day.
`fix_resolution_rate` covers only the fixes that were executed (8 in the baseline, 18 in the published run).

On the 22 completed baseline runs category was 19/22 (86 %); most of the category gain comes from eliminating failed runs.

## Bugs the eval caught (A-D)

- **A. Tagged quotes rejected.** The model prefixed quotes with the `[source]` evidence tag, so the verifier's
  substring check failed and correct actions were downgraded to `none`.
- **B. Alert quotes rejected.** The model quoted the alert's own annotations, which were not part of the evidence.
  An `alert/<name>` evidence item now carries them.
- **C. Lost incidents.** An Alertmanager refire inside `group_interval` (5m) with `send_resolved: false` was
  suppressed. `group_interval` is now 1m and the harness waits 75 s after the alerts go quiet.
- **D. Reliability gap.** 6 of 30 baseline runs failed on Gemini 503 overload. The LLM client now makes up to
  5 attempts with a 60 s timeout.

## Remaining misses

These are model choices. No prompt was tuned against the eval.

- `dependency_down`: category right 3/3, but action `none` where `scale_up inventory` was expected.
- `resource_exhaustion`: run 1 was categorized as `dependency_down`; runs 2 and 3 chose `none` where `restart`
  was expected.
- `disk_pressure`: run 3 was categorized as `resource_exhaustion`.

## Replay (CI)

`uv run python -m eval.replay` re-runs diagnosis and verification on the 30 recordings, with recorded evidence and
triage, Kubernetes stubbed and a real LLM call. One local run on 2026-12-23 exited 0.

| metric | replay | gate (`eval/thresholds.json`) |
|---|---|---|
| category_accuracy | 0.900 | >= 0.83 |
| evidence_precision | 1.000 | >= 0.90 |
| action_accuracy | 0.833 | >= 0.70 |
| failures | 0 | |

Replay differs from the live run per fault: `disk_pressure` category 0/3 (live 2/3), `resource_exhaustion`
category 3/3 (live 2/3), `dependency_down` action 1/3 (live 0/3). The gate also fails on any write without approval;
there were none.

## Known limits

- The demo app only.
- 3 runs per fault, so one run moves a per-fault score by a third.
- Alert-only quotes can ground `restart`/`scale_up`; rollback needs cluster evidence. The action allowlist, the
  target check and human approval still gate them. The rollback rule was added after the published run; replaying the
  verifier over the 30 recordings changes no action.
- A verified quote exists in the evidence; that does not prove it supports the root cause.

## Extras

Secondary alerts raised by the same fault; not scored.

- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_crash
- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_crash
- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_errors
- bad_deploy_crash: other incident DemoPodEvicted: diagnosed/resource_exhaustion
- bad_image: other incident DemoPodNotReady: awaiting_approval/bad_image
- bad_deploy_errors: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- bad_deploy_errors: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- bad_deploy_errors: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- bad_deploy_errors: other incident DemoPodEvicted: diagnosed/resource_exhaustion
- dependency_down: other incident DemoHighLatency: diagnosed/dependency_down
- dependency_down: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- dependency_down: other incident DemoHighLatency: awaiting_approval/dependency_down
- dependency_down: other incident DemoHighLatency: diagnosed/dependency_down
- dependency_down: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- dependency_down: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- dependency_down: other incident DemoHighLatency: diagnosed/slow_dependency
- dependency_down: other incident DemoHighLatency: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- resource_exhaustion: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency

