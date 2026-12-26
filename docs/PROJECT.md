# On-call Copilot: Project Dossier

The living record of this project: what it is, how it works, what's proven, and how to present it.
**Update it at the end of every plan** (see [How to update](#how-to-update-this-file)).

Last updated: 2026-12-26: AWS runs the fine-tuned triage, Ollama limit 1.5 GiB, AWS resources destroyed.

---

## 1. One-liner

An open-source, Helm-installable AI incident copilot for Kubernetes. When an alert fires, it gathers evidence
from the cluster and diagnoses the root cause with an LLM, quoting that evidence. It then proposes a safe fix,
and the fix runs only after a human clicks **Approve** in Discord.

## 2. The problem

Small teams running k3s/Kubernetes have no dedicated SRE. When an alert fires at 3 a.m., someone has to dig
through pod status, events, logs and rollout history to work out what broke, and then decide whether to roll back.
LLMs can help, but two things make them dangerous here:

1. **Hallucinated evidence:** the model cites log lines that never existed.
2. **Unsafe actions:** the model changes the cluster on its own.

On-call Copilot is built around stopping both. Every quote in a diagnosis must match the fetched evidence
verbatim, and no cluster write happens without a human approval. Code, RBAC and tests enforce this.

## 3. Status

| Plan | Scope | Status |
|---|---|---|
| Plan 1 | Diagnose-only loop: alert → evidence → verified diagnosis → Discord. Terraform for AWS. | ✅ Merged, live on AWS 2026-12-21 |
| Plan 2 | Fix-with-approval: rollback / restart / scale-up behind Discord Approve/Reject, durable approvals, guards, RBAC | ✅ Merged 2026-12-22, live on k3d |
| Plan 3 | Eval: 10-fault catalog, chaos CronJob, live eval harness, replay CI gate, published numbers | ✅ Merged and pushed 2026-12-24; replay CI gate passed its first CI run (2026-12-24) |
| Plan 4 | Fine-tune: QLoRA Qwen3-0.6B triage model served by in-cluster Ollama, compared against Gemini | ✅ Merged and pushed 2026-12-24; shipped as default triage, live on k3d |
| Plan 5 | Close the known gaps: redaction, webhook auth, incident lifecycle, triage fallback, category definitions, `unknown` class, v2 live eval | ✅ Merged 2026-12-26 (276 tests, final whole-branch review clean); pushed; CI replay of the v2 prompt passed (category 0.967, precision 1.0, action 0.833 vs 0.70) |

**Plan 3, part by part (2026-12-23):**

| Part | Status |
|---|---|
| Hardening: checkpoint TTL, terminal-status guard, bot start logging, smoke trap | Implemented |
| Demo app fault switches, metrics and load generator | Implemented |
| Ten-fault catalog and nine alert rules | Implemented |
| Eval fields stored on each incident, `eval/catalog.py`, `eval/metrics.py` | Implemented |
| Live eval harness (`eval/live.py`) | Implemented; 30/30 published run |
| Replay eval and CI gate (`eval/replay.py`) | Implemented; passed locally and in CI (2026-12-24: category 0.933, precision 1.0, action 0.733 vs 0.70 threshold) |
| Chaos CronJob | Implemented, off by default |
| Published report with accuracy numbers | Implemented: [eval/REPORT.md](../eval/REPORT.md) |

## 4. Architecture

```
Alertmanager ──webhook──▶ FastAPI /alerts ──XADD──▶ Redis stream "alerts"  (dedupe: SET NX on fingerprint)
                                                      │
                                                      ▼
                         worker (consumer group) ─▶ LangGraph run  (thread_id = incident id, checkpointed in Redis)
   triage ─▶ gather_evidence ─▶ diagnose ─▶ verify ─▶ notify (Discord + buttons)
                                                           │ action ≠ none
                                                           ▼
                                                  interrupt()  ── waits for a human (survives restarts)
                                                           │ Approve (approver role)        │ Reject / 30-min timeout
                                                           ▼                                ▼
                                                  execute ─▶ recheck alert ─▶ report       end, no change
```

- **One Python service** (FastAPI webhook, worker loop and discord.py gateway bot in one process). It was picked
  over 3 microservices to ship faster with one image to debug.
- **Redis** holds the alert stream, dedupe keys, LangGraph checkpoints, the approvals ZSET (scored by deadline)
  and an audit list.
- **Evidence** is gathered read-only: pod status, events, container logs, rollout (ReplicaSet) history and deployment readiness.
- **Verifier** (code, not a model):
  - every quote must appear verbatim in one evidence item;
  - the action must be legal for the diagnosed category;
  - the target must come from the evidence.
  If any check fails, the proposal is downgraded to "no action".
  This proves that a quote exists in the evidence. It does not prove that the quote supports the root cause.
- **Prompt-injection hardening:** evidence is fenced in a random per-run tag (`<evidence-{hex}>`), so log
  content can't close the fence.

### Repo map

| Path | What |
|---|---|
| `copilot/` | `intake.py` webhook · `worker.py` stream consumer · `graph.py` LangGraph · `evidence.py` · `llm.py` · `verify.py` · `actions.py` (the only module allowed to write to the cluster) · `approvals.py` · `bot.py` Discord · `approve.py` operator CLI · `notify.py` · `config.py` |
| `charts/oncall-copilot` | Helm chart: copilot + Redis (PVC, AOF), RBAC, NetworkPolicy |
| `charts/demo` | Demo app `frontend → orders → inventory → postgres` + nine PrometheusRule alerts, PodMonitor and load generator |
| `chaos/inject.py` | Fault injector: `oom`, `bad_deploy_crash`, `bad_image`, `bad_deploy_errors`, `bad_probe`, `dependency_down`, `cpu_saturation`, `resource_exhaustion`, `slow_dependency`, `disk_pressure` |
| `demo/` | Demo app source: fault switches (`POST /fault/{name}`) and Prometheus metrics |
| `eval/` | `catalog.py` expected alert, action and target per fault · `metrics.py` scoring · `live.py` live harness · `replay.py` CI gate · `REPORT.md`, `runs/`, `recordings/` |
| `infra/` | Terraform: one EC2 instance running k3s, IAM/SSM, budgets, self-terminate |
| `scripts/` | `dev-up.sh` (k3d) · `install-stack.sh` · `smoke.sh` (+ `--approve`) · `check-rbac.py` (CI) |
| `tests/` | 170 pytest tests (2026-12-23) |
| `.github/workflows/ci.yml` | ruff, pytest, `uv sync --locked`, `helm lint`, RBAC check, `terraform fmt` and `validate`, multi-arch image build to GHCR |

## 5. Tech stack

| Area | Tools |
|---|---|
| Language / tooling | Python 3.12, uv, ruff, pytest |
| Agent | LangGraph (StateGraph, `interrupt()` / `Command(resume=…)`), LangChain, Gemini (`gemini-3.5-flash-lite`, free tier) |
| State | Redis 8 (Streams, consumer groups, ZSET, Search + JSON modules for `langgraph-checkpoint-redis`) |
| API / bot | FastAPI, discord.py (gateway + REST components) |
| Kubernetes | k3s / k3d, Helm charts, RBAC (ClusterRole + per-namespace Roles), NetworkPolicy, kube-prometheus-stack (Prometheus, Alertmanager, kube-state-metrics) |
| IaC / cloud | Terraform (S3 backend), AWS EC2 `m7i-flex.large` (was `c7i-flex.large` in Plan 1), IAM, SSM Parameter Store + Session Manager, AWS Budgets, IMDSv2 |
| CI/CD | GitHub Actions, docker buildx multi-arch images, GHCR |
| Observability | Langfuse (LLM traces, cost and latency) |
| Eval | Live fault-injection harness and a replay CI gate with per-metric thresholds (passing in CI; manual or same-repo PR trigger) |
| Fine-tuning / serving | Unsloth QLoRA (WSL2, RTX 4050 6 GB), trl SFT (completion-only loss), GGUF q4_k_m via llama.cpp, Ollama (CPU, in-cluster, 1.5Gi) |

## 6. Key engineering decisions (and why)

1. **Approval is enforced in three places.**
   - **Code:** an AST test fails CI if any module other than `actions.py` calls a Kubernetes write API.
   - **Graph:** the only edge to `execute` is from an approved interrupt.
   - **RBAC:** writes are limited to `deployments: get, patch` and `pods: delete`, in allow-listed namespaces only.
2. **Single-use approvals under races.** The Discord bot, the operator CLI and the expiry sweeper all have to
   win a Redis `ZREM` before resuming the graph. A barrier test forces both sides of the race.
3. **Durable human-in-the-loop.** LangGraph checkpoints live in Redis (AOF on a PVC), so an incident waiting for
   approval survives a copilot restart. This was verified live.
4. **Defence-in-depth on actions:**
   - a per-target 15-min cooldown lock, released if the write fails;
   - a rollback recency window;
   - restart only for pods owned by a ReplicaSet or StatefulSet;
   - a scale-up cap, and scale-up only for the alerting Deployment or an under-replicated one;
   - a **rollback-loop guard**: a Deployment annotation records the revision the copilot rolled back from,
     so a second or stale approval can't re-apply the bad version. A review found this case and it was fixed.
5. **Fail closed everywhere:**
   - unknown action → refused;
   - Alertmanager unreachable → "still firing";
   - empty approver role → nobody can approve;
   - empty write-namespace list → every action refused.
6. **$0 cloud:** an on-demand EC2 instance on Free-plan credits that terminates itself after `max_hours` and
   re-arms on every boot. Secrets never touch git, Terraform state or `user_data`; they come from SSM.
7. **Gemini free-tier pragmatism:** the flash models hit a 20 requests/day quota or 503s, so the default is
   `flash-lite` (1–2 s per call). The provider is swappable through config.

## 7. Verified results (evidence, not claims)

**Plan 1, AWS (2026-12-21, ap-south-1, c7i-flex.large):**
- `terraform apply` created 8 resources. The bootstrap took about 2 minutes, and the stack used about 1.7 GiB of 4 GB RAM.
- In the smoke run, all 3 faults were diagnosed with verified quotes and posted to Discord.
- The instance terminated itself as designed. A later check found no live instances, volumes or EIPs.

**Plan 2, k3d (2026-12-22):**
- `smoke.sh --approve` ran from fault injection to `resolved` and exited 0.
- A real Discord **Approve** by a role holder led to "rolled back orders to rev 55" and then `resolved`.
- The copilot was restarted while an approval was pending. The approval survived, and the **Reject** clicked
  afterwards ended it with no change.
- A second approval of the same incident was refused ("already handled").
- The live run found and fixed 3 real bugs:
  - the Redis modules weren't loading;
  - the approve CLI was killed for running out of memory;
  - the rollback recency check broke when Kubernetes reused an old ReplicaSet.

**Plan 3 eval, k3d (2026-12-23, `gemini-3.5-flash-lite`, 10 faults × 3 runs; full report in `eval/REPORT.md`):**

| Metric | Baseline (2026-12-22) | Published (2026-12-23) |
|---|---|---|
| Category accuracy | 0.633 | 0.933 |
| Action accuracy | 0.40 | 0.80 |
| Evidence precision (not comparable, see below; 0.848 recomputed with the current scorer, the run file records 0.788) | 0.848 | 1.0 |
| Executed fixes that resolved | 8/8 | 18/18 |
| Failed runs | 8 | 0 |
| Time to diagnosis p50 | 15.3 s | 16.7 s |

- The baseline run exposed 3 bugs and 1 reliability gap, then fixed: tagged quotes rejected by the verifier; alert
  annotations missing from the evidence; refires suppressed by Alertmanager's `group_interval`; Gemini 503s with too
  few retries.
- Evidence precision is not comparable: alert quotes now count as evidence, so an alert-only quote can ground
  restart/scale_up (the allowlist, target check and human approval still gate it).
- Remaining misses are model choices, with no prompt tuning against the eval: `dependency_down` action `none` (3/3),
  `resource_exhaustion` (0/3 actions), `disk_pressure` category (1 of 3 wrong).
- Replay (one local run): category 0.90, precision 1.0, action 0.833, exit 0 against thresholds 0.83 / 0.90 / 0.70.

**Plan 4 triage fine-tune (2026-12-24; full table and notes in `eval/TRIAGE.md`):**
- Data: harvested 70 real alerts live (7 rounds × 10 faults), plus 28 baseline alerts, augmented to 540 train / 60 val.
  A leakage guard checks the 30 held-out eval alerts at source and output level.
- Trained Qwen3-0.6B and 1.7B with QLoRA (3 epochs, RTX 4050); val accuracy 1.0 both. GGUF q4_k_m: 397 MB / 1.1 GB.
- Triage on the 30 held-out alerts, Ollama on laptop CPU:

| Model | Correct | p50 latency |
|---|---|---|
| Fine-tuned 0.6B (shipped default) | 29/30 (96.7 %) | 0.55 s |
| Gemini `flash-lite` (previous triage) | 24/30 (80.0 %) | 0.90 s |
| Fine-tuned 1.7B (reference) | 27/30 (90.0 %) | 1.32 s |
| Prompted base `qwen3:0.6b` | 15/30 (50.0 %) | 7.68 s |

- Caveats: demo alert text is templated (360 of 600 training examples match an eval alert except pod name,
  fingerprint, time and values), so this measures recognition of known demo alerts, not generalisation. It is
  the triage step only; Gemini still diagnoses, and this comparison was measured before the fine-tuned default went through the full live eval (see the Plan 5 v2 run below).
- Live on k3d: a `bad_image` alert triaged by in-cluster Ollama (0.72 s warm, 3.17 s cold), pod at 844 Mi under a
  1 Gi limit. With Ollama scaled to 0, triage fell back to Gemini (spec §7.2), verified live.
- The live run found and fixed 3 serving bugs: Ollama's `think:false` changed the prompt (347 vs 343 tokens,
  markdown output); Ollama silently used the GPU through Vulkan; a 4096-token context OOM-killed the pod at 1 Gi.

**Plan 5 gap fixes and v2 live eval (2026-12-24; full report in `eval/REPORT.md`):**
- Fixed every source-review gap in the table below, plus: the fine-tune gained an `unknown` class, the graph logs which
  model triaged and falls back to Gemini on `unknown` or confidence < 0.5, and the diagnose prompt carries the spec's
  category definitions.
- Triage v2 (`oncall-triage:0.6b-v2`, 594 train / 66 val): 30/30 on the held-out demo alerts (Gemini 23/30), and
  `unknown` for 50 of 51 held-out kube-prometheus-stack alerts (v1 model: 4/51).
- v2 live eval on k3d with the fine-tuned triage in the loop (30 runs). It is a new run, not a held-out test: the
  definitions were added after the v1 misses.

| Metric | v1 (2026-12-23) | v2 (2026-12-24) |
|---|---|---|
| Category accuracy | 0.933 | 1.000 |
| Action accuracy | 0.80 | 0.833 |
| Evidence precision | 1.0 | 1.0 |
| Executed fixes that resolved | 18/18 | 19/19 |
| Triaged by the fine-tune | n/a (Gemini triage) | 27/30 (3 Ollama errors → Gemini) |
| Time to diagnosis p50 | 16.7 s | 14.8 s |

- Remaining misses are all `none` where a fix was expected: `resource_exhaustion` 0/3, `oom` 1/3, `dependency_down` 1/3.
- Live checks: Alertmanager delivers with the bearer token (no token or wrong token: 401); one chaos CronJob tick
  injected and the next reverted a fault.

**Quality gates at the Plan 2 merge:** 89 tests, ruff, RBAC policy check, a per-task code review, and a final whole-branch review
before each merge.

**Honest gaps** (from the README's Known gaps): the v2 eval's remaining model misses are the `resource_exhaustion`
action (0/3) and one each of `oom` and `dependency_down` (`eval/REPORT.md`); the Gemini free tier is the bottleneck.

**Gaps found in a source review on 2026-12-22** (by reading, not reproduced live). All fixed in Plan 5 (2026-12-24);
the replicas row was resolved by the `Recreate` strategy (one pod, one consumer), not by `XAUTOCLAIM`:

| Gap | Where | Recommended improvement |
|---|---|---|
| The approval is registered after the Discord message is posted. A click in between gets "already handled"; if Redis fails there, the incident can't be approved | `notify.process_entry` | Register before posting |
| A crash replay creates a new incident id, so a duplicate message | `notify.process_entry` | Derive the id from the stream entry id |
| The consumer name is hard-coded and entries are processed one at a time, so extra replicas are unsafe | `worker.run_worker` | Pod name as consumer, `XAUTOCLAIM` |
| The dedupe key isn't cleared on `resolved`, so a re-fire within an hour is dropped | `intake.enqueue` | Clear the key on `resolved` |
| `POST /alerts` has no authentication; only the NetworkPolicy protects it | `intake.py` | Shared secret or mTLS |
| Logs go to the LLM provider without redaction | `evidence.py`, `llm.py` | Redact secrets first |
| Synchronous Redis calls run inside async handlers | `intake.py`, `bot.py` | Async client |
| An `ApiException` while listing events fails the whole diagnosis | `evidence._events` | Catch it, as the other calls do |

## 8. Skills this project demonstrates

| Gap to fill | Where it shows up |
|---|---|
| AWS | Terraform EC2/IAM/SSM/Budgets, IMDSv2 hardening, SSM-only access (no SSH), self-terminating cost guard |
| Kubernetes | Helm charts, least-privilege RBAC, NetworkPolicy, kube-prometheus-stack, rollout and ReplicaSet internals |
| IaC | Terraform with an S3 backend, templated `user_data`, budgets as code |
| LangGraph / LangChain | Multi-node StateGraph, `interrupt()` human-in-the-loop, Redis checkpointer, custom serde allow-list |
| LLM safety / evals | Evidence-quoting verifier, prompt-injection fencing, fail-closed action gating, live and replay eval harness |
| LLM observability | Langfuse callback on every graph run, tagged with the incident id (live traces not yet confirmed; to do: grab a trace link) |
| Redis | Streams + consumer groups, dedupe, ZSET deadlines, atomic claims, audit lists, AOF durability |
| Fine-tuning | QLoRA (Unsloth) on Qwen3-0.6B from live-harvested alerts, leakage-guarded dataset, GGUF export, Ollama serving with train/serve prompt parity checked by token count |
| CI/CD | GitHub Actions, multi-arch buildx, GHCR, a policy-as-code RBAC check |
| Go | Not covered (cut for speed); a Go alert receiver is a possible later add |

## 9. Resume bullets

Use 3–4 of these.

- Built **On-call Copilot**, an open-source Kubernetes incident copilot (Python, **LangGraph**, Gemini, Redis,
  Helm). It turns Alertmanager alerts into root-cause diagnoses that quote cluster evidence, and posts them to Discord.
- Designed **human-in-the-loop remediation** (rollback, restart, scale-up) with LangGraph `interrupt()` and
  Redis-checkpointed state. It survives restarts, and approvals are single-use and role-gated through Discord buttons.
- Made the agent **unable to change the cluster without approval**, enforced in code (an AST guard in CI), in
  graph routing and in least-privilege RBAC. Added cooldown locks and a rollback-loop guard that caught a
  re-apply-the-bad-version race.
- Built a **code-based verifier** that rejects hallucinated evidence: every quoted log line or event must match
  the fetched evidence verbatim, and action targets must come from that evidence.
- Shipped **$0 on-demand AWS infrastructure** with Terraform: k3s on EC2, SSM-only access, secrets from Parameter
  Store, budgets, and a self-terminate guard. Deployed live and verified end to end.
- Measured diagnosis accuracy on a 10-fault chaos catalog (30 live runs, demo app): **93 % category accuracy, 80 %
  action accuracy, 100 % evidence precision**, with a CI replay gate on those metrics (passing in CI). The eval caught three bugs and a
  reliability gap; fixing them cut failed runs from 8/30 to 0 and doubled action accuracy (40 % → 80 %).
- Fine-tuned **Qwen3-0.6B with QLoRA** on alerts harvested from live chaos runs, served on CPU by in-cluster
  **Ollama** in 1.5 GiB. On 30 held-out demo alerts it triaged **30/30 vs Gemini's 23/30** at 0.71 s p50 and $0,
  and answers `unknown` (handing off to Gemini) for **50/51 unseen kube-prometheus-stack alerts** (synthetic; they differ from demo alerts on the surface, so
  this measures "not a demo alert"). Shipped as the
  default triage; a 30-run live eval with it in the loop scored 100 % category and 83 % action accuracy.
  *(Say "demo alerts": the alert text is templated, so this is not a generalisation claim.)*

## 10. Portfolio blurb

> **On-call Copilot**: an AI incident responder for Kubernetes that knows when not to act. It reads the
> cluster's evidence, explains what broke with quotes you can check, and proposes one safe fix. Nothing changes
> until a human clicks Approve. Built with LangGraph, Redis, Helm and Terraform; runs on k3s locally or on AWS
> for $0.
>
> *Links:* GitHub repo · demo video (local, `brag-output/brag.mp4`) ·
> [eval report](../eval/REPORT.md)

## 11. Interview talking points

- **"How do you trust an LLM in production?"** You don't trust it; you verify it. Every quote is checked in
  code, every action passes an allow-list, and a human approves every write.
- **A real race found in review:** two alerts from one fault produce two incidents. Approving the second one
  after the cooldown would have rolled back to the bad version. Fix: an annotation-based guard plus a regression test.
- **Live debugging stories:**
  - the Redis modules didn't load (a Helm `command` vs `args` override);
  - the exec'd CLI was OOM-killed inside the pod's memory limit;
  - ReplicaSet reuse broke the rollback recency check, so it switched to the Deployment's Progressing condition time.
- **Fine-tuning that held up in serving:** val accuracy was 1.0, but Ollama answered in markdown. A token count
  (347 served vs 343 trained) traced it to the `think:false` flag changing the prompt. Other finds: Ollama had
  quietly used the GPU, which would have inflated CPU latency, and the 4096-token context OOM-killed the pod
  until it was capped at 1024.
- **Honest eval design:** a leakage guard keeps held-out alerts out of training. Provider errors are kept
  separate from model misses, so a Gemini 429 can't bias the ship decision. The published table says the
  alerts are templated.
- **Cost engineering:** an on-demand instance that terminates itself, budgets as code, and about $0.09/hour.
- **Trade-off:** one service instead of microservices, because it ships faster and is easier to debug, and its
  scaling needs don't justify splitting it.

## 12. Roadmap

- **Plan 3, eval:**
  - Done: hardening, the 10-fault catalog, scoring, the live harness, the replay CI gate, the chaos CronJob and the published REPORT.
  - Left: the `resource_exhaustion` action miss (Plan 5's v2 run scored `dependency_down` 2/3 and category 30/30; per-fault changes are within run-to-run variance).
- **Plan 4, fine-tune:**
  - Done: harvest, dataset, training, Ollama serving, comparison (ship: yes) and the live k3d checks.
  - Published 2026-12-26: [oncall-triage-qwen3-0.6b-GGUF](https://huggingface.co/akashkuushwahaa/oncall-triage-qwen3-0.6b-GGUF); the chart's Ollama pulls it on first start.
  - The `unknown` class was added in Plan 5.
- **Plan 5, gaps:** Done, merged, pushed; CI replay passed.
- **Hugging Face:** Done 2026-12-26. AWS now pulls it too (`m7i-flex.large`, 8 GB); not yet run live on AWS.
- **Presentation:** Closed 2026-12-26. A 25 s demo video was rendered (kept local, gitignored in `brag-output/`);
  the Discord screenshots, public Langfuse trace links and the portfolio entry were dropped from this repo's roadmap.

## 13. Changelog

| Date | Event |
|---|---|
| 2026-12-17 | Design spec approved; Plan 1 started |
| 2026-12-21 | Plan 1 live on AWS (3/3 faults diagnosed and verified); merged to `main` |
| 2026-12-22 | Plan 2 merged: fix-with-approval, live on k3d with real Discord approvals; 89 tests |
| 2026-12-22 | Plan 3 started: hardening, demo fault switches, ten-fault catalog and eval scoring |
| 2026-12-23 | Plan 3 eval published: 30 live runs on k3d, category 0.933, action 0.80, evidence precision 1.0; thresholds and replay gate set |
| 2026-12-24 | Plan 4: QLoRA Qwen3-0.6B triage 29/30 vs Gemini 24/30 on held-out demo alerts; shipped as default triage on in-cluster Ollama with Gemini fallback; 227 tests |
| 2026-12-24 | Plan 5: source-review gaps fixed (redaction, webhook auth, crash-safe incident ids, async Redis, dedupe clear); triage v2 with `unknown` class (50/51 non-demo alerts deferred); v2 live eval category 1.0, action 0.833 with fine-tuned triage; 274 tests |
| 2026-12-26 | Plan 5 merged and pushed; CI replay of the v2 prompt passed (category 0.967, action 0.833). Triage GGUF published on Hugging Face; the chart's Ollama pulls it on first start, verified on a fresh store (30/30 demo, 50/51 unknown, same as local) and live on k3d |
| 2026-12-26 | 25 s demo video rendered (incident `5382fdb9682c`: evidence, verified quote, Approve, rollback, eval numbers); kept local |
| 2026-12-26 | Ollama memory limit raised to 1.5 GiB (1 GiB was OOM-killed 4 times in the v2 eval). AWS switched to `m7i-flex.large` (8 GB, Free-plan eligible, $0.109/h total) with Ollama on, so it triages with the fine-tune. Remaining AWS resources destroyed; presentation items closed |

---

## How to update this file

At the end of each plan, or after any live run worth citing:
1. Update **Status** (§3) and **Last updated**.
2. Add the new evidence to **Verified results** (§7), with dates, environment and incident IDs where useful.
3. Replace the placeholders in **Resume bullets** (§9) with real numbers. Never invent figures.
4. Add any new skills to §8, any new stories to §11, and a **Changelog** row (§13).
