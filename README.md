# Cámara de Diputados México — snapshot legacy

> **Estado:** snapshot público legacy. Este repositorio conserva una copia limpia de código/configuración/documentación publicable del scraper histórico. **No es la base activa de desarrollo** y no incluye bases de datos, reportes, caches, logs, outputs ni fixtures con PII real.

## Contenido del snapshot
- Código fuente del scraper y parsers.
- Configuración Python/Scrapy no sensible.
- Pruebas Python sin fixtures/datos reales incluidos.
- Scripts de validación/probe documentados.
- Licencia GPLv3.

---

# diputados-scrapy

Scrapy spiders for Mexican Chamber of Deputies voting data.

## Verificación local

### Suite offline por defecto

La suite de pytest está configurada para excluir pruebas marcadas como `live` por defecto (`-m 'not live'`). Este comando no requiere red ni SITL:

```bash
uv run pytest
```

### Probe live opt-in/read-only

El probe live es explícito y acotado: descubre el universo de votaciones, selecciona una muestra reproducible con `random.Random(seed)`, crawlea solo `n` votaciones hacia una DB temporal explícita y escribe un reporte JSON. La evaluación del reporte abre SQLite en modo read-only (`mode=ro`); el script no debe usarse sobre DBs históricas/productivas.

Comando exacto recomendado para una muestra de 7 votaciones con seed fijo, DB temporal explícita y reporte versionable:

```bash
uv run python scripts/live_vote_probe.py \
  --seed 20260429 \
  --n 7 \
  --db /tmp/diputados-live-probe/vote_probe_20260429.sqlite \
  --report reports/live/vote_probe_20260429_n7.json
```

Ubicación de reportes:

- El reporte se escribe exactamente en la ruta pasada con `--report`.
- Para reportes compartibles del proyecto, usar `reports/live/` (por ejemplo `reports/live/vote_probe_20260429_n7.json`).
- La base SQLite del probe debe ser temporal y quedar fuera de la DB histórica/productiva; usar una ruta explícita bajo `/tmp/` como en el comando anterior.

Requisitos y garantía operativa:

- `live_vote_probe.py` requiere red y disponibilidad del sitio de la Cámara de Diputados (SITL). Si falla por red, bloqueo, timeout o caída del sitio, no bloquea la suite offline: `uv run pytest` sigue siendo la verificación base.
- No usar una DB histórica/productiva para el probe live.
- No usar `diputados.db` ni una ruta productiva como `--db`; el script rechaza rutas con apariencia productiva, pero la operación segura es pasar siempre una DB temporal explícita.
- `--no-crawl` solo descubre/samplea y escribe un reporte target-only: no inicializa DB, no crea el directorio de `--db` y no ejecuta Scrapy.
- La única creación de directorios esperada fuera del crawl temporal es la ruta explícita de `--report`.
- El live solo corre si se invoca explícitamente el script anterior; no forma parte del pytest offline por defecto.

### Validador offline/read-only de DB limpia

Para revisar una DB resultante de un recrawl acotado sin mutarla:

```bash
uv run python scripts/validate_clean_db.py --db /ruta/a/clean.sqlite --format json
```

El validador abre SQLite con URI `mode=ro`, no inicializa ni migra la base y no toca `comisiones`. Falla con exit code `1` si detecta schema mínimo faltante, tablas canónicas vacías, columna `circunscripcion` en `diputados`, críticos RP sin `entidad`/`distrito` esperado, `curul` con patrón `C-0##` o problemas de integridad en `votos_nominales`.

Contrato vigente nominal-only: `votos_nominales` es la única fuente canónica para votos y conteos derivados. La tabla agregada `conteos_partido`, cuando aparezca en DBs o reportes históricos, es legado/no promovible y no forma parte del schema vigente.
