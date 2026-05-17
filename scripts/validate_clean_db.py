"""Read-only validator for a cleaned Diputados SQLite database.

The helper is intended for offline preflight/post-recrawl checks. It never
initializes, migrates, or mutates the target DB: the SQLite handle is opened
through a URI with ``mode=ro`` and every validation uses SELECT/PRAGMA reads.

Example:
    uv run python scripts/validate_clean_db.py --db /tmp/clean.sqlite --format json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

REPORT_SCHEMA_VERSION = 2

REQUIRED_COLUMNS: dict[str, set[str]] = {
    "votaciones": {"id", "legislatura", "tema", "fecha", "url"},
    "votos_nominales": {"votacion_id", "legislatura", "iddipt", "nombre", "partido", "voto"},
    "diputados": {"iddipt", "legislatura", "nombre", "partido"},
}


@dataclass(frozen=True)
class CriticalDeputy:
    legislatura: int
    iddipt: int
    entidad: str
    distrito: str


CRITICAL_DEPUTIES: tuple[CriticalDeputy, ...] = (
    CriticalDeputy(65, 330, "Jalisco", "Circ. 1"),
    CriticalDeputy(65, 356, "Coahuila", "Circ. 2"),
    CriticalDeputy(66, 349, "San Luis Potosí", "Circ. 2"),
    CriticalDeputy(66, 481, "Michoacán", "Circ. 5"),
)


class ValidationError(RuntimeError):
    """Raised for unsafe or invalid validation setup."""


def open_readonly_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing SQLite DB using an explicit read-only URI."""
    path = Path(db_path).expanduser().resolve()
    if not path.exists():
        raise ValidationError(f"DB does not exist: {path}")
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _check(name: str, passed: bool, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "status": "PASS" if passed else "FAIL",
        "message": "ok" if passed else message,
        "details": details or {},
    }


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    return row is not None


def check_no_circunscripcion_column(conn: sqlite3.Connection) -> dict[str, Any]:
    columns = _table_columns(conn, "diputados")
    return _check(
        "diputados_without_circunscripcion_column",
        "circunscripcion" not in columns,
        "diputados table contains forbidden column circunscripcion",
        {"columns": sorted(columns)},
    )


def check_required_nominal_only_schema(conn: sqlite3.Connection) -> dict[str, Any]:
    """Validate the minimum nominal-only contract tables and columns."""
    missing_tables = [table for table in REQUIRED_COLUMNS if not _table_exists(conn, table)]
    missing_columns: dict[str, list[str]] = {}
    observed_columns: dict[str, list[str]] = {}
    for table, required in REQUIRED_COLUMNS.items():
        if table in missing_tables:
            continue
        columns = _table_columns(conn, table)
        observed_columns[table] = sorted(columns)
        missing = sorted(required - columns)
        if missing:
            missing_columns[table] = missing

    failed = bool(missing_tables or missing_columns)
    return _check(
        "nominal_only_required_schema",
        not failed,
        "missing required tables or columns for nominal-only contract",
        {
            "required_columns": {table: sorted(columns) for table, columns in REQUIRED_COLUMNS.items()},
            "observed_columns": observed_columns,
            "missing_tables": missing_tables,
            "missing_columns": missing_columns,
            "ignored_tables": ["conteos_partido"],
        },
    )


def check_minimum_nominal_only_rows(conn: sqlite3.Connection) -> dict[str, Any]:
    """Require non-empty canonical tables for a usable clean dataset."""
    counts = {
        table: int(conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"])
        for table in REQUIRED_COLUMNS
    }
    empty = sorted(table for table, count in counts.items() if count <= 0)
    return _check(
        "nominal_only_minimum_rows",
        not empty,
        f"canonical tables without rows: {empty}",
        {"table_counts": counts},
    )


def check_critical_deputies(conn: sqlite3.Connection) -> dict[str, Any]:
    failures: list[dict[str, Any]] = []
    observed: list[dict[str, Any]] = []
    for critical in CRITICAL_DEPUTIES:
        row = conn.execute(
            """
            SELECT legislatura, iddipt, entidad, distrito
            FROM diputados
            WHERE legislatura = ? AND iddipt = ?
            """,
            (critical.legislatura, critical.iddipt),
        ).fetchone()
        expected = asdict(critical)
        actual = dict(row) if row else None
        observed.append({"expected": expected, "actual": actual})
        if row is None or row["entidad"] != critical.entidad or row["distrito"] != critical.distrito:
            failures.append({"expected": expected, "actual": actual})

    return _check(
        "critical_rp_deputies_entidad_distrito",
        not failures,
        f"{len(failures)} critical deputies missing or mismatched",
        {"failures": failures, "observed": observed},
    )


def check_curul_without_c_zero(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = [
        dict(row)
        for row in conn.execute(
            """
            SELECT legislatura, iddipt, nombre, curul
            FROM diputados
            WHERE curul GLOB 'C-0[0-9][0-9]'
            ORDER BY legislatura, iddipt
            """
        )
    ]
    return _check(
        "curul_without_c_0xx",
        not rows,
        f"found {len(rows)} curul values with forbidden C-0## pattern",
        {"count": len(rows), "rows": rows[:50]},
    )


def derive_party_counts_from_nominales(
    conn: sqlite3.Connection,
    *,
    legislatura: int | None = None,
    votacion_ids: tuple[int, ...] | None = None,
) -> list[dict[str, Any]]:
    """Return runtime-only party counts derived from votos_nominales.

    This is intentionally a SELECT helper: it does not create or update any
    table and replaces any need to read persisted aggregate party counts.
    """
    where: list[str] = []
    params: list[Any] = []
    if legislatura is not None:
        where.append("legislatura = ?")
        params.append(legislatura)
    if votacion_ids:
        placeholders = ", ".join("?" for _ in votacion_ids)
        where.append(f"votacion_id IN ({placeholders})")
        params.extend(votacion_ids)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    return [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT
                votacion_id,
                legislatura,
                partido,
                SUM(CASE WHEN lower(voto) LIKE 'a favor%' THEN 1 ELSE 0 END) AS a_favor,
                SUM(CASE WHEN lower(voto) LIKE 'en contra%' THEN 1 ELSE 0 END) AS en_contra,
                SUM(CASE WHEN lower(voto) LIKE 'abstenci%' THEN 1 ELSE 0 END) AS abstencion,
                SUM(
                    CASE
                        WHEN lower(replace(replace(voto, 'Sólo', 'Solo'), 'sólo', 'solo')) LIKE 'solo asistencia%'
                        THEN 1 ELSE 0
                    END
                ) AS solo_asistencia,
                SUM(CASE WHEN lower(voto) LIKE 'ausente%' THEN 1 ELSE 0 END) AS ausente,
                COUNT(*) AS total
            FROM votos_nominales
            {where_sql}
            GROUP BY votacion_id, legislatura, partido
            ORDER BY legislatura, votacion_id, partido
            """,
            params,
        )
    ]


def check_nominal_integrity(conn: sqlite3.Connection) -> dict[str, Any]:
    """Validate nominal-only referential and key integrity."""
    duplicate_votes = [
        dict(row)
        for row in conn.execute(
            """
            SELECT legislatura, votacion_id, iddipt, COUNT(*) AS n
            FROM votos_nominales
            GROUP BY legislatura, votacion_id, iddipt
            HAVING COUNT(*) > 1
            ORDER BY legislatura, votacion_id, iddipt
            LIMIT 100
            """
        )
    ]
    orphan_votaciones = [
        dict(row)
        for row in conn.execute(
            """
            SELECT n.legislatura, n.votacion_id, COUNT(*) AS nominal_rows
            FROM votos_nominales n
            LEFT JOIN votaciones v
                ON v.legislatura = n.legislatura
                AND v.id = n.votacion_id
            WHERE v.id IS NULL
            GROUP BY n.legislatura, n.votacion_id
            ORDER BY n.legislatura, n.votacion_id
            LIMIT 100
            """
        )
    ]
    orphan_diputados = [
        dict(row)
        for row in conn.execute(
            """
            SELECT n.legislatura, n.iddipt, COUNT(*) AS nominal_rows
            FROM votos_nominales n
            LEFT JOIN diputados d
                ON d.legislatura = n.legislatura
                AND d.iddipt = n.iddipt
            WHERE d.iddipt IS NULL
            GROUP BY n.legislatura, n.iddipt
            ORDER BY n.legislatura, n.iddipt
            LIMIT 100
            """
        )
    ]
    votaciones_without_nominales = [
        dict(row)
        for row in conn.execute(
            """
            SELECT v.legislatura, v.id AS votacion_id, v.tema, v.fecha
            FROM votaciones v
            LEFT JOIN votos_nominales n
                ON n.legislatura = v.legislatura
                AND n.votacion_id = v.id
            GROUP BY v.legislatura, v.id
            HAVING COUNT(n.iddipt) = 0
            ORDER BY v.legislatura, v.id
            LIMIT 100
            """
        )
    ]

    failed = bool(duplicate_votes or orphan_votaciones or orphan_diputados or votaciones_without_nominales)
    derived_counts_sample = derive_party_counts_from_nominales(conn)[:20]
    return _check(
        "votos_nominales_integrity",
        not failed,
        "nominal votes have duplicate keys, orphans, or votaciones without nominal rows",
        {
            "duplicate_vote_keys_count_sampled": len(duplicate_votes),
            "duplicate_vote_keys": duplicate_votes,
            "orphan_votaciones_count_sampled": len(orphan_votaciones),
            "orphan_votaciones": orphan_votaciones,
            "orphan_diputados_count_sampled": len(orphan_diputados),
            "orphan_diputados": orphan_diputados,
            "votaciones_without_nominales_count_sampled": len(votaciones_without_nominales),
            "votaciones_without_nominales": votaciones_without_nominales,
            "derived_party_counts_source": "votos_nominales runtime SELECT (not persisted)",
            "derived_party_counts_sample": derived_counts_sample,
        },
    )


def validate_db(db_path: str | Path, *, only_lxv_194_201: bool = False) -> dict[str, Any]:
    """Return a JSON-serializable validation report without mutating the DB."""
    path = Path(db_path).expanduser().resolve()
    conn = open_readonly_connection(path)
    try:
        schema_check = check_required_nominal_only_schema(conn)
        if schema_check["status"] == "FAIL":
            checks = [schema_check]
        else:
            checks = [
                schema_check,
                check_minimum_nominal_only_rows(conn),
                check_no_circunscripcion_column(conn),
                check_critical_deputies(conn),
                check_curul_without_c_zero(conn),
                check_nominal_integrity(conn),
            ]
    finally:
        conn.close()

    status = "FAIL" if any(check["status"] == "FAIL" for check in checks) else "PASS"
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "status": status,
        "db": str(path),
        "read_only_contract": (
            "SQLite URI mode=ro; validator uses only PRAGMA/SELECT; "
            "conteos_partido is outside the nominal-only contract and is never read."
        ),
        "options": {"only_lxv_194_201": only_lxv_194_201},
        "summary": {
            "PASS": sum(1 for check in checks if check["status"] == "PASS"),
            "FAIL": sum(1 for check in checks if check["status"] == "FAIL"),
        },
        "checks": checks,
    }


def format_text(report: dict[str, Any]) -> str:
    lines = [f"validate_clean_db: {report['status']}", f"db: {report['db']}"]
    for check in report["checks"]:
        lines.append(f"- {check['status']} {check['name']}: {check['message']}")
        count = check.get("details", {}).get("count")
        if count is not None:
            lines.append(f"  count: {count}")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="Existing SQLite DB to validate in read-only mode")
    parser.add_argument("--format", choices=("json", "text"), default="json", help="Output format (default: json)")
    parser.add_argument(
        "--only-lxv-194-201",
        action="store_true",
        help="Deprecated compatibility flag; ignored under nominal-only validation",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = validate_db(args.db, only_lxv_194_201=args.only_lxv_194_201)
    except Exception as exc:  # pragma: no cover - CLI guardrail
        print(f"validate_clean_db failed: {exc}", file=sys.stderr)
        return 2

    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(format_text(report))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
