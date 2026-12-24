# Triage comparison (2026-12-24)

- Results: eval/triage/2026-12-24
- Host CPU: Intel64 Family 6 Model 191 Stepping 2, GenuineIntel
- Ollama: 0.40.22
- ft: `ollama:oncall-triage:0.6b`
- big: `google_genai:gemini-3.5-flash-lite`
- ft1.7: `ollama:oncall-triage:1.7b`
- base: `ollama:qwen3:0.6b`
- Alerts: 30 held-out recordings

| model | n | correct | accuracy | p50 latency (s) | errors | cost |
|---|---|---|---|---|---|---|
| ft | 30 | 29 | 96.7% | 0.55 | 0 | $0 (local CPU) |
| big | 30 | 24 | 80.0% | 0.90 | 0 | n/a (Gemini free tier, $0 billed) |
| ft1.7 | 30 | 27 | 90.0% | 1.32 | 0 | $0 (local CPU) |
| base | 30 | 15 | 50.0% | 7.68 | 0 | $0 (local CPU) |

Ship fine-tuned as default: yes

## Notes

- Demo alert text is templated: 360 of 600 training examples match an eval alert except pod name, fingerprint, time and measured values. The held-out score measures recognition of known demo alert templates, not generalisation to unseen alerts.
- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the end-to-end category accuracy in `eval/REPORT.md`.
- The base `qwen3:0.6b` row ran with Ollama's default thinking behaviour. The copilot sends no think flag, because `think:false` made Ollama alter the fine-tune's prompt.
- Latency: the procedure is a laptop with Ollama run with OLLAMA_VULKAN=0 (CPU); this script does not check that. The first call per Ollama model includes model load. Gemini latencies include any client retry backoff.
- Cost per 1k alerts: $0 billed for both the local CPU model and the Gemini free tier; no paid-tier price was computed.
- If the triage model fails, the graph asks the big model instead (spec §7.2) and logs it. The confidence-threshold half of §7.2 cannot fire, because the fine-tune always answers 0.9.
- `triage_fallbacks` (in eval metrics) now means both triage models failed (or the only one, when triage and diagnosis share a model). It is a proxy: a genuine unknown/0.0 answer would also count.
- 2026-12-24 run: Gemini hit a per-minute 429 at row 18. The run was resumed into the same results dir and is complete.
