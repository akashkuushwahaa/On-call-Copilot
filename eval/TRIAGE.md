# Triage comparison (2026-12-24)

- Results: eval/triage/2026-12-24-v2
- Host CPU: Intel64 Family 6 Model 191 Stepping 2, GenuineIntel
- Ollama: 0.40.22
- ft: `ollama:oncall-triage:0.6b-v2`
- big: `google_genai:gemini-3.5-flash-lite`
- base: `ollama:qwen3:0.6b`
- Alerts: 30 from eval/recordings

| model | n | correct | accuracy | p50 latency (s) | errors | cost |
|---|---|---|---|---|---|---|
| ft | 30 | 30 | 100.0% | 0.71 | 0 | $0 (local CPU) |
| big | 30 | 23 | 76.7% | 2.21 | 0 | n/a (Gemini free tier, $0 billed) |
| base | 30 | 15 | 50.0% | 8.52 | 0 | $0 (local CPU) |

Ship fine-tuned as default: yes

## Notes

- Demo alert text is templated: 360 of the 600 demo-fault training examples (660 with the unknown class) match an eval alert except pod name, fingerprint, time and measured values. The held-out score measures recognition of known demo alert templates, not generalisation to unseen alerts.
- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the end-to-end category accuracy in `eval/REPORT.md`.
- The base `qwen3:0.6b` row ran with Ollama's default thinking behaviour. The copilot sends no think flag, because `think:false` made Ollama alter the fine-tune's prompt.
- Latency: the procedure is a laptop with Ollama run with OLLAMA_VULKAN=0 (CPU); this script does not check that. The first call per Ollama model includes model load. Gemini latencies include any client retry backoff.
- Cost per 1k alerts: $0 billed for both the local CPU model and the Gemini free tier; no paid-tier price was computed.
- If the triage model fails, answers unknown, or is below 0.5 confidence, the graph asks the big model instead (spec §7.2) and logs which model triaged. The fine-tune answers 0.9 for every demo class it answers (unknown is 0.0), so in practice its unknown answer is what hands an alert to the big model.
- Unknown set (`--alerts eval/unknown_alerts`): kube-prometheus-stack rule groups held out from training. Synthetic upstream alerts differ from demo alerts on the surface (runbook_url, labels), so this measures "not a demo alert" more than understanding. 4 of 51 held-out rules are near-templates of training rules.
- `triage_fallbacks` (in eval metrics) now means both triage models failed (or the only one, when triage and diagnosis share a model). It is a proxy: a genuine unknown/0.0 answer would also count.
- 2026-12-24 v2 run: `ft` is `oncall-triage:0.6b-v2`, retrained with the `unknown` class (594 train / 66 val, val_accuracy 1.0). Same 30 recordings as v1. The laptop's memory reaper stopped the run once at row 60; it was resumed into the same results dir and is complete. No Gemini 429s.
- Gemini scored 23/30 here and 24/30 in v1 on the same alerts: run-to-run variance of the big model, not a change on our side.

## Unknown set (non-demo alerts)

51 held-out kube-prometheus-stack alerts, never seen in training. Correct = the model answered `unknown`, which hands the alert to the big model. Full report: [`triage/2026-12-24-v2-unknown/TRIAGE.md`](triage/2026-12-24-v2-unknown/TRIAGE.md).

| model | n | answered unknown | p50 latency (s) |
|---|---|---|---|
| ft (`oncall-triage:0.6b-v2`) | 51 | 50 (98.0%) | 0.67 |
| ftv1 (Plan 4 model, no unknown class) | 51 | 4 (7.8%) | 0.71 |
| base (`qwen3:0.6b`) | 51 | 15 (29.4%) | 8.17 |

The v1 fine-tune treated almost every non-demo alert as one of its 10 demo faults; v2 hands them to Gemini.

## Earlier run

The Plan 4 comparison (v1 model, no `unknown` class; ft 29/30, Gemini 24/30, ft1.7 27/30, base 15/30) is kept unchanged at [`triage/2026-12-24/TRIAGE.md`](triage/2026-12-24/TRIAGE.md).
