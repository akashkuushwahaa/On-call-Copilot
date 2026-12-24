from copilot.bot import authorize

NO_ROLE = "approvals are disabled (no approver role configured)"


def test_authorize_accepts_approver_on_bot_message():
    assert authorize("oc:approve:abc123", 7, 7, [5, 9], "9") == ("approve", "abc123")
    assert authorize("oc:reject:abc123", 7, 7, [9], "9") == ("reject", "abc123")


def test_authorize_refuses():
    assert authorize("other:approve:x", 7, 7, [9], "9") == "not a copilot button"
    assert authorize("oc:nuke:x", 7, 7, [9], "9") == "not a copilot button"
    assert authorize("oc:approve:x", 8, 7, [9], "9") == "not from this bot"
    assert authorize("oc:approve:x", 7, 7, [9], None) == NO_ROLE
    assert authorize("oc:approve:x", 7, 7, [5], "9") == "you need the approver role"


def test_redis_serde_revives_state_types_strictly(caplog):
    from copilot.main import make_serde
    from copilot.models import Diagnosis
    s, d = make_serde(), Diagnosis(category="oom", root_cause="r", quotes=[], action="none", target=None)
    assert s._revive_if_needed(s.loads_typed(s.dumps_typed({"d": d}))) == {"d": d}
    assert "allowlist" not in caplog.text


# --- on_interaction handler ---
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from copilot.approvals import register
from copilot.bot import make_client


def click(fake_redis, roles=(9,), author=7, register_it=True, edit_fails=False, content="x"):
    spy = Mock()
    c = make_client(fake_redis, spy, "9")
    c._connection.user = SimpleNamespace(id=7)
    if register_it:
        register(fake_redis, "i1", time.time() + 60)
    resp = SimpleNamespace(send_message=AsyncMock(), edit_message=AsyncMock(side_effect=OSError("400") if edit_fails else None))
    i = SimpleNamespace(type=discord.InteractionType.component, data={"custom_id": "oc:approve:i1"},
                        message=SimpleNamespace(author=SimpleNamespace(id=author), content=content),
                        user=SimpleNamespace(roles=[SimpleNamespace(id=r) for r in roles]), response=resp)

    async def go():
        await c.on_interaction(i)
        await asyncio.sleep(0.2)  # let the to_thread task run
    asyncio.run(go())
    return spy, resp


def test_click_without_role_is_refused_and_audited(fake_redis):
    spy, resp = click(fake_redis, roles=(5,))
    spy.assert_not_called()
    assert resp.send_message.call_args.kwargs["ephemeral"] is True
    assert b"unauthorized_click" in fake_redis.lrange("audit", 0, -1)[0]


def test_click_on_unregistered_incident_is_handled(fake_redis):
    spy, resp = click(fake_redis, register_it=False)
    spy.assert_not_called()
    assert resp.send_message.call_args.kwargs["ephemeral"] is True


def test_click_on_foreign_message_is_ignored(fake_redis):
    spy, _ = click(fake_redis, author=8)
    spy.assert_not_called()


def test_approved_click_edits_then_resumes_once(fake_redis):
    spy, resp = click(fake_redis)
    resp.edit_message.assert_awaited_once()
    spy.assert_called_once()
    assert spy.call_args.args[:2] == ("i1", "approve")


def test_failed_edit_still_resumes(fake_redis):
    spy, _ = click(fake_redis, edit_fails=True)
    spy.assert_called_once()


def test_edited_content_fits_discord_limit(fake_redis):
    _, resp = click(fake_redis, content="x" * 2000)
    assert len(resp.edit_message.call_args.kwargs["content"]) <= 2000


def test_bot_click_before_incident_ready_says_try_again(fake_redis):
    spy, resp = click(fake_redis, register_it=False)
    spy.assert_not_called()
    assert resp.send_message.call_args.args == ("still preparing this incident, try again in a few seconds",)
    fake_redis.hset("incident:i1", "status", "approved")
    _, resp = click(fake_redis, register_it=False)
    assert resp.send_message.call_args.args == ("already handled (handled)",)


def test_bot_redis_calls_run_off_loop(fake_redis, monkeypatch):
    from copilot.approvals import claim
    real = asyncio.to_thread
    to_thread = AsyncMock(side_effect=real)
    monkeypatch.setattr("copilot.bot.asyncio.to_thread", to_thread)
    spy, _ = click(fake_redis)
    assert any(c.args[0] is claim for c in to_thread.await_args_list)
    spy.assert_called_once()
