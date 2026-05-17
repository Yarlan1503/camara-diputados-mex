"""Offline tests for deriving vote counts from canonical nominal votes."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "validate_clean_db.py"


@pytest.fixture(scope="module")
def validate_clean_db():
    spec = importlib.util.spec_from_file_location("validate_clean_db", SCRIPT_PATH)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["validate_clean_db_nominal_counts"] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_derive_party_counts_reads_only_votos_nominales(validate_clean_db):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(
            """
            CREATE TABLE votos_nominales (
                votacion_id INTEGER,
                legislatura INTEGER,
                iddipt INTEGER,
                nombre TEXT,
                partido TEXT,
                voto TEXT
            );
            INSERT INTO votos_nominales VALUES (194, 65, 1, 'Diputada Uno', 'GP-A', 'A favor');
            INSERT INTO votos_nominales VALUES (194, 65, 2, 'Diputado Dos', 'GP-A', 'En Contra');
            INSERT INTO votos_nominales VALUES (194, 65, 3, 'Diputada Tres', 'GP-A', 'Sólo Asistencia');
            INSERT INTO votos_nominales VALUES (194, 65, 4, 'Diputado Cuatro', 'GP-B', 'Abstención');
            INSERT INTO votos_nominales VALUES (194, 65, 5, 'Diputada Cinco', 'GP-B', 'Ausente');
            """
        )
        before = conn.total_changes

        rows = validate_clean_db.derive_party_counts_from_nominales(conn, legislatura=65, votacion_ids=(194,))

        assert conn.total_changes == before
        assert rows == [
            {
                "votacion_id": 194,
                "legislatura": 65,
                "partido": "GP-A",
                "a_favor": 1,
                "en_contra": 1,
                "abstencion": 0,
                "solo_asistencia": 1,
                "ausente": 0,
                "total": 3,
            },
            {
                "votacion_id": 194,
                "legislatura": 65,
                "partido": "GP-B",
                "a_favor": 0,
                "en_contra": 0,
                "abstencion": 1,
                "solo_asistencia": 0,
                "ausente": 1,
                "total": 2,
            },
        ]
    finally:
        conn.close()


def test_derive_party_counts_does_not_require_legacy_aggregate_table(validate_clean_db):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(
            """
            CREATE TABLE votos_nominales (
                votacion_id INTEGER,
                legislatura INTEGER,
                iddipt INTEGER,
                nombre TEXT,
                partido TEXT,
                voto TEXT
            )
            """
        )
        conn.execute("INSERT INTO votos_nominales VALUES (1, 66, 10, 'Diputada', 'GP', 'A favor')")

        legacy_table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'conteos_partido'"
        ).fetchone()
        rows = validate_clean_db.derive_party_counts_from_nominales(conn)

        assert legacy_table is None
        assert rows[0]["partido"] == "GP"
        assert rows[0]["total"] == 1
    finally:
        conn.close()
