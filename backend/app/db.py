from __future__ import annotations

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(f"sqlite:///{settings.db_path}", connect_args={"check_same_thread": False, "timeout": 30})


@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    from . import models  # noqa: F401

    Base.metadata.create_all(engine)
    added = _add_missing_columns()
    if ("grupos", "ignorar") in added:  # primera vez: el grupo P de CPCCS se ignora por defecto
        from sqlalchemy import text
        with engine.begin() as conn:
            conn.execute(text("UPDATE grupos SET ignorar = 1 WHERE codigo = 'P' AND dignidad_id IN "
                              "(SELECT id FROM dignidades WHERE codigo = 'CPCCS')"))


def _add_missing_columns() -> set:
    """Migración mínima: agrega columnas nuevas a una base existente (SQLite)."""
    from sqlalchemy import inspect, text

    insp = inspect(engine)
    added = set()
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {col.type.compile(engine.dialect)}'))
                    added.add((table.name, col.name))
    return added
