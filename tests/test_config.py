import pytest

from copilot.config import Settings


def test_non_numeric_approver_role_id_fails_at_startup(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("DISCORD_APPROVER_ROLE_ID", "approvers")
    with pytest.raises(ValueError, match="DISCORD_APPROVER_ROLE_ID"):
        Settings.from_env()
    monkeypatch.setenv("DISCORD_APPROVER_ROLE_ID", "123")
    assert Settings.from_env().approver_role_id == "123"
    monkeypatch.setenv("DISCORD_APPROVER_ROLE_ID", "")
    assert Settings.from_env().approver_role_id is None


def test_role_id_rejects_unicode_digits(monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "m")
    monkeypatch.setenv("DISCORD_APPROVER_ROLE_ID", "²")
    with pytest.raises(ValueError, match="DISCORD_APPROVER_ROLE_ID"):
        Settings.from_env()
