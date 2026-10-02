"""Build copilot Settings from st.secrets (cloud) or .env (local). UI layer only."""

import os
from collections.abc import Mapping
from pathlib import Path

import streamlit as st
from dotenv import dotenv_values

from copilot.config import Settings


def _read_secrets() -> dict[str, str]:
    """Top-level scalar entries of st.secrets; empty if no secrets file exists."""
    try:
        return {k: str(v) for k, v in st.secrets.items() if not isinstance(v, Mapping)}
    except FileNotFoundError:
        return {}


def build_settings(secrets: Mapping[str, str], dotenv: Mapping[str, str | None]) -> Settings:
    """Merge sources. Precedence: process env > secrets > .env.

    A blank value in any source means "unset" and falls through to the next source.
    """
    merged: dict[str, str] = {}
    for source in (dotenv, secrets):  # later sources override earlier ones
        merged.update({k.upper(): v for k, v in source.items() if v is not None and v.strip()})
    values = {k.lower(): v for k, v in merged.items() if not os.environ.get(k, "").strip()}
    return Settings(**values)


def load_settings(env_file: str | Path = ".env") -> Settings:
    return build_settings(_read_secrets(), dotenv_values(env_file))
