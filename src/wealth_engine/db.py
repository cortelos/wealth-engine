"""Database engine, sessions and schema bootstrap."""

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from wealth_engine.config import PACKAGE_DIR, Settings


class Base(DeclarativeBase):
    """Base class for all ORM models."""


def make_engine(settings: Settings) -> Engine:
    """Create the SQLite engine, creating the data folder if needed."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(settings.database_url)

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_connection, _record):  # pragma: no cover - trivial
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    return engine


def _alembic_config(settings: Settings) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(PACKAGE_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    return cfg


def upgrade_pending(settings: Settings) -> bool:
    """True when an existing database is behind the app's schema (an upgrade will run)."""
    if not settings.db_path.exists():
        return False
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(_alembic_config(settings)).get_current_head()
    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
    finally:
        engine.dispose()
    return current is not None and current != head


def run_migrations(settings: Settings) -> None:
    """Bring the database schema up to date (creates the file on first run)."""
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    command.upgrade(_alembic_config(settings), "head")


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def database_ok(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
