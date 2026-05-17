"""SQLite database helper with schema management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "diputados.db"

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS votaciones (
    id INTEGER NOT NULL,
    legislatura INTEGER NOT NULL,
    tema TEXT,
    fecha TEXT,
    url TEXT NOT NULL,
    scraped_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    PRIMARY KEY (id, legislatura)
);

CREATE TABLE IF NOT EXISTS votos_nominales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    votacion_id INTEGER NOT NULL,
    legislatura INTEGER NOT NULL,
    iddipt INTEGER NOT NULL,
    nombre TEXT NOT NULL,
    partido TEXT NOT NULL,
    voto TEXT NOT NULL,
    UNIQUE(votacion_id, legislatura, iddipt)
);

CREATE TABLE IF NOT EXISTS diputados (
    iddipt INTEGER NOT NULL,
    nombre TEXT NOT NULL,
    partido TEXT,
    legislatura INTEGER NOT NULL,
    url TEXT,
    entidad TEXT,
    distrito TEXT,
    tipo_eleccion TEXT,
    curul TEXT,
    suplente TEXT,
    correo TEXT,
    en_licencia INTEGER DEFAULT 0,
    reelecto TEXT,
    PRIMARY KEY (iddipt, legislatura)
);

CREATE INDEX IF NOT EXISTS idx_votos_votacion_id ON votos_nominales(votacion_id);
CREATE INDEX IF NOT EXISTS idx_votos_iddipt ON votos_nominales(iddipt);
CREATE INDEX IF NOT EXISTS idx_diputados_legislatura ON diputados(legislatura);
"""


DIPUTADOS_INCREMENTAL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("entidad", "TEXT"),
    ("distrito", "TEXT"),
    ("tipo_eleccion", "TEXT"),
    ("curul", "TEXT"),
    ("suplente", "TEXT"),
    ("correo", "TEXT"),
    ("en_licencia", "INTEGER DEFAULT 0"),
    ("reelecto", "TEXT"),
)


def _add_missing_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    """Add missing columns from the current schema without rewriting data."""
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    for col_name, col_type in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}")
            existing.add(col_name)


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    """Get a SQLite connection with proper configuration."""
    path = Path(db_path) if db_path else DB_PATH
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.row_factory = sqlite3.Row
    return conn


def get_db_path() -> Path:
    """Resolve DB path — allows override via scrapy settings."""
    return DB_PATH


def migrate_add_entidad_distrito(db_path: Path | str | None = None) -> None:
    """Add entidad and distrito columns to diputados table (idempotent)."""
    conn = get_connection(db_path)
    try:
        _add_missing_columns(
            conn,
            "diputados",
            tuple(col for col in DIPUTADOS_INCREMENTAL_COLUMNS if col[0] in {"entidad", "distrito"}),
        )
        conn.commit()
    finally:
        conn.close()


def migrate_add_curricula_columns(db_path: Path | str | None = None) -> None:
    """Add curricula columns to diputados table (idempotent)."""
    conn = get_connection(db_path)
    try:
        _add_missing_columns(conn, "diputados", DIPUTADOS_INCREMENTAL_COLUMNS)
        conn.commit()
    finally:
        conn.close()


def init_db(db_path: Path | str | None = None) -> None:
    """Initialize database with schema."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        # Add current diputados columns if they don't exist (safe for existing DBs).
        _add_missing_columns(conn, "diputados", DIPUTADOS_INCREMENTAL_COLUMNS)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    print(f"Database initialized at {DB_PATH}")
