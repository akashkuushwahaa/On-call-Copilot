import functools
import logging
import os
import threading
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI
from kubernetes import client, config
from langchain.chat_models import init_chat_model

from copilot.config import Settings
from copilot.evidence import gather
from copilot.graph import build_graph
from copilot.intake import router
from copilot.notify import format_message, post_message
from copilot.worker import run_worker

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = Settings.from_env()
    r = redis.Redis.from_url(s.redis_url)
    try:
        config.load_incluster_config()
    except config.ConfigException:
        config.load_kube_config()
    core, apps = client.CoreV1Api(), client.AppsV1Api()
    post = functools.partial(post_message, s.discord_token, s.discord_channel_id)
    # Bounded calls: with no timeout one hung Gemini request stalls the single worker forever.
    llm = functools.partial(init_chat_model, timeout=90, max_retries=2)
    graph = build_graph(
        llm(s.triage_model), llm(s.llm_model),
        lambda a: gather(a, core, apps, s.evidence_budget_chars),
        lambda st: post(format_message(st["incident_id"], st["alert"], st["diagnosis"], st["verified"])),
    )
    callbacks = []
    if os.environ.get("LANGFUSE_PUBLIC_KEY"):
        from langfuse.langchain import CallbackHandler
        callbacks = [CallbackHandler()]
    app.state.settings, app.state.redis = s, r
    stop = threading.Event()
    threading.Thread(target=run_worker, args=(r, graph, post, stop, callbacks), daemon=True).start()
    yield
    stop.set()


app = FastAPI(lifespan=lifespan)
app.include_router(router)
