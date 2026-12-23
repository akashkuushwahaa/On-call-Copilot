# Eval report

env: k3d · model: google_genai:gemini-3.5-flash-lite · date: 2026-12-22 · runs: 3

| metric | value |
|---|---|
| n | 30 |
| failures | 8 |
| category_accuracy | 0.633 |
| evidence_precision | 0.788 |
| no_quote_incidents | 0 |
| action_accuracy | 0.400 |
| fix_resolution_rate | 1.000 |
| ttd_p50_s | 15.256 |
| ttd_p95_s | 24.351 |
| e2e_p50_s | 127.804 |
| e2e_p95_s | 371.487 |
| cost_per_incident_usd | n/a |

| fault | n | category_ok | action_ok |
|---|---|---|---|
| oom | 3 | 3 | 0 |
| bad_deploy_crash | 3 | 3 | 1 |
| bad_image | 3 | 1 | 1 |
| bad_deploy_errors | 3 | 2 | 2 |
| bad_probe | 3 | 3 | 3 |
| dependency_down | 3 | 0 | 0 |
| cpu_saturation | 3 | 2 | 0 |
| resource_exhaustion | 3 | 2 | 0 |
| slow_dependency | 3 | 3 | 3 |
| disk_pressure | 3 | 0 | 2 |

## Extras
- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_crash
- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_errors
- bad_deploy_crash: other incident DemoPodNotReady: awaiting_approval/bad_deploy_errors
- bad_image: other incident DemoPodNotReady: awaiting_approval/bad_image
- bad_image: other incident DemoPodNotReady: awaiting_approval/bad_image
- bad_deploy_errors: other incident DemoUpstreamUnavailable: diagnosed/dependency_down
- dependency_down: no incident for the expected alert within 600s
- dependency_down: no incident for the expected alert within 600s
- resource_exhaustion: other incident DemoUpstreamUnavailable: failed/None
- resource_exhaustion: other incident DemoUpstreamUnavailable: failed/None
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
- slow_dependency: other incident DemoHighLatency: diagnosed/slow_dependency
