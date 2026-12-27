---
license: apache-2.0
base_model: Qwen/Qwen3-0.6B
base_model_relation: finetune
language: [en]
pipeline_tag: text-classification
library_name: gguf
tags: [gguf, ollama, qwen3, kubernetes, alertmanager, incident-response, sre, qlora, unsloth]
---

# On-call triage, Qwen3-0.6B

Reads one Kubernetes alert and names the fault, or says `unknown`. 397 MB, about 0.7 s per alert on a laptop CPU.

![51 alerts it was never trained on: v1 guessed a fault on 47, v2 answered unknown on 50](before-after.png)

**It knows 10 faults from one demo app.** Everything else should come back as `unknown`, so a bigger model can take
over. It is not a general alert classifier.

## Try it

```bash
ollama pull hf.co/akashkuushwahaa/oncall-triage-qwen3-0.6b-GGUF:Q4_K_M

curl -s http://localhost:11434/api/chat -d @- <<'JSON'
{
  "model": "hf.co/akashkuushwahaa/oncall-triage-qwen3-0.6b-GGUF:Q4_K_M",
  "stream": false,
  "format": {"type": "object", "properties": {"category": {"type": "string"}, "confidence": {"type": "number"}}, "required": ["category", "confidence"]},
  "messages": [
    {"role": "system", "content": "You triage Kubernetes alerts. Using only the alert (name, labels, annotations), pick the single best category from exactly these strings: oom, bad_deploy_crash, bad_image, bad_deploy_errors, bad_probe, dependency_down, cpu_saturation, resource_exhaustion, slow_dependency, disk_pressure, unknown. Also give a confidence between 0 and 1. Use unknown if unsure."},
    {"role": "user", "content": "{\"alertname\":\"etcdNoLeader\",\"namespace\":\"monitoring\",\"labels\":{\"severity\":\"critical\"},\"annotations\":{\"summary\":\"etcd cluster has no leader.\"}}"}
  ]
}
JSON
```

The reply's `message.content` is `{"category": "unknown", "confidence": 0.9}`.

- Keep the system prompt exactly as above. It is the one used in training.
- Do not send a `think` flag. `think:false` changes the trained prompt.
- Ignore `confidence`. Every training label used 0.9, so it is not calibrated.

## Results

All on a laptop CPU through Ollama, except Gemini.

| Test set | This model | Gemini `3.5-flash-lite` | Base `qwen3:0.6b` |
|---|---|---|---|
| 30 held-out demo alerts, right category | **30/30** (0.71 s) | 23/30 (2.21 s) | 15/30 (8.52 s) |
| 51 unseen upstream alerts, answered `unknown` | **50/51** (0.67 s) | not run | 15/51 (8.17 s) |

Times are medians. The first version of this model, trained without an `unknown` class, scored 4/51 on the second set.

**Read these with care**

- Demo alerts are templated. 360 of the 600 demo training examples match a test alert except for pod name, fingerprint,
  time and measured values, so 30/30 shows recognition, not generalisation.
- The 51 upstream alerts are synthetic and look different from demo alerts, so 50/51 mostly measures "not a demo
  alert". 4 of them are near-copies of training rules.
- Alerts longer than 1024 tokens may be truncated.

## Training

- QLoRA on `unsloth/Qwen3-0.6B` in 4-bit: r=16, 3 epochs, lr 2e-4, max sequence 1024, completion-only loss, thinking
  off. One RTX 4050 laptop GPU (6 GB).
- 594 training and 66 validation rows, 60 per class. Validation accuracy 66/66.
- The 10 faults come from alerts harvested from the demo app's chaos runs, then augmented. `unknown` comes from the
  default rules of kube-prometheus-stack 96.5.0. Every third rule group was held out for the test above.

## Where it is used

It is the triage step of [On-call Copilot](https://github.com/akashkuushwahaa/On-call-Copilot), an open-source
incident copilot for Kubernetes. There its answer is only a hint: a larger model diagnoses the incident and must quote
cluster evidence, and every fix needs human approval. The Helm chart pulls this model by default.

In a 30-incident live run it triaged 27; the other 3 fell back to Gemini when the Ollama pod ran out of memory.
Full reports: [eval/TRIAGE.md](https://github.com/akashkuushwahaa/On-call-Copilot/blob/main/eval/TRIAGE.md) and
[eval/REPORT.md](https://github.com/akashkuushwahaa/On-call-Copilot/blob/main/eval/REPORT.md).

## Files

- `qwen3-0.6b-v2.Q4_K_M.gguf`: the model.
- `template`, `params`: the chat template and stop token from training. Ollama reads them on pull.
