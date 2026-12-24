import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest

from copilot import main


def test_saver_has_seven_day_ttl(fake_redis):
    with patch.object(main.RedisSaver, "setup"):
        saver = main.make_saver(fake_redis)
    assert saver.ttl_config["default_ttl"] == 7 * 24 * 60  # langgraph-checkpoint-redis ttl is in minutes


def test_bot_start_failure_is_logged(caplog):
    async def boom():
        raise RuntimeError("bad token")

    async def go():
        t = main.start_bot(boom())
        await asyncio.wait({t})
        await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR):
        asyncio.run(go())
    assert any(r.levelno == logging.ERROR and "bad token" in (r.exc_text or r.getMessage()) for r in caplog.records)


def test_timeout_resume_carries_langfuse_tags(fake_redis):
    rt = MagicMock(run_resume=MagicMock(return_value="expired"))
    main.make_timeout_resume(rt)("i1")
    rt.run_resume.assert_called_once_with("i1", "timeout", "timeout")


def test_run_resume_adds_langfuse_tags(fake_redis, monkeypatch):
    fake_redis.hset("incident:i1", mapping={"category": "bad_image", "action": "rollback"})
    seen = {}
    monkeypatch.setattr(main.approvals, "resume", lambda g, r, i, d, a, cb, metadata=None: seen.update(m=metadata) or "ok")
    with patch.object(main, "redis") as rd, patch.object(main, "config"), patch.object(main, "client"), \
         patch.object(main, "make_saver"), patch.object(main, "build_graph"), patch.object(main, "init_chat_model"):
        rd.Redis.from_url.return_value = fake_redis
        rt = main.build_runtime(MagicMock(approval_timeout_s=60, recheck_timeout_s=60, evidence_budget_chars=1))
    rt.run_resume("i1", "timeout", "timeout")
    assert seen["m"] == {"langfuse_tags": ["bad_image", "rollback"]}


@pytest.mark.parametrize("triage_model,shared", [("p:big", True), ("ollama:small", False)])
def test_one_client_when_triage_and_diagnosis_use_the_same_model(fake_redis, triage_model, shared):
    s = MagicMock(llm_model="p:big", triage_model=triage_model)
    with patch.object(main, "redis"), patch.object(main, "config"), patch.object(main, "client"), \
         patch.object(main, "make_saver"), patch.object(main, "build_graph") as build, \
         patch.object(main, "make_llm", side_effect=lambda _m: object()):
        main.build_runtime(s)
    triage_llm, diagnose_llm = build.call_args.args[:2]
    assert (triage_llm is diagnose_llm) is shared


def test_make_llm_ollama_sends_no_think_flag():
    llm = main.make_llm("ollama:oncall-triage:0.6b")
    assert type(llm).__name__ == "ChatOllama" and llm.model == "oncall-triage:0.6b"
    assert llm.reasoning is None and llm.temperature == 0  # any think flag changes the trained prompt
    assert llm.client_kwargs == {"timeout": 60}  # a hung model must not stall the single worker


def test_make_llm_other_providers_keep_bounded_retries():
    with patch.object(main, "init_chat_model") as init:
        main.make_llm("google_genai:m")
    init.assert_called_once_with("google_genai:m", timeout=60, max_retries=5, temperature=0)
