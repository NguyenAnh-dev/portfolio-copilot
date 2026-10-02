import logging

import pytest

from copilot.config import MissingApiKeyError, Settings
from copilot.logging_setup import configure_logging

ENV_NAMES = [
    "ANTHROPIC_API_KEY",
    "MODEL_NAME",
    "APP_MODE",
    "DEMO_PASSCODE",
    "MAX_QUESTIONS_PER_SESSION",
    "DAILY_QUESTION_BUDGET",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_defaults_without_env():
    s = Settings()
    assert s.anthropic_api_key is None
    assert s.model_name == "claude-haiku-4-5"
    assert s.app_mode == "local"
    assert s.max_questions_per_session == 20
    assert s.daily_question_budget == 200


def test_builds_from_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-123")
    monkeypatch.setenv("MODEL_NAME", "some-model")
    monkeypatch.setenv("APP_MODE", "demo")
    monkeypatch.setenv("DEMO_PASSCODE", "letmein")
    monkeypatch.setenv("MAX_QUESTIONS_PER_SESSION", "5")
    monkeypatch.setenv("DAILY_QUESTION_BUDGET", "50")
    s = Settings()
    assert s.require_anthropic_api_key() == "sk-test-123"
    assert s.model_name == "some-model"
    assert s.app_mode == "demo"
    assert s.demo_passcode.get_secret_value() == "letmein"
    assert s.max_questions_per_session == 5
    assert s.daily_question_budget == 50


def test_invalid_app_mode_rejected(monkeypatch):
    monkeypatch.setenv("APP_MODE", "production")
    with pytest.raises(ValueError):
        Settings()


def test_ai_path_errors_clearly_without_key():
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        Settings().require_anthropic_api_key()


def test_empty_key_counts_as_missing(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    with pytest.raises(MissingApiKeyError):
        Settings().require_anthropic_api_key()


def test_secrets_are_not_exposed_in_repr(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")
    monkeypatch.setenv("DEMO_PASSCODE", "pass-secret")
    text = repr(Settings()) + str(Settings())
    assert "sk-test-secret" not in text
    assert "pass-secret" not in text


def test_configure_logging_is_idempotent():
    logger = configure_logging(logging.DEBUG)
    n = len(logger.handlers)
    assert configure_logging(logging.WARNING) is logger
    assert len(logger.handlers) == n
    assert logger.level == logging.WARNING


@pytest.mark.parametrize("blank", ["", "   "])
def test_explicitly_empty_key_passed_directly_raises(blank):
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        Settings(anthropic_api_key=blank).require_anthropic_api_key()
