"""Scrapy items for Mexican Chamber of Deputies voting data."""

import scrapy


class VotacionItem(scrapy.Item):
    """Votación (roll call vote) metadata."""
    id = scrapy.Field()           # votaciont ID (integer)
    legislatura = scrapy.Field()  # 60-66
    tema = scrapy.Field()         # Topic/description text
    fecha = scrapy.Field()        # ISO date string YYYY-MM-DD
    url = scrapy.Field()          # Full URL of the agregado page


class VotoNominalItem(scrapy.Item):
    """Individual deputy vote within a votación."""
    votacion_id = scrapy.Field()  # FK to votaciones.id
    legislatura = scrapy.Field()  # Legislature number (60-66)
    iddipt = scrapy.Field()       # Deputy ID from href param
    nombre = scrapy.Field()       # Deputy name
    partido = scrapy.Field()      # Party name
    voto = scrapy.Field()         # Vote text: "A favor", "En contra", "Abstención", "Ausente", etc.


class DiputadoItem(scrapy.Item):
    """Deputy profile data (extracted from nominal pages)."""
    iddipt = scrapy.Field()       # Deputy ID
    nombre = scrapy.Field()       # Full name
    partido = scrapy.Field()      # Party name
    legislatura = scrapy.Field()  # Legislature number (60-66)
    url = scrapy.Field()          # Profile URL if available
    entidad = scrapy.Field()      # State/entity (e.g. "Tabasco")
    distrito = scrapy.Field()     # District number


class CurriculaItem(scrapy.Item):
    """Enriched deputy data from curricula page."""
    iddipt = scrapy.Field()
    legislatura = scrapy.Field()
    tipo_eleccion = scrapy.Field()
    entidad = scrapy.Field()
    distrito = scrapy.Field()
    curul = scrapy.Field()
    suplente = scrapy.Field()
