import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    redis_url: str
    discord_token: str | None
    discord_channel_id: str | None
    llm_model: str
    triage_model: str
    watch_namespaces: tuple[str, ...]
    evidence_budget_chars: int
    dedupe_ttl_s: int
    alertmanager_url: str = ""
    write_namespaces: tuple[str, ...] = ()  # empty = every action refused
    max_replicas: int = 3
    rollback_window_s: int = 3600
    approval_timeout_s: int = 1800
    recheck_timeout_s: int = 600
    action_cooldown_s: int = 900
    approver_role_id: str | None = None
    webhook_token: str = ""  # empty = every alert rejected

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ
        llm_model = e["LLM_MODEL"]  # required, no default
        role = e.get("DISCORD_APPROVER_ROLE_ID") or None
        if role and not (role.isascii() and role.isdigit()):
            raise ValueError(f"DISCORD_APPROVER_ROLE_ID must be a numeric Discord role id, got {role!r}")
        return cls(
            redis_url=e.get("REDIS_URL", "redis://localhost:6379/0"),
            discord_token=e.get("DISCORD_BOT_TOKEN"),
            discord_channel_id=e.get("DISCORD_CHANNEL_ID"),
            llm_model=llm_model,
            triage_model=e.get("TRIAGE_MODEL") or llm_model,
            watch_namespaces=tuple(n.strip() for n in e.get("WATCH_NAMESPACES", "").split(",") if n.strip()),
            evidence_budget_chars=int(e.get("EVIDENCE_BUDGET_CHARS", "12000")),
            dedupe_ttl_s=int(e.get("DEDUPE_TTL_S", "3600")),
            alertmanager_url=e.get("ALERTMANAGER_URL", ""),
            write_namespaces=tuple(n.strip() for n in e.get("WRITE_NAMESPACES", "").split(",") if n.strip()),
            max_replicas=int(e.get("MAX_REPLICAS", "3")),
            rollback_window_s=int(e.get("ROLLBACK_WINDOW_S", "3600")),
            approval_timeout_s=int(e.get("APPROVAL_TIMEOUT_S", "1800")),
            recheck_timeout_s=int(e.get("RECHECK_TIMEOUT_S", "600")),
            action_cooldown_s=int(e.get("ACTION_COOLDOWN_S", "900")),
            approver_role_id=role,
            webhook_token=e.get("WEBHOOK_TOKEN", ""),
        )
