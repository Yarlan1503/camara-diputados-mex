"""Spider para enriquecer diputados con datos de curricula.

Lee las URLs de curricula almacenadas en la tabla `diputados` (insertadas
por el spider de votaciones) y crawlea cada página para extraer
tipo_eleccion, entidad, distrito y curul.

Flujo:
    1. spider votaciones → inserta diputados con curricula URL
    2. spider diputados  → lee URLs de DB, crawlea curricula, UPDATE enriquecido

Uso:
    scrapy crawl diputados
    scrapy crawl diputados -a legislatura=LXVI
    scrapy crawl diputados -a legislatura=66
"""

import re

import scrapy
from scrapy.http import Response

from diputados_scrapy.config import (
    get_legislatura,
    resolve_legislatura,
)
from diputados_scrapy.db import DB_PATH, get_connection
from diputados_scrapy.items import CurriculaItem
from diputados_scrapy.parsers import get_parser, parse_listado_total_territorial

# Regex para extraer iddipt de la URL curricula.php?dipt=N
_RE_DIPT = re.compile(r"dipt=(\d+)")


class DiputadosSpider(scrapy.Spider):
    """Spider de enriquecimiento de diputados via curricula."""

    name = "diputados"

    def __init__(self, legislatura: str = "", *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.leg_num: int | None = None
        if legislatura:
            self.leg_num = resolve_legislatura(legislatura)
        self.logger.info(
            f"Spider initialized: legislatura={self.leg_num or 'ALL'}"
        )

    def start_requests(self):
        """Leer URLs de curricula desde la DB y emitir requests."""
        db_path = self.settings.get("DB_PATH", DB_PATH) if self.settings else DB_PATH
        conn = get_connection(db_path)
        try:
            if self.leg_num:
                rows = conn.execute(
                    "SELECT iddipt, url, legislatura FROM diputados "
                    "WHERE legislatura = ? AND url LIKE '%curricula%' "
                    "ORDER BY legislatura, iddipt",
                    (self.leg_num,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT iddipt, url, legislatura FROM diputados "
                    "WHERE url LIKE '%curricula%' "
                    "ORDER BY legislatura, iddipt"
                ).fetchall()
        finally:
            conn.close()

        self.logger.info(f"Found {len(rows)} curricula URLs to crawl")

        target_ids_by_leg = {
            leg_num: {row[0] for row in rows if row[2] == leg_num}
            for leg_num in sorted({row[2] for row in rows})
        }
        for leg_num in sorted({row[2] for row in rows}):
            leg = get_legislatura(leg_num)
            yield scrapy.Request(
                url=leg.directorio_url,
                callback=self.parse_directorio_total,
                meta={
                    "legislatura": leg_num,
                    "target_iddipts": target_ids_by_leg[leg_num],
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )

        for row in rows:
            iddipt, url, legislatura = row
            yield scrapy.Request(
                url=url,
                callback=self.parse_curricula,
                meta={
                    "iddipt": iddipt,
                    "legislatura": legislatura,
                    "impersonate": "chrome131",
                },
                dont_filter=True,
                errback=self.handle_error,
            )

    def parse_directorio_total(self, response: Response):
        """Parse official TOTAL directory as fallback territorial source."""
        leg_num = response.meta.get("legislatura")
        if not leg_num:
            self.logger.warning(f"Missing legislatura meta for {response.url}")
            return

        territorial_by_id = parse_listado_total_territorial(response.text)
        target_iddipts = response.meta.get("target_iddipts")
        self.logger.info(
            f"Parsed {len(territorial_by_id)} territorial rows from TOTAL directory "
            f"leg={leg_num}"
        )

        for territorial in territorial_by_id.values():
            if target_iddipts is not None and territorial.iddipt not in target_iddipts:
                continue
            yield CurriculaItem(
                iddipt=territorial.iddipt,
                legislatura=leg_num,
                tipo_eleccion=None,
                entidad=territorial.entidad,
                distrito=territorial.distrito,
                curul=territorial.curul,
                suplente=None,
            )

    def parse_curricula(self, response: Response):
        """Parse individual curricula page for enriched deputy data."""
        iddipt = response.meta.get("iddipt")
        leg_num = response.meta.get("legislatura")

        if not iddipt or not leg_num:
            self.logger.warning(f"Missing meta for {response.url}")
            return

        try:
            parser = get_parser(leg_num)
        except ValueError as e:
            self.logger.warning(f"No parser for legislatura {leg_num}: {e}")
            return

        try:
            data = parser.parse(response.text, iddipt)
        except Exception as e:
            self.logger.warning(
                f"Parse error for iddipt={iddipt} leg={leg_num}: {e}"
            )
            return

        if data is None:
            self.logger.debug(f"No data parsed for iddipt={iddipt} leg={leg_num}")
            return

        yield CurriculaItem(
            iddipt=iddipt,
            legislatura=leg_num,
            tipo_eleccion=data.tipo_eleccion,
            entidad=data.entidad,
            distrito=data.distrito,
            curul=data.curul,
            suplente=data.suplente,
        )

    def handle_error(self, failure):
        """Handle 404s and network errors without crashing."""
        url = failure.request.url
        self.logger.debug(f"Request failed for {url}: {failure.value}")
