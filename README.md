# On-call Copilot

An in-cluster incident copilot for k3s/Kubernetes. Alertmanager fires a webhook; the copilot gathers
read-only evidence from the cluster (pod status, events, logs, rollout history), asks Gemini for a diagnosis
that must quote that evidence verbatim, checks the quotes, and posts the result to Discord.

## Eval results

Live run v2 of 2026-12-24: k3d demo app, fine-tuned triage on in-cluster Ollama, `gemini-3.5-flash-lite` for
diagnosis, 10 faults × 3 runs. Details, the v1 run, misses and limits: [eval/REPORT.md](eval/REPORT.md).
The diagnose prompt gained the spec's category definitions after the v1 misses, so v2 is a new run, not a held-out test.

| run | category accuracy | action accuracy | evidence precision | executed fixes resolved | time to diagnosis p50 |
|---|---|---|---|---|---|
| v2 (2026-12-24, fine-tuned triage) | 100 % | 83 % | 100 % | 19/19 | 14.8 s |
| v1 (2026-12-23, Gemini triage) | 93 % | 80 % | 100 % | 18/18 | 16.7 s |

```bash
uv run python -m eval.live --runs 3   # needs the k3d stack up; takes hours
uv run python -m eval.replay          # needs only GOOGLE_API_KEY; the CI gate
```

The CI replay gate runs on pull requests from this repo and on manual dispatch, not on every push (it needs the
`GOOGLE_API_KEY` repo secret). First green run on main: category
accuracy 0.933, evidence precision 1.000, action accuracy 0.733 (threshold 0.70). With the v2 prompt (2026-12-26):
category 0.967, evidence precision 1.000, action 0.833.

## Triage model comparison

A fine-tuned Qwen3 0.6B ([finetune/README.md](finetune/README.md)) against Gemini on 30 held-out alerts,
2026-12-24 (v2 model, with an `unknown` class). Latency is laptop CPU; it includes cold load and Gemini retries.
Details and all notes: [eval/TRIAGE.md](eval/TRIAGE.md). The v1 run is kept at
[eval/triage/2026-12-24/TRIAGE.md](eval/triage/2026-12-24/TRIAGE.md).

| model | n | correct | accuracy | p50 latency (s) | errors | cost |
|---|---|---|---|---|---|---|
| ft (`oncall-triage:0.6b-v2`) | 30 | 30 | 100.0% | 0.71 | 0 | $0 (local CPU) |
| big (`gemini-3.5-flash-lite`) | 30 | 23 | 76.7% | 2.21 | 0 | n/a (Gemini free tier, $0 billed) |
| base (`qwen3:0.6b`) | 30 | 15 | 50.0% | 8.52 | 0 | $0 (local CPU) |

On 51 held-out kube-prometheus-stack alerts (rule groups never seen in training) the v2 fine-tune answered
`unknown` for 50 (98.0%), which hands them to Gemini; the v1 model did so for 4.

Ship fine-tuned as default: **yes**. The chart now sets `ollama.enabled: true`. The weights are not in git; they are on
Hugging Face ([oncall-triage-qwen3-0.6b-GGUF](https://huggingface.co/akashkuushwahaa/oncall-triage-qwen3-0.6b-GGUF)) and the in-cluster Ollama pulls them on first start.

Cost per 1k alerts: $0 billed for both the local CPU model and the Gemini free tier; no paid-tier price was computed.

- Demo alert text is templated: 360 of the 600 demo-fault training examples (660 with the unknown class) match an eval alert except pod name, fingerprint,
  time and measured values. The held-out score measures recognition of known demo alert templates, not
  generalisation to unseen alerts.
- **Demo faults only.** The fine-tune classifies the demo's 10 alert rules and answers `unknown` for anything
  else. `unknown` means "defer to the big model", not "nothing is wrong". Alerts longer than the 1024-token
  context may be truncated.
- If the triage model fails, answers `unknown`, or is below 0.5 confidence, the big model does triage (spec §7.2)
  and the copilot logs which model triaged. The fine-tune was trained to answer 0.9 for every class,
  `unknown` included, so in practice the fallback is triggered by an `unknown` answer or a failed call. `triage_fallbacks` in eval
  metrics means both triage models failed.
- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the
  end-to-end category accuracy in [eval/REPORT.md](eval/REPORT.md).

## Quickstart (local k3d)

### Prerequisites

- Docker (Docker Desktop on Windows/macOS), with about 4 GB of memory for the cluster
- [k3d](https://k3d.io) 5.x, `kubectl`, `helm` 4.x
- `bash` (Git Bash on Windows) and Python 3 (stdlib only, for the fault injector)
- A Discord bot token and channel ID, and a Google AI Studio (Gemini) API key. Google may use free-tier prompts and responses to improve its products, so real users should use a paid key.

### 1. Secrets

```bash
cp .env.example .env   # .env is gitignored; never commit it
```

Fill in `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID` and `GOOGLE_API_KEY`. `DISCORD_APPROVER_ROLE_ID` (see
[Approver role setup](#approver-role-setup)) and the `LANGFUSE_*` keys are optional. `scripts/install-stack.sh` reads only these keys from the file (last occurrence wins, surrounding
quotes are stripped) and stores them in Secret `oncall-copilot-secrets` in namespace `copilot`. It also generates
`WEBHOOK_TOKEN` itself (see [Security model](#security-model)); you don't set it in `.env`.

### 2. Bring the stack up

```bash
scripts/dev-up.sh                        # Ollama pulls the fine-tune from Hugging Face on first start (397 MB)
OLLAMA_ENABLED=false scripts/dev-up.sh   # or: no Ollama, Gemini does triage

# optional, your own GGUF trained as in finetune/README.md (replaces the pulled model):
scripts/load-triage-model.sh finetune/outputs/qwen3-0.6b-v2/gguf/qwen3-0.6b-v2.Q4_K_M.gguf finetune/outputs/qwen3-0.6b-v2/gguf/Modelfile
```

The pull (`ollama.pull`) runs only when Ollama's volume has no `ollama.model` yet, so a loaded model is kept; set
`ollama.pull=""` to disable it. Until the model is there, or if the pull fails, triage falls back to the big model.
Setting `OLLAMA_ENABLED=false` on a cluster that already has Ollama deletes the loaded weights.

This creates the k3d cluster `oncall` (traefik disabled), builds `oncall-copilot:dev` and `oncall-demo:dev`,
imports them into the cluster and runs `scripts/install-stack.sh`, which installs:

| Namespace | Release | What |
|---|---|---|
| `monitoring` | `kube-prometheus-stack` | Prometheus, Alertmanager (webhook to the copilot), kube-state-metrics; values in `deploy/kube-prometheus-values.yaml` |
| `copilot` | `oncall-copilot` | the copilot, its Redis, and Ollama for triage unless `OLLAMA_ENABLED=false` (`charts/oncall-copilot`) |
| `demo` | `demo` | `frontend` → `orders` → `inventory` → `postgres` plus PrometheusRule `demo-alerts` (`charts/demo`) |

First run takes a few minutes (image builds and chart pulls). Check with `kubectl get pods -A`: everything
should be `Running`. `install-stack.sh` is idempotent, so re-running `dev-up.sh` is safe. After rebuilding
an image with the same `dev` tag, restart the Deployment (`kubectl -n copilot rollout restart deploy/oncall-copilot`)
to pick it up.

### 3. Smoke test

```bash
scripts/smoke.sh                 # the default three faults (any of the ten can be named)
scripts/smoke.sh bad_image       # or just one
```

The injector (`chaos/inject.py <fault> [--revert]`, `--reset` restores the baseline) knows ten faults:
`oom`, `bad_deploy_crash`, `bad_image`, `bad_deploy_errors`, `bad_probe`, `dependency_down`, `cpu_saturation`,
`resource_exhaustion`, `slow_dependency`, `disk_pressure`. Config faults on `orders` revert with `rollout undo` only if
nobody changed the revision since (annotation `chaos.oncall/injected-revision`); runtime faults revert by deleting the pods.

For each fault (default `bad_image`, `bad_deploy_crash`, `bad_probe`, all on Deployment `orders`) it runs
`chaos/inject.py`, waits up to 5 minutes for a new `incident:*` hash in Redis, prints its `status`,
`category`, `verified` (1/0), `action` and `target`, then reverts with `kubectl rollout undo` and waits for the
rollout. Expect a Discord message per fault. A fault takes about 2-3 minutes: alert rules need 1-2 minutes of
`for:` before firing, plus the scrape interval and the LLM call.

You can also inject by hand:

```bash
python chaos/inject.py bad_deploy_crash
python chaos/inject.py bad_deploy_crash --revert
```

**Continuous chaos (AWS demo).** `helm upgrade --install demo charts/demo --set chaos.enabled=true` adds a CronJob
(`chaos/inject.py --chaos-tick`, image `oncall-chaos`) that injects one random fault every `chaos.intervalMinutes`
(default 180), never while another is active, and reverts it itself after `chaos.revertAfterMinutes` (default 45) if
nobody fixed it. It is off by default and does not post to Discord: the copilot's own incident messages are the only ones.
Leave `chaos.enabled=false` while running `eval/live.py`; both inject faults.
Verified live on k3d (2026-12-24): tick 1 injected `slow_dependency` and recorded it in ConfigMap `chaos-state`; tick 2
reverted it.

All scripts honor `KUBECTL` (for example `KUBECTL="k3s kubectl"` on a k3s node).

### Tear down

```bash
k3d cluster delete oncall
```

## Deploy to AWS (on demand, Free-plan credits)

`infra/` brings the same stack up on one EC2 instance for a demo, and `terraform destroy` removes it afterwards.
Nothing in it runs permanently. What it creates:

| Resource | Notes |
|---|---|
| EC2 `m7i-flex.large` (2 vCPU, 8 GB, x86_64), on demand | Amazon Linux 2023, 30 GB encrypted gp3 root volume, default VPC, public IPv4 for outbound traffic. **Terminates itself `max_hours` (default 4) after each boot.** |
| Security group `oncall-copilot` | **No inbound rules.** You reach the instance through SSM Session Manager, so there is no SSH key or open port. |
| IAM role + instance profile | `AmazonSSMManagedInstanceCore`, plus read access to `/oncall-copilot/*` parameters only |
| 2 AWS Budgets | `oncall-copilot-burn`: gross usage with credits not subtracted, $10/month. `oncall-copilot-cash`: net cost after credits, $1/month. Both email you at 80 %. |

At first boot, `user_data` schedules the self-terminate, installs k3s and Helm (pinned versions), clones this
repo at `git_ref`, reads the secrets from SSM Parameter Store into a tmpfs file, and runs
`scripts/install-stack.sh` with the GHCR images at `image_tag` (it keeps its cleaned copy of the secrets in a
0600 `mktemp` file and deletes it on exit). Secrets never appear in Terraform state,
`user_data` or the bootstrap log.

On AWS, triage runs on the fine-tuned model too: the in-cluster Ollama (1.5 GiB limit) pulls it from Hugging Face on
first start, which is why the instance has 8 GB. Until the pull finishes, triage falls back to Gemini.

### Prerequisites

- Terraform >= 1.11, AWS CLI v2, and the Session Manager plugin
  (`winget install Amazon.SessionManagerPlugin` on Windows).
- **The GHCR packages `oncall-copilot` and `oncall-demo` must be public** (GitHub > your profile > Packages >
  package > Package settings > Change visibility). The instance pulls them anonymously.
- The `git_ref` must exist on GitHub (pushed), and CI must have pushed images tagged `image_tag`.
- Run the commands below in Git Bash, from the repo root. Git Bash rewrites arguments that start with `/` into
  Windows paths, which breaks the `/oncall-copilot/...` parameter names, so first run:

```bash
export MSYS_NO_PATHCONV=1
export AWS_REGION=ap-south-1
```

### 1. One-time bootstrap

Run `aws configure` (or `aws configure sso`) **in your own terminal**. Never paste keys into a chat or a file
in this repo. Then:

```bash
# Which plan is the account on? The Free plan never bills your card (see Cost below).
aws freetier get-account-plan-state --region us-east-1
# m7i-flex.large should be in this list. Also check that it shows "Free tier eligible" in the EC2 console's
# launch wizard (ap-south-1).
aws ec2 describe-instance-types --filters Name=free-tier-eligible,Values=true \
  --query 'InstanceTypes[].InstanceType' --output text

# State bucket: versioned, all public access blocked.
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=oncall-copilot-tfstate-$ACCOUNT
aws s3api create-bucket --bucket "$BUCKET" --create-bucket-configuration LocationConstraint=ap-south-1
aws s3api put-bucket-versioning --bucket "$BUCKET" --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket "$BUCKET" --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true

# Secrets as SecureString parameters (standard tier, free). `read -s` keeps values out of shell
# history and off the screen. Press Enter on an optional LANGFUSE_* key to skip it.
for key in DISCORD_BOT_TOKEN DISCORD_CHANNEL_ID GOOGLE_API_KEY LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST; do
  read -rsp "$key: " value; echo
  [ -n "$value" ] && aws ssm put-parameter --type SecureString --overwrite \
    --name "/oncall-copilot/$key" --value "$value" >/dev/null
done
unset value
aws ssm get-parameters-by-path --path /oncall-copilot --query 'Parameters[].Name'   # names only
```

`DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID` and `GOOGLE_API_KEY` are required: the bootstrap stops if one is missing.

### 2. Apply

```bash
export MSYS_NO_PATHCONV=1 AWS_REGION=ap-south-1   # again, if this is a new terminal
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
BUCKET=oncall-copilot-tfstate-$ACCOUNT
export TF_VAR_budget_email=you@example.com   # never commit it; *.tfvars is gitignored
terraform -chdir=infra init -backend-config="bucket=$BUCKET"
# Until plan-1-diagnose-loop is merged, deploy the branch and its images; after that, drop both -var flags
# (defaults: git_ref=main, image_tag=latest).
terraform -chdir=infra plan -var git_ref=plan-1-diagnose-loop -var image_tag=plan-1-diagnose-loop
terraform -chdir=infra apply -var git_ref=plan-1-diagnose-loop -var image_tag=plan-1-diagnose-loop
```

The plan should show 8 resources to add: the instance, the security group, the IAM role, inline policy,
policy attachment and instance profile, and 2 budgets. `-var max_hours=8` gives a longer demo window.

### 3. Watch the bootstrap

```bash
$(terraform -chdir=infra output -raw ssm_command)      # opens a shell on the instance (see the note below)
sudo tail -f /var/log/oncall-bootstrap.log             # until "bootstrap finished with exit code 0" (~10 min)
sudo /usr/local/bin/k3s kubectl get pods -A            # everything Running
free -m                                                # expect under 3 GiB used
```

In Git Bash, `aws ssm start-session` may fail to attach to the terminal. Prefix it with `winpty`
(`winpty aws ssm start-session --region ap-south-1 --target <instance_id>`), or run the `ssm_command` output from
PowerShell.

**If the bootstrap failed** (the log ends with a non-zero exit code), fix the cause (for example a missing
SSM parameter or a private image), then replace just the instance, with the same `-var` flags as the apply:

```bash
terraform -chdir=infra apply -replace=aws_instance.this -var git_ref=plan-1-diagnose-loop -var image_tag=plan-1-diagnose-loop
```

### 4. Live smoke

On the instance:

```bash
cd /opt/oncall-copilot
sudo env KUBECTL="/usr/local/bin/k3s kubectl" scripts/smoke.sh
```

Expect 3 Discord messages and, with the `LANGFUSE_*` parameters set, 3 traces in Langfuse. `smoke.sh` exits
non-zero if a fault produces no incident or an incident whose `status` is not `diagnosed`.

### 5. The self-terminate safety net

`user_data` runs `shutdown -h +<max_hours*60>` before anything else, and the instance's shutdown behavior is
`terminate`. It also installs `/var/lib/cloud/scripts/per-boot/00-self-terminate`, which cloud-init runs on
every later boot, so a reboot or a stop/start re-arms the timer with a fresh `max_hours` window instead of
clearing it. A forgotten demo burns at most `max_hours` of credits after its last boot. The root volume goes
with it.

```bash
sudo shutdown --show                   # on the instance: when it will terminate
sudo shutdown -c && sudo shutdown -h +120   # push it back: 2 hours from now
```

After a self-termination, `terraform apply` creates a new instance (Terraform treats a terminated instance as
gone), and `terraform destroy` still works and removes everything else.

### 6. Destroy and check that nothing billable is left

```bash
terraform -chdir=infra destroy   # needs TF_VAR_budget_email set, as for apply

# Each of these should print nothing (they cover the whole region, not just this project):
aws ec2 describe-instances --filters Name=instance-state-name,Values=pending,running,stopping,stopped,shutting-down \
  --query 'Reservations[].Instances[].[InstanceId,State.Name]' --output text
aws ec2 describe-volumes --query 'Volumes[].[VolumeId,State,Size]' --output text
aws ec2 describe-addresses --query 'Addresses[].[PublicIp,AllocationId]' --output text
aws ec2 describe-network-interfaces --query 'NetworkInterfaces[].[NetworkInterfaceId,Status,Description]' --output text
```

What stays is free or close to it: the SSM parameters (standard tier, free) and the state bucket (a few KB).
Remove them when you are done with AWS for good:

```bash
for key in DISCORD_BOT_TOKEN DISCORD_CHANNEL_ID GOOGLE_API_KEY LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_HOST; do
  aws ssm delete-parameter --name "/oncall-copilot/$key" 2>/dev/null
done
# The bucket is versioned: empty every version first (S3 console > Empty), then
aws s3api delete-bucket --bucket "$BUCKET"
```

### Cost

ap-south-1 on-demand list prices, from the AWS Price List API (`AmazonEC2` and `AmazonVPC` offers for
ap-south-1, effective 2026-12-01) and the [VPC pricing page](https://aws.amazon.com/vpc/pricing/):

| Item | Price | Per hour |
|---|---|---|
| `m7i-flex.large` Linux, on demand | $0.10075/hour | $0.1008 |
| 30 GB gp3 root volume | $0.0912/GB-month (×30 ÷ 730 h) | $0.0037 |
| Public IPv4 address | $0.005/hour | $0.0050 |
| **Total while it runs** | | **≈ $0.109/hour** (≈ $0.44 per 4-hour demo) |

When the instance is destroyed, all three stop. The SSM parameters are free, and the state bucket costs
fractions of a cent. Data transfer is negligible (image pulls are inbound, which is free).

- **$100 of credits ≈ 910 demo hours** at $0.109/hour. If tax is also counted against credits (AWS India
  charges 18 % GST, [AWS tax help](https://aws.amazon.com/tax-help/india/)), it is ≈ $0.13/hour, or about 770 hours.
- **The Free plan never bills your card.** It closes after 6 months or when the credits run out, whichever
  comes first ([AWS docs](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html)).
  After that, demos need a paid account (about $0.13/hour including GST) or run locally with `scripts/dev-up.sh`.
- The budgets only **send email**; they don't stop or delete anything. The self-terminate and `terraform destroy`
  are what stop the spending.

### Security notes

- IMDSv2 is required, with a hop limit of 1, so pods can't reach the instance role (which can read the secrets).
  Pods with `hostNetwork: true` are not covered by this; the stack runs none today (node-exporter is disabled).
- The instance role can read only `/oncall-copilot/*` parameters (an explicit deny overrides the broader
  `ssm:GetParameter` in `AmazonSSMManagedInstanceCore`), and `kms:Decrypt` is limited to Parameter Store
  calls for those parameters.
- The cluster's Secret lives in k3s's datastore on the encrypted root volume, which is deleted with the instance.

## Fix with approval

The copilot proposes one action per incident (rollback, scale up, or restart a pod). Nothing runs until an
approver clicks a button.

### Approver role setup

1. In Discord: Server Settings > Roles > create a role (e.g. `oncall-approver`).
2. User Settings > Advanced > turn on Developer Mode, then right-click the role > Copy Role ID.
3. Put it in `.env` as `DISCORD_APPROVER_ROLE_ID`. On AWS, also store it as SSM parameter
   `/oncall-copilot/DISCORD_APPROVER_ROLE_ID` (SecureString, same as the other secrets).
4. Give the role to yourself. Re-run `scripts/install-stack.sh` (it restarts the copilot so the new secret applies).

### The approval flow

- The incident message carries **Approve** and **Reject** buttons; only members with the approver role can use them.
- Each approval is single use and expires after 30 minutes (`approvalTimeoutS`); an expired one is closed and audited.
- After an approved action runs, the copilot re-checks the workload and replies with the outcome.
- A per-workload cooldown (`actions.cooldownS`, 15 min) blocks repeated actions on the same target.

- A rollback never lands on the revision the copilot last rolled back from (annotation
  `oncall-copilot/rolled-back-from` on the Deployment), so a second or stale approval can't re-apply the bad version.

### Operator CLI

If Discord is unavailable, an operator can decide an approval from the cluster:

```bash
kubectl -n copilot exec deploy/oncall-copilot -- python -m copilot.approve <incident-id> approve   # or: reject
```

`scripts/smoke.sh --approve` injects `bad_probe`, approves the incident through this CLI, and expects `resolved`.

### Verified live

k3d, 2026-12-22 (AWS was not run for plan 2):
- `smoke.sh` and `smoke.sh --approve` exit 0 (approve: incident `45104155dbb1` awaiting_approval, approved, executed, resolved).
- Discord Approve by a role holder (incident `6c5ff9484d33`): buttons disappeared, then executed "rolled back orders to rev 55", then resolved.
- `rollout restart` of the copilot while incident `0e837dfeed8d` was pending: it stayed awaiting_approval with its
  deadline intact. Reject then gave `rejected` and left orders untouched.
- A second CLI approve gave "not claimed: handled" (exit 1, no change). Discord removes the buttons on the first
  click, so single use is checked through the CLI.
- The rollback-loop guard was seen working live through the annotation.

### Security model

- The alert webhook (`POST /alerts`) requires `Authorization: Bearer <WEBHOOK_TOKEN>`; with no token set, every
  request gets 401. `install-stack.sh` generates the token once, stores it in Secret `oncall-copilot-webhook`
  (`monitoring`, mounted into Alertmanager) and as `WEBHOOK_TOKEN` in `oncall-copilot-secrets` (`copilot`).
  A manual `helm` install has to create both.
- Writes happen only in `actions.namespaces` (default `demo`). The same value feeds `WRITE_NAMESPACES` and the
  per-namespace Role, so code and RBAC can't drift. An empty list refuses every action (fail closed).
- RBAC: cluster-wide it is read-only (`get/list/watch`). Per allowed namespace, Role `oncall-copilot-write` adds
  only `deployments: get, patch` and `pods: delete`. No secrets, no `deployments/scale`, nothing else.
  CI enforces this with `scripts/check-rbac.py`.
- Scale-up is capped by `actions.maxReplicas`; rollbacks only reach back `actions.rollbackWindowS`.
- NetworkPolicy (ingress only): the copilot's port 8080 accepts only the `monitoring` namespace, and Redis
  accepts only the copilot pod. Ollama (no auth) accepts only the copilot pod, on port 11434. Egress stays open (Discord, Gemini, Alertmanager). k3s enforces NetworkPolicy;
  other CNIs may not.
- Redis runs with AOF on a PersistentVolumeClaim, so pending approvals survive a restart.
- Logs, events and alert text are redacted before the LLM (`redact()` in `copilot/evidence.py`); alert labels and
  annotations are already redacted at intake. It covers known secret shapes only (key=value passwords and tokens,
  Bearer, AWS/Google keys, JWT, URL userinfo, PEM), not entropy-based scrubbing.

## Known gaps

Accuracy is measured in [eval/REPORT.md](eval/REPORT.md); no prompt was fitted to the recordings. The v2 diagnose
prompt did gain the spec's category definitions after the v1 misses, so v2 is not a held-out test of that change.

- **Remaining model misses** (live eval v2, 2026-12-24, 3 runs per fault): all are `none` where a fix was expected.
  - `resource_exhaustion`: category right 3/3, but `none` instead of `restart` all three times.
  - `oom` (1 of 3) and `dependency_down` (1 of 3).
- **In-cluster Ollama was OOM-killed 4 times at its old 1 GiB limit during the 30-run eval** (Gemini covered those
  3 triages). The limit is now 1.5 GiB; that has not been re-measured with a full 30-run eval.
- **`dependency_down`: the spec §8.1 hint "scale up the dependency" is not in the prompt's definition.** In run 1 the
  model proposed `scale_up orders` (the caller) and the verifier blocked it. Adding the hint changes the shipped prompt
  and would need a v3 eval run.
- **Which model triaged an incident is only in the logs.** `triage_fallbacks` counts double failures only.
- **Gemini free tier is the bottleneck.** `gemini-flash-latest` (resolved to `gemini-3.8-flash`) has a
  free-tier quota of 20 requests/day per model, and each incident costs 2 calls (triage + diagnose), so one
  smoke run plus retries used it up (429 `RESOURCE_EXHAUSTED`). `gemini-3.5-flash` answered, but with
  frequent 503/504s and 30-90 s per call, so incidents landed after the 5-minute smoke timeout. The chart
  default is therefore `google_genai:gemini-3.5-flash-lite` (1-2 s per call, full smoke in about 8 minutes).
  Override with `--set llmModel=...`.
- **Alerts are processed one at a time.** Each fault raises two alerts (the specific one plus
  `DemoPodNotReady`). When the LLM is slow, the second one is diagnosed after the fault was reverted and the pod
  is gone, so it comes back `unknown`. Raise `TIMEOUT_S` for `smoke.sh` if your model is slow.
- **A manual `helm upgrade` (Helm 4) of a release installed before the `Recreate` strategy fails** with
  `spec.strategy.rollingUpdate: Forbidden`. First run, for each Deployment named in the error:
  `kubectl -n copilot patch deploy <name> -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}'`.
  `scripts/install-stack.sh` does this automatically.
- **Outcome entries (`executed`/`action_failed`/outcome) for one approval are written together after the run; the decision entry is written before it.**
- **A copilot crash between an approved write and its recheck leaves the incident non-terminal (`awaiting_approval`); the decision is audited, the outcome is not.**
- **The exec'd approve CLI builds the full runtime** in the copilot container, which is why its memory limit is 768Mi.
- **The click from a non-role account was verified by unit tests only** (no second account to try it live).
- **Alert-only quotes can ground `restart`/`scale_up`; rollback needs cluster evidence.** Human approval still gates all three.
- **During a Gemini outage the single worker can stall about 10 min per incident** (5 attempts × 60 s timeout × 2 calls);
  approval expiry runs in the same loop.

## License

MIT, see [LICENSE](LICENSE). The fine-tuned triage model on Hugging Face is Apache-2.0, like its Qwen3 base.
