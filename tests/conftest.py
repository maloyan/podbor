"""Shared test settings."""
import pytest


@pytest.fixture(autouse=True)
def _no_ai_disclaimer(monkeypatch):
    """The first-answer disclaimer line is off in the older tests (they compare the answer text).
    tests/test_agent_wave4.py turns it on where it tests it. No Telegram notice in any test."""
    monkeypatch.setenv("AI_DISCLAIMER", "0")
    # wave 5 speed features (prefetch by code, fast paths with no model): off in the older scripted tests, whose
    # scripts start with the model's own first tool call; tests/test_agent_speed.py turns them on
    monkeypatch.setenv("PREFETCH", "0")
    monkeypatch.setenv("FAST_PATHS", "0")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_MANAGER_CHAT_ID", raising=False)
