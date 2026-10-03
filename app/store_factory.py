"""Choose the holdings store for the current app mode. UI layer only."""

from pathlib import Path

from copilot.config import Settings
from copilot.db.protocol import HoldingsStore
from copilot.db.repository import HoldingsRepository
from copilot.db.schema import create_sqlite_engine
from copilot.db.session_store import SessionHoldingsStore

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "portfolio.db"


def create_store(settings: Settings, db_path: Path | None = None) -> HoldingsStore:
    """Demo mode keeps holdings in memory for one session; local mode persists to SQLite."""
    if settings.app_mode == "demo":
        return SessionHoldingsStore()
    return HoldingsRepository(create_sqlite_engine(db_path or DEFAULT_DB_PATH))
