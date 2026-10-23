"""The Anthropic client for the agent loop, built from `Settings` (never from the environment or
the app's secrets directly)."""

import anthropic

from copilot.config import Settings


def make_client(settings: Settings) -> anthropic.Anthropic:
    """A client using the settings' API key; raises `MissingApiKeyError` without one."""
    return anthropic.Anthropic(api_key=settings.require_anthropic_api_key())
