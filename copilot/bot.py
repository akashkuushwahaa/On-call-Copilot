import asyncio
import logging
import time
from collections.abc import Callable

import discord

from copilot.approvals import audit, claim

log = logging.getLogger(__name__)


def authorize(custom_id: str, message_author_id: int, bot_user_id: int, user_role_ids: list[int],
              approver_role_id: str | None) -> tuple[str, str] | str:
    parts = custom_id.split(":", 2)
    if len(parts) != 3 or parts[0] != "oc" or parts[1] not in ("approve", "reject") or not parts[2]:
        return "not a copilot button"
    if message_author_id != bot_user_id:
        return "not from this bot"
    if not approver_role_id:  # fail closed
        return "approvals are disabled (no approver role configured)"
    if int(approver_role_id) not in user_role_ids:
        return "you need the approver role"
    return parts[1], parts[2]


def make_client(r, run_resume: Callable[[str, str, str], None], approver_role_id: str | None = None) -> discord.Client:
    client = discord.Client(intents=discord.Intents.default())  # no privileged intents

    @client.event
    async def on_interaction(i: discord.Interaction):
        cid = (i.data or {}).get("custom_id", "")
        if i.type != discord.InteractionType.component or not cid.startswith("oc:"):
            return
        roles = [x.id for x in getattr(i.user, "roles", [])]  # empty for DMs (User, not Member)
        res = authorize(cid, i.message.author.id, client.user.id, roles, approver_role_id)
        if isinstance(res, str):
            if res.startswith(("you need", "approvals are")):
                try:
                    await asyncio.to_thread(audit, r, cid.split(":")[-1], "unauthorized_click", str(i.user), res)
                except Exception:
                    log.exception("audit failed")
            await i.response.send_message(res, ephemeral=True)
            return
        decision, iid = res
        try:
            got = await asyncio.to_thread(claim, r, iid, time.time())
            # handled + no status yet: the worker hasn't finished writing this incident (click raced registration)
            early = got == "handled" and await asyncio.to_thread(r.hget, f"incident:{iid}", "status") is None
        except Exception:
            log.exception("claim failed for %s", iid)
            await i.response.send_message("could not record your decision, try again", ephemeral=True)
            return
        if got != "ok":
            msg = ("still preparing this incident, try again in a few seconds" if early
                   else f"already handled ({got})" if got == "handled" else "approval expired")
            await i.response.send_message(msg, ephemeral=True)
            return
        verb = "Approved" if decision == "approve" else "Rejected"
        suffix = f"\n{verb} by {i.user}"[:200]
        try:
            await i.response.edit_message(content=i.message.content[:2000 - len(suffix)] + suffix, view=None)
        except Exception:  # the claim is spent: resume must still run
            log.exception("could not edit message for %s", iid)
        task = asyncio.create_task(asyncio.to_thread(run_resume, iid, decision, str(i.user)))
        task.add_done_callback(lambda t: t.exception() and log.error("resume task failed", exc_info=t.exception()))

    return client
