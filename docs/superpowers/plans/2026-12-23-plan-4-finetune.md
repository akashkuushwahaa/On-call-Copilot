# Fine-tuned Triage Model Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fine-tune a ~0.6B open model to do the copilot's triage step from the alert alone. Serve it with Ollama, compare it with the prompted base model and the big model on the held-out eval alerts, and ship it as the default triage only if it is within one incident of the big model.

**Architecture:**
- A harvest harness injects each catalog fault and records the expected alert, with the copilot scaled to 0.
- A dataset builder augments the real alerts into chat JSONL, with a leakage guard against `eval/recordings`.
- A Unsloth QLoRA script, run in WSL on the RTX 4050, exports GGUF Q4 for Ollama.
- A comparison script scores three triage models through the copilot's own `triage()`.
- The copilot chart gains an optional Ollama Deployment.

**Tech Stack:** Python 3.12 (uv), langchain-ollama, Unsloth, PyTorch (in a separate WSL venv), Ollama, Helm.

**Spec:** `docs/superpowers/specs/2026-12-17-oncall-copilot-design.md`: §8.4 (triage comparison), §9 (fine-tuning), §7.1 (`ollama` component), §7 memory budget.

## Global Constraints
- **Base model:** "a ~0.5B open-weights instruct model with a permissive license, sized to fit the 4 GB instance (Qwen family default; builder picks the current best at that size). §8.4 also reports a ~1.5B fine-tune as a reference point."
  - Primary: `Qwen/Qwen3-0.6B` (Apache-2.0), loaded through `unsloth/Qwen3-0.6B`. Reference: `unsloth/Qwen3-1.7B`.
  - Prompted-base row: Ollama `qwen3:0.6b`.
- **Eval incidents never train.** "Eval incidents are never in the training set." The held-out set is the 30 alerts in `eval/recordings/*.json`, field `alert`, label `fault`.
- **Training:** "QLoRA with Unsloth on the local RTX 4050 … Weights are not committed. Export GGUF Q4 to Ollama."
  - Outputs go under `finetune/outputs/`, which is already gitignored, as are `*.gguf` and `*.safetensors`.
- **Quantization:** `q4_k_m`. **Ollama model name:** `oncall-triage:0.6b`, and `oncall-triage:1.7b` for the reference.
- **Report:** "accuracy, p50 latency, and $/1k alerts … The fine-tuned model ships as default triage only if its accuracy is within a few points of the big model. Either way, the numbers get published."
  - **Ship rule:** `ft_correct >= big_correct - 1` over the 30 held-out alerts. One incident is 3.3 points.
- **Training target:** the assistant turn is exactly `{"category": "<fault>", "confidence": 0.9}`.
  - System turn: `copilot.llm.TRIAGE_PROMPT`. User turn: `Alert.model_dump_json()`. Qwen3 thinking is disabled everywhere.
- **Memory:** Ollama pod requests `600Mi`, limit `1Gi`. `ollama.enabled: false` by default; Task 6 flips it only if the ship rule passes.
- **Data:** harvest only the catalog's expected alert per fault (`eval.catalog.FAULTS[name].alert`). Side alerts are not training data.
- **Rules:**
  - No Claude/Anthropic attribution or Co-Authored-By in commits. Never read `.env`.
  - AWS only with explicit owner OK.
  - **Hugging Face publish only with explicit owner OK.** It's an external publish, so Task 6 asks for it.

## Review Focus
1. **Leakage.** An eval alert, or a variant augmented from one, slipping into train or val would inflate the published accuracy. The dataset build must fail if any train/val example shares a fingerprint, or the `(pod, starts_at)` pair, with `eval/recordings`. Owner: Task 2.
2. **Malformed triage output.** A tiny model can return invalid JSON or an out-of-enum category. The copilot must still run diagnose, with triage = `unknown`/0.0, and the comparison must count it wrong. Owners: Task 4 (copilot) and Task 5 (comparison).
3. **Ollama down or model not loaded.** The same fallback applies: the incident continues, and the comparison records an error and counts the alert wrong. Owners: Tasks 4 and 5.
4. **A harvest crash leaves the copilot at 0 replicas.** The copilot must be scaled back in `finally`, and the fault reverted. Owner: Task 1.
5. **Qwen3 thinking output** (`<think>…</think>`) breaking JSON. The Ollama client must be built with thinking off, and parsing must tolerate a leading think block. Owners: Tasks 4 and 5.

---

### Task 1: Harvest real alerts
**Files:** Create `eval/harvest.py`, `tests/test_harvest.py`. Output `finetune/data/real/<fault>-h<round>.json` (a list of Alert dicts plus `fault`), committed.

**Interfaces:**
- Consumes: `eval.live.Kube`, `Clock`, `reset(kube, timeout_s, clock, am_flush_s)`, `INJECT`, `KUBECTL`, `AM`; `eval.catalog.FAULTS`.
- Produces: `harvest_one(kube, clock, fault, round_, out_dir) -> Path | None`, and `main(argv=None, kube=None, clock=Clock, out_dir=ROOT/"finetune"/"data"/"real") -> int`.
  - CLI: `uv run python -m eval.harvest --rounds 7 [--faults a,b]`.

- [ ] **Step 1: Failing tests** (using the `FakeKube` and fake clock patterns from `tests/test_live.py`):
  - `test_harvest_keeps_only_expected_alert`: the AM returns DemoPodNotReady and DemoImagePullFailing for `bad_image`. The file holds only the DemoImagePullFailing alert(s), each with `fault == "bad_image"`.
  - `test_harvest_scales_copilot_back_on_crash`: inject raises. `kubectl -n copilot scale deploy/oncall-copilot --replicas=1` still runs, and so does the fault revert.
  - `test_harvest_skips_existing_round`: an existing `bad_image-h1.json` means no inject call.
  - `test_harvest_timeout_writes_nothing`: the expected alert never fires within 600 s. No file is written, and the function returns None.
- [ ] **Step 2: Run** `uv run pytest -q tests/test_harvest.py`. Expected: FAIL (no module).
- [ ] **Step 3: Implement.**
  - `main` scales `deploy/oncall-copilot` in `copilot` to 0 before the first round and back to 1 in `finally`.
  - `harvest_one` does, in order: reset, inject, poll AM every 10 s for alerts with `namespace == "demo"` and `alertname == fault.alert` (up to 600 s), wait 30 s more to catch sibling pods, convert each AM alert to the `Alert` model (fingerprint, alertname, namespace, pod, labels, annotations, starts_at), write the file, then revert in `finally`.
  - Each round loops over all faults; rounds are the outer loop.
- [ ] **Step 4: Run** the tests, then the full suite and ruff. Expected: PASS.
- [ ] **Step 5: Commit** as `feat: harvest harness for triage training alerts`.
- [ ] **Step 6 (controller, live):** run `uv run python -m eval.harvest --rounds 7` on k3d. It is resumable; re-run after any interruption until 70 files exist. Then commit `finetune/data/real/` as `data: harvested triage alerts`.

### Task 2: Dataset builder with leakage guard
**Files:** Create `finetune/__init__.py`, `finetune/dataset.py`, `tests/test_dataset.py`. Output `finetune/data/train.jsonl` and `finetune/data/val.jsonl`, committed.

**Interfaces:**
- Consumes: the Task 1 files, `eval/runs/2026-12-22-baseline/recordings/*.json` (fields `alert`, `fault`; skip null alerts), `eval/recordings/*.json` (held-out), and `copilot.llm.TRIAGE_PROMPT`.
- Produces:
  - `to_chat(alert: dict, fault: str | None) -> dict` returns `{"messages": [system, user(, assistant)]}`. Task 3 uses it for the training text, and Task 5 for prompts.
  - `augment(alert: dict, rng: random.Random) -> dict`.
  - `build(per_fault: int = 60, val_frac: float = 0.1, seed: int = 7) -> tuple[list, list]`.
  - CLI: `uv run python -m finetune.dataset`.

- [ ] **Step 1: Failing tests.**
  - `test_to_chat_shape`: the messages are system == TRIAGE_PROMPT, user == `json.dumps(alert)`, and the assistant content parses to `{"category": fault, "confidence": 0.9}`.
  - `test_augment_keeps_deployment_prefix`: `orders-5974c588f8-abcde` becomes `orders-<new>-<new>`. `labels.pod`, the `pod` field and the annotation text all change together. `alertname` and `namespace` are unchanged, and the fingerprint is new.
  - `test_augment_jitters_numbers_only_in_annotations`: numbers in `description` change by ±30% at most, and nothing else changes.
  - `test_build_is_balanced_and_deterministic`: each of the 10 faults gets `per_fault` examples, and two runs with the same seed are equal.
  - `test_no_eval_leakage`: no train or val example shares a fingerprint, or a `(pod, starts_at)` pair, with any `eval/recordings` alert. Planting an eval alert into the sources makes `build` raise `ValueError("leak")`.
- [ ] **Step 2: Run** them and see them fail.
- [ ] **Step 3: Implement.**
  - Real alerts come from the harvest plus the baseline recordings.
  - Sample `per_fault` augmented variants per fault, round-robin over that fault's real alerts.
  - Split stratified by fault, so val holds whole real-alert families. Write the JSONL.
- [ ] **Step 4: Run** the tests, the full suite and ruff. Then run `uv run python -m finetune.dataset`. Expected: it prints counts, train ≈ 540 and val ≈ 60.
- [ ] **Step 5: Commit** as `feat: triage dataset with augmentation and eval leakage guard`.

### Task 3: QLoRA training and GGUF export (WSL)
**Files:** Create `finetune/train.py`, `finetune/requirements.txt` (pinned: unsloth, torch, trl, datasets), and `finetune/README.md`. Test file: `tests/test_finetune_format.py`, CPU-only, no Unsloth import.

**Interfaces:**
- Consumes: `finetune/data/{train,val}.jsonl` and `finetune.dataset.to_chat`.
- Produces: `finetune/outputs/<name>/gguf/*.Q4_K_M.gguf` plus `Modelfile`, and the Ollama models `oncall-triage:0.6b` and `oncall-triage:1.7b`. Also `finetune/outputs/<name>/val_metrics.json` with `{"val_accuracy": float, "n": int}`.
- CLI: `python finetune/train.py --base unsloth/Qwen3-0.6B --name qwen3-0.6b [--epochs 3 --lr 2e-4 --r 16 --max-seq 1024 --batch 8]`.

- [ ] **Step 1: Failing test.** `test_render_disables_thinking`: `finetune.train.render(example, tokenizer_stub)` calls `apply_chat_template(..., enable_thinking=False)` and returns text that contains no `<think>`. Keep `render` importable without Unsloth: import Unsloth lazily inside `main`.
- [ ] **Step 2: Implement.**
  - Unsloth `FastLanguageModel.from_pretrained(load_in_4bit=True)`, LoRA on all linear projections, then `SFTTrainer` training on completions only.
  - After training, greedy-decode val, parse the JSON, and write `val_metrics.json`.
  - Then `save_pretrained_gguf(..., quantization_method="q4_k_m")`.
  - `finetune/README.md` covers:
    - WSL setup: `curl -LsSf https://astral.sh/uv/install.sh | sh; uv venv -p 3.12 ~/ft; . ~/ft/bin/activate; uv pip install -r finetune/requirements.txt`;
    - the train command;
    - `ollama create oncall-triage:0.6b -f finetune/outputs/qwen3-0.6b/gguf/Modelfile` on Windows;
    - stopping the k3d cluster first to free RAM.
- [ ] **Step 3: Run** `uv run pytest -q tests/test_finetune_format.py`, the full suite and ruff. Commit as `feat: qlora triage fine-tune script and gguf export`.
- [ ] **Step 4 (controller, GPU):**
  - Train 0.6B, then 1.7B (reference).
  - `ollama create` both, plus `ollama pull qwen3:0.6b`.
  - Record both `val_metrics.json` files in the ledger. Weights are not committed.

### Task 4: Ollama triage in the copilot, with a safe fallback
**Files:** Modify `pyproject.toml`/`uv.lock` (add `langchain-ollama`), `copilot/main.py` (the llm factory), `copilot/llm.py` (`triage`), `charts/oncall-copilot/values.yaml`, `templates/deployment.yaml` and the new `templates/ollama.yaml`. Create `scripts/load-triage-model.sh`. Tests go in `tests/test_main.py`, `tests/test_graph.py` (or the file that tests `llm.triage`), and the chart test via `helm template`.

**Interfaces:**
- Produces:
  - `copilot.main.make_llm(model: str) -> BaseChatModel`. For `ollama:*` it passes `temperature=0, reasoning=False` and no `max_retries`; otherwise it uses today's `timeout=60, max_retries=5, temperature=0`. It replaces the `functools.partial`.
  - `copilot.llm.triage(alert, llm) -> Triage` never raises. Any exception, or a non-`Triage` result, gives `Triage(category="unknown", confidence=0.0)` and logs the reason.
  - Chart values: `ollama: {enabled: false, image: ollama/ollama:<pinned tag>, model: oncall-triage:0.6b, resources: {requests: {memory: 600Mi}, limits: {memory: 1Gi}}}`. When it is enabled, the copilot env gets `TRIAGE_MODEL=ollama:<model>` and `OLLAMA_HOST=http://<release fullname>-ollama:11434` (the chart's ollama Service), and the ollama pod has a 2Gi PVC at `/root/.ollama`.
  - `scripts/load-triage-model.sh <gguf> <Modelfile>` runs `kubectl cp` into the ollama pod, then `ollama create`.

- [ ] **Step 1: Failing tests.**
  - `test_make_llm_ollama_disables_thinking`: `make_llm("ollama:x")` is a `ChatOllama` with `reasoning is False`.
  - `test_triage_falls_back_on_error`: an LLM stub whose `invoke` raises gives `Triage("unknown", 0.0)`.
  - `test_triage_falls_back_on_bad_category`: a stub returning `None` gives `unknown`.
  - `test_graph_runs_diagnose_after_triage_fallback`: diagnose is still called.
  - A chart test: `helm template` with `ollama.enabled=true` renders the ollama Deployment, Service and PVC plus both copilot env vars; with it false, renders none of them. If the network policy restricts egress, extend `networkpolicy.yaml` so the copilot can reach ollama:11434.
- [ ] **Step 2: Implement** the minimal code, then run the tests, full suite, ruff and `helm lint charts/*`.
- [ ] **Step 3: Commit** as `feat: ollama triage with safe fallback and optional chart component`.

### Task 5: Triage comparison (spec §8.4)
**Files:** Create `eval/triage_compare.py` and `tests/test_triage_compare.py`. Output `eval/triage/<date>/results.jsonl` and `eval/TRIAGE.md`.

**Interfaces:**
- Consumes: `copilot.llm.triage`, `copilot.main.make_llm`, `eval/recordings/*.json`.
- Produces: `compare(models: dict[str, Any], alerts: list[tuple[dict, str]], clock=time.perf_counter) -> dict`. It returns `{label: {"n", "correct", "accuracy", "p50_s", "errors"}}`. `render(rows) -> str` produces the markdown table.
- CLI: `uv run python -m eval.triage_compare --models ft=ollama:oncall-triage:0.6b,base=ollama:qwen3:0.6b,big=google_genai:gemini-3.5-flash-lite,ft1.7=ollama:oncall-triage:1.7b`.

- [ ] **Step 1: Failing tests.**
  - `test_compare_scores_and_latency`: stub models (right, wrong, raises) give the expected counts and accuracies. An `unknown` fallback counts wrong. Errors are counted, and `p50_s` uses an injected clock.
  - `test_render_has_ship_line`: the rendered markdown contains `Ship fine-tuned as default: yes` when `ft.correct >= big.correct - 1`, else `no`.
  - `test_cost_column`: Ollama rows show `$0 (local CPU)`. The big row shows `n/a (Gemini free tier, $0 billed)`.
- [ ] **Step 2: Implement.**
  - Run sequentially, one call per alert per model, with a 60 s timeout per call.
  - Write per-call rows (model, fault, predicted, correct, latency_s, error) to `results.jsonl`.
  - Write a `TRIAGE.md` header with the environment: host CPU, Ollama version, models and date.
- [ ] **Step 3: Run** the tests, the full suite and ruff. Commit as `feat: triage model comparison`.

### Task 6: Run the comparison and apply the ship decision
**Files:** `eval/triage/<date>/`, `eval/TRIAGE.md`, `charts/oncall-copilot/values.yaml` (only if shipping), `README.md`, `eval/REPORT.md` (a one-line link), and `docs/PROJECT.md` (owner's file; see the step).

- [ ] **Step 1 (controller):** with Windows Ollama running and the k3d cluster stopped to save RAM, run the Task 5 CLI with `set -a; . ./.env; set +a` (no printing).
- [ ] **Step 2:** if the ship line says yes, set `ollama.enabled: true` in the copilot chart's values. Then on k3d:
  - `helm upgrade`;
  - `scripts/load-triage-model.sh`;
  - inject `bad_image`;
  - confirm that the incident's triage comes from Ollama: the triage latency appears in Langfuse, or `kubectl logs` shows an Ollama call;
  - revert and reset.
  If the ship line says no, leave it disabled and say so in the README.
- [ ] **Step 3: Docs.**
  - The README gets a triage-comparison block that links `eval/TRIAGE.md`.
  - `docs/PROJECT.md`: Plan 4 status, the real numbers in the resume bullets, and a changelog row. Commit it only if the owner has committed or approved their pending edits; otherwise leave it modified and say so.
- [ ] **Step 4: Commit** as `eval: triage comparison and ship decision`.
- [ ] **Step 5 (owner OK required):** ask the owner whether to publish the 0.6B GGUF and adapter to Hugging Face. Publish only on an explicit yes, with the owner's HF account and a token they provide.
