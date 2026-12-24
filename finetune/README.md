# Triage fine-tune

QLoRA on a small Qwen3 so it classifies an alert into a fault category from the alert alone,
exported as GGUF Q4_K_M for Ollama. Training runs in WSL on the GPU; weights are never committed.

## WSL setup

`nvidia-smi` must work inside WSL (it uses the Windows NVIDIA driver; driver 580+ for CUDA 13).
Run from the repo root (`/mnt/d/...`):

```bash
sudo apt update && sudo apt install -y build-essential cmake git curl libcurl4-openssl-dev  # llama.cpp, for GGUF
curl -LsSf https://astral.sh/uv/install.sh | sh
uv venv -p 3.12 ~/ft
. ~/ft/bin/activate
uv pip install -r finetune/requirements.txt
```

## Train

Stop the k3d cluster first to free RAM (`k3d cluster stop <name>`, on Windows).
The data comes from `uv run python -m finetune.dataset` (`finetune/data/{train,val}.jsonl`).

The `unknown` class (60 examples, like each demo fault) is built from alerts the demo never fires: the default
alerting rules of kube-prometheus-stack 96.5.0, rendered offline with `helm template` and kept in
`finetune/data/upstream_rules.json` (159 rules, 19 groups). `finetune/unknown_alerts.py` fills their Go templates
with plausible labels and values. Whole rule groups are held out: groups sorted by name, every 3rd one goes to
`eval/unknown_alerts/` (written by `uv run python -m finetune.unknown_alerts`), and `build()` raises if a held-out
alertname appears in training. Score that set with `python -m eval.triage_compare --alerts eval/unknown_alerts ...`.

```bash
python finetune/train.py --base unsloth/Qwen3-0.6B --name qwen3-0.6b
python finetune/train.py --base unsloth/Qwen3-1.7B --name qwen3-1.7b   # reference
```

Options: `--epochs 3 --lr 2e-4 --r 16 --max-seq 1024 --batch 8`. The base loads in 4-bit.
Measured on an RTX 4050 (6 GB): 0.6B and 1.7B both trained at the default batch (VRAM use was not recorded).
3 epochs on 540 train / 60 val rows gave `val_accuracy` 1.0 for both (templated alerts, augmented from the
same sources; not evidence of generalisation). The Q4_K_M GGUF is 397 MB (0.6B) and
1.1 GB (1.7B). If a card runs out of memory, use `--batch 4`.

The loss covers the assistant completion only: examples are passed to trl's `SFTTrainer` as
`prompt`/`completion` pairs with `completion_only_loss=True`. Thinking is off, and the empty
`<think></think>` block Qwen3 adds is removed from training, evaluation and the Ollama template alike.

Output in `finetune/outputs/<name>/`:

- `val_metrics.json`: `{"val_accuracy": ..., "n": ...}`, greedy decoding on `val.jsonl`
- `gguf/<name>.Q4_K_M.gguf` and `gguf/Modelfile`
- `merged*/`: intermediate weights, safe to delete

## Load into Ollama (Windows)

The repo is on the Windows drive, so there is nothing to copy. (If you trained in a clone inside
WSL, copy the `gguf` folder to the Windows repo first.) From the repo root:

```powershell
ollama create oncall-triage:0.6b -f finetune/outputs/qwen3-0.6b/gguf/Modelfile
ollama create oncall-triage:1.7b -f finetune/outputs/qwen3-1.7b/gguf/Modelfile
```

## Running the models

- **CPU only:** Ollama on Windows picked up the GPU through Vulkan. For CPU numbers, as in
  [eval/TRIAGE.md](../eval/TRIAGE.md), set `OLLAMA_VULKAN=0` and `CUDA_VISIBLE_DEVICES=-1` before the Ollama server
  starts.
- **No think flag:** the client sends none for `ollama:` models. `think:false` made Ollama alter the trained
  prompt (347 prompt tokens instead of 343) and the model answered in markdown.
