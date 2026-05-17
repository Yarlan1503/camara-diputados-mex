"""Offline tests for the read-only clean DB validator."""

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
    sys.modules["validate_clean_db"] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _create_db(path: Path, *, circunscripcion: bool = False) -> None:
    conn = sqlite3.connect(path)
    try:
        circ_column = ", circunscripcion TEXT" if circunscripcion else ""
        conn.executescript(
            f"""
            CREATE TABLE diputados (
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
                reelecto TEXT{circ_column},
                PRIMARY KEY (iddipt, legislatura)
            );
            CREATE TABLE votaciones (
                id INTEGER NOT NULL,
                legislatura INTEGER NOT NULL,
                periodo INTEGER,
                fecha TEXT,
                tema TEXT,
                url TEXT,
                PRIMARY KEY (id, legislatura)
            );
            CREATE TABLE votos_nominales (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                votacion_id INTEGER NOT NULL,
                legislatura INTEGER NOT NULL,
                iddipt INTEGER NOT NULL,
                nombre TEXT NOT NULL,
                partido TEXT NOT NULL,
                voto TEXT NOT NULL
            );
            CREATE TABLE comisiones (id INTEGER PRIMARY KEY, nombre TEXT);
            """
        )
        conn.executemany(
            """
            INSERT INTO diputados (legislatura, iddipt, nombre, entidad, distrito, curul)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (65, 330, "Diputada Jalisco", "Jalisco", "Circ. 1", "C-330"),
                (65, 356, "Diputada Coahuila", "Coahuila", "Circ. 2", "C-356"),
                (66, 349, "Diputada SLP", "San Luis Potosí", "Circ. 2", "C-349"),
                (66, 481, "Diputada Michoacán", "Michoacán", "Circ. 5", "C-481"),
                (65, 1, "Diputada Uno", "Jalisco", "1", "1"),
                (65, 2, "Diputado Dos", "Jalisco", "2", "2"),
            ],
        )
        conn.execute(
            """
            INSERT INTO votaciones (id, legislatura, periodo, fecha, tema, url)
            VALUES (194, 65, 1, '2025-01-01', 'Votación de prueba', 'https://example.test/vote')
            """
        )
        conn.executemany(
            """
            INSERT INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
            VALUES (194, 65, ?, ?, 'GP-A', 'A favor')
            """,
            [(1, "Diputada Uno"), (2, "Diputado Dos")],
        )
        conn.commit()
    finally:
        conn.close()


def _status_by_name(report: dict, name: str) -> str:
    return next(check["status"] for check in report["checks"] if check["name"] == name)


def test_validate_clean_db_passes_basic_tmp_db(validate_clean_db, tmp_path):
    db_path = tmp_path / "clean.sqlite"
    _create_db(db_path)

    report = validate_clean_db.validate_db(db_path)

    assert report["status"] == "PASS"
    assert report["summary"] == {"PASS": 6, "FAIL": 0}


def test_validate_clean_db_opens_target_read_only(validate_clean_db, tmp_path):
    db_path = tmp_path / "clean.sqlite"
    _create_db(db_path)

    conn = validate_clean_db.open_readonly_connection(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO comisiones (nombre) VALUES ('must fail')")
    finally:
        conn.close()


def test_validate_clean_db_fails_for_critical_deputy_mismatch(validate_clean_db, tmp_path):
    db_path = tmp_path / "bad-critical.sqlite"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE diputados SET entidad = 'Circunscripción 1' WHERE legislatura = 65 AND iddipt = 330")
        conn.commit()
    finally:
        conn.close()

    report = validate_clean_db.validate_db(db_path)

    assert report["status"] == "FAIL"
    assert _status_by_name(report, "critical_rp_deputies_entidad_distrito") == "FAIL"


def test_validate_clean_db_fails_for_forbidden_curul(validate_clean_db, tmp_path):
    db_path = tmp_path / "bad-curul.sqlite"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("UPDATE diputados SET curul = 'C-001' WHERE legislatura = 66 AND iddipt = 349")
        conn.commit()
    finally:
        conn.close()

    report = validate_clean_db.validate_db(db_path)

    assert report["status"] == "FAIL"
    assert _status_by_name(report, "curul_without_c_0xx") == "FAIL"


def test_validate_clean_db_fails_for_duplicate_nominal_vote_key(validate_clean_db, tmp_path):
    db_path = tmp_path / "bad-duplicates.sqlite"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
            VALUES (194, 65, 1, 'Diputada Uno Duplicada', 'GP-A', 'A favor')
            """
        )
        conn.commit()
    finally:
        conn.close()

    report = validate_clean_db.validate_db(db_path)
    nominal_check = next(check for check in report["checks"] if check["name"] == "votos_nominales_integrity")

    assert report["status"] == "FAIL"
    assert nominal_check["status"] == "FAIL"
    assert nominal_check["details"]["duplicate_vote_keys_count_sampled"] == 1


def test_validate_clean_db_fails_for_nominal_vote_without_votacion(validate_clean_db, tmp_path):
    db_path = tmp_path / "bad-orphan-votacion.sqlite"
    _create_db(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM votaciones WHERE id = 194 AND legislatura = 65")
        conn.commit()
    finally:
        conn.close()

    report = validate_clean_db.validate_db(db_path)
    nominal_check = next(check for check in report["checks"] if check["name"] == "votos_nominales_integrity")

    assert report["status"] == "FAIL"
    assert nominal_check["status"] == "FAIL"
    assert nominal_check["details"]["orphan_votaciones_count_sampled"] == 1


def test_validate_clean_db_fails_for_forbidden_circunscripcion_column(validate_clean_db, tmp_path):
    db_path = tmp_path / "bad-column.sqlite"
    _create_db(db_path, circunscripcion=True)

    report = validate_clean_db.validate_db(db_path)

    assert report["status"] == "FAIL"
    assert _status_by_name(report, "diputados_without_circunscripcion_column") == "FAIL"


def test_validate_clean_db_main_returns_nonzero_on_failure(validate_clean_db, tmp_path, capsys):
    db_path = tmp_path / "bad-cli.sqlite"
    _create_db(db_path, circunscripcion=True)

    status = validate_clean_db.main(["--db", str(db_path), "--format", "text"])

    assert status == 1
    assert "validate_clean_db: FAIL" in capsys.readouterr().out
