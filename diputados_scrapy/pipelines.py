"""Scrapy pipelines for SQLite storage with deduplication."""

from __future__ import annotations

import re
import threading

from diputados_scrapy.db import get_connection, init_db, DB_PATH
from diputados_scrapy.items import (
    CurriculaItem,
    DiputadoItem,
    VotacionItem,
    VotoNominalItem,
)


_MEXICAN_ENTITIES = {
    "Aguascalientes",
    "Baja California",
    "Baja California Sur",
    "Campeche",
    "Chiapas",
    "Chihuahua",
    "Ciudad de México",
    "Coahuila",
    "Colima",
    "Durango",
    "México",
    "Guanajuato",
    "Guerrero",
    "Hidalgo",
    "Jalisco",
    "Michoacán",
    "Morelos",
    "Nayarit",
    "Nuevo León",
    "Oaxaca",
    "Puebla",
    "Querétaro",
    "Quintana Roo",
    "San Luis Potosí",
    "Sinaloa",
    "Sonora",
    "Tabasco",
    "Tamaulipas",
    "Tlaxcala",
    "Veracruz",
    "Yucatán",
    "Zacatecas",
}

_ENTITY_ALIASES = {
    "cdmx": "Ciudad de México",
    "ciudad de mexico": "Ciudad de México",
    "distrito federal": "Ciudad de México",
    "edomex": "México",
    "estado de mexico": "México",
    "mexico": "México",
    "michoacan": "Michoacán",
    "nuevo leon": "Nuevo León",
    "queretaro": "Querétaro",
    "san luis potosi": "San Luis Potosí",
    "yucatan": "Yucatán",
}

_LABEL_BLOCK_RE = re.compile(
    r"\||\b(entidad|distrito|circunscripci[oó]n|curul|suplente|tipo de elecci[oó]n)\s*:",
    re.IGNORECASE,
)
_HTML_OR_SCRIPT_RE = re.compile(r"<[^>]+>|\b(?:https?://|www\.|javascript:)\b", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"^(?:n/?a|na|no aplica|sin dato|sin datos|ninguno|ninguna|null|none|-+)$", re.IGNORECASE)
_SUPLENTE_TERRITORIAL_RE = re.compile(r"\b(?:distrito|circ\.?|circunscripci[oó]n|entidad|curul)\b", re.IGNORECASE)
_SUPLENTE_NAME_RE = re.compile(r"^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ.\- ]+$")
_CURUL_TERRITORIAL_RE = re.compile(
    r"\b(?:distrito|dist\.?|circ\.?|circunscripci[oó]n|entidad|oficina)\b",
    re.IGNORECASE,
)


class DiputadosSQLitePipeline:
    """Pipeline to store scraped items into SQLite with upserts and batching.

    Thread-safe: uses a lock to serialize writes since Scrapy processes
    items concurrently and SQLite doesn't support parallel writes.
    """

    def __init__(self) -> None:
        self.conn: object = None  # sqlite3.Connection
        self._buffer_count: int = 0
        self._batch_size: int = 100
        self._lock = threading.Lock()

    def open_spider(self, spider: object) -> None:
        """Initialize DB connection and schema when spider opens."""
        # Allow DB_PATH override via scrapy settings
        db_path = getattr(spider, "settings", None)
        if db_path:
            db_path = db_path.get("DB_PATH", DB_PATH)
        else:
            db_path = DB_PATH
        init_db(db_path)
        self.conn = get_connection(db_path)

    def _flush_buffer(self) -> None:
        """Commit pending buffered writes and reset counter."""
        self.conn.commit()
        self._buffer_count = 0

    def close_spider(self, spider: object) -> None:
        """Flush remaining buffer and close DB connection."""
        if self.conn:
            if self._buffer_count > 0:
                self._flush_buffer()
            self.conn.close()

    def process_item(self, item: object, spider: object) -> object:
        """Route item to appropriate handler based on type."""
        with self._lock:
            if isinstance(item, VotacionItem):
                self._upsert_votacion(item)
            elif isinstance(item, VotoNominalItem):
                self._insert_voto_nominal(item)
            elif isinstance(item, DiputadoItem):
                self._upsert_diputado(item)
            elif isinstance(item, CurriculaItem):
                self._update_curricula(item)
        return item

    def _upsert_votacion(self, item: VotacionItem) -> None:
        """INSERT OR REPLACE a votación."""
        self.conn.execute(
            """
            INSERT OR REPLACE INTO votaciones (id, legislatura, tema, fecha, url)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                item["id"],
                item["legislatura"],
                item["tema"],
                item["fecha"],
                item["url"],
            ),
        )
        self._buffer_count += 1
        if self._buffer_count >= self._batch_size:
            self._flush_buffer()

    def _insert_voto_nominal(self, item: VotoNominalItem) -> None:
        """INSERT OR REPLACE a voto nominal (dedup by UNIQUE constraint)."""
        self.conn.execute(
            """
            INSERT OR REPLACE INTO votos_nominales (votacion_id, legislatura, iddipt, nombre, partido, voto)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                item["votacion_id"],
                item["legislatura"],
                item["iddipt"],
                item["nombre"],
                item["partido"],
                item["voto"],
            ),
        )
        self._buffer_count += 1
        if self._buffer_count >= self._batch_size:
            self._flush_buffer()

    def _upsert_diputado(self, item: DiputadoItem) -> None:
        """Upsert base diputado data without deleting enriched fields."""
        self.conn.execute(
            """
            INSERT INTO diputados (iddipt, nombre, partido, legislatura, url)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(iddipt, legislatura) DO UPDATE SET
                nombre=excluded.nombre,
                partido=excluded.partido,
                url=excluded.url
            """,
            (
                item["iddipt"],
                item["nombre"],
                item["partido"],
                item["legislatura"],
                item["url"],
            ),
        )
        self._buffer_count += 1
        if self._buffer_count >= self._batch_size:
            self._flush_buffer()

    def _update_curricula(self, item: CurriculaItem) -> None:
        """Merge curricula data field-by-field without degrading valid values."""
        self.conn.execute(
            """
            INSERT INTO diputados
                (iddipt, nombre, legislatura, tipo_eleccion, entidad, distrito, curul, suplente)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(iddipt, legislatura) DO UPDATE SET
                tipo_eleccion=COALESCE(excluded.tipo_eleccion, diputados.tipo_eleccion),
                entidad=COALESCE(excluded.entidad, diputados.entidad),
                distrito=COALESCE(excluded.distrito, diputados.distrito),
                curul=COALESCE(excluded.curul, diputados.curul),
                suplente=COALESCE(excluded.suplente, diputados.suplente)
            """,
            (
                item["iddipt"],
                "",
                item["legislatura"],
                _clean_text(item.get("tipo_eleccion")),
                _valid_entidad(item.get("entidad")),
                _valid_distrito(item.get("distrito")),
                _valid_curul(item.get("curul")),
                _valid_suplente(item.get("suplente")),
            ),
        )
        self._buffer_count += 1
        if self._buffer_count >= self._batch_size:
            self._flush_buffer()


def _clean_text(value: object) -> str | None:
    """Return stripped text or None for empty/non-string nulls."""
    if value is None:
        return None
    cleaned = str(value).replace("\xa0", " ").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned or None


def _catalog_key(value: str) -> str:
    """Lowercase key with common accent folds for catalog lookup."""
    return (
        value.lower()
        .replace("á", "a")
        .replace("é", "e")
        .replace("í", "i")
        .replace("ó", "o")
        .replace("ú", "u")
        .replace("ü", "u")
    )


def _valid_entidad(value: object) -> str | None:
    """Accept only canonical Mexican federal entities or known aliases."""
    cleaned = _clean_text(value)
    if not cleaned or _LABEL_BLOCK_RE.search(cleaned):
        return None
    if cleaned in _MEXICAN_ENTITIES:
        return cleaned
    return _ENTITY_ALIASES.get(_catalog_key(cleaned))


def _valid_distrito(value: object) -> str | None:
    """Accept district numbers and the project's 'Circ. N' convention only."""
    cleaned = _clean_text(value)
    if not cleaned:
        return None
    match = re.fullmatch(r"(?:circ\.?|circunscripci[oó]n)\s*(\d{1,2})", cleaned, flags=re.IGNORECASE)
    if match:
        return f"Circ. {match.group(1)}"
    if _LABEL_BLOCK_RE.search(cleaned):
        return None
    if re.fullmatch(r"\d{1,2}", cleaned):
        return cleaned
    return None


def _valid_plain_field(value: object) -> str | None:
    """Accept non-empty single-field values; reject labelled/text blocks."""
    cleaned = _clean_text(value)
    if not cleaned or _LABEL_BLOCK_RE.search(cleaned):
        return None
    return cleaned


def _valid_curul(value: object) -> str | None:
    """Accept only numeric curules and legitimate ``C-###`` seat codes."""
    cleaned = _clean_text(value)
    if not cleaned or _HTML_OR_SCRIPT_RE.search(cleaned):
        return None
    if _PLACEHOLDER_RE.fullmatch(cleaned):
        return None
    if _CURUL_TERRITORIAL_RE.search(cleaned):
        return None
    catalog_text = _catalog_key(cleaned)
    if any(re.search(rf"\b{re.escape(_catalog_key(entity))}\b", catalog_text) for entity in _MEXICAN_ENTITIES):
        return None

    c_code_match = re.fullmatch(r"c\s*-\s*(\d{1,3})", cleaned, flags=re.IGNORECASE)
    if c_code_match:
        seat = int(c_code_match.group(1))
        if not 1 <= seat <= 500:
            return None
        return f"C-{seat}"

    match = re.fullmatch(r"\d{1,3}", cleaned)
    if not match:
        match = re.fullmatch(r"curul\s*:?\s*(\d{1,3})", cleaned, flags=re.IGNORECASE)
    if not match:
        return None
    seat = int(match.group(1) if match.lastindex else match.group())
    if not 1 <= seat <= 500:
        return None
    return cleaned


def _valid_suplente(value: object) -> str | None:
    """Accept reasonable human names; reject placeholders, territory, HTML/URL/JS."""
    cleaned = _clean_text(value)
    if not cleaned or _LABEL_BLOCK_RE.search(cleaned) or _HTML_OR_SCRIPT_RE.search(cleaned):
        return None
    if _PLACEHOLDER_RE.fullmatch(cleaned):
        return None
    if cleaned.isdigit() or any(char.isdigit() for char in cleaned):
        return None
    if _SUPLENTE_TERRITORIAL_RE.search(cleaned):
        return None
    if not re.search(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", cleaned):
        return None
    if not _SUPLENTE_NAME_RE.fullmatch(cleaned):
        return None
    return cleaned
