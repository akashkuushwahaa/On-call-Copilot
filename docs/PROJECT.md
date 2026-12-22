# On-call Copilot: Project Dossier

The living record of this project: what it is, how it works, what's proven, and how to present it.
**Update it at the end of every plan** (see [How to update](#how-to-update-this-file)).

Last updated: 2026-12-22, after Plan 2 merged.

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
| Plan 3 | Eval: 10-fault catalog, chaos CronJob, live eval harness, replay CI gate, published numbers | ⏳ Next |
| Plan 4 | Fine-tune: QLoRA ~0.5B triage model served by Ollama, compared against the prompted big model | ⏳ Planned |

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
- **Prompt-injection hardening:** evidence is fenced in a random per-run tag (`<evidence-{hex}>`), so log
  content can't close the fence.

### Repo map

| Path | What |
|---|---|
| `copilot/` | `intake.py` webhook · `worker.py` stream consumer · `graph.py` LangGraph · `evidence.py` · `llm.py` · `verify.py` · `actions.py` (the only module allowed to write to the cluster) · `approvals.py` · `bot.py` Discord · `approve.py` operator CLI · `notify.py` · `config.py` |
| `charts/oncall-copilot` | Helm chart: copilot + Redis (PVC, AOF), RBAC, NetworkPolicy |
| `charts/demo` | Demo app `frontend → orders → inventory → postgres` + PrometheusRule alerts |
| `chaos/inject.py` | Fault injector (`bad_image`, `bad_deploy_crash`, `bad_probe`) |
| `infra/` | Terraform: one EC2 instance running k3s, IAM/SSM, budgets, self-terminate |
| `scripts/` | `dev-up.sh` (k3d) · `install-stack.sh` · `smoke.sh` (+ `--approve`) · `check-rbac.py` (CI) |
| `tests/` | 89 pytest tests |
| `.github/workflows/ci.yml` | ruff, pytest, `uv sync --locked`, RBAC check, multi-arch image build to GHCR |

## 5. Tech stack

| Area | Tools |
|---|---|
| Language / tooling | Python 3.12, uv, ruff, pytest |
| Agent | LangGraph (StateGraph, `interrupt()` / `Command(resume=…)`), LangChain, Gemini (`gemini-3.5-flash-lite`, free tier) |
| State | Redis 8 (Streams, consumer groups, ZSET, Search + JSON modules for `langgraph-checkpoint-redis`) |
| API / bot | FastAPI, discord.py (gateway + REST components) |
| Kubernetes | k3s / k3d, Helm charts, RBAC (ClusterRole + per-namespace Roles), NetworkPolicy, kube-prometheus-stack (Prometheus, Alertmanager, kube-state-metrics) |
| IaC / cloud | Terraform (S3 backend), AWS EC2 `c7i-flex.large`, IAM, SSM Parameter Store + Session Manager, AWS Budgets, IMDSv2 |
| CI/CD | GitHub Actions, docker buildx multi-arch images, GHCR |
| Observability | Langfuse (LLM traces, cost and latency) |
| Planned | Ollama, QLoRA fine-tuning (~0.5B model), an eval harness with a CI regression gate |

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

**Quality gates:** 89 tests, ruff, RBAC policy check, a per-task code review, and a final whole-branch review
before each merge.

**Honest gaps** (from the README's Known gaps): category labels vary between runs; `bad_deploy_crash` often
returns no quotes; the Gemini free tier is the bottleneck. Plan 3's eval will measure accuracy.

## 8. Skills this project demonstrates

| Gap to fill | Where it shows up |
|---|---|
| AWS | Terraform EC2/IAM/SSM/Budgets, IMDSv2 hardening, SSM-only access (no SSH), self-terminating cost guard |
| Kubernetes | Helm charts, least-privilege RBAC, NetworkPolicy, kube-prometheus-stack, rollout and ReplicaSet internals |
| IaC | Terraform with an S3 backend, templated `user_data`, budgets as code |
| LangGraph / LangChain | Multi-node StateGraph, `interrupt()` human-in-the-loop, Redis checkpointer, custom serde allow-list |
| LLM safety / evals | Evidence-quoting verifier, prompt-injection fencing, fail-closed action gating (eval harness in Plan 3) |
| LLM observability | Langfuse callback on every graph run, tagged with the incident id (live traces not yet confirmed; to do: grab a trace link) |
| Redis | Streams + consumer groups, dedupe, ZSET deadlines, atomic claims, audit lists, AOF durability |
| Fine-tuning | Plan 4: QLoRA small triage model served by Ollama |
| CI/CD | GitHub Actions, multi-arch buildx, GHCR, a policy-as-code RBAC check |
| Go | Not covered (cut for speed); a Go alert receiver is a possible later add |

## 9. Resume bullets

Use 3–4 of these. Swap in eval numbers after Plan 3.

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
- *(After Plan 3)* Measured diagnosis accuracy on a 10-fault chaos catalog: **X % category accuracy, Y % evidence
  precision**, with a CI replay gate that blocks regressions.
- *(After Plan 4)* Fine-tuned a ~0.5B triage model with **QLoRA**, served by Ollama. It reaches **X %** of the big
  model's triage accuracy at **Y×** lower latency.

## 10. Portfolio blurb

> **On-call Copilot**: an AI incident responder for Kubernetes that knows when not to act. It reads the
> cluster's evidence, explains what broke with quotes you can check, and proposes one safe fix. Nothing changes
> until a human clicks Approve. Built with LangGraph, Redis, Helm and Terraform; runs on k3s locally or on AWS
> for $0.
>
> *Links:* GitHub repo · demo video *(todo)* · Discord screenshots *(todo)* · Langfuse trace *(todo)* ·
> eval report *(Plan 3)*

## 11. Interview talking points

- **"How do you trust an LLM in production?"** You don't trust it; you verify it. Every quote is checked in
  code, every action passes an allow-list, and a human approves every write.
- **A real race found in review:** two alerts from one fault produce two incidents. Approving the second one
  after the cooldown would have rolled back to the bad version. Fix: an annotation-based guard plus a regression test.
- **Live debugging stories:**
  - the Redis modules didn't load (a Helm `command` vs `args` override);
  - the exec'd CLI was OOM-killed inside the pod's memory limit;
  - ReplicaSet reuse broke the rollback recency check, so it switched to the Deployment's Progressing condition time.
- **Cost engineering:** an on-demand instance that terminates itself, budgets as code, and about $0.09/hour.
- **Trade-off:** one service instead of microservices, because it ships faster and is easier to debug, and its
  scaling needs don't justify splitting it.

## 12. Roadmap

- **Plan 3, eval:**
  - First, a hardening task: checkpoint TTL in Redis (it must land before the chaos CronJob runs), a terminal-status
    overwrite guard, a log line when the bot fails to start, smoke-script trap fixes, and check-rbac gaps.
  - Then: the 10-fault catalog, a chaos CronJob, `eval/live.py` using the claim and resume path, a replay CI gate,
    and a published REPORT.
- **Plan 4, fine-tune:** QLoRA on ~0.5B, GGUF Q4 served by Ollama as the default triage step, with a measured
  comparison against Gemini.
- **Presentation:** a demo video, Discord screenshots, public Langfuse trace links, and a portfolio entry.

## 13. Changelog

| Date | Event |
|---|---|
| 2026-12-17 | Design spec approved; Plan 1 started |
| 2026-12-21 | Plan 1 live on AWS (3/3 faults diagnosed and verified); merged to `main` |
| 2026-12-22 | Plan 2 merged: fix-with-approval, live on k3d with real Discord approvals; 89 tests |

---

## How to update this file

At the end of each plan, or after any live run worth citing:
1. Update **Status** (§3) and **Last updated**.
2. Add the new evidence to **Verified results** (§7), with dates, environment and incident IDs where useful.
3. Replace the placeholders in **Resume bullets** (§9) with real numbers. Never invent figures.
4. Add any new skills to §8, any new stories to §11, and a **Changelog** row (§13).
