"""Offline tests for the SQLite schema and derived legislature config."""

from __future__ import annotations

import sqlite3

import pytest

from diputados_scrapy.config import get_legislatura, resolve_legislatura
from diputados_scrapy.db import get_connection, init_db
from diputados_scrapy.items import CurriculaItem, DiputadoItem
from diputados_scrapy.pipelines import DiputadosSQLitePipeline, _valid_curul


def _make_pipeline(conn):
    pipeline = DiputadosSQLitePipeline()
    pipeline.conn = conn
    return pipeline


def test_votaciones_composite_pk_allows_same_id_in_different_legislaturas(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            "INSERT INTO votaciones (id, legislatura, tema, fecha, url) VALUES (?, ?, ?, ?, ?)",
            (123, 60, "Tema LX", "2024-01-01", "https://example.test/lx"),
        )
        conn.execute(
            "INSERT INTO votaciones (id, legislatura, tema, fecha, url) VALUES (?, ?, ?, ?, ?)",
            (123, 66, "Tema LXVI", "2024-01-02", "https://example.test/lxvi"),
        )
        conn.commit()

        rows = conn.execute(
            "SELECT id, legislatura, tema FROM votaciones WHERE id = ? ORDER BY legislatura",
            (123,),
        ).fetchall()
    finally:
        conn.close()

    assert [(row["id"], row["legislatura"], row["tema"]) for row in rows] == [
        (123, 60, "Tema LX"),
        (123, 66, "Tema LXVI"),
    ]


def test_votos_nominales_unique_by_votacion_legislatura_iddipt(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        payload = (123, 66, 456, "Diputada Ejemplo", "GP", "A favor")
        conn.execute(
            """
            INSERT INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            payload,
        )

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                payload,
            )

        conn.execute(
            """
            INSERT INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (123, 60, 456, "Diputada Ejemplo", "GP", "A favor"),
        )
        conn.commit()

        count = conn.execute("SELECT COUNT(*) FROM votos_nominales WHERE votacion_id = 123 AND iddipt = 456").fetchone()[0]
    finally:
        conn.close()

    assert count == 2


def test_init_db_nominal_only_schema_does_not_create_conteos_partido(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name IN ('votos_nominales', 'conteos_partido')"
            )
        }
    finally:
        conn.close()

    assert tables == {"votos_nominales"}


def test_connection_applies_wal_busy_timeout_and_row_factory(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        conn.execute(
            "INSERT INTO votaciones (id, legislatura, tema, fecha, url) VALUES (?, ?, ?, ?, ?)",
            (1, 66, "Tema", "2024-01-01", "https://example.test"),
        )
        row = conn.execute("SELECT id, legislatura FROM votaciones WHERE id = ?", (1,)).fetchone()
    finally:
        conn.close()

    assert journal_mode == "wal"
    assert busy_timeout == 5000
    assert isinstance(row, sqlite3.Row)
    assert row["legislatura"] == 66


def test_init_db_migrates_existing_diputados_table_to_current_columns(tmp_path):
    db_path = tmp_path / "diputados_legacy.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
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
                PRIMARY KEY (iddipt, legislatura)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, tipo_eleccion, curul)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (1, "Diputada Legacy", "GP", 66, "https://example.test", "Jalisco", "14", "Mayoría Relativa", "081"),
        )
        conn.commit()
    finally:
        conn.close()

    init_db(db_path)
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        columns = {row["name"]: row for row in conn.execute("PRAGMA table_info(diputados)").fetchall()}
        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (1, 66)).fetchone()
    finally:
        conn.close()

    for column in ("suplente", "correo", "en_licencia", "reelecto"):
        assert column in columns
    assert columns["en_licencia"]["dflt_value"] == "0"
    assert row["nombre"] == "Diputada Legacy"
    assert row["entidad"] == "Jalisco"
    assert row["curul"] == "081"
    assert row["en_licencia"] == 0


def test_legislatura_config_derives_basic_lx_and_lxvi_urls():
    lx = get_legislatura(resolve_legislatura("LX"))
    lxvi = get_legislatura(resolve_legislatura("LXVI"))

    assert lx.num == 60
    assert lx.roman == "LX"
    assert lx.pattern == "subdomain"
    assert lx.base_url == "https://sitllx.diputados.gob.mx/"
    assert lx.periodos_index_url.endswith("votaciones_por_periodonp.php")
    assert lx.nominal_url.endswith("listados_votacionesnp.php")

    assert lxvi.num == 66
    assert lxvi.roman == "LXVI"
    assert lxvi.pattern == "path"
    assert lxvi.base_url == "https://sitl.diputados.gob.mx/LXVI_leg/"
    assert lxvi.periodos_index_url.endswith("votaciones_por_periodonplxvi.php")
    assert lxvi.nominal_url.endswith("listados_votacionesnplxvi.php")


def test_diputado_base_upsert_preserves_enriched_fields(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (456, "Nombre Anterior", "GP1", 66, "https://old.test", "Jalisco", "14", "081", "Suplente Uno"),
        )

        _make_pipeline(conn)._upsert_diputado(
            DiputadoItem(
                iddipt=456,
                nombre="Nombre Actualizado",
                partido="GP2",
                legislatura=66,
                url="https://new.test",
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (456, 66)).fetchone()
    finally:
        conn.close()

    assert row["nombre"] == "Nombre Actualizado"
    assert row["partido"] == "GP2"
    assert row["url"] == "https://new.test"
    assert row["entidad"] == "Jalisco"
    assert row["distrito"] == "14"
    assert row["curul"] == "081"
    assert row["suplente"] == "Suplente Uno"


@pytest.mark.parametrize(
    "bad_entidad,bad_distrito,bad_curul,bad_suplente",
    [
        (None, None, None, None),
        ("", "", "", ""),
        ("Entidad: Puebla | Distrito: 6 | Curul: 010 | Suplente: X", "Distrito: 6", "Distrito 6", "Suplente: X"),
        ("Atlántida", "Distrito sin número", "Entidad: Puebla | Curul: 010", "Distrito: 6 | Suplente: X"),
    ],
)
def test_curricula_merge_rejects_invalid_values_without_degrading_enriched_fields(
    tmp_path, bad_entidad, bad_distrito, bad_curul, bad_suplente
):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (789, "Diputada Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "081", "Suplente Uno"),
        )

        _make_pipeline(conn)._update_curricula(
            CurriculaItem(
                iddipt=789,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad=bad_entidad,
                distrito=bad_distrito,
                curul=bad_curul,
                suplente=bad_suplente,
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (789, 66)).fetchone()
    finally:
        conn.close()

    assert row["tipo_eleccion"] == "Mayoría Relativa"
    assert row["entidad"] == "Jalisco"
    assert row["distrito"] == "14"
    assert row["curul"] == "081"
    assert row["suplente"] == "Suplente Uno"


def test_curricula_merge_accepts_valid_enriched_values(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (321, "Diputado Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "081", "Suplente Uno"),
        )

        _make_pipeline(conn)._update_curricula(
            CurriculaItem(
                iddipt=321,
                legislatura=66,
                tipo_eleccion="Representación Proporcional",
                entidad="Ciudad de Mexico",
                distrito="Circunscripción 4",
                curul="Curul 222",
                suplente="Suplente Dos",
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (321, 66)).fetchone()
    finally:
        conn.close()

    assert row["tipo_eleccion"] == "Representación Proporcional"
    assert row["entidad"] == "Ciudad de México"
    assert row["distrito"] == "Circ. 4"
    assert row["curul"] == "Curul 222"
    assert row["suplente"] == "Suplente Dos"


def test_curricula_merge_mixed_valid_invalid_fields_updates_only_valid_values(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (987, "Diputada Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "081", "María Pérez"),
        )

        pipeline = _make_pipeline(conn)
        pipeline._update_curricula(
            CurriculaItem(
                iddipt=987,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad="Puebla",
                distrito="Distrito sin número",
                curul="222",
                suplente="Circunscripción 4",
            )
        )
        pipeline._update_curricula(
            CurriculaItem(
                iddipt=987,
                legislatura=66,
                tipo_eleccion="Representación Proporcional",
                entidad="Entidad: Puebla | Distrito: 6 | Curul: 010",
                distrito="Circunscripción 4",
                curul="000",
                suplente="Ma. José Álvarez-Pérez",
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (987, 66)).fetchone()
    finally:
        conn.close()

    assert row["tipo_eleccion"] == "Representación Proporcional"
    assert row["entidad"] == "Puebla"
    assert row["distrito"] == "Circ. 4"
    assert row["curul"] == "222"
    assert row["suplente"] == "Ma. José Álvarez-Pérez"


@pytest.mark.parametrize(
    ("raw_curul", "expected_curul"),
    [
        ("123", "123"),
        ("001", "001"),
        ("Curul 123", "Curul 123"),
        ("curul: 123", "curul: 123"),
        ("C-194", "C-194"),
        ("C-081", "C-81"),
        ("c-081", "C-81"),
        ("C - 081", "C-81"),
        ("c-349", "C-349"),
        ("C - 356", "C-356"),
    ],
)
def test_valid_curul_accepts_explicit_numeric_curul_forms(raw_curul, expected_curul):
    assert _valid_curul(raw_curul) == expected_curul


@pytest.mark.parametrize(
    "raw_curul",
    [
        "Distrito 6",
        "Dist. 6",
        "Circ. 2",
        "Circunscripción 2",
        "Entidad Puebla 6",
        "Puebla 6",
        "Oficina 210",
        "ABC123DEF",
        "C-000",
        "C-0",
        "C-501",
        "C-9999",
        "Distrito C-6",
        "Circ. C-2",
        "Curul C-222",
        "https://example.test/123",
        "<span>123</span>",
        "javascript:alert(123)",
        "texto 123",
    ],
)
def test_valid_curul_rejects_territorial_html_alphanumeric_and_unlabelled_text(raw_curul):
    assert _valid_curul(raw_curul) is None


@pytest.mark.parametrize(
    ("bad_curul", "bad_suplente"),
    [
        (None, None),
        ("", ""),
        ("Sin dato", "N/A"),
        ("C-000", "12345"),
        ("C-9999", "12345"),
        ("-12", "Distrito 6"),
        ("Curul: C-222", "Circunscripción 4"),
        ("Distrito 6", "Nombre 123"),
        ("Circ. 2", "Oficina 210"),
        ("Circunscripción 2", "Entidad Puebla"),
        ("Oficina 210", "Distrito Federal 6"),
        ("ABC123DEF", "Jalisco 6"),
        ("Sin número útil", "<script>alert(1)</script>"),
        ("https://example.test/C-081", "https://example.test/persona"),
    ],
)
def test_curricula_merge_rejects_semantically_invalid_curul_and_suplente(tmp_path, bad_curul, bad_suplente):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (988, "Diputada Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "081", "María Pérez"),
        )

        _make_pipeline(conn)._update_curricula(
            CurriculaItem(
                iddipt=988,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad="Puebla",
                distrito="15",
                curul=bad_curul,
                suplente=bad_suplente,
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (988, 66)).fetchone()
    finally:
        conn.close()

    assert row["entidad"] == "Puebla"
    assert row["distrito"] == "15"
    assert row["curul"] == "081"
    assert row["suplente"] == "María Pérez"


def test_curricula_merge_materializes_historical_curul_without_leading_zeroes(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (990, "Diputada Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "001", "María Pérez"),
        )

        _make_pipeline(conn)._update_curricula(
            CurriculaItem(
                iddipt=990,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad="Puebla",
                distrito="15",
                curul="C - 081",
                suplente="Suplente Dos",
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (990, 66)).fetchone()
    finally:
        conn.close()

    assert row["entidad"] == "Puebla"
    assert row["distrito"] == "15"
    assert row["curul"] == "C-81"
    assert row["suplente"] == "Suplente Dos"


def test_curricula_before_diputado_creates_partial_row_and_later_base_upsert_preserves_enrichment(tmp_path):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        pipeline = _make_pipeline(conn)
        pipeline._update_curricula(
            CurriculaItem(
                iddipt=989,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad="Jalisco",
                distrito="14",
                curul="001",
                suplente="María Pérez",
            )
        )
        pipeline._upsert_diputado(
            DiputadoItem(
                iddipt=989,
                nombre="Diputada Base",
                partido="GP",
                legislatura=66,
                url="https://example.test/base",
            )
        )
        conn.commit()

        row = conn.execute("SELECT * FROM diputados WHERE iddipt = ? AND legislatura = ?", (989, 66)).fetchone()
    finally:
        conn.close()

    assert row["nombre"] == "Diputada Base"
    assert row["partido"] == "GP"
    assert row["url"] == "https://example.test/base"
    assert row["tipo_eleccion"] == "Mayoría Relativa"
    assert row["entidad"] == "Jalisco"
    assert row["distrito"] == "14"
    assert row["curul"] == "001"
    assert row["suplente"] == "María Pérez"


@pytest.mark.parametrize(
    ("raw_entidad", "expected_entidad"),
    [
        ("México", "México"),
        ("Estado de México", "México"),
        ("Edomex", "México"),
        ("mexico", "México"),
    ],
)
def test_curricula_merge_normalizes_mexico_entity_aliases(tmp_path, raw_entidad, expected_entidad):
    db_path = tmp_path / "diputados_test.db"
    init_db(db_path)

    conn = get_connection(db_path)
    try:
        conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, partido, legislatura, url, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (654, "Diputada Ejemplo", "GP", 66, "https://example.test", "Jalisco", "14", "081", "Suplente Uno"),
        )

        _make_pipeline(conn)._update_curricula(
            CurriculaItem(
                iddipt=654,
                legislatura=66,
                tipo_eleccion="Mayoría Relativa",
                entidad=raw_entidad,
                distrito="15",
                curul="654",
                suplente="Suplente Dos",
            )
        )
        conn.commit()

        row = conn.execute("SELECT entidad FROM diputados WHERE iddipt = ? AND legislatura = ?", (654, 66)).fetchone()
    finally:
        conn.close()

    assert row["entidad"] == expected_entidad
