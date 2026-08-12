# slow-investor

Data engine de análisis fundamental y filings SEC para inversión Deep Value.

Backend Django + Django-Ninja (solo REST, cero UI). Consumidores: n8n y agentes LLM locales.
Datos: openbb + openbb-sec (SEC EDGAR/XBRL). Postgres compartido (NocoDB inspecciona/edita).

## Stack

- Python 3.12, UV, Django 5.2 LTS, Django-Ninja
- PostgreSQL 16 (compartido: backend define schema vía migraciones aditivas; NocoDB copropietario)
- openbb 4.7 + openbb-sec (única fuente de datos: SEC XBRL, sin API keys)
- Ruff (format+lint), Ty (tipado estricto), prek (hooks), pytest + pytest-django

## Quickstart

```bash
uv sync                          # instala deps + dev
uv run prek install -f           # hooks git (ruff format, ruff check, ty)
cp .env.example .env             # opcional en dev
docker compose up -d --build     # web + db + nocodb + n8n
docker compose run --rm web python manage.py migrate   # migraciones aditivas (explícito, no automático)
```

Servicios:

| Servicio | Host | Nota |
|----------|------|------|
| web (API) | http://localhost:8000 | /health, /api/docs (OpenAPI) |
| NocoDB | http://localhost:8081 | misma Postgres que el backend |
| n8n | http://localhost:5681 | llama a `http://web:8000` en red interna |
| db | localhost:5433 (host) | interno db:5432 |

## Endpoints

```
GET  /health
GET  /api/v1/companies/{ticker}
GET  /api/v1/companies/{ticker}/filings?form_type=&start=&end=
POST /api/v1/companies/{ticker}/ingest
GET  /api/v1/companies/{ticker}/financials?statement=&period=
POST /api/v1/companies/{ticker}/financials/ingest?statement=all|income|balance|cash
GET  /api/v1/companies/{ticker}/ratios
GET  /api/docs
```

Auth: header `X-API-Key` obligatorio si `API_KEY` está seteada (desactivada en dev).

## Calidad

```bash
uv run ruff format . && uv run ruff check .
uv run ty check
DATABASE_URL=postgres://slow_investor:slow_investor@localhost:5433/slow_investor uv run pytest -q
```

- Tipado estricto obligatorio; pragmas `# ty: ignore[...]` solo en fronteras de terceros (ORM dinámico, openbb).
- Modelos idempotentes: unique constraints a nivel DB, ingestión con `get_or_create`.
- Lógica de negocio en funciones puras (`apps/*/services/`); views solo serializan.
- Migraciones SOLO aditivas (Postgres compartida con NocoDB).

## Arquitectura

```
n8n (cron/orquestación) ──HTTP──▶ web (Django+Ninja) ──▶ services (puros) ──▶ openbb ──▶ SEC EDGAR
                                        │                                              (XBRL 10-K/10-Q)
                                        ▼
                              Postgres ◀── NocoDB (inspección/edición)
```

Ver `TODOS.md` para el roadmap diferido.
