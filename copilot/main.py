import asyncio
import functools
import logging
import os
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime

import redis
from fastapi import FastAPI
from kubernetes import client, config
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.redis import RedisSaver
from langgraph.checkpoint.redis.jsonplus_redis import JsonPlusRedisSerializer

from copilot import actions, approvals
from copilot.bot import make_client
from copilot.config import Settings
from copilot.evidence import gather
from copilot.graph import build_graph
from copilot.intake import router
from copilot.models import Alert, Diagnosis, Evidence, EvidenceItem, Triage
from copilot.notify import buttons, format_message, format_outcome, post_message
from copilot.worker import run_worker

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

# Types stored in graph state; the strict checkpoint serde refuses unregistered ones.
STATE_TYPES = [Alert, Triage, Evidence, EvidenceItem, Diagnosis]


def make_serde() -> JsonPlusRedisSerializer:
    return JsonPlusRedisSerializer(allowed_msgpack_modules=STATE_TYPES,
                                   allowed_json_modules=[("copilot", "models", t.__name__) for t in STATE_TYPES])


CHECKPOINT_TTL_MIN = 7 * 24 * 60  # langgraph-checkpoint-redis ttl is in minutes; Redis has no maxmemory


def make_saver(r) -> RedisSaver:
    saver = RedisSaver(redis_client=r, ttl={"default_ttl": CHECKPOINT_TTL_MIN})
    saver.serde = make_serde()  # RedisSaver hardcodes a permissive serde in __init__
    saver.setup()  # once per process
    return saver


def start_bot(coro) -> asyncio.Task:
    def done(t):
        if not t.cancelled() and t.exception():
            log.error("discord bot stopped", exc_info=t.exception())
    task = asyncio.create_task(coro)
    task.add_done_callback(done)
    return task


def make_timeout_resume(rt):
    return lambda iid: rt.run_resume(iid, "timeout", "timeout")


def make_llm(model: str) -> BaseChatModel:
    # Bounded calls: with no timeout one hung request stalls the single worker forever.
    if model.startswith("ollama:"):  # server comes from OLLAMA_HOST
        # No `reasoning`: think:false makes Ollama alter the prompt, and the fine-tune's Modelfile has no thinking.
        return init_chat_model(model, temperature=0, client_kwargs={"timeout": 60})
    return init_chat_model(model, timeout=60, max_retries=5, temperature=0)


@dataclass
class Runtime:
    r: redis.Redis
    graph: object
    post: object
    callbacks: list
    run_resume: object  # (iid, decision, actor) -> outcome


def build_runtime(s: Settings) -> Runtime:
    r = redis.Redis.from_url(s.redis_url)
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    core, apps = client.CoreV1Api(), client.AppsV1Api()
    post = functools.partial(post_message, s.discord_token, s.discord_channel_id)
    saver = make_saver(r)

    def notify(st):
        d = st["diagnosis"]
        text = format_message(st["incident_id"], st["alert"], d, st["verified"], s.approval_timeout_s // 60)
        return post(text, components=buttons(st["incident_id"])) if d.action != "none" else post(text)

    diagnose_llm = make_llm(s.llm_model)
    # one client when both names match, so a failed triage isn't retried on the same model
    triage_llm = diagnose_llm if s.triage_model == s.llm_model else make_llm(s.triage_model)
    graph = build_graph(
        triage_llm, diagnose_llm,
        lambda a: gather(a, core, apps, s.evidence_budget_chars),
        notify,
        lambda a, d: actions.execute(a, d, apps, core, r, s, now=datetime.now(UTC)),
        lambda a: actions.wait_resolved(s.alertmanager_url, a.fingerprint, s.recheck_timeout_s),
        lambda st: post(format_outcome(st, s.recheck_timeout_s // 60), reply_to=st.get("message_id")),
        checkpointer=saver,
    )
    callbacks = []
    if os.environ.get("LANGFUSE_PUBLIC_KEY"):
        from langfuse.langchain import CallbackHandler
        callbacks = [CallbackHandler()]

    def run_resume(iid: str, decision: str, actor: str) -> str:
        tags = [(r.hget(f"incident:{iid}", k) or b"").decode() for k in ("category", "action")]
        return approvals.resume(graph, r, iid, decision, actor, callbacks, metadata={"langfuse_tags": tags})

    return Runtime(r, graph, post, callbacks, run_resume)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = Settings.from_env()
    if not s.webhook_token:
        log.warning("WEBHOOK_TOKEN unset: rejecting all alerts")
    rt = build_runtime(s)
    app.state.settings, app.state.redis = s, rt.r
    stop = threading.Event()
    threading.Thread(target=run_worker, args=(rt.r, rt.graph, rt.post, stop, rt.callbacks), daemon=True, kwargs={
        "approval_timeout_s": s.approval_timeout_s,
        "resume_fn": make_timeout_resume(rt),
    }).start()
    bot = None
    if s.discord_token:
        bot = make_client(rt.r, rt.run_resume, s.approver_role_id)
        bot_task = start_bot(bot.start(s.discord_token))
    yield
    stop.set()
    if bot:
        await bot.close()
        bot_task.cancel()


app = FastAPI(lifespan=lifespan)
app.include_router(router)
