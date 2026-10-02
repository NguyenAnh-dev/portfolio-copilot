import pytest

import settings_loader
from copilot.config import MissingApiKeyError, Settings

ENV_NAMES = ["ANTHROPIC_API_KEY", "MODEL_NAME", "APP_MODE", "DEMO_PASSCODE"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_builds_from_dotenv_only():
    s = settings_loader.build_settings({}, {"ANTHROPIC_API_KEY": "sk-dotenv", "APP_MODE": "demo"})
    assert isinstance(s, Settings)
    assert s.require_anthropic_api_key() == "sk-dotenv"
    assert s.app_mode == "demo"


def test_secrets_override_dotenv():
    s = settings_loader.build_settings(
        {"MODEL_NAME": "from-secrets"}, {"MODEL_NAME": "from-dotenv"}
    )
    assert s.model_name == "from-secrets"


def test_process_env_overrides_secrets_and_dotenv(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "from-env")
    s = settings_loader.build_settings(
        {"MODEL_NAME": "from-secrets"}, {"MODEL_NAME": "from-dotenv"}
    )
    assert s.model_name == "from-env"


def test_blank_dotenv_value_means_unset():
    s = settings_loader.build_settings({}, {"ANTHROPIC_API_KEY": ""})
    assert s.anthropic_api_key is None


def test_load_settings_without_secrets_file_or_dotenv(tmp_path):
    # No .streamlit/secrets.toml exists in the repo and no .env at this path.
    s = settings_loader.load_settings(tmp_path / "missing.env")
    assert s.anthropic_api_key is None


def test_empty_process_env_falls_back_to_secrets(monkeypatch):
    monkeypatch.setenv("MODEL_NAME", "")
    s = settings_loader.build_settings(
        {"MODEL_NAME": "from-secrets"}, {"MODEL_NAME": "from-dotenv"}
    )
    assert s.model_name == "from-secrets"


def test_empty_process_env_falls_back_to_dotenv(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    s = settings_loader.build_settings({}, {"ANTHROPIC_API_KEY": "sk-dotenv"})
    assert s.require_anthropic_api_key() == "sk-dotenv"


def test_blank_secret_falls_back_to_dotenv():
    s = settings_loader.build_settings({"MODEL_NAME": ""}, {"MODEL_NAME": "from-dotenv"})
    assert s.model_name == "from-dotenv"


def test_populated_env_beats_blank_and_populated_lower_sources(monkeypatch):
    monkeypatch.setenv("APP_MODE", "demo")
    s = settings_loader.build_settings({"APP_MODE": ""}, {"APP_MODE": "local"})
    assert s.app_mode == "demo"


def test_explicitly_empty_api_key_raises(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    s = settings_loader.build_settings({"ANTHROPIC_API_KEY": ""}, {"ANTHROPIC_API_KEY": "  "})
    with pytest.raises(MissingApiKeyError, match="ANTHROPIC_API_KEY"):
        s.require_anthropic_api_key()
