"""Application settings. Reads environment variables only; never imports streamlit."""

from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingApiKeyError(RuntimeError):
    """Raised when an AI feature is used without ANTHROPIC_API_KEY configured."""


class Settings(BaseSettings):
    """Core settings. The UI layer builds this object and passes it in."""

    model_config = SettingsConfigDict(
        case_sensitive=False,
        env_ignore_empty=True,  # `ANTHROPIC_API_KEY=` in .env.example means "unset"
        extra="ignore",
    )

    anthropic_api_key: SecretStr | None = None
    model_name: str = "claude-haiku-4-5"
    app_mode: Literal["local", "demo"] = "local"
    demo_passcode: SecretStr | None = None
    max_questions_per_session: int = 20
    daily_question_budget: int = 200

    def require_anthropic_api_key(self) -> str:
        """Return the API key for the AI path, or fail with a clear message."""
        key = self.anthropic_api_key.get_secret_value().strip() if self.anthropic_api_key else ""
        if not key:
            raise MissingApiKeyError(
                "ANTHROPIC_API_KEY is not set. Add it to .env (local) or the app secrets "
                "(cloud) to use the assistant. The dashboard works without it."
            )
        return key
