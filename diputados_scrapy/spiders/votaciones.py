"""Spider para votaciones nominales de la Camara de Diputados de Mexico.

Flujo de 4 niveles (corregido para subdomain vs path):
  1. periodos_index_url        -> extraer links pert=N (IDs de periodos)
  2. votaciones_url?pert=N     -> extraer links votaciont=ID (IDs de votaciones)
  3. agregado_url?votaciont=ID -> tema, fecha, conteos por partido
  4. nominal_url?partidot=P&votaciont=ID -> votos individuales

El spider distingue correctamente entre la pagina indice de periodos
(periodos_index_url, que contiene links pert=N) y la pagina de listado
de votaciones por periodo (votaciones_url?pert=N, que contiene links
votaciont=ID). Esto corrige el bug critico del spider anterior que
confundia ambas paginas para las legislaturas subdomain (LX-LXIII).

Uso:
    scrapy crawl votaciones
    scrapy crawl votaciones -a legislatura=LXVI
    scrapy crawl votaciones -a legislatura=66 -a periodos=1,3,5
"""

import re

import scrapy
from bs4 import BeautifulSoup
from scrapy.http import Response

from diputados_scrapy.config import (
    PORTAL_ROOT_URL,
    get_legislatura,
    resolve_legislatura,
    LegislaturaConfig,
)
from diputados_scrapy.items import (
    DiputadoItem,
    VotacionItem,
    VotoNominalItem,
)

# --- Regex patterns ---
_RE_VOTACIONT = re.compile(r"votaciont=(\d+)")
_RE_PARTIDOT = re.compile(r"partidot=(\d+)")
_RE_IDDIPT = re.compile(r"iddipt=(\d+)")
_RE_DATE_DMY = re.compile(r"(\d{1,2})-([A-Za-z]+)-(\d{4})")
_RE_PERT = re.compile(r"pert=(\d+)")

# --- Month name to number mapping ---
SPANISH_MONTHS: dict[str, int] = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4,
    "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
    "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}


COUNT_FIELDS = (
    "a_favor",
    "en_contra",
    "abstencion",
    "solo_asistencia",
    "ausente",
    "total",
)


def _cell_text(cell) -> str:
    """Normalize visible text from a BeautifulSoup cell."""
    return " ".join(cell.get_text(" ", strip=True).split())


def _int_cell(cell) -> int | None:
    """Parse integer table cells, tolerating thousands separators."""
    text = _cell_text(cell).replace(",", "")
    if not re.fullmatch(r"\d+", text):
        return None
    return int(text)


def _is_total_party_name(partido: str) -> bool:
    """Return True for synthetic total/summary rows, not real parties."""
    normalized = " ".join(partido.strip().upper().split())
    return normalized in {"TOTAL", "TOTALES"}


def _header_groups_for_table(table) -> list[tuple[int, int, str]]:
    """Return top-level header spans as zero-based data-cell ranges.

    LXV/LXVI aggregate pages may contain two adjacent six-column count
    blocks. Positional parsing (cells[1:7]) can select the duplicated or
    summary block. Keeping the header spans lets the row extractor prefer
    the block explicitly labelled as party/nominal counts and avoid summary
    or duplicated blocks.
    """
    groups: list[tuple[int, int, str]] = []
    for tr in table.find_all("tr"):
        headers = tr.find_all("th")
        if not headers:
            continue

        cursor = 0
        row_groups: list[tuple[int, int, str]] = []
        for th in headers:
            colspan = int(th.get("colspan", "1") or 1)
            text = _cell_text(th).lower()
            row_groups.append((cursor, cursor + colspan, text))
            cursor += colspan

        if any(end - start >= len(COUNT_FIELDS) for start, end, _ in row_groups):
            groups = row_groups
            break
    return groups


def _score_count_window(
    start: int,
    values: list[int],
    header_groups: list[tuple[int, int, str]],
) -> int:
    """Score a six-cell count window; higher is more likely canonical."""
    score = 0
    text = " ".join(
        group_text
        for group_start, group_end, group_text in header_groups
        if group_start <= start < group_end or start < group_start < start + len(values)
    )

    preferred_markers = ("partido", "nominal", "votaci", "sentido")
    rejected_markers = ("duplic", "acumul", "resumen", "total de la votaci")
    if any(marker in text for marker in preferred_markers):
        score += 10
    if any(marker in text for marker in rejected_markers):
        score -= 20

    # A valid party row should satisfy total == sum(vote-state columns).
    if sum(values[:5]) == values[5]:
        score += 5
    else:
        score -= 10
    return score


def _extract_counts_from_party_row(cells, header_groups: list[tuple[int, int, str]]) -> tuple[int, ...] | None:
    """Extract the canonical six vote counts from one party row.

    The old parser used cells[1:7] blindly. This helper enumerates every
    contiguous six-cell numeric window after the party link, validates the
    arithmetic total, and uses table headers to prefer the canonical block
    when LXV/LXVI pages include duplicated/extra count blocks.
    """
    candidates: list[tuple[int, int, tuple[int, ...]]] = []
    max_start = len(cells) - len(COUNT_FIELDS) + 1
    for start in range(1, max_start):
        values = [_int_cell(cell) for cell in cells[start:start + len(COUNT_FIELDS)]]
        if any(value is None for value in values):
            continue
        parsed = tuple(value for value in values if value is not None)
        score = _score_count_window(start, list(parsed), header_groups)
        candidates.append((score, start, parsed))

    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def extract_partidos_from_agregado_soup(soup: BeautifulSoup) -> list[dict]:
    """Extract party links and page counts from an agregado soup without Scrapy.

    Returns dictionaries with partidot, partido and the six COUNT_FIELDS.
    The counts are used only as in-memory crawl controls for nominal-page
    discovery; nominal votes are the only canonical persisted vote source.
    """
    partidos_data: list[dict] = []

    for table in soup.find_all("table") or [soup]:
        header_groups = _header_groups_for_table(table)
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 1 + len(COUNT_FIELDS):
                continue

            first_cell = cells[0]
            link = first_cell.find("a", href=True)
            if not link:
                continue

            partidot_match = _RE_PARTIDOT.search(link["href"])
            if not partidot_match:
                continue

            counts = _extract_counts_from_party_row(cells, header_groups)
            if counts is None:
                continue

            row = {
                "partidot": int(partidot_match.group(1)),
                "partido": link.get_text(strip=True),
            }
            # ``TOTAL`` is a synthetic summary/control row on some aggregate
            # pages. It is useful as a page arithmetic control, but it is not
            # a party and must not be used to request nominal pages (there is
            # no real partido=TOTAL caucus).
            if _is_total_party_name(row["partido"]):
                continue
            row.update(dict(zip(COUNT_FIELDS, counts, strict=True)))
            partidos_data.append(row)

    return partidos_data


def parse_date_dmy(text: str) -> str:
    """Parse '7-Septiembre-2006' -> '2006-09-07'."""
    match = _RE_DATE_DMY.search(text)
    if not match:
        return ""
    day = int(match.group(1))
    month_name = match.group(2).lower()
    year = int(match.group(3))
    month = SPANISH_MONTHS.get(month_name, 0)
    if month == 0:
        return ""
    return f"{year:04d}-{month:02d}-{day:02d}"


def _resolve_leg(response_or_meta, self_leg) -> LegislaturaConfig:
    """Resolve LegislaturaConfig from meta or spider attribute.

    Handles the case where leg is passed as LegislaturaConfig, int, or None.
    """
    meta = response_or_meta.meta if hasattr(response_or_meta, "meta") else response_or_meta
    leg = meta.get("leg") or self_leg
    if isinstance(leg, int):
        leg = get_legislatura(leg)
    return leg


class VotacionesSpider(scrapy.Spider):
    """Spider de votaciones nominales de la Camara de Diputados.

    Flujo de 4 niveles con descubrimiento dinamico de periodos.
    Corrige el bug donde se confundia el indice de periodos con el
    listado de votaciones para legislaturas subdomain (LX-LXIII).
    """

    name = "votaciones"

    def __init__(
        self,
        legislatura: str = "",
        periodos: str = "",
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        # Resolver legislatura si se especifica
        self.leg_num: int | None = None
        self.leg: LegislaturaConfig | None = None

        if legislatura:
            self.leg_num = resolve_legislatura(legislatura)
            self.leg = get_legislatura(self.leg_num)

        # Periodos filtro (si se especifican manualmente)
        self.periodos_filter: list[int] = []
        if periodos:
            self.periodos_filter = [
                int(p.strip()) for p in periodos.split(",") if p.strip()
            ]

        self.logger.info(
            f"Spider initialized: legislatura={self.leg.roman if self.leg else 'ALL'}, "
            f"periodos_filter={self.periodos_filter}"
        )

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def start_requests(self):
        """Emitir requests iniciales segun la configuracion."""
        if self.leg:
            # Legislatura especifica: ir directo al indice de periodos
            self.logger.info(
                f"Fetching periodos index: {self.leg.periodos_index_url}"
            )
            yield scrapy.Request(
                url=self.leg.periodos_index_url,
                callback=self.parse_periodos_index,
                meta={"impersonate": "chrome131"},
                dont_filter=True,
                errback=self.handle_error,
            )
        else:
            # Sin legislatura: descubrir desde portal raiz iterando 60-66
            self.logger.info(
                "No legislatura specified. Discovering all from portal root "
                "(range 60-66)"
            )
            yield scrapy.Request(
                url=PORTAL_ROOT_URL,
                callback=self.parse_portal_root,
                meta={"impersonate": "chrome131"},
                dont_filter=True,
                errback=self.handle_error,
            )

    # ------------------------------------------------------------------
    # Nivel 0: Portal root -> descubrir legislaturas
    # ------------------------------------------------------------------

    def parse_portal_root(self, response: Response):
        """Descubrir legislaturas desde portal raiz.

        Enfoque robusto: iterar el rango conocido 60-66 y hacer fetch
        del periodos_index de cada uno. Si responde 404, handle_error
        lo ignora silenciosamente.
        """
        for num in range(60, 67):
            leg = get_legislatura(num)
            self.logger.info(f"Discovering legislatura {leg.roman}: {leg.periodos_index_url}")
            yield scrapy.Request(
                url=leg.periodos_index_url,
                callback=self.parse_periodos_index,
                meta={"leg_num": num, "impersonate": "chrome131"},
                dont_filter=True,
                errback=self.handle_error,
            )

    # ------------------------------------------------------------------
    # Nivel 1: Indice de periodos -> extraer pert=N
    # ------------------------------------------------------------------

    def parse_periodos_index(self, response: Response):
        """Extraer IDs de periodos desde la pagina indice.

        Busca links con pert=N en la pagina de indice de periodos
        (periodos_index_url). Esta es la pagina que lista los periodos
        disponibles, NO la pagina de listado de votaciones.
        """
        leg = self.leg or get_legislatura(
            response.meta.get("leg_num", self.leg_num)
        )

        soup = BeautifulSoup(response.text, "html.parser")

        # Buscar todos los links con pert=
        periodos_encontrados: dict[int, str] = {}  # pert_id -> nombre

        for a_tag in soup.find_all("a", href=True):
            match = _RE_PERT.search(a_tag["href"])
            if match:
                pert_id = int(match.group(1))
                nombre = a_tag.get_text(strip=True) or f"Periodo {pert_id}"
                periodos_encontrados[pert_id] = nombre

        # Aplicar filtro si existe
        if self.periodos_filter:
            periodos_encontrados = {
                k: v
                for k, v in periodos_encontrados.items()
                if k in self.periodos_filter
            }

        if not periodos_encontrados:
            self.logger.warning(
                f"No periods found for legislatura={leg.roman}"
            )
            return

        self.logger.info(
            f"Found {len(periodos_encontrados)} periods for "
            f"legislatura={leg.roman}: {sorted(periodos_encontrados.keys())}"
        )

        # Para cada periodo: fetch listado de votaciones
        for pert_id in sorted(periodos_encontrados.keys()):
            url = f"{leg.votaciones_url}?pert={pert_id}"
            yield scrapy.Request(
                url=url,
                callback=self.parse_votaciones_por_periodo,
                meta={
                    "leg": leg,
                    "pert_id": pert_id,
                    "pert_nombre": periodos_encontrados[pert_id],
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )

    # ------------------------------------------------------------------
    # Nivel 2: Listado de votaciones por periodo -> extraer votaciont=ID
    # ------------------------------------------------------------------

    def parse_votaciones_por_periodo(self, response: Response):
        """Extraer IDs de votaciones desde el listado por periodo.

        Esta es la pagina votaciones_url?pert=N que contiene links
        votaciont=ID. Difiere del indice de periodos (nivel 1) que
        contiene links pert=N.
        """
        leg = _resolve_leg(response, self.leg)

        pert_id = response.meta["pert_id"]
        pert_nombre = response.meta.get("pert_nombre", f"Periodo {pert_id}")

        soup = BeautifulSoup(response.text, "html.parser")

        # Buscar links con votaciont=
        votacion_ids: set[int] = set()
        for a_tag in soup.find_all("a", href=True):
            match = _RE_VOTACIONT.search(a_tag["href"])
            if match:
                votacion_ids.add(int(match.group(1)))

        if not votacion_ids:
            self.logger.warning(
                f"No votaciones found for legislatura={leg.roman}, "
                f"periodo={pert_id}"
            )
            return

        self.logger.info(
            f"Found {len(votacion_ids)} votaciones in legislatura={leg.roman}, "
            f"periodo={pert_id} ({pert_nombre})"
        )

        for vote_id in sorted(votacion_ids):
            url = f"{leg.agregado_url}?votaciont={vote_id}"
            yield scrapy.Request(
                url=url,
                callback=self.parse_agregado,
                meta={
                    "leg": leg,
                    "vote_id": vote_id,
                    "pert_id": pert_id,
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )

    # ------------------------------------------------------------------
    # Nivel 3: Agregado -> tema, fecha, conteos por partido
    # ------------------------------------------------------------------

    def parse_agregado(self, response: Response):
        """Extraer tema, fecha y conteos por partido.

        Maneja 3 generaciones de HTML con fallbacks:

        | Aspecto     | Gen1 (LX-LXIII)  | Gen2 (LXIV)      | Gen3 (LXV-LXVI)  |
        |-------------|------------------|------------------|------------------|
        | Tema/fecha  | td.Estilo51      | td.Estilo51      | span.Estilo61encx|
        | Encoding    | ISO-8859-1       | ISO-8859-1       | UTF-8            |

        Estrategia tema/fecha:
        1. span.Estilo61encx (Gen3, LXV-LXVI)
        2. td.Estilo51 con colspan (Gen1-2, LX-LXIV)
        3. td con colspan generico (fallback)
        4. Regex de fecha en todo el texto (ultimo recurso)
        """
        leg = _resolve_leg(response, self.leg)

        vote_id = response.meta["vote_id"]

        soup = BeautifulSoup(response.text, "html.parser")

        # --- Extraer tema y fecha (3 generaciones) ---
        tema = ""
        fecha = ""

        # Estrategia 1: Gen3 (LXV-LXVI) -- span.Estilo61encx
        tema_spans = soup.find_all("span", class_="Estilo61encx")
        if tema_spans:
            tema = tema_spans[0].get_text(strip=True)
            if len(tema_spans) > 1:
                fecha = parse_date_dmy(tema_spans[1].get_text(strip=True))

        # Estrategia 2: Gen1-2 (LX-LXIV) -- td.Estilo51 con colspan
        # Nota: el primer td.Estilo51[colspan] puede estar vacio (decorativo),
        # iterar hasta encontrar uno con contenido real.
        if not tema:
            for td_estilo in soup.find_all(
                "td", class_="Estilo51", attrs={"colspan": True}
            ):
                cell_text = td_estilo.get_text(separator="\n", strip=True)
                lines = [line.strip() for line in cell_text.split("\n") if line.strip()]
                if not lines:
                    continue
                tema = lines[0]
                if len(lines) >= 2:
                    fecha = parse_date_dmy(lines[-1])
                break

        # Estrategia 3: Fallback -- td con colspan >= 7 (tabla de conteos)
        if not tema:
            for td_colspan in soup.find_all("td", attrs={"colspan": True}):
                colspan_val = int(td_colspan.get("colspan", "0"))
                if colspan_val < 7:
                    continue
                cell_text = td_colspan.get_text(separator="\n", strip=True)
                lines = [line.strip() for line in cell_text.split("\n") if line.strip()]
                if not lines:
                    continue
                tema = lines[0]
                if len(lines) >= 2:
                    fecha = parse_date_dmy(lines[-1])
                break

        # Fallback fecha: regex en todo el texto
        if not fecha:
            fecha = parse_date_dmy(soup.get_text())

        # --- Emitir VotacionItem ---
        yield VotacionItem(
            id=vote_id,
            legislatura=leg.num,
            tema=tema,
            fecha=fecha,
            url=response.url,
        )

        # --- Extraer partidos nominales (header-aware, offline-testable) ---
        partidos_data = extract_partidos_from_agregado_soup(soup)

        # --- Para cada partido: fetch nominal ---
        for p in partidos_data:
            if p["total"] <= 0:
                continue
            url = (
                f"{leg.nominal_url}"
                f"?partidot={p['partidot']}&votaciont={vote_id}"
            )
            yield scrapy.Request(
                url=url,
                callback=self.parse_nominal,
                meta={
                    "leg": leg,
                    "vote_id": vote_id,
                    "partidot": p["partidot"],
                    "partido": p["partido"],
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )

    # ------------------------------------------------------------------
    # Nivel 4: Nominal -> votos individuales
    # ------------------------------------------------------------------

    def parse_nominal(self, response: Response):
        """Extraer votos individuales por partido."""
        leg = _resolve_leg(response, self.leg)

        vote_id = response.meta["vote_id"]
        partido = response.meta["partido"]

        soup = BeautifulSoup(response.text, "html.parser")

        for tr in soup.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 3:
                continue

            name_cell = cells[1] if len(cells) >= 3 else cells[0]
            link = name_cell.find("a", href=True)
            if not link:
                continue

            nombre = link.get_text(strip=True)
            if not nombre:
                continue

            iddipt_match = _RE_IDDIPT.search(link["href"])
            if not iddipt_match:
                continue
            iddipt = int(iddipt_match.group(1))

            vote_cell = cells[-1] if len(cells) >= 3 else cells[2]
            voto = vote_cell.get_text(strip=True).title()

            if iddipt and nombre:
                yield VotoNominalItem(
                    votacion_id=vote_id,
                    legislatura=leg.num,
                    iddipt=iddipt,
                    nombre=nombre,
                    partido=partido,
                    voto=voto,
                )
                yield DiputadoItem(
                    iddipt=iddipt,
                    nombre=nombre,
                    partido=partido,
                    legislatura=leg.num,
                    url=f"{leg.curricula_url}?dipt={iddipt}",
                )

    # ------------------------------------------------------------------
    # Error handling
    # ------------------------------------------------------------------

    def handle_error(self, failure):
        """Manejar 404s y errores de red sin crash."""
        url = failure.request.url
        self.logger.debug(f"Request failed for {url}: {failure.value}")
