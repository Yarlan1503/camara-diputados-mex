"""Parsers for curricula pages of Mexican deputies across 4 HTML generations.

Strategy Pattern: each legislature generation has its own parser class that
extracts CurriculaData from raw HTML.  Use ``get_parser(legislatura_num)``
to obtain the correct parser instance.

Generations:
    Gen1  (LX-LXII,   60-62): HTML4 tables, Estilo67/textoNegro classes.
    Gen1v (LXIII,      63):    Same classes, pipe-separated fields.
    Gen2  (LXIV-LXV,   64-65): HTML4 tables, textocurri classes.
    Gen3  (LXVI,       66):    HTML5 + Bootstrap, semantic divs, NO tables.
"""

from __future__ import annotations

import re
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass

from bs4 import BeautifulSoup, Tag


# ---------------------------------------------------------------------------
# CurriculaData — structured output
# ---------------------------------------------------------------------------

@dataclass
class CurriculaData:
    """Structured data extracted from a deputy's curricula page."""

    tipo_eleccion: str | None  # "Mayoría Relativa" / "Representación Proporcional"
    entidad: str | None        # State name (e.g. "Tabasco")
    distrito: str | None       # District number or "Circ. N"
    curul: str | None          # Seat number (e.g. "C-081")
    suplente: str | None = None  # Institutional substitute deputy, when present


@dataclass
class TerritorialData:
    """Territorial representation extracted from official directory listings."""

    iddipt: int
    entidad: str | None
    distrito: str | None
    curul: str | None = None


# ---------------------------------------------------------------------------
# Shared normalisation helpers
# ---------------------------------------------------------------------------

def _normalize_tipo_eleccion(raw: str | None) -> str | None:
    """Normalise election type to canonical forms."""
    if not raw:
        return None
    t = raw.strip()
    # Typo fix: "Mayor a Relativa" → "Mayoría Relativa"
    if "Mayor a Relativa" in t:
        return "Mayoría Relativa"
    if "mayoría relativa" in t.lower() or "mayoria relativa" in t.lower():
        return "Mayoría Relativa"
    if "representación proporcional" in t.lower() or "representacion proporcional" in t.lower():
        return "Representación Proporcional"
    # Encoding roto: "Representaci n proporcional" (ó perdida)
    if "representaci" in t.lower() and "proporcional" in t.lower():
        return "Representación Proporcional"
    return t.strip() or None


def _clean_text(text: str | None) -> str | None:
    """Strip whitespace, return None for empty strings."""
    if not text:
        return None
    cleaned = text.strip()
    return cleaned if cleaned else None


_LABEL_RE = r"Entidad|Distrito|Circunscripci[oó]n|Circunscripci\s*n|Circunscripci.n|Curul|Suplente"
_LABELLED_VALUE_RE = re.compile(
    rf"(?P<label>{_LABEL_RE})\s*:?\s*(?P<value>.*?)(?=(?:\s*\|\s*)?(?:{_LABEL_RE})\s*:?|$)",
    re.IGNORECASE | re.DOTALL,
)


_ENTIDADES_CANONICAS = {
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
    "Guanajuato",
    "Guerrero",
    "Hidalgo",
    "Jalisco",
    "México",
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


def _fold_key(text: str) -> str:
    """Return accent/case-insensitive key for catalog comparisons."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_text.lower()).strip()


_ENTIDAD_ALIASES = {
    _fold_key(entidad): entidad for entidad in _ENTIDADES_CANONICAS
}
_ENTIDAD_ALIASES.update(
    {
        "cdmx": "Ciudad de México",
        "ciudad de mexico": "Ciudad de México",
        "distrito federal": "Ciudad de México",
        "df": "Ciudad de México",
        "estado de mexico": "México",
        "edomex": "México",
        "mexico": "México",
        "coahuila de zaragoza": "Coahuila",
        "michoacan de ocampo": "Michoacán",
        "nuevo leon": "Nuevo León",
        "queretaro de arteaga": "Querétaro",
        "veracruz de ignacio de la llave": "Veracruz",
    }
)


def _collapse_ws(text: str | None) -> str | None:
    """Collapse HTML whitespace while preserving label/value content."""
    if not text:
        return None
    return re.sub(r"\s+", " ", text.replace("\xa0", " ")).strip() or None


def _clean_label_value(value: str | None) -> str | None:
    """Clean a value captured after a known label."""
    cleaned = _collapse_ws(value)
    if not cleaned:
        return None
    cleaned = cleaned.strip(" |:-")
    return cleaned or None


def _normalize_entidad(raw: str | None) -> str | None:
    """Return a canonical federal entity, never free text or territorial metadata."""
    value = _clean_label_value(raw)
    if not value:
        return None

    # A valid entity is a short catalog value.  Reject labelled blocks, pipes,
    # HTML-collapsed paragraphs and other multi-field snippets before aliasing.
    if re.search(_LABEL_RE, value, flags=re.IGNORECASE):
        return None
    if "|" in value or len(value) > 40:
        return None

    lower = value.lower()
    if lower.startswith("circ") or "circunscrip" in lower:
        return None
    if lower.startswith(("distrito", "curul", "suplente")):
        return None

    alias = _ENTIDAD_ALIASES.get(_fold_key(value))
    if alias:
        return alias

    # Strip common decorations that appear in labels but keep catalog strictness.
    candidate = re.sub(r"\b(entidad federativa|estado)\b", "", value, flags=re.IGNORECASE).strip(" :-")
    return _ENTIDAD_ALIASES.get(_fold_key(candidate))


def _normalize_distrito(raw: str | None) -> str | None:
    """Clean district value without converting real districts to circunscriptions."""
    value = _clean_label_value(raw)
    if not value:
        return None
    if "circunscrip" in value.lower():
        return None
    m = re.search(r"\b(\d{1,2})\b", value)
    return m.group(1) if m else value


def _normalize_circunscripcion(raw: str | None) -> str | None:
    """Store circunscription in existing distrito field as 'Circ. N'."""
    value = _clean_label_value(raw)
    if not value:
        return None
    m = re.search(r"\b(\d{1,2})\b", value)
    return f"Circ. {m.group(1)}" if m else f"Circ. {value}"


def _parse_labelled_territorial_fields(text: str) -> tuple[str | None, str | None, str | None, str | None]:
    """Parse labelled Entidad/Distrito/Circunscripción/Curul/Suplente fields defensively.

    Circunscripción is intentionally mapped to the existing ``distrito`` field
    as ``Circ. N`` only when no real Distrito was found.  It is never stored in
    ``entidad``.
    """
    normalized = _collapse_ws(text)
    if not normalized:
        return None, None, None, None

    entidad = None
    distrito = None
    circunscripcion = None
    curul = None
    suplente = None

    for match in _LABELLED_VALUE_RE.finditer(normalized):
        label = match.group("label").lower()
        value = _clean_label_value(match.group("value"))
        if not value:
            continue
        if label.startswith("entidad"):
            entidad = _normalize_entidad(value) or entidad
        elif label.startswith("distrito"):
            distrito = _normalize_distrito(value) or distrito
        elif label.startswith("circunscripci"):
            circunscripcion = _normalize_circunscripcion(value) or circunscripcion
        elif label.startswith("curul"):
            curul = value
        elif label.startswith("suplente"):
            # Institutional field only: do not infer territorial representation
            # from a substitute's biographical origin.
            suplente = value

    if not distrito and circunscripcion:
        distrito = circunscripcion

    if not entidad and "|" in normalized:
        # Backwards-compatible legacy shape: "Jalisco | Distrito: 14 | Curul: C-081".
        # Keep this narrow and still run through _normalize_entidad so a bare
        # circunscription/district block cannot become entidad.
        first_segment = normalized.split("|", 1)[0]
        entidad = _normalize_entidad(first_segment)

    return entidad, distrito, curul, suplente


def _parse_labelled_territorial_fields_from_nodes(nodes: list[Tag]) -> tuple[str | None, str | None, str | None, str | None]:
    """Parse territorial fields from multiple HTML nodes using a common path.

    Joining each node with a pipe preserves field boundaries for Gen3 layouts
    where labels live in separate paragraphs and values may be nested in <b>.
    """
    text = " | ".join(filter(None, (node.get_text(" ", strip=True) for node in nodes)))
    return _parse_labelled_territorial_fields(text)


def _parse_pipes_entidad_distrito_curul(text: str) -> tuple[str | None, str | None, str | None, str | None]:
    """Backward-compatible wrapper for the legacy pipe-field parser name."""
    return _parse_labelled_territorial_fields(text)


def _split_row_text(cells: list[Tag]) -> list[str]:
    """Return collapsed text for each table cell."""
    return [cell.get_text(" ", strip=True) for cell in cells]


def _extract_iddipt_from_row(row: Tag) -> int | None:
    """Find deputy id from any curricula link in a directory row."""
    for a_tag in row.find_all("a", href=True):
        match = re.search(r"(?:dipt|iddipt)=(\d+)", a_tag["href"])
        if match:
            return int(match.group(1))
    return None


def _parse_listado_row_by_headers(headers: list[str], cells_text: list[str]) -> tuple[str | None, str | None, str | None]:
    """Parse Entidad/Distrito/Circunscripción/Curul from a table row with headers."""
    entidad = None
    distrito = None
    circunscripcion = None
    curul = None

    for header, value in zip(headers, cells_text, strict=False):
        header_key = _fold_key(header)
        if "entidad" in header_key or "estado" in header_key:
            entidad = _normalize_entidad(value) or entidad
        elif "distrito" in header_key:
            distrito = _normalize_distrito(value) or distrito
        elif "circunscrip" in header_key:
            circunscripcion = _normalize_circunscripcion(value) or circunscripcion
        elif "curul" in header_key:
            curul = _clean_label_value(value) or curul

    return entidad, distrito or circunscripcion, curul


def _parse_listado_row_by_content(cells_text: list[str]) -> tuple[str | None, str | None, str | None]:
    """Fallback parser for directory rows without explicit headers."""
    labelled = _parse_labelled_territorial_fields(" | ".join(cells_text))
    entidad, distrito, curul, _suplente = labelled
    if entidad or distrito or curul:
        return entidad, distrito, curul

    # Last-resort common directory shape: cells include one catalog entity,
    # one circunscription/district cell and optionally a curul cell.  The entity
    # still goes through the strict catalog normalizer, so names/suplentes cannot
    # become territorial representation.
    for value in cells_text:
        entidad = entidad or _normalize_entidad(value)
        if not distrito:
            if "circ" in value.lower() or "circunscrip" in value.lower():
                distrito = _normalize_circunscripcion(value)
            elif re.fullmatch(r"\d{1,2}", value.strip()):
                distrito = _normalize_distrito(value)
        if not curul and re.fullmatch(r"C-?\s*\d{1,3}|\d{1,3}", value.strip(), flags=re.IGNORECASE):
            curul = _clean_label_value(value)

    return entidad, distrito, curul


def parse_listado_total_territorial(html: str) -> dict[int, TerritorialData]:
    """Parse official ``listado_diputados_gpnp.php?tipot=TOTAL`` territorial data.

    This helper is intentionally pure/offline-testable.  It extracts only the
    owner's institutional representation (``entidad``, ``distrito`` as a real
    district or ``Circ. N``, and optional ``curul``) keyed by ``iddipt``.  It does
    not parse or infer anything from ``Suplente:`` fields.
    """
    soup = BeautifulSoup(html, "html.parser")
    results: dict[int, TerritorialData] = {}

    for table in soup.find_all("table"):
        headers: list[str] = []
        for tr in table.find_all("tr"):
            header_cells = tr.find_all("th")
            if header_cells:
                headers = _split_row_text(header_cells)
                continue

            cells = tr.find_all("td")
            if not cells:
                continue
            iddipt = _extract_iddipt_from_row(tr)
            if iddipt is None:
                continue

            cells_text = _split_row_text(cells)
            if headers:
                entidad, distrito, curul = _parse_listado_row_by_headers(headers, cells_text)
                if not (entidad and distrito and curul):
                    fallback_entidad, fallback_distrito, fallback_curul = _parse_listado_row_by_content(cells_text)
                    entidad = entidad or fallback_entidad
                    distrito = distrito or fallback_distrito
                    curul = curul or fallback_curul
            else:
                entidad, distrito, curul = _parse_listado_row_by_content(cells_text)

            if entidad or distrito or curul:
                results[iddipt] = TerritorialData(
                    iddipt=iddipt,
                    entidad=entidad,
                    distrito=distrito,
                    curul=curul,
                )

    return results


# ---------------------------------------------------------------------------
# ABC base
# ---------------------------------------------------------------------------

class CurriculaParser(ABC):
    """Abstract base for curricula-page parsers."""

    @abstractmethod
    def parse(self, html: str, iddipt: int) -> CurriculaData:
        """Parse raw HTML into a CurriculaData instance."""


# ---------------------------------------------------------------------------
# Gen1 — LX (60), LXI (61), LXII (62)
# ---------------------------------------------------------------------------

class Gen1Parser(CurriculaParser):
    """LX (60), LXI (61), LXII (62) — HTML4 tables, Estilo67/textoNegro classes."""

    def parse(self, html: str, iddipt: int) -> CurriculaData:
        soup = BeautifulSoup(html, "html.parser")

        tipo_eleccion = self._find_field_by_label(soup, "Tipo de elección:")
        curul = self._find_field_by_label(soup, "Curul:")
        entidad = self._find_field_by_label(soup, "Entidad:")
        distrito = self._find_field_by_label(soup, "Distrito:")
        circunscripcion = self._find_field_by_label(soup, "Circunscripción:") or self._find_field_by_label(
            soup, "Circunscripci n:"
        )
        suplente = self._find_field_by_label(soup, "Suplente:")

        return CurriculaData(
            tipo_eleccion=_normalize_tipo_eleccion(tipo_eleccion),
            entidad=_normalize_entidad(entidad),
            distrito=_normalize_distrito(distrito) or _normalize_circunscripcion(circunscripcion),
            curul=_clean_label_value(curul),
            suplente=_clean_label_value(suplente),
        )

    # -- helpers --

    def _find_field_by_label(self, soup: BeautifulSoup, label_text: str) -> str | None:
        """Find value via span.Estilo67 label → sibling td.textoNegro."""
        for span in soup.find_all("span", class_="Estilo67"):
            if label_text in span.get_text():
                parent_td = span.find_parent("td")
                if parent_td:
                    next_td = parent_td.find_next_sibling("td", class_="textoNegro")
                    if next_td:
                        return next_td.get_text(strip=True)
        return None


# ---------------------------------------------------------------------------
# Gen1v — LXIII (63)
# ---------------------------------------------------------------------------

class Gen1vParser(CurriculaParser):
    """LXIII (63) — Same HTML classes as Gen1 but pipe-separated fields."""

    def parse(self, html: str, iddipt: int) -> CurriculaData:
        soup = BeautifulSoup(html, "html.parser")

        tipo_eleccion = self._find_field_by_label(soup, "Tipo de elección:")
        entidad, distrito, curul, suplente = self._find_entidad_distrito_curul(soup)

        return CurriculaData(
            tipo_eleccion=_normalize_tipo_eleccion(tipo_eleccion),
            entidad=_normalize_entidad(entidad),
            distrito=_clean_label_value(distrito),
            curul=_clean_label_value(curul),
            suplente=_clean_label_value(suplente),
        )

    # -- helpers --

    def _find_field_by_label(self, soup: BeautifulSoup, label_text: str) -> str | None:
        """Same as Gen1 — spans with Estilo67."""
        for span in soup.find_all("span", class_="Estilo67"):
            if label_text in span.get_text():
                parent_td = span.find_parent("td")
                if parent_td:
                    next_td = parent_td.find_next_sibling("td", class_="textoNegro")
                    if next_td:
                        return next_td.get_text(strip=True)
        # Fallback: plain <td> with <font> containing label (LXIII pattern)
        for td in soup.find_all("td"):
            font = td.find("font")
            if font and label_text in font.get_text():
                next_td = td.find_next_sibling("td")
                if next_td:
                    return next_td.get_text(strip=True)
        return None

    def _find_entidad_distrito_curul(self, soup: BeautifulSoup) -> tuple[str | None, str | None, str | None, str | None]:
        """Find territorial fields from labelled cells."""
        for td in soup.find_all("td"):
            text = td.get_text()
            if "|" in text and re.search(_LABEL_RE, text, flags=re.IGNORECASE):
                return _parse_labelled_territorial_fields(text)
        return None, None, None, None


# ---------------------------------------------------------------------------
# Gen2 — LXIV (64), LXV (65)
# ---------------------------------------------------------------------------

class Gen2Parser(CurriculaParser):
    """LXIV (64), LXV (65) — HTML4 with textocurri/textocurrienc classes."""

    def parse(self, html: str, iddipt: int) -> CurriculaData:
        soup = BeautifulSoup(html, "html.parser")

        tipo_eleccion = (
            self._find_label_value(soup, "Tipo de elección:")
            or self._find_label_value(soup, "Principio de elección:")
        )
        entidad, distrito, curul, suplente = self._find_entidad_distrito_curul(soup)

        return CurriculaData(
            tipo_eleccion=_normalize_tipo_eleccion(tipo_eleccion),
            entidad=_normalize_entidad(entidad),
            distrito=_clean_label_value(distrito),
            curul=_clean_label_value(curul),
            suplente=_clean_label_value(suplente),
        )

    # -- helpers --

    def _find_label_value(self, soup: BeautifulSoup, label_text: str) -> str | None:
        """Find value after label in textocurri cells."""
        for td in soup.find_all("td", class_="textocurri"):
            text = td.get_text()
            if label_text in text:
                # Value may be in the same cell after the label
                m = re.search(re.escape(label_text) + r"\s*(.+?)(?:\n|$)", text)
                if m:
                    return m.group(1).strip()
                # Or in next sibling td
                next_td = td.find_next_sibling("td")
                if next_td:
                    return next_td.get_text(strip=True)
        # Fallback: plain <td> with <font> containing label (LXV pattern)
        for td in soup.find_all("td"):
            font = td.find("font")
            if font and label_text in font.get_text():
                next_td = td.find_next_sibling("td")
                if next_td:
                    return next_td.get_text(strip=True)
        return None

    def _find_entidad_distrito_curul(self, soup: BeautifulSoup) -> tuple[str | None, str | None, str | None, str | None]:
        """Find territorial fields from labelled cells in textocurri."""
        for td in soup.find_all("td"):
            text = td.get_text()
            if re.search(_LABEL_RE, text, flags=re.IGNORECASE):
                parsed = _parse_labelled_territorial_fields(text)
                if any(parsed):
                    return parsed

        # Fallback for two-cell table rows: <td><font>Entidad:</font></td><td>Jalisco</td>.
        entidad = self._find_label_value(soup, "Entidad:")
        distrito = self._find_label_value(soup, "Distrito:")
        circunscripcion = self._find_label_value(soup, "Circunscripción:") or self._find_label_value(
            soup, "Circunscripci n:"
        )
        curul = self._find_label_value(soup, "Curul:")
        suplente = self._find_label_value(soup, "Suplente:")
        normalized_distrito = _normalize_distrito(distrito) or _normalize_circunscripcion(circunscripcion)
        return _normalize_entidad(entidad), normalized_distrito, _clean_label_value(curul), _clean_label_value(suplente)


# ---------------------------------------------------------------------------
# Gen3 — LXVI (66) ONLY
# ---------------------------------------------------------------------------

class Gen3Parser(CurriculaParser):
    """LXVI (66) ONLY — HTML5 + Bootstrap, semantic divs, NO tables."""

    def parse(self, html: str, iddipt: int) -> CurriculaData:
        soup = BeautifulSoup(html, "html.parser")

        contact = soup.find("div", class_="header-contact")

        tipo_eleccion = self._find_tipo_eleccion(soup)

        entidad, distrito, curul, suplente = self._find_entidad_distrito_curul(contact)

        return CurriculaData(
            tipo_eleccion=_normalize_tipo_eleccion(tipo_eleccion),
            entidad=entidad,
            distrito=distrito,
            curul=curul,
            suplente=suplente,
        )

    # -- helpers --

    def _find_tipo_eleccion(self, soup: BeautifulSoup) -> str | None:
        """From h4.header-job: 'Principio de elección: Mayoría Relativa'."""
        header_job = soup.find("h4", class_="header-job")
        if header_job:
            text = header_job.get_text(strip=True)
            m = re.search(r"(?:Principio|Tipo) de elecci[oó]n\s*:\s*(.+)", text)
            if m:
                return m.group(1).strip()
        return None

    def _find_field_in_contact(self, contact_div: Tag | None, label: str) -> str | None:
        """Find field value in a <p> tag within header-contact div."""
        if not contact_div:
            return None
        for p in contact_div.find_all("p"):
            text = p.get_text(" ", strip=True)
            if label in text:
                m = re.search(re.escape(label) + r"\s*(.+)", text)
                if m:
                    return m.group(1).strip()
                b = p.find("b")
                if b and label not in b.get_text():
                    return b.get_text(strip=True)
        return None

    def _find_entidad_distrito_curul(
        self, contact_div: Tag | None
    ) -> tuple[str | None, str | None, str | None, str | None]:
        """Find Gen3 territorial fields from header-contact paragraphs."""
        if not contact_div:
            return None, None, None, None

        parsed = _parse_labelled_territorial_fields_from_nodes(contact_div.find_all("p"))
        if any(parsed):
            entidad, distrito, curul, suplente = parsed
            return entidad, distrito, _clean_label_value(curul), _clean_label_value(suplente)

        entidad = self._find_field_in_contact(contact_div, "Entidad:")
        distrito = self._find_field_in_contact(contact_div, "Distrito:")
        circunscripcion = self._find_field_in_contact(contact_div, "Circunscripción:") or self._find_field_in_contact(
            contact_div, "Circunscripci n:"
        )
        curul = self._find_field_in_contact(contact_div, "Curul:")
        suplente = self._find_field_in_contact(contact_div, "Suplente:")
        normalized_distrito = _normalize_distrito(distrito) or _normalize_circunscripcion(circunscripcion)
        return _normalize_entidad(entidad), normalized_distrito, _clean_label_value(curul), _clean_label_value(suplente)


# ---------------------------------------------------------------------------
# Registry & helper
# ---------------------------------------------------------------------------

PARSERS: dict[int, type[CurriculaParser]] = {
    60: Gen1Parser,
    61: Gen1Parser,
    62: Gen1Parser,  # Gen1
    63: Gen1vParser,  # Gen1 variant
    64: Gen2Parser,
    65: Gen2Parser,  # Gen2
    66: Gen3Parser,  # Gen3
}


def get_parser(legislatura: int) -> CurriculaParser:
    """Return the appropriate parser instance for the given legislature number."""
    parser_cls = PARSERS.get(legislatura)
    if not parser_cls:
        raise ValueError(f"No parser for legislatura {legislatura}")
    return parser_cls()
