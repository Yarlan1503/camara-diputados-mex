"""Live quality probe for a small reproducible sample of Diputados votes.

This script is intentionally opt-in, bounded, and read-only except for explicit
outputs. It refuses to use the production ``diputados.db`` path, discovers the
voting universe first, samples with ``random.Random(seed)``, then either writes
a target-only report (``--no-crawl``) or crawls only the selected votes into the
user-provided temporary database before producing a JSON quality report. Report
generation opens SQLite databases with a read-only URI.

Example:
    uv run python scripts/live_vote_probe.py --seed 20260429 --n 7 \
        --db /tmp/diputados_vote_probe.db --report /tmp/vote_probe.json
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import scrapy
from bs4 import BeautifulSoup
from scrapy.crawler import CrawlerProcess

from diputados_scrapy.config import get_legislatura
from diputados_scrapy.db import DB_PATH, init_db
from diputados_scrapy.spiders.votaciones import VotacionesSpider, _RE_PERT, _RE_VOTACIONT

PRODUCTION_DB_NAME = "diputados.db"
REPORT_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class VoteTarget:
    """Traceable target selected for live crawling."""

    legislatura: int
    legislatura_roman: str
    periodo_id: int
    votacion_id: int
    listado_url: str
    agregado_url: str


class ProbeError(RuntimeError):
    """Raised when the live probe cannot safely continue."""


def _safe_db_path(raw_path: str | Path, *, create_parent: bool = False) -> Path:
    """Resolve and validate the user-supplied SQLite target path.

    Parent directories are created only when explicitly requested by the crawl
    path. Read-only and target-only modes must not create filesystem state for
    the DB argument.
    """
    db_path = Path(raw_path).expanduser().resolve()
    production_path = DB_PATH.resolve()
    if db_path == production_path or db_path.name == PRODUCTION_DB_NAME:
        raise ProbeError(
            "Refusing to use production-looking DB path. Pass a temporary/new "
            "database path that is not named diputados.db."
        )
    if create_parent:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    return db_path


def open_readonly_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing SQLite DB with an explicit read-only URI."""
    path = _safe_db_path(db_path, create_parent=False)
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.execute("PRAGMA busy_timeout=5000")
    conn.row_factory = sqlite3.Row
    return conn


def _extract_period_ids(html: str) -> list[int]:
    soup = BeautifulSoup(html, "html.parser")
    period_ids: set[int] = set()
    for link in soup.find_all("a", href=True):
        match = _RE_PERT.search(link["href"])
        if match:
            period_ids.add(int(match.group(1)))
    return sorted(period_ids)


def _extract_vote_ids(html: str) -> list[int]:
    soup = BeautifulSoup(html, "html.parser")
    vote_ids: set[int] = set()
    for link in soup.find_all("a", href=True):
        match = _RE_VOTACIONT.search(link["href"])
        if match:
            vote_ids.add(int(match.group(1)))
    return sorted(vote_ids)


def _fetch_text(url: str, timeout: float) -> str:
    """Fetch one discovery page with Scrapy's downloader unavailable."""
    from urllib.request import Request, urlopen

    request = Request(url, headers={"User-Agent": "Mozilla/5.0 live_vote_probe/1.0"})
    with urlopen(request, timeout=timeout) as response:  # noqa: S310 - live opt-in CLI
        charset = response.headers.get_content_charset() or "utf-8"
        return response.read().decode(charset, errors="replace")


def discover_universe(timeout: float = 30.0) -> list[VoteTarget]:
    """Discover vote IDs without crawling vote detail or nominal pages."""
    targets: list[VoteTarget] = []
    for leg_num in range(60, 67):
        leg = get_legislatura(leg_num)
        periods_html = _fetch_text(leg.periodos_index_url, timeout)
        for period_id in _extract_period_ids(periods_html):
            listado_url = f"{leg.votaciones_url}?pert={period_id}"
            votes_html = _fetch_text(listado_url, timeout)
            for vote_id in _extract_vote_ids(votes_html):
                targets.append(
                    VoteTarget(
                        legislatura=leg.num,
                        legislatura_roman=leg.roman,
                        periodo_id=period_id,
                        votacion_id=vote_id,
                        listado_url=listado_url,
                        agregado_url=f"{leg.agregado_url}?votaciont={vote_id}",
                    )
                )
    return targets


def select_targets(universe: list[VoteTarget], seed: int, n: int) -> list[VoteTarget]:
    """Select reproducible targets with explicit Random(seed)."""
    if n <= 0:
        raise ProbeError("--n must be positive")
    if len(universe) < n:
        raise ProbeError(f"Universe has only {len(universe)} votes; cannot sample {n}")
    return random.Random(seed).sample(universe, n)


class ProbeVotacionesSpider(VotacionesSpider):
    """Bounded spider that starts directly from selected aggregated vote URLs."""

    name = "votaciones_probe"

    def __init__(self, targets_json: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.targets = [VoteTarget(**item) for item in json.loads(targets_json)]

    def start_requests(self):  # type: ignore[override]
        for target in self.targets:
            leg = get_legislatura(target.legislatura)
            yield scrapy.Request(
                url=target.agregado_url,
                callback=self.parse_agregado,
                meta={
                    "leg": leg,
                    "vote_id": target.votacion_id,
                    "pert_id": target.periodo_id,
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )


def crawl_selected(db_path: Path, targets: list[VoteTarget]) -> None:
    """Run a bounded Scrapy process against selected vote IDs only."""
    db_path = _safe_db_path(db_path, create_parent=True)
    init_db(db_path)
    process = CrawlerProcess(
        settings={
            "BOT_NAME": "diputados_probe",
            "SPIDER_MODULES": ["diputados_scrapy.spiders"],
            "NEWSPIDER_MODULE": "diputados_scrapy.spiders",
            "ITEM_PIPELINES": {"diputados_scrapy.pipelines.DiputadosSQLitePipeline": 300},
            "DOWNLOAD_HANDLERS": {
                "http": "scrapy_impersonate.ImpersonateDownloadHandler",
                "https": "scrapy_impersonate.ImpersonateDownloadHandler",
            },
            "TWISTED_REACTOR": "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
            "DB_PATH": str(db_path),
            "LOG_LEVEL": "INFO",
            "ROBOTSTXT_OBEY": False,
            "CONCURRENT_REQUESTS": 4,
            "DOWNLOAD_DELAY": 0.25,
            "RETRY_TIMES": 2,
        }
    )
    process.crawl(ProbeVotacionesSpider, targets_json=json.dumps([asdict(t) for t in targets]))
    process.start()


def _status(checks: list[dict[str, Any]]) -> str:
    if any(check["status"] == "FAIL" for check in checks):
        return "FAIL"
    if any(check["status"] == "WARN" for check in checks):
        return "WARN"
    return "PASS"


def _check(name: str, ok: bool, fail_message: str, warn: bool = False) -> dict[str, Any]:
    return {
        "name": name,
        "status": "PASS" if ok else ("WARN" if warn else "FAIL"),
        "message": "ok" if ok else fail_message,
    }


def derive_party_counts_from_nominales(conn: sqlite3.Connection, target: VoteTarget) -> list[dict[str, Any]]:
    """Derive party counts from canonical nominal votes at query time only."""
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT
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
            WHERE legislatura=? AND votacion_id=?
            GROUP BY partido
            ORDER BY partido
            """,
            (target.legislatura, target.votacion_id),
        )
    ]


def evaluate_vote(conn: sqlite3.Connection, target: VoteTarget) -> dict[str, Any]:
    """Evaluate minimum quality checks for one selected vote."""
    vote = conn.execute(
        "SELECT * FROM votaciones WHERE legislatura=? AND id=?",
        (target.legislatura, target.votacion_id),
    ).fetchone()
    nominal = conn.execute(
        "SELECT * FROM votos_nominales WHERE legislatura=? AND votacion_id=?",
        (target.legislatura, target.votacion_id),
    ).fetchall()
    duplicates = conn.execute(
        """
        SELECT legislatura, votacion_id, iddipt, COUNT(*) AS n
        FROM votos_nominales
        WHERE legislatura=? AND votacion_id=?
        GROUP BY legislatura, votacion_id, iddipt HAVING COUNT(*) > 1
        """,
        (target.legislatura, target.votacion_id),
    ).fetchall()

    counts = derive_party_counts_from_nominales(conn, target)
    total_aggregated = sum(int(row["total"] or 0) for row in counts)
    nominal_count = len(nominal)
    aggregate_parties = {str(row["partido"]).strip().upper() for row in counts if row["partido"]}
    nominal_parties = {str(row["partido"]).strip().upper() for row in nominal if row["partido"]}
    unexpected_nominal_parties = sorted(nominal_parties - aggregate_parties)

    checks = [
        _check("votacion_row_present", vote is not None, "votacion row missing"),
        _check(
            "tema_fecha_no_vacios",
            bool(vote and str(vote["tema"] or "").strip() and str(vote["fecha"] or "").strip()),
            "tema or fecha empty",
        ),
        _check("conteos_derivados_nominales_presentes", len(counts) > 0, "no derived nominal party counts"),
        _check("votos_nominales_gt_0", nominal_count > 0, "no nominal votes"),
        _check(
            "suma_nominal_compatible_con_derivados",
            nominal_count == total_aggregated,
            f"nominal={nominal_count}, aggregated_total={total_aggregated}",
        ),
        _check("sin_duplicados_leg_vot_iddipt", len(duplicates) == 0, f"duplicates={len(duplicates)}"),
        _check(
            "partidos_nominales_en_derivados",
            not unexpected_nominal_parties,
            f"unexpected nominal parties={unexpected_nominal_parties}",
        ),
        _check(
            "metadata_legislatura_periodo_consistente",
            bool(vote and vote["legislatura"] == target.legislatura and target.periodo_id > 0),
            "legislatura or periodo mismatch",
        ),
    ]
    return {
        "target": asdict(target),
        "status": _status(checks),
        "checks": checks,
        "observed": {
            "tema": vote["tema"] if vote else None,
            "fecha": vote["fecha"] if vote else None,
            "url": vote["url"] if vote else target.agregado_url,
            "derived_party_count_rows": len(counts),
            "derived_party_count_total": total_aggregated,
            "nominal_votes": nominal_count,
            "duplicate_keys": len(duplicates),
            "derived_party_count_parties": sorted(aggregate_parties),
            "nominal_parties": sorted(nominal_parties),
            "derived_party_counts_source": "votos_nominales runtime SELECT (not persisted)",
        },
    }


def build_report(db_path: Path, targets: list[VoteTarget], seed: int, n: int) -> dict[str, Any]:
    """Build the probe JSON report from the controlled DB in read-only mode."""
    conn = open_readonly_connection(db_path)
    try:
        votes = [evaluate_vote(conn, target) for target in targets]
    finally:
        conn.close()
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "seed": seed,
        "n": n,
        "db": str(db_path),
        "summary": {
            status: sum(1 for vote in votes if vote["status"] == status)
            for status in ("PASS", "WARN", "FAIL")
        },
        "votes": votes,
    }


def build_target_only_report(db_path: Path, targets: list[VoteTarget], seed: int, n: int) -> dict[str, Any]:
    """Build a deterministic target-only report when --no-crawl is requested."""
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "seed": seed,
        "n": n,
        "db": str(db_path),
        "summary": {"PASS": 0, "WARN": 0, "FAIL": 0},
        "selected_targets": [asdict(target) for target in targets],
        "note": "--no-crawl used; quality checks were not evaluated.",
    }


def write_report(path: str | Path, report: dict[str, Any]) -> Path:
    report_path = Path(path).expanduser().resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report_path


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, type=int, help="Seed for random.Random(seed)")
    parser.add_argument("--n", default=7, type=int, help="Number of votes to sample (default: 7)")
    parser.add_argument("--db", required=True, help="Temporary/new SQLite DB path; production diputados.db is refused")
    parser.add_argument("--report", required=True, help="JSON report output path")
    parser.add_argument("--timeout", default=30.0, type=float, help="Per-page discovery timeout in seconds")
    parser.add_argument(
        "--no-crawl",
        action="store_true",
        help="Discover/sample and write target-only report without crawling selected votes",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        db_path = _safe_db_path(args.db, create_parent=False)
        universe = discover_universe(timeout=args.timeout)
        targets = select_targets(universe, seed=args.seed, n=args.n)
        if args.no_crawl:
            report = build_target_only_report(db_path, targets, seed=args.seed, n=args.n)
        else:
            crawl_selected(db_path, targets)
            report = build_report(db_path, targets, seed=args.seed, n=args.n)
        report_path = write_report(args.report, report)
    except Exception as exc:  # pragma: no cover - CLI guardrail
        print(f"live_vote_probe failed: {exc}", file=sys.stderr)
        return 2

    print(f"Report written to {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
