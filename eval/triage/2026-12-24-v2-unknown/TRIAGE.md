# Triage comparison (2026-12-24)

- Results: eval/triage/2026-12-24-v2-unknown
- Host CPU: Intel64 Family 6 Model 191 Stepping 2, GenuineIntel
- Ollama: 0.40.22
- ft: `ollama:oncall-triage:0.6b-v2`
- ftv1: `ollama:oncall-triage:0.6b`
- base: `ollama:qwen3:0.6b`
- Alerts: 51 from eval/unknown_alerts

| model | n | correct | accuracy | p50 latency (s) | errors | cost |
|---|---|---|---|---|---|---|
| ft | 51 | 50 | 98.0% | 0.67 | 0 | $0 (local CPU) |
| ftv1 | 51 | 4 | 7.8% | 0.71 | 0 | $0 (local CPU) |
| base | 51 | 15 | 29.4% | 8.17 | 0 | $0 (local CPU) |

Ship fine-tuned as default: inconclusive (needs both ft and big)

## Notes

- Demo alert text is templated: 360 of the 600 demo-fault training examples (660 with the unknown class) match an eval alert except pod name, fingerprint, time and measured values. The held-out score measures recognition of known demo alert templates, not generalisation to unseen alerts.
- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the end-to-end category accuracy in `eval/REPORT.md`.
- The base `qwen3:0.6b` row ran with Ollama's default thinking behaviour. The copilot sends no think flag, because `think:false` made Ollama alter the fine-tune's prompt.
- Latency: the procedure is a laptop with Ollama run with OLLAMA_VULKAN=0 (CPU); this script does not check that. The first call per Ollama model includes model load. Gemini latencies include any client retry backoff.
- Cost per 1k alerts: $0 billed for both the local CPU model and the Gemini free tier; no paid-tier price was computed.
- If the triage model fails, answers unknown, or is below 0.5 confidence, the graph asks the big model instead (spec §7.2) and logs which model triaged. The fine-tune answers 0.9 for every class, so in practice its unknown answer is what hands an alert to the big model.
- Unknown set (`--alerts eval/unknown_alerts`): kube-prometheus-stack rule groups held out from training. Synthetic upstream alerts differ from demo alerts on the surface (runbook_url, labels), so this measures "not a demo alert" more than understanding. 4 of 51 held-out rules are near-templates of training rules.
- `triage_fallbacks` (in eval metrics) now means both triage models failed (or the only one, when triage and diagnosis share a model). It is a proxy: a genuine unknown/0.0 answer would also count.
- 2026-12-24 unknown-set run: 51 held-out kube-prometheus-stack alerts (every 3rd rule group by name; no held-out alertname is in training). Correct = answered `unknown`. `ft` is `oncall-triage:0.6b-v2`; `ftv1` is the Plan 4 model, trained without an `unknown` class. No `big` row: there is no ground truth for Gemini here, so the ship rule does not apply to this set.
- `ft` missed one: `etcdGRPCRequestsSlow` → `slow_dependency`. The 4 near-template rules (KubeSchedulerDown, KubeControllerManagerDown and their InstanceUnreachable alerts) were all answered `unknown`; without them `ft` is 46/47.
