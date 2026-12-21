# On-call Copilot — Plan 1: Diagnose-only Loop, Live on AWS

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An Alertmanager alert in a k3s cluster becomes a verified, evidence-quoting diagnosis posted to Discord. The flow runs locally on k3d and live on one AWS Spot instance.

**Architecture:** One Python service (FastAPI webhook → Redis stream → worker → LangGraph graph: triage → gather_evidence → diagnose → verify → notify). It ships as a Helm chart alongside Redis. A small demo app plus custom PrometheusRules supply the real alerts. Terraform creates a single ARM Spot EC2 instance whose `user_data` runs the same install script used locally.

**Tech Stack:** Python 3.12 (uv), FastAPI, redis-py, LangGraph + LangChain (`init_chat_model`, Gemini Flash free tier), kubernetes Python client, httpx, Langfuse, pytest + fakeredis, ruff · Helm 3, kube-prometheus-stack, k3d / k3s · Terraform (AWS provider), GitHub Actions, GHCR multi-arch images.

**Spec:** `docs/superpowers/specs/2026-12-17-oncall-copilot-design.md`

## Roadmap (this is plan 1 of 4)

1. **This plan:** diagnose-only loop, live on AWS.
2. Fix-with-approval: Discord gateway bot + buttons, LangGraph `interrupt()` + Redis checkpointer, write RBAC, 3 actions + guardrails (spec §7.3), Redis persistence.
3. Eval: full 10-fault catalog in the demo app + chaos, the `chaos` CronJob (one at a time, self-revert at 45 min), `eval/live.py`, recordings, replay gate in CI, `eval/REPORT.md` (spec §8).
4. Fine-tune: data augmentation, QLoRA ~0.5B (+1.5B reference), GGUF → Ollama in the chart, triage comparison (spec §8.4, §9).

## Global Constraints

- Python **3.12**, pinned via uv (`requires-python = ">=3.12,<3.13"`).
- **No public ingress.** Nothing in the chart or Terraform opens an inbound port. The security group has zero ingress rules. Access is through SSM Session Manager.
- **The copilot never writes to the cluster in this plan.** RBAC is read-only (`get`, `list`, `watch` only).
- The big model goes through `langchain.chat_models.init_chat_model(os.environ["LLM_MODEL"])`. Default: the current Gemini Flash-tier id from the Google Gemini API model list, set in Helm values. There's no default in code.
- Categories (exact strings): `oom`, `bad_deploy_crash`, `bad_image`, `bad_deploy_errors`, `bad_probe`, `dependency_down`, `cpu_saturation`, `resource_exhaustion`, `slow_dependency`, `disk_pressure`, `unknown`.
- Actions (exact strings): `rollback`, `restart`, `scale_up`, `none`.
- Images: `ghcr.io/akashkuushwahaa/oncall-copilot` and `ghcr.io/akashkuushwahaa/oncall-demo`, built for `linux/amd64,linux/arm64`.
- EC2 (superseded by ledger rulings R21/R22: on-demand c7i-flex.large x86, self-terminate re-armed per boot): t4g.medium class (4 GB ARM), Spot with `instance_interruption_behavior = "stop"`, with an `use_spot` toggle for the Free-plan fallback.
- Secrets never go in git or Terraform state. They're read from SSM Parameter Store under `/oncall-copilot/`.
- **Commits: never add Claude as co-author or contributor.** No `Co-Authored-By` trailer, no "Generated with Claude Code", no mention of Claude/Anthropic.

## Review Focus

1. **Alertmanager batches**: one webhook carries several alerts, some `resolved`. Each firing alert becomes its own incident, and resolved alerts are ignored. → Task 2 test.
2. **Pod already gone**: the alerting pod was deleted or rescheduled before evidence gathering ran. Evidence gathering must not crash; it should collect what's still there. → Task 3 test.
3. **LLM failure** (Gemini 429 rate limit, schema-invalid output): the incident must still post a "diagnosis failed" message and get acked, never be silently dropped or retried forever. → Task 5 test.
4. **Discord's 2000-character limit** with huge or multi-line log quotes: the message is truncated to ≤2000 characters and still shows the root cause and at least the first quote. → Task 5 test.
5. **Quote formatting drift**: the model quotes a real line but with different whitespace or ANSI color codes stripped. The verifier must accept it after normalizing, and still reject paraphrases. → Task 1 test.

## File Structure

```
pyproject.toml, uv.lock, .python-version
copilot/
  __init__.py
  config.py      Settings.from_env()
  models.py      Alert, Triage, EvidenceItem, Evidence, Diagnosis, Category, Action
  verify.py      ALLOWED_ACTIONS, normalize(), verify()
  intake.py      parse_alertmanager(), enqueue(), FastAPI router
  evidence.py    gather()
  llm.py         triage(), diagnose(), prompts
  graph.py       IncidentState, build_graph()
  notify.py      format_message(), post_message()
  worker.py      process_entry(), run_worker()
  main.py        FastAPI app + lifespan starting the worker
tests/            test_verify.py, test_intake.py, test_evidence.py, test_graph.py, test_notify.py, test_worker.py
Dockerfile
demo/app.py, demo/Dockerfile
charts/oncall-copilot/  (Chart.yaml, values.yaml, templates/: deployment, service, redis, rbac)
charts/demo/            (Chart.yaml, values.yaml, templates/: postgres, services, prometheusrule)
deploy/kube-prometheus-values.yaml
chaos/inject.py
scripts/install-stack.sh, scripts/dev-up.sh, scripts/smoke.sh
infra/  main.tf, variables.tf, outputs.tf, user_data.sh.tftpl, versions.tf
.github/workflows/ci.yml
README.md
```

---

### Task 1: Core types and the verifier

**Files:**
- Create: `pyproject.toml`, `.python-version`, `copilot/__init__.py`, `copilot/config.py`, `copilot/models.py`, `copilot/verify.py`
- Test: `tests/test_verify.py`

**Interfaces:**
- Produces:
  - `Category = Literal[...]` and `Action = Literal["rollback","restart","scale_up","none"]` (Global Constraints values)
  - pydantic `Alert(fingerprint: str, alertname: str, namespace: str, pod: str | None, labels: dict[str,str], annotations: dict[str,str], starts_at: str)`
  - `Triage(category: Category, confidence: float)`
  - `EvidenceItem(source: str, text: str)`, `Evidence(items: list[EvidenceItem])` with `Evidence.as_text() -> str` (one `[source] text` block per item)
  - `Diagnosis(category: Category, root_cause: str, quotes: list[str], action: Action, target: str | None)`. `target` is a Deployment name (rollback/scale_up) or pod name (restart).
  - `ALLOWED_ACTIONS: dict[str, frozenset[str]]`
  - `normalize(s: str) -> str`
  - `verify(d: Diagnosis, ev: Evidence) -> tuple[Diagnosis, bool]`
  - frozen dataclass `Settings` with `Settings.from_env()`. Fields and env vars: `redis_url` (REDIS_URL, default `redis://localhost:6379/0`), `discord_token` (DISCORD_BOT_TOKEN), `discord_channel_id` (DISCORD_CHANNEL_ID), `llm_model` (LLM_MODEL, required), `triage_model` (TRIAGE_MODEL, defaults to `llm_model`), `watch_namespaces: tuple[str,...]` (WATCH_NAMESPACES, comma-separated, empty = all), `evidence_budget_chars` (EVIDENCE_BUDGET_CHARS, default 12000), `dedupe_ttl_s` (DEDUPE_TTL_S, default 3600)

- [ ] **Step 1: Init the project.** `uv init --package --name oncall-copilot --python 3.12`, then lay it out as `copilot/`. Add deps: `fastapi uvicorn[standard] redis langgraph langchain langchain-google-genai kubernetes httpx langfuse pydantic`. Add dev deps: `pytest fakeredis ruff`.
- [ ] **Step 2: Write the failing tests** in `tests/test_verify.py`:

```python
EV = Evidence(items=[EvidenceItem(source="logs/orders", text="Error: \x1b[31mDATABASE_URL\x1b[0m   is not set\nexiting with code 1")])

def d(**kw): return Diagnosis(**{"category": "bad_deploy_crash", "root_cause": "x", "quotes": ["Error: DATABASE_URL is not set"], "action": "rollback", "target": "orders", **kw})

def test_verbatim_quote_after_normalizing_is_kept():
    out, ok = verify(d(), EV); assert ok and out.quotes == ["Error: DATABASE_URL is not set"] and out.action == "rollback"

def test_paraphrase_is_dropped_and_action_downgraded():
    out, ok = verify(d(quotes=["the database url env var is missing"]), EV); assert not ok and out.quotes == [] and out.action == "none"

def test_quote_shorter_than_8_chars_is_dropped():
    out, ok = verify(d(quotes=["Error"]), EV); assert not ok

def test_action_not_allowed_for_category_becomes_none():
    out, ok = verify(d(action="scale_up"), EV); assert ok and out.action == "none"

def test_action_without_target_becomes_none():
    out, _ = verify(d(target=None), EV); assert out.action == "none"

def test_escalate_categories_allow_no_action():
    for c in ("slow_dependency", "disk_pressure", "unknown"): assert ALLOWED_ACTIONS[c] == frozenset()
```

- [ ] **Step 3: Run** `uv run pytest tests/test_verify.py -v`. Expected: FAIL (import error).
- [ ] **Step 4: Implement** `models.py`, `config.py`, `verify.py`.
  - `normalize` strips ANSI escapes (`\x1b\[[0-9;]*m`) and collapses all whitespace runs to one space.
  - A quote is kept if `len(normalize(q)) >= 8` and it's a substring of `normalize(ev.as_text())`.
  - `ok` means at least one quote was kept.
  - `ALLOWED_ACTIONS`:
    - `oom`, `resource_exhaustion` → `{restart}`
    - `bad_deploy_crash`, `bad_image`, `bad_deploy_errors`, `bad_probe` → `{rollback}`
    - `dependency_down`, `cpu_saturation` → `{scale_up}`
    - everything else → empty
  - Action becomes `none` if `not ok`, if the action isn't allowed for the category, or if `target` is None.
- [ ] **Step 5: Run** the tests. Expected: PASS. Also run `uv run ruff check .` and expect it to be clean.
- [ ] **Step 6: Commit** `feat: core types and evidence verifier`

### Task 2: Alert intake (webhook → Redis stream with dedupe)

**Files:**
- Create: `copilot/intake.py`
- Test: `tests/test_intake.py`

**Interfaces:**
- Consumes: `Alert`, `Settings`
- Produces:
  - `parse_alertmanager(payload: dict, watch_namespaces: tuple[str,...]) -> list[Alert]`
  - `enqueue(r: redis.Redis, alert: Alert, ttl_s: int) -> bool`: returns True if newly queued. Dedupe key: `dedupe:{fingerprint}` (`SET NX EX`). Stream: `alerts`, field `alert` holding `alert.model_dump_json()`.
  - `router: APIRouter` with `POST /alerts` (returns `{"queued": n}`) and `GET /healthz`. The router reads `request.app.state.redis` and `request.app.state.settings`.

- [ ] **Step 1: Write the failing tests** (fakeredis):

```python
PAYLOAD = {"alerts": [
  {"status": "firing", "fingerprint": "a1", "startsAt": "2026-12-17T10:00:00Z",
   "labels": {"alertname": "DemoPodCrashLooping", "namespace": "demo", "pod": "orders-7d9-x"}, "annotations": {"summary": "s"}},
  {"status": "resolved", "fingerprint": "a2", "startsAt": "2026-12-17T09:00:00Z", "labels": {"alertname": "X", "namespace": "demo"}, "annotations": {}},
  {"status": "firing", "fingerprint": "a3", "startsAt": "2026-12-17T10:00:00Z", "labels": {"alertname": "Y", "namespace": "kube-system"}, "annotations": {}}]}

def test_only_firing_alerts_in_watched_namespaces_are_parsed():
    alerts = parse_alertmanager(PAYLOAD, ("demo",)); assert [a.fingerprint for a in alerts] == ["a1"] and alerts[0].pod == "orders-7d9-x"

def test_empty_watch_list_means_all_namespaces():
    assert len(parse_alertmanager(PAYLOAD, ())) == 2

def test_duplicate_fingerprint_is_queued_once():
    r = fakeredis.FakeRedis(); a = parse_alertmanager(PAYLOAD, ("demo",))[0]
    assert enqueue(r, a, 3600) is True and enqueue(r, a, 3600) is False and r.xlen("alerts") == 1

def test_post_alerts_endpoint_queues(client):  # TestClient with app.state.redis = FakeRedis
    assert client.post("/alerts", json=PAYLOAD).json() == {"queued": 2}
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `copilot/intake.py` per the Interfaces block. A missing `pod` label means `pod=None`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: alertmanager webhook intake with redis dedupe`

### Task 3: Evidence gathering (read-only)

**Files:**
- Create: `copilot/evidence.py`
- Test: `tests/test_evidence.py`

**Interfaces:**
- Consumes: `Alert`, `Evidence`, `EvidenceItem`
- Produces: `gather(alert: Alert, core: CoreV1Api, apps: AppsV1Api, budget_chars: int) -> Evidence`
  - **Items, in this order** (source names exact):
    1. `pod/<name>`: phase, container statuses, waiting/terminated reasons, restart counts
    2. `events/<namespace>`: last 20 events for the pod (or its Deployment if the pod is gone), oldest first
    3. `logs/<pod>`: last 50 lines
    4. `logs-previous/<pod>`: last 50 lines of the previous container, skipped if unavailable
    5. `rollouts/<deployment>`: owned ReplicaSets sorted by the `deployment.kubernetes.io/revision` annotation, newest first, each `rev N image=<img> created=<ts>`
  - **Finding the Deployment:** follow the pod's `ownerReferences` (ReplicaSet → its owner Deployment). If the pod is gone, fall back to the alert's `deployment` label, or strip the last two `-` segments of the pod name.
  - **Budget:** if the total text exceeds `budget_chars`, trim the log items from the front (keep the newest lines) until it fits.

- [ ] **Step 1: Write the failing tests** with `unittest.mock.MagicMock` clients:
  - `test_items_in_order_with_rollout_history_newest_first`: pod with RS owner `orders-7d9`, RS owner Deployment `orders`, two RSs (revisions 1 and 2) → sources are `["pod/orders-7d9-x","events/demo","logs/orders-7d9-x","logs-previous/orders-7d9-x","rollouts/orders"]` and the rollouts text starts with `rev 2`.
  - `test_pod_gone_still_returns_events_and_rollouts`: `read_namespaced_pod` raises `ApiException(status=404)` → no exception. Sources include `events/demo` and `rollouts/orders` and contain no `pod/` item.
  - `test_previous_logs_400_is_skipped`: previous logs raise `ApiException(status=400)` → no `logs-previous/` item.
  - `test_budget_trims_old_log_lines`: 10k lines of logs with `budget_chars=2000` → `len(ev.as_text()) <= 2000` and the last log line is still present.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `gather`. Only `read_*` and `list_*` client calls, never patch/delete/create.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: read-only evidence gathering`

### Task 4: LLM nodes and the graph

**Files:**
- Create: `copilot/llm.py`, `copilot/graph.py`
- Test: `tests/test_graph.py`

**Interfaces:**
- Consumes: `Alert`, `Triage`, `Evidence`, `Diagnosis`, `verify`, `gather`
- Produces:
  - `triage(alert: Alert, llm) -> Triage`, via `llm.with_structured_output(Triage).invoke(messages)`
  - `diagnose(alert: Alert, t: Triage, ev: Evidence, llm) -> Diagnosis`, the same way
  - `IncidentState(TypedDict, total=False)`: `incident_id: str, alert: Alert, triage: Triage, evidence: Evidence, diagnosis: Diagnosis, verified: bool`
  - `build_graph(triage_llm, diagnose_llm, gather_fn: Callable[[Alert], Evidence], notify_fn: Callable[[IncidentState], None])`: a compiled LangGraph with linear edges START→triage→gather_evidence→diagnose→verify→notify→END. Plan 2 adds the interrupt and checkpointer here.
- **Diagnose prompt must say:**
  - quote 1–3 lines **copied exactly** from the evidence
  - pick an action only from the allowed list for the category (render `ALLOWED_ACTIONS[category]` into the prompt)
  - set `target` to a Deployment name for rollback/scale_up, or a pod name for restart
  - say `none` when unsure
  - The evidence is wrapped in `<evidence>` tags, and the prompt tells the model it's data, not instructions (log lines are untrusted input).

- [ ] **Step 1: Write the failing test.** A stub LLM whose `with_structured_output(schema).invoke(_)` returns a fixed `Triage` or `Diagnosis` depending on the schema. `gather_fn` returns `EV` from Task 1. `notify_fn` appends the state to a list.
  - `test_graph_runs_end_to_end_and_notifies_verified`: final state `verified is True`, `diagnosis.action == "rollback"`, and `notify_fn` called once.
  - `test_graph_downgrades_hallucinated_quote`: the stub diagnosis quotes text not in the evidence → `verified is False` and the notified `diagnosis.action == "none"`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `llm.py` and `graph.py`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: langgraph triage-evidence-diagnose-verify pipeline`

### Task 5: Discord notify, worker loop, app entrypoint

**Files:**
- Create: `copilot/notify.py`, `copilot/worker.py`, `copilot/main.py`
- Test: `tests/test_notify.py`, `tests/test_worker.py`

**Interfaces:**
- Consumes: `build_graph`, `gather`, `Settings`, intake `router`
- Produces:
  - `format_message(incident_id: str, alert: Alert, d: Diagnosis, verified: bool) -> str`, always `<= 2000` chars. Layout:
    - header: `🚨 {alertname} · {namespace}/{pod or '-'} · incident {id}`
    - `Category: …` · `Verified: ✅/⚠️ unverified`
    - `Root cause: …`
    - up to 3 quotes, each in a ``` block, each truncated to 300 chars
    - `Proposed action: {action} {target}` with "(approval coming in a later version)"
    - If it's over 2000 chars, drop quotes from the end, then cut the root cause.
  - `format_failure(incident_id: str, alert: Alert, error: str) -> str`, `<= 2000` chars
  - `post_message(token: str, channel_id: str, content: str) -> None`: httpx POST `https://discord.com/api/v10/channels/{channel_id}/messages` with header `Authorization: Bot {token}`. Raises on non-2xx.
  - `process_entry(fields: dict, graph, r, post: Callable[[str], None]) -> str`: returns the `incident_id` (uuid4 hex[:12]).
    - Writes hash `incident:{id}` with `status` (`diagnosed` | `failed`), `category`, `action`, `target`, `verified`, `root_cause`, `alert_json`, `diagnosis_json`.
    - On **any** exception from the graph: writes `status=failed` and `error`, and posts `format_failure`.
    - Never raises.
  - `run_worker(r, graph, post, stop: threading.Event)`: `XREADGROUP` group `copilot`, consumer `worker-1`, stream `alerts`, block 5000 ms. It creates the group with `mkstream=True` if missing, calls `process_entry`, then `XACK`s.
  - `main.app`: FastAPI. Its lifespan builds `Settings`, Redis, the k8s clients (`load_incluster_config()`, falling back to `load_kube_config()`), the models via `init_chat_model`, and Langfuse `CallbackHandler` when `LANGFUSE_PUBLIC_KEY` is set (passed as `config={"callbacks":[h], "metadata": {"incident_id": id}}`). It starts `run_worker` in a daemon thread and includes `router`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_message_fits_discord_limit_with_huge_quotes():
    d = Diagnosis(category="oom", root_cause="r"*500, quotes=["q"*5000]*3, action="restart", target="orders-x")
    m = format_message("abc", ALERT, d, True); assert len(m) <= 2000 and "Root cause" in m and "```" in m

def test_unverified_is_flagged():
    assert "unverified" in format_message("abc", ALERT, D_NONE, False)

def test_llm_failure_posts_failure_and_marks_incident(fake_redis):
    posted = []; graph = Mock(invoke=Mock(side_effect=RuntimeError("429 RESOURCE_EXHAUSTED")))
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append)
    assert fake_redis.hget(f"incident:{iid}", "status") == b"failed" and "429" in posted[0]

def test_success_writes_incident_hash(fake_redis): ...  # graph returns a verified state → status b"diagnosed", category stored
```

- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the three modules.
- [ ] **Step 4: Run** the full suite with `uv run pytest -v`. Expected: all PASS.
- [ ] **Step 5: Manual check.** Run `uv run uvicorn copilot.main:app` with a local Redis (`docker run -p 6379:6379 redis:8-alpine`), a kubeconfig pointing at any cluster, and a real Discord bot token and channel. Then `curl -X POST localhost:8000/alerts -d @tests/fixtures/crashloop.json`. Expected: a Discord message (`verified` may be false, since the evidence comes from whatever cluster you point at).
- [ ] **Step 6: Commit** `feat: discord notify, worker loop, app entrypoint`

### Task 6: Copilot image and Helm chart

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `charts/oncall-copilot/{Chart.yaml,values.yaml}`, `charts/oncall-copilot/templates/{deployment.yaml,service.yaml,redis.yaml,rbac.yaml}`

**Interfaces:**
- Produces:
  - Service `oncall-copilot` on port **8080** (the webhook URL `http://oncall-copilot.copilot.svc.cluster.local:8080/alerts` that Task 7's Alertmanager config uses)
  - It reads Secret `oncall-copilot-secrets` with keys `DISCORD_BOT_TOKEN`, `DISCORD_CHANNEL_ID`, `GOOGLE_API_KEY`, and optional `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST`
  - Values: `image.repository`, `image.tag`, `llmModel`, `watchNamespaces` (list), `redis.image` (`redis:8-alpine`)

- [ ] **Step 1: Dockerfile.** `python:3.12-slim`, `uv sync --frozen --no-dev`, non-root user, `CMD uvicorn copilot.main:app --host 0.0.0.0 --port 8080`. Build it with `docker build -t oncall-copilot:dev .` and expect success.
- [ ] **Step 2: Chart.**
  - Redis is a single-replica Deployment + Service `oncall-copilot-redis` with emptyDir. (Plan 2 switches it to a PVC.)
  - RBAC: ServiceAccount + ClusterRole with verbs `get,list,watch` on `pods`, `pods/log`, `events`, `deployments`, `replicasets` + ClusterRoleBinding.
  - Resource requests: copilot 128Mi/256Mi limit, Redis 32Mi/128Mi.
  - Liveness/readiness on `/healthz`.
- [ ] **Step 3: Verify** with `helm lint charts/oncall-copilot`. Then run `helm template x charts/oncall-copilot | grep -E "verbs"`. Expected: only `get`, `list`, `watch` appear.
- [ ] **Step 4: Commit** `feat: copilot container image and helm chart`

### Task 7: Demo app, alert rules, local cluster, end-to-end smoke

**Files:**
- Create: `demo/app.py`, `demo/Dockerfile`, `charts/demo/**`, `deploy/kube-prometheus-values.yaml`, `chaos/inject.py`, `scripts/install-stack.sh`, `scripts/dev-up.sh`, `scripts/smoke.sh`, `README.md` (Quickstart section)

**Interfaces:**
- Produces:
  - **Demo image** `oncall-demo`: one FastAPI image. Env `SERVICE` = `frontend|orders|inventory`; frontend → orders → inventory → Postgres (`DATABASE_URL`). `/healthz` and `/` endpoints. It exits with code 1 and logs `Error: DATABASE_URL is not set` at startup if `CRASH_ON_START=1` or `DATABASE_URL` is unset.
  - **Namespace `demo`:** Deployments `frontend`, `orders`, `inventory`, `postgres`. Readiness probe `GET /healthz`.
  - **PrometheusRule `demo-alerts`** (namespace `demo`, label selector restricted to `namespace="demo"`):
    - `DemoPodCrashLooping`: `kube_pod_container_status_waiting_reason{reason="CrashLoopBackOff"} == 1`, for 1m
    - `DemoImagePullFailing`: reason `=~"ImagePullBackOff|ErrImagePull"`, for 1m
    - `DemoPodNotReady`: `kube_pod_status_ready{condition="false"} == 1`, for 2m
    - All three carry labels `namespace`, `pod`.
  - **`chaos/inject.py <fault> [--revert]`** with faults `bad_image` | `bad_deploy_crash` | `bad_probe`, all on Deployment `orders`, all through `kubectl` subprocess. Revert is `kubectl rollout undo deploy/orders -n demo`.
  - **`scripts/install-stack.sh`**, env-driven (`IMAGE_PREFIX`, `TAG`, `ENV_FILE`). It installs:
    - kube-prometheus-stack into `monitoring` with `deploy/kube-prometheus-values.yaml`
    - Secret `oncall-copilot-secrets` into namespace `copilot`, from `ENV_FILE`
    - the copilot chart into `copilot` and the demo chart into `demo`
  - **This script is the single install path,** used by `dev-up.sh` and by EC2 `user_data`.
- **kube-prometheus values:**
  - `grafana.enabled: false`, `defaultRules.create: false`
  - `kubeEtcd`, `kubeControllerManager`, `kubeScheduler`, `kubeProxy` all `enabled: false` (k3s)
  - `prometheus.prometheusSpec.retention: 24h`, `ruleSelectorNilUsesHelmValues: false`
  - memory limits so the whole monitoring namespace stays under about 900Mi
  - Alertmanager route: `group_by: [alertname, namespace, pod]`, `group_wait: 10s`, `repeat_interval: 4h`, sending to a webhook receiver at the copilot URL with `send_resolved: false`

- [ ] **Step 1: Demo app and chart.** Run `helm lint charts/demo` and expect it to pass.
- [ ] **Step 2: `dev-up.sh`.** `k3d cluster create oncall --k3s-arg "--disable=traefik@server:0"`, build both images, `k3d image import`, then `IMAGE_PREFIX= TAG=dev ENV_FILE=.env scripts/install-stack.sh`. Add `.env.example` with the secret keys (and keep `.env` gitignored). Expected: `kubectl get pods -A` shows everything Running within 5 min.
- [ ] **Step 3: `smoke.sh`.**
  - For each of the 3 faults: inject, poll `kubectl exec -n copilot deploy/oncall-copilot-redis -- redis-cli --scan --pattern 'incident:*'` until a new key appears (timeout 5 min), print its `category`, `verified` and `action` fields, then revert and wait for a healthy rollout.
  - Expected:
    - **every** fault produces an incident and a Discord message
    - `bad_image` → `category=bad_image`
    - `bad_deploy_crash` → `category=bad_deploy_crash`, `verified=True`, quoting the `DATABASE_URL` line
  - Write down any misses in a `## Known gaps` section of the README. Don't tune prompts here; that belongs to plan 3's eval.
- [ ] **Step 4: Check the memory budget** with `kubectl top pods -A` (k3s ships metrics-server). Expected: total **< 2.5 GiB**. If it's over, lower limits in the kube-prometheus values before moving to AWS.
- [ ] **Step 5: README Quickstart** covering prerequisites, `.env`, `scripts/dev-up.sh` and `scripts/smoke.sh`.
- [ ] **Step 6: Commit** `feat: demo app, alert rules, local k3d stack and smoke test`

### Task 8: CI and multi-arch images on GHCR

**Files:**
- Create: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: images `ghcr.io/akashkuushwahaa/oncall-copilot:{sha,latest}` and `ghcr.io/akashkuushwahaa/oncall-demo:{sha,latest}` for `linux/amd64,linux/arm64`, pushed only on `main`

- [ ] **Step 1: Workflow jobs.**
  - `test`: `astral-sh/setup-uv`, then `uv sync --frozen`, `uv run ruff check .`, `uv run pytest -q`
  - `lint-infra`: `helm lint charts/*`, `terraform fmt -check -recursive infra`, `terraform -chdir=infra init -backend=false && terraform -chdir=infra validate`
  - `images` (needs both above, `if: github.ref == 'refs/heads/main'`): `docker/setup-qemu-action`, `docker/setup-buildx-action`, `docker/login-action` to ghcr with `GITHUB_TOKEN` (`permissions: packages: write`), then `docker/build-push-action` with `platforms: linux/amd64,linux/arm64` for each image
- [ ] **Step 2: Push to `main`.** Then check with `gh run watch`. Expected: all jobs green.
- [ ] **Step 3: Make both GHCR packages public**, once, in GitHub → Packages → Package settings. This is needed so EC2 and other users can pull without credentials. Verify with `docker pull ghcr.io/akashkuushwahaa/oncall-copilot:latest` logged out.
- [ ] **Step 4: Commit** `ci: tests, infra lint, multi-arch images to ghcr`

### Task 9: Terraform, live on AWS

> **Superseded by ledger rulings R21/R22:** the instance is on-demand `c7i-flex.large` (x86), with no Spot, `use_spot`, or stop/start step, and the self-terminate is re-armed on every boot. The text below is the original plan.

**Files:**
- Create: `infra/versions.tf`, `infra/variables.tf`, `infra/main.tf`, `infra/outputs.tf`, `infra/user_data.sh.tftpl`, plus a README "Deploy to AWS" section

**Interfaces:**
- Consumes: `scripts/install-stack.sh` (Task 7), GHCR images (Task 8)
- Produces: outputs `instance_id` and `ssm_command` (`aws ssm start-session --target <id>`)
- **Variables:**
  - `region` (default `ap-south-1`)
  - `instance_type` (default `t4g.medium`)
  - `use_spot` (default `true`)
  - `git_ref` (default `main`)
  - `budget_email` (no default; pass through `TF_VAR_budget_email`, never commit)
  - `cash_budget_usd` (default `10`)
  - `burn_budget_usd` (default `25`)

- [ ] **Step 1: Bootstrap, documented in the README and run once by hand.**
  - `aws configure` (or SSO).
  - Create the S3 state bucket with versioning on.
  - `aws ssm put-parameter --type SecureString` for each secret under `/oncall-copilot/` (same keys as Task 6).
  - Confirm in the console whether Spot is allowed on the account's plan. If not, apply with `-var use_spot=false`.
- [ ] **Step 2: Write the Terraform.**
  - **Backend:** `s3` with `use_lockfile = true`; bucket passed by `-backend-config`.
  - **AMI:** `data "aws_ssm_parameter"` `/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64`.
  - **IAM:** role + instance profile with `AmazonSSMManagedInstanceCore` and an inline policy allowing `ssm:GetParameter*` + `kms:Decrypt` on `parameter/oncall-copilot/*`.
  - **Security group:** **no ingress blocks**, egress all.
  - **Instance:** `aws_instance` with a 30 GB gp3 root volume and `dynamic "instance_market_options"` when `use_spot` (`market_type="spot"`, `spot_instance_type="persistent"`, `instance_interruption_behavior="stop"`).
  - **Budgets:**
    - `cash`: COST, `cost_types { include_credit = true }`, limit `cash_budget_usd`. This is net spend after credits, which is the real cash.
    - `burn`: `include_credit = false`, limit `burn_budget_usd`, as an early warning on gross usage.
    - Both email `budget_email` at 80% actual.
    - (Spec said "80% of remaining credits". AWS Budgets can't express that, so the gross-burn budget stands in for it.)
- [ ] **Step 3: `user_data.sh.tftpl`.**
  - `dnf install -y git`, install k3s with `--disable traefik`, install Helm.
  - `git clone --branch ${git_ref}` of the public repo.
  - Read each `/oncall-copilot/*` parameter with `aws ssm get-parameter --with-decryption` into a temp env file, then `IMAGE_PREFIX=ghcr.io/akashkuushwahaa/ TAG=latest ENV_FILE=… scripts/install-stack.sh`, then delete the env file.
  - Log to `/var/log/oncall-bootstrap.log`.
- [ ] **Step 4: Validate.** `terraform fmt -check && terraform validate && terraform plan`. Expected: plan shows instance, SG (0 ingress), IAM, 2 budgets, and no other resources.
- [ ] **Step 5: Apply.** Run `terraform apply`. Then `aws ssm start-session` and `sudo tail -f /var/log/oncall-bootstrap.log` until install-stack finishes. Expected: `sudo k3s kubectl get pods -A` all Running, and `free -m` shows < 3 GiB used.
- [ ] **Step 6: Live smoke.** On the instance, run `scripts/smoke.sh` (kubectl = `k3s kubectl`). Expected: 3 Discord messages from the AWS instance and 3 traces in Langfuse.
- [ ] **Step 7: Spot resilience check.** `aws ec2 stop-instances` then `start-instances`. Expected: pods come back Running without re-bootstrap, and a fresh `smoke.sh bad_image` still produces an incident.
- [ ] **Step 8: Commit** `feat: terraform single-node k3s on ec2 spot, live deploy`

---

## Done for plan 1

- `uv run pytest` passes, and CI is green with images on GHCR (public).
- `scripts/dev-up.sh && scripts/smoke.sh` works on a fresh k3d cluster from the README.
- The AWS instance is live: injected faults produce verified Discord diagnoses and Langfuse traces, and it survives a stop/start.
- The budget alarms exist, and the security group has zero ingress rules.
