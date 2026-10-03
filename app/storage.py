"""Where local-mode holdings live on disk. UI-independent: no Streamlit import."""

from pathlib import Path

from sqlalchemy import Engine, create_engine

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "portfolio.db"


def sqlite_engine(db_path: Path = DEFAULT_DB_PATH) -> Engine:
    """Engine for the local database file, creating its folder when needed."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return create_engine(f"sqlite:///{db_path.as_posix()}")
