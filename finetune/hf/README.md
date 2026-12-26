---
license: apache-2.0
base_model: Qwen/Qwen3-0.6B
language: [en]
pipeline_tag: text-classification
library_name: gguf
tags: [gguf, ollama, qwen3, kubernetes, alertmanager, incident-response, sre, qlora, unsloth]
---

# oncall-triage-qwen3-0.6b-GGUF

A QLoRA fine-tune of [Qwen3-0.6B](https://huggingface.co/Qwen/Qwen3-0.6B) that triages a Prometheus
Alertmanager alert into a fault category from the alert alone. It is the triage model of
[On-call Copilot](https://github.com/akashkuushwahaa/On-call-Copilot), a Helm-installable incident copilot for
Kubernetes, where it runs on CPU in-cluster (Ollama, 1 GiB) before a larger model diagnoses the incident.

**It knows one demo app.** It classifies the 10 fault types of the project's demo app and answers `unknown` for
anything else, which hands the alert to the big model. It is not a general alert classifier.

## Files

- `qwen3-0.6b-v2.Q4_K_M.gguf`: 397 MB, Q4_K_M.
- `template`, `params`: the exact chat template and stop token used in training, read by Ollama on pull.

## Use with Ollama

```bash
ollama pull hf.co/akashkuushwahaa/oncall-triage-qwen3-0.6b-GGUF:Q4_K_M
```

Send the system prompt below and the alert as JSON, and ask for structured output
(`{"category": str, "confidence": float}`). Do not send a `think` flag: `think:false` changes the trained prompt.

```text
You triage Kubernetes alerts. Using only the alert (name, labels, annotations), pick the single best category from exactly these strings: oom, bad_deploy_crash, bad_image, bad_deploy_errors, bad_probe, dependency_down, cpu_saturation, resource_exhaustion, slow_dependency, disk_pressure, unknown. Also give a confidence between 0 and 1. Use unknown if unsure.
```

The user message is the alert serialised as the copilot does it (`copilot/llm.py`, `_alert_json`): `fingerprint`,
`alertname`, `namespace`, `pod`, `labels`, `annotations` and `starts_at`, with secrets redacted. In On-call Copilot, set `ollama.enabled=true`
(the default) and the chart pulls this model itself.

## Training

- Base `unsloth/Qwen3-0.6B` in 4-bit, LoRA r=16, 3 epochs, lr 2e-4, max sequence 1024, completion-only loss,
  thinking off. One RTX 4050 (6 GB).
- Data: 594 train / 66 validation rows, 60 per class. The 10 fault classes come from alerts harvested live from
  the demo app's chaos runs, augmented. The `unknown` class comes from the default alerting rules of
  kube-prometheus-stack 96.5.0 with their templates filled in; every third rule group is held out for evaluation.
- Validation accuracy 1.0 (66/66). The training labels give confidence 0.9 for every class, `unknown` included,
  so the confidence is not calibrated.

## Evaluation

All on a laptop CPU (Ollama, Vulkan off). Full reports are in the project's `eval/` folder.

| Set | This model | Gemini `3.5-flash-lite` | Base `qwen3:0.6b` |
|---|---|---|---|
| 30 held-out demo alerts, correct category | 30/30, p50 0.71 s | 23/30, p50 2.21 s | 15/30, p50 8.52 s |
| 51 held-out kube-prometheus-stack alerts, answered `unknown` | 50/51, p50 0.67 s | n/a | 15/51 |

In a 30-incident live run on k3d with this model as the triage step, it triaged 27 incidents; 3 fell back to
Gemini when the Ollama pod was OOM-killed. End to end (with Gemini diagnosing) the run scored 100 % category and
83 % action accuracy.

## Limitations

- Demo alert text is templated: 360 of the 600 demo-fault training examples match an eval alert except pod name,
  fingerprint, time and measured values. The demo score measures recognition of known alert templates.
- The held-out upstream alerts are synthetic and differ from demo alerts on the surface (runbook URLs, labels),
  so 50/51 measures "not a demo alert" more than understanding. 4 of the 51 are near-copies of training rules.
- Alerts longer than 1024 tokens may be truncated.
- Its answer is a hint. In On-call Copilot the diagnosis must quote cluster evidence verbatim, and every fix needs
  a human approval.
