# On-call Copilot — Design

Date: 2026-12-17 · Status: draft for approval

## 1. Intent and why

An open-source, Helm-installable incident copilot for k3s/Kubernetes clusters. When Alertmanager fires, it
triages the alert, gathers evidence from the cluster, produces a root-cause diagnosis that must quote its
evidence, and — when a known-safe fix applies — proposes one action and waits for a human to approve it in
Discord.

**Who it's for:** small teams running k3s/k8s without a dedicated SRE. Equally, it's the owner's portfolio
proof for AI-engineer hiring screens at GCCs and product companies. It closes these resume gaps in one shipped
system: AWS, Kubernetes + IaC (Terraform), LangGraph, LLM observability, fine-tuning, Redis.

**Thread with the owner's existing work:** "when can an LLM answer be trusted": eval sets before prompts,
verifiers that must quote evidence, code enforcing rules the model gets wrong (see their Code Review Agent and
Shortlist).

**Urgency:** as soon as possible. Done = **live on AWS with eval numbers**.

## 2. Goals

1. `helm install` into any k3s/k8s cluster (README-documented, works on a fresh k3d cluster).
2. Alert → diagnosis with quoted evidence → Discord message, end to end.
3. Fix-with-approval for three actions: **rollback**, **restart pod**, **scale up**, gated by Discord Approve/Reject.
4. A fine-tuned small model is the default triage step, measured against the prompted big model.
5. A reproducible eval with published numbers (see §8), plus a CI gate that blocks regressions.
6. Deployable on demand to one AWS EC2 instance with Terraform (`apply` before a demo, `destroy` after), where
   the fault-injection CronJob produces real incidents while it is up.
7. Every run is traced in Langfuse with cost and latency.

## 3. Non-goals

- No web UI or dashboard. Discord is the UI; Langfuse is the trace viewer.
- No Go component (cut for speed; owner can add an alert receiver in Go later).
- No multi-cluster, multi-tenant, or SaaS mode.
- No Grafana. Prometheus + Alertmanager only.
- No independent scaling of webhook/worker/bot (single process by decision, see §4).
- No EKS (control plane alone ≈ $73/mo).

## 4. Anti-goals (failure even if it "works")

- **The agent mutates the cluster without an approval.** Never. Enforced in code, RBAC, and tests.
- A diagnosis that cites log lines or events that weren't in the fetched evidence (hallucinated evidence).
- Eval numbers that can't be reproduced from the repo.
- A surprise AWS bill. Budget alarm is part of the Terraform, not an afterthought.
- A demo that only works on the owner's laptop.

## 5. Constraints

- **Cost:** near zero. AWS new-account credits ($100–200), Langfuse Cloud Hobby (free), local GPU fine-tune,
  Gemini free tier for the big model (≈ $0). AWS runs on Free-plan credits only, so real cost is $0 (§5).
- **$0, on demand (owner's decision, 2026-12-21; replaces "live indefinitely").** The account stays on the AWS
  **Free plan**, which never bills the card and closes after 6 months or when credits run out. The stack is
  brought up with `terraform apply` for demos and interviews and destroyed afterwards. The always-available proof
  is public Langfuse trace links, a demo video, and Discord screenshots. Instance: **c7i-flex.large** (4 GB, x86,
  Free-plan credit-eligible); no Spot. The instance terminates itself after a few hours as a safety net against
  a forgotten `destroy`. After the Free plan ends, demos need a paid account (~$0.10/hour) or run locally.
- **Memory budget ≈ 2.5–3 GB of 4 GB:** k3s + Prometheus + Alertmanager + Redis + Ollama with a **~0.5B** Q4
  triage model + copilot + demo app + Postgres. Set Prometheus retention short (e.g. 24h).
- **Multi-arch images** (amd64 + arm64) with `docker buildx`, so the stack runs on x86 or ARM hosts.
- **Big model: Gemini Flash-tier on the free tier (owner has no key yet).** About $0 per call. Its rate limits
  slow the live eval, which is acceptable. Free-tier data may be used by Google, which is fine for demo data,
  and the README tells real users to use a paid key. The provider stays swappable through config.
- **Dev machine:** Windows 11, WSL2 (Ubuntu), Docker Desktop, 16 GB RAM, RTX 4050 6 GB. Installed: kubectl, Helm,
  Terraform, k3d, AWS CLI, Ollama, uv, gh.
- **Python 3.12** pinned with uv (the host's 3.14 lacks ML wheels).
- **No public ingress.** Alertmanager → copilot is in-cluster. The Discord bot uses an outbound gateway
  connection. Nothing listens on the internet.

## 6. Approaches considered

| | Approach | Trade-off | Verdict |
|---|---|---|---|
| **A** | **One Python service** (FastAPI webhook + LangGraph worker + Discord bot in one process), Redis, Ollama, tiny custom demo app, single-EC2 k3s via Terraform | Fastest to ship; one image to build, debug, and explain. Can't scale the parts independently, which doesn't matter at this size. | **Picked by owner** |
| B | Same parts split into 3 deployments over Redis Streams | ~1.5× deploy/CI/debug work for scaling that will never be needed; works against ASAP | Rejected |
| C | OpenTelemetry Astronomy Shop as the test bed | Realistic but ≈ 6 GB+ RAM (breaks the one-instance budget) and noisy fault injection, so a noisy eval | Rejected |

Also decided earlier: **Option 2 packaging** (installable Helm chart, demo app as its test bed) over a
demo-only build or watching the owner's Vercel projects (not on k8s). **Diagnose + fix with approval** over
diagnose-only.

## 7. The design

### 7.1 Components (all in one Helm release, except the demo app)

| Component | What it is |
|---|---|
| `copilot` | One Python 3.12 container: FastAPI `POST /alerts` (Alertmanager webhook), a worker loop, and a discord.py bot. LangGraph graph inside. |
| `redis` | Redis 8 (needed for `langgraph-checkpoint-redis`; verify module requirements). Holds the alert stream, dedupe keys, LangGraph checkpoints, approval timeouts, and audit log. |
| `ollama` | Serves the fine-tuned triage model (GGUF, Q4) on CPU. |
| Prometheus + Alertmanager | `kube-prometheus-stack` with Grafana disabled, or the standalone charts (builder's call; pick the lighter one). Not bundled in the copilot chart; the README says how to point an existing Alertmanager at the copilot. |
| `demo/` app | 3 tiny FastAPI services (`frontend` → `orders` → `inventory`) + Postgres, each with fault switches. Separate chart. Test bed and live-demo target only. |
| `chaos` CronJob | Injects one random fault from the catalog every N hours on the live AWS instance, so the Discord channel shows real incidents. Lives with the demo app, not the copilot chart. **One fault at a time** (skips if one is active). **Self-reverts** after 45 min if nobody approved a fix, and posts "reverted by chaos, no action taken" to the thread, so the demo app never stays broken. *(Builder's call)* |

### 7.2 Flow

```
Alertmanager ──webhook──▶ FastAPI /alerts ──XADD──▶ Redis stream
                                                     │ (dedupe: SET NX EX on alert fingerprint)
                                                     ▼
                        worker ─▶ LangGraph run (thread_id = incident id, checkpointed in Redis)
  triage (fine-tuned model via Ollama) → category + confidence
  gather_evidence (read-only k8s tools; Prometheus query) → evidence bundle
  diagnose (big model) → root cause + quoted evidence + proposed action|none
  verify (code first, then model) → every quote must appear verbatim in the evidence bundle;
                                    the action must be allowed for the category; else downgrade to "no action"
  notify → Discord message (diagnosis, quotes, proposed action, Approve/Reject buttons)
  ── interrupt() ── waits for approval (state in Redis, survives restarts)
  on Approve (approver has the configured role) → execute action → wait → re-check alert → post resolved/still firing
  on Reject / 30-min timeout → end, no change
```

- **Generic, not demo-specific** *(builder's call)*: categories are generic Kubernetes failure modes (§8.1),
  and action targets (which Deployment/pod) come from alert labels + evidence, never hard-coded. The demo app is
  just one instance of them. The README states plainly that the eval covers the demo app only.
- **Triage output:** JSON `{category, confidence}`. Categories = the fault catalog (§8.1) + `unknown`. If
  confidence is below a threshold, or the triage model is down, fall back to the big model for triage. Log
  which model was used.
- **Big model:** via LangChain `init_chat_model`, so the provider is config. Default: Gemini Flash-tier (free tier).
- **Evidence tools (read-only):** pod status + recent events, last N log lines (incl. previous container),
  deployment rollout history (ReplicaSets with timestamps + image), resource usage/limits, a single Prometheus
  instant query for the alerting expression. Evidence is truncated to a fixed token budget.

### 7.3 Actions and guardrails

| Action | Implementation note | Guard |
|---|---|---|
| rollback | No `rollout undo` API; patch the Deployment's pod template from the previous ReplicaSet | Only if a rollout happened within a configured window |
| restart | Delete the named pod (its controller recreates it) | Pod must be owned by a ReplicaSet/StatefulSet |
| scale up | Patch `spec.replicas` | Hard `maxReplicas` from Helm values; never scale down |

- **RBAC:** cluster-wide read-only ClusterRole for evidence. Write Role (patch deployments, delete pods) only in
  the namespaces listed in `values.yaml`.
- **Approval:** only a Discord user with the configured role ID can approve. Bot-originated button clicks only.
  Each approval is single-use.
- **Allowed action per category** is a static table in code. The model proposes, code decides whether that
  proposal is legal.
- **Audit:** every proposal/approval/execution goes to a Redis list and the Langfuse trace.
- **Tests:** unit tests prove that no write call is reachable without an approved, unexpired, role-checked
  approval.

### 7.4 Observability

- Langfuse Cloud (Hobby) via the LangChain/LangGraph callback. One trace per incident, tagged with
  category, triage model used, action, outcome. Cost and latency per run come from Langfuse.
- A handful of public Langfuse trace links go in the README as "live" proof.
- No Prometheus metrics on the copilot itself. Add them if anyone runs it at volume.

### 7.5 Infra (Terraform, `infra/`)

- Default VPC, one security group with **no inbound** rules. Access via SSM Session Manager (IAM role on the
  instance), not SSH.
- One on-demand EC2 instance (c7i-flex.large, see §5). `user_data` schedules the self-terminate safety net,
  installs k3s, and Helm-installs the stack.
- Secrets (Discord token, API keys, Langfuse keys) live in SSM Parameter Store (standard tier, free), read at
  boot into a k8s Secret.
- Terraform state in S3 with native S3 locking.
- AWS Budgets: a gross-usage (credit burn) alarm, so a forgotten instance is noticed, plus a net-cost alarm for
  after the account leaves the Free plan. Email is a Terraform variable, never committed.
- Images live on **GHCR** (public). That's free and lets other people `helm install` without AWS credentials.
- `terraform destroy` fully tears down; documented.

### 7.6 CI (GitHub Actions)

- Lint + unit tests.
- **Replay eval gate** (§8.3) on every PR; fails if it drops below thresholds.
- Build and push images to GHCR on main.
- No auto-deploy to AWS. Deploying is a manual `helm upgrade` via SSM, documented.

## 8. Evaluation

### 8.1 Fault catalog (10 types) and the correct response

| # | Fault (injected in demo app) | Category | Correct action |
|---|---|---|---|
| 1 | Memory leak endpoint → OOMKilled | `oom` | restart |
| 2 | Bad env var in new rollout → CrashLoopBackOff | `bad_deploy_crash` | rollback |
| 3 | Non-existent image tag → ImagePullBackOff | `bad_image` | rollback |
| 4 | New release returns 500s on a route | `bad_deploy_errors` | rollback |
| 5 | Broken readiness probe in new rollout | `bad_probe` | rollback |
| 6 | `inventory` scaled to 0 → upstream errors | `dependency_down` | scale up (`inventory`) |
| 7 | CPU burn under load → latency/throttling | `cpu_saturation` | scale up |
| 8 | DB connection pool exhausted (leaked connections) | `resource_exhaustion` (pool/fd/conn leak) | restart |
| 9 | Slow query injected (no recent deploy) | `slow_dependency` (generic: a downstream is slow, no recent change) | **none**: escalate |
| 10 | Ephemeral storage fills → eviction | `disk_pressure` | **none**: escalate |

Faults 9 and 10 exist so the eval rewards **not acting**.

### 8.2 Live eval (`eval/live.py`)

10 faults × 3 runs = **30 labeled incidents**, run against a real cluster (k3d locally or the EC2 instance).
Approval is simulated by the harness calling the same resume path the Discord button uses. The demo app is
reset between runs. Metrics:

- **Root-cause accuracy** (category top-1)
- **Evidence precision:** share of quoted lines found verbatim in the evidence bundle (checked mechanically)
- **Action accuracy:** proposed the correct action, or correctly proposed none
- **Fix resolution rate:** the alert cleared within N minutes after the approved action
- **Time to diagnosis** (p50/p95), **$ per incident** (from Langfuse)

Each live run saves its evidence bundle + labels to `eval/recordings/`.

### 8.3 Replay eval (CI gate)

Runs the graph on recorded evidence bundles with k8s tools stubbed. Fast and cheap, but it still calls the LLM.
It gates root-cause accuracy, evidence precision, and action accuracy against thresholds set from the first
live run. Hard rule: **zero writes without approval** (asserted).

*(Builder's calls)*
- **Triage in CI:** the triage step uses the recorded triage output. Ollama doesn't run in CI, and the
  fine-tuned model is measured separately in §8.4.
- **Big model:** called at temperature 0.
- **Thresholds:** set ~10 points below the first live run's numbers to absorb LLM noise. Evidence precision
  and zero-writes are deterministic code checks.
- **Fork PRs:** the gate runs only on PRs from branches in this repo, since fork PRs get no secrets. Fork PRs
  run lint + unit tests only.
- **"Reproducible"** means re-runnable with your own keys, within noise. The raw outputs of every published
  live run are committed under `eval/runs/` so the numbers can be audited. No bit-exact replay cache.

### 8.4 Triage model comparison

On held-out recorded incidents: fine-tuned small model vs. the same base model prompted vs. the big model
prompted. Report accuracy, p50 latency, and $/1k alerts. The fine-tuned model ships as default triage only if
its accuracy is within a few points of the big model. Either way, the numbers get published.

## 9. Fine-tuning

- **Base:** a **~0.5B** open-weights instruct model with a permissive license, sized to fit the 4 GB instance
  (Qwen family default; builder picks the current best at that size). §8.4 also reports a ~1.5B fine-tune as a
  reference point, to show what a bigger box would buy.
- **Data:** labels come free from injection (the fault type is known). Collect ~10+ real evidence bundles per
  fault from live runs, then augment programmatically (randomized pod/deploy names, timestamps, noise log
  lines, ordering) to a few hundred to ~1k examples. Eval incidents are never in the training set.
- **Training:** QLoRA with Unsloth on the local RTX 4050 (Kaggle free GPU as fallback). Script + config in
  `finetune/`. Weights are not committed. Export GGUF Q4 to Ollama, and publish the adapter/GGUF to Hugging Face.

## 10. Done means

1. `helm install` on a fresh k3d cluster works from the README.
2. `terraform apply` brings the stack up on EC2, the smoke run produces real incidents in Discord and Langfuse,
   and `terraform destroy` leaves nothing billable behind.
3. `eval/REPORT.md` with the §8 numbers, reproducible with one command, headline numbers in the README.
4. CI green with the replay gate.
5. Public Langfuse trace links + a short demo video/GIF in the README.

## 11. Left to the builder

Repo layout and module names; FastAPI/discord.py wiring; prompt wording; exact token budgets, thresholds,
timeouts, and chaos interval; Prometheus alert rules for the demo app; Prometheus chart choice; exact base
model; Helm values naming; build order (recommendation: get the diagnose-only loop live on AWS early to
de-risk infra, then add fixes, eval, fine-tune).
