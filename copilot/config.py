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

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ
        llm_model = e["LLM_MODEL"]  # required, no default
        return cls(
            redis_url=e.get("REDIS_URL", "redis://localhost:6379/0"),
            discord_token=e.get("DISCORD_BOT_TOKEN"),
            discord_channel_id=e.get("DISCORD_CHANNEL_ID"),
            llm_model=llm_model,
            triage_model=e.get("TRIAGE_MODEL") or llm_model,
            watch_namespaces=tuple(n.strip() for n in e.get("WATCH_NAMESPACES", "").split(",") if n.strip()),
            evidence_budget_chars=int(e.get("EVIDENCE_BUDGET_CHARS", "12000")),
            dedupe_ttl_s=int(e.get("DEDUPE_TTL_S", "3600")),
        )
