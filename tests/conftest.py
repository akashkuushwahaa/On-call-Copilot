import fakeredis
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from copilot.config import Settings
from copilot.intake import router
from copilot.models import Evidence, EvidenceItem

EV = Evidence(items=[EvidenceItem(source="logs/orders", text="Error: \x1b[31mDATABASE_URL\x1b[0m   is not set\nexiting with code 1"),
                     EvidenceItem(source="rollouts/orders", text="rev 2 image=x")])


@pytest.fixture
def fake_redis():
    return fakeredis.FakeRedis()


@pytest.fixture
def client(fake_redis):
    app = FastAPI()
    app.include_router(router)
    app.state.redis = fake_redis
    app.state.settings = Settings(
        redis_url="redis://unused", discord_token=None, discord_channel_id=None,
        llm_model="m", triage_model="m", watch_namespaces=(),
        evidence_budget_chars=12000, dedupe_ttl_s=3600, webhook_token="t0ken",
    )
    return TestClient(app, headers={"Authorization": "Bearer t0ken"})
