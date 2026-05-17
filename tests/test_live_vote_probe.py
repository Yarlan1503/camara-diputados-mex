"""Offline interface tests for the live vote quality probe.

Live execution is intentionally not triggered by default. To run a real probe,
invoke the script manually with a temporary DB path; do not point it at
``diputados.db``.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import pytest


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "live_vote_probe.py"


@pytest.fixture(scope="module")
def live_vote_probe():
    spec = importlib.util.spec_from_file_location("live_vote_probe", SCRIPT_PATH)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["live_vote_probe"] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_live_vote_probe_cli_requires_explicit_db_and_report(live_vote_probe):
    with pytest.raises(SystemExit):
        live_vote_probe.parse_args(["--seed", "123", "--n", "7"])


def test_default_pytest_configuration_excludes_live_marker(pytestconfig):
    assert pytestconfig.option.markexpr == "not live"


def test_live_vote_probe_refuses_production_named_db(live_vote_probe, tmp_path):
    with pytest.raises(live_vote_probe.ProbeError):
        live_vote_probe._safe_db_path(tmp_path / "diputados.db")


def test_live_vote_probe_crawl_helper_reuses_db_safety_guard(live_vote_probe, tmp_path):
    with pytest.raises(live_vote_probe.ProbeError):
        live_vote_probe.crawl_selected(tmp_path / "diputados.db", [])


def test_live_vote_probe_db_guard_does_not_create_parent_unless_requested(live_vote_probe, tmp_path):
    db_path = tmp_path / "missing" / "probe.sqlite"

    assert live_vote_probe._safe_db_path(db_path) == db_path.resolve()
    assert not db_path.parent.exists()

    assert live_vote_probe._safe_db_path(db_path, create_parent=True) == db_path.resolve()
    assert db_path.parent.exists()


def test_live_vote_probe_readonly_connection_rejects_writes(live_vote_probe, tmp_path):
    db_path = tmp_path / "probe.sqlite"
    writable = sqlite3.connect(db_path)
    try:
        writable.execute("CREATE TABLE votaciones (id INTEGER, legislatura INTEGER, tema TEXT, fecha TEXT, url TEXT)")
        writable.execute("CREATE TABLE votos_nominales (legislatura INTEGER, votacion_id INTEGER, iddipt INTEGER, partido TEXT)")
        writable.commit()
    finally:
        writable.close()

    readonly = live_vote_probe.open_readonly_connection(db_path)
    try:
        with pytest.raises(sqlite3.OperationalError):
            readonly.execute("CREATE TABLE should_fail (id INTEGER)")
    finally:
        readonly.close()


def test_live_vote_probe_sampling_is_reproducible(live_vote_probe):
    universe = [
        live_vote_probe.VoteTarget(
            legislatura=66,
            legislatura_roman="LXVI",
            periodo_id=1,
            votacion_id=i,
            listado_url=f"https://example.test/list?pert=1&n={i}",
            agregado_url=f"https://example.test/vote?votaciont={i}",
        )
        for i in range(20)
    ]
    first = live_vote_probe.select_targets(universe, seed=42, n=7)
    second = live_vote_probe.select_targets(universe, seed=42, n=7)
    assert first == second
    assert [target.votacion_id for target in first] == [target.votacion_id for target in second]


def test_live_vote_probe_target_only_report_and_json_are_reproducible(live_vote_probe, tmp_path):
    targets = [
        live_vote_probe.VoteTarget(
            legislatura=66,
            legislatura_roman="LXVI",
            periodo_id=1,
            votacion_id=123,
            listado_url="https://example.test/list?pert=1",
            agregado_url="https://example.test/vote?votaciont=123",
        )
    ]
    db_path = tmp_path / "probe.sqlite"
    report_path = tmp_path / "report.json"

    first = live_vote_probe.build_target_only_report(db_path, targets, seed=42, n=1)
    second = live_vote_probe.build_target_only_report(db_path, targets, seed=42, n=1)

    assert first == second
    assert "generated_at" not in first
    assert first["schema_version"] == live_vote_probe.REPORT_SCHEMA_VERSION

    live_vote_probe.write_report(report_path, first)
    first_json = report_path.read_text(encoding="utf-8")
    live_vote_probe.write_report(report_path, second)
    second_json = report_path.read_text(encoding="utf-8")

    assert first_json == second_json
    assert json.loads(first_json) == first


def test_live_vote_probe_no_crawl_writes_only_explicit_report(live_vote_probe, tmp_path, monkeypatch):
    target = live_vote_probe.VoteTarget(
        legislatura=66,
        legislatura_roman="LXVI",
        periodo_id=1,
        votacion_id=123,
        listado_url="https://example.test/list?pert=1",
        agregado_url="https://example.test/vote?votaciont=123",
    )
    db_path = tmp_path / "db-parent-not-created" / "probe.sqlite"
    report_path = tmp_path / "reports" / "target-only.json"

    def fail_fetch(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("network fetch must be mocked out in offline tests")

    def fail_crawl(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("--no-crawl must not call crawl_selected")

    monkeypatch.setattr(live_vote_probe, "_fetch_text", fail_fetch)
    monkeypatch.setattr(live_vote_probe, "discover_universe", lambda timeout=30.0: [target])
    monkeypatch.setattr(live_vote_probe, "crawl_selected", fail_crawl)

    status = live_vote_probe.main(
        [
            "--seed",
            "42",
            "--n",
            "1",
            "--db",
            str(db_path),
            "--report",
            str(report_path),
            "--no-crawl",
        ]
    )

    assert status == 0
    assert report_path.exists()
    assert not db_path.exists()
    assert not db_path.parent.exists()
    assert json.loads(report_path.read_text(encoding="utf-8"))["selected_targets"] == [live_vote_probe.asdict(target)]


@pytest.mark.live
@pytest.mark.skip(reason="Live network probe is opt-in; run scripts/live_vote_probe.py manually.")
def test_live_vote_probe_marker_documentation():
    """Marker placeholder prevents accidental network execution in pytest."""
