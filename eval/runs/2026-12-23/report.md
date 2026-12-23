# Eval report

env: k3d · model: google_genai:gemini-3.5-flash-lite · date: 2026-12-23 · runs: 3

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

## Extras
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
