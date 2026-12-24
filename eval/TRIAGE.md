# Triage comparison (2026-12-24)

- Results: eval/triage/2026-12-24
- Host CPU: Intel64 Family 6 Model 191 Stepping 2, GenuineIntel
- Ollama: 0.40.22
- ft: `ollama:oncall-triage:0.6b`
- big: `google_genai:gemini-3.5-flash-lite`
- ft1.7: `ollama:oncall-triage:1.7b`
- base: `ollama:qwen3:0.6b`
- Alerts: 30 held-out recordings
- Latency: the first call per Ollama model includes a cold load; Gemini latency includes retry backoff

| model | n | correct | accuracy | p50 latency (s) | errors | cost |
|---|---|---|---|---|---|---|
| ft | 30 | 29 | 96.7% | 0.55 | 0 | $0 (local CPU) |
| big | 30 | 24 | 80.0% | 0.90 | 0 | n/a (Gemini free tier, $0 billed) |
| ft1.7 | 30 | 27 | 90.0% | 1.32 | 0 | $0 (local CPU) |
| base | 30 | 15 | 50.0% | 7.68 | 0 | $0 (local CPU) |

Ship fine-tuned as default: yes

## Notes

- Demo alert text is templated. About half the baseline alerts equal an eval alert except for the pod hash, fingerprint and time. The held-out score measures recognition of known demo alert templates, not generalisation to unseen alerts.
- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the end-to-end category accuracy in `eval/REPORT.md`.
- The base `qwen3:0.6b` row ran with Ollama's default thinking behaviour. The copilot sends no think flag, because `think:false` made Ollama alter the fine-tune's prompt.
- Latency is laptop CPU. The first call per Ollama model includes model load. Gemini latencies include any client retry backoff.
- 2026-12-24 run: Gemini hit a per-minute 429 at row 18. The run was resumed into the same results dir and is complete.
- `triage_fallbacks` (in eval metrics) is a proxy: a genuine unknown/0.0 answer would also count.
