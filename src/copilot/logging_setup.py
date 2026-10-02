"""Logging setup for the core package. Never log secrets (API keys, passcodes)."""

import logging

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def configure_logging(level: int | str = logging.INFO) -> logging.Logger:
    """Configure the `copilot` logger once and return it. Safe to call repeatedly."""
    logger = logging.getLogger("copilot")
    logger.setLevel(level)
    if not any(getattr(h, "_copilot_handler", False) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(_LOG_FORMAT))
        handler._copilot_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)
        logger.propagate = False
    return logger
