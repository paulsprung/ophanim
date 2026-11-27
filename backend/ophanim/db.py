"""SQLite-Anbindung (WAL). Zeitpunkte liegen überall als Unix-Sekunden (UTC) vor."""

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import JSON, create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


settings.ensure_dirs()
engine = create_engine(
    f"sqlite:///{(settings.data_dir / 'ophanim.db').as_posix()}",
    connect_args={"check_same_thread": False, "timeout": 15},
    pool_size=20,
    max_overflow=40,
)


@event.listens_for(engine, "connect")
def _pragmas(conn, _):
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA busy_timeout=15000")
    cur.close()


SessionLocal = sessionmaker(engine, expire_on_commit=False)


def now() -> float:
    return time.time()


def get_db() -> Iterator[Session]:
    with SessionLocal() as db:
        yield db


@contextmanager
def session() -> Iterator[Session]:
    """Sitzung für Hintergrunddienste, schreibt am Ende fest."""
    with SessionLocal() as db:
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise


def init_db() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(engine)
    # Neue Spalten aus späteren Versionen werden additiv ergänzt.
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(engine.dialect)}'
                arg = col.default.arg if col.default is not None else None
                if callable(arg):
                    try:
                        arg = arg(None)
                    except Exception:
                        arg = None
                if isinstance(col.type, JSON) and arg is not None:
                    arg = json.dumps(arg)
                if isinstance(arg, (bool, int, float)):
                    ddl += f" DEFAULT {float(arg) if isinstance(arg, float) else int(arg)}"
                elif isinstance(arg, str):
                    quoted = arg.replace("'", "''")
                    ddl += f" DEFAULT '{quoted}'"
                conn.execute(text(ddl))
