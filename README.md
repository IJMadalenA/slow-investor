# slow-investor

Data engine de análisis fundamental y filings SEC para inversión Deep Value.

Backend Django + Django-Ninja (solo REST, cero UI). Consumidores: n8n y agentes LLM locales.
Datos: openbb (SEC EDGAR/XBRL sin key, FMP free tier para screener con fallback CBOE/Yahoo). Postgres exclusiva del backend (migraciones aditivas).
Análisis de cadena de suministro: LLM vía OpenRouter (modelo oficial: deepseek/deepseek-v4-flash).

## Stack

- Python 3.12, UV, Django 5.2 LTS, Django-Ninja
- PostgreSQL 16 (exclusiva del backend: schema definido vía migraciones aditivas)
- openbb 4.7: openbb-sec (filings/estados SEC, sin key), openbb-yfinance (precios, sin key), openbb-cboe (fallback gratuito), openbb-fmp (screener)
- LLM: OpenRouter (OpenAI-compatible), deepseek/deepseek-v4-flash único modelo oficial
- Ruff (format+lint), Ty (tipado estricto), prek (hooks), pytest + pytest-django

## Quickstart

```bash
uv sync                          # instala deps + dev
uv run prek install -f           # hooks git (ruff format, ruff check, ty)
cp .env.example .env             # OPENROUTER_API_KEY (LLM); FMP_API_KEY opcional (screener FMP)
docker compose up -d --build     # web + db + n8n + mcp
docker compose run --rm web python manage.py migrate   # migraciones aditivas (explícito, no automático)
```

Servicios:

| Servicio | Host | Nota |
|----------|------|------|
| web (API) | http://localhost:8600 | /health, /api/docs (OpenAPI); admin Django registra las posiciones (única vía, Fase 73) |
| n8n | http://localhost:5681 | llama a `http://web:8000` en red interna |
| db | localhost:5433 (host) | interno db:5432 |
| SearXNG | interno `http://searxng:8080` (sin puerto host) | radar geopolítico: noticias vía `?format=json`, soberanía de datos, cero APIs de pago |

## Endpoints

```
GET  /health
GET  /api/v1/companies/{ticker}
GET  /api/v1/companies/{ticker}/filings?form_type=&start=&end=
POST /api/v1/companies/{ticker}/ingest
GET  /api/v1/companies/{ticker}/financials?statement=&period=
POST /api/v1/companies/{ticker}/financials/ingest?statement=all|income|balance|cash
GET  /api/v1/companies/{ticker}/ratios
GET  /api/v1/companies/{ticker}/filings/latest-10k/context        # Item 1 Business + 1A Risk Factors (texto limpio)
GET  /api/v1/companies/{ticker}/prices?start=&end=
POST /api/v1/companies/{ticker}/prices/ingest
GET  /api/v1/companies/{ticker}/valuation                        # P/E, P/B, P/S, EV/EBITDA, etc. on-the-fly
POST /api/v1/companies/{ticker}/supply-chain/analyze?refresh=&model=
GET  /api/v1/companies/{ticker}/supply-chain
GET  /api/v1/companies/{ticker}/scoring                        # Piotroski F-Score + Altman Z-Score
GET  /api/v1/companies/{ticker}/insiders?days=90               # compras open-market Form 4 (código P, F44)
GET  /api/v1/companies/{ticker}/dividends                      # racha, payout y pagos (F45)
GET  /api/v1/companies/{ticker}/brief                          # ⭐ briefing compuesto: todo el contexto (F46)
POST /api/v1/nlp/headlines                                    # sentimiento de titulares (EMA + volumen)
GET  /api/v1/portfolio/positions                               # posiciones ACTIVAS (solo lectura)
GET  /api/v1/portfolio/positions/{ticker}                      # lotes activos de un ticker
GET  /api/v1/portfolio/stress                                  # estrés de cartera: P/L, caps, Altman, ancla (F50)
GET  /api/v1/companies/{ticker}/trends?years=5                 # Piotroski F + Altman Z multi-año, mcap histórico (F52)
GET  /api/v1/radar/compare?days=7                              # candidatos del sweep lado a lado con métricas rápidas (F52)
GET  /api/v1/radar/sectors?months=6                            # rotación sectorial del radar por semana ISO (F52)
GET  /api/v1/calendar/upcoming?days_ahead=45                   # ex-dividendos proyectados y ventanas de filing (estimado) (F52)
GET  /api/v1/tribunal/stale-buys?stale_days=30                 # veredictos BUY caducados, candidatos a re-chequeo (F55)
POST /api/v1/tribunal/evaluate {ticker, model?}                # Tribunal completo síncrono (source=n8n; 1-5 min) (F55)
GET  /api/v1/whales/consensus/{ticker}?days=90                 # consenso de compra de ballenas por perfil (F56)
GET  /api/v1/tribunal/scorecard                                # precisión del Tribunal: hit-rate y alpha
POST /api/v1/tribunal/score                                    # outcome diario + alerta misses Telegram (F43)
POST /api/v1/reports/weekly                                    # informe semanal → Telegram (F47)
POST /api/v1/margin/check                                      # vigilante de margen → Telegram (F49)
GET  /api/docs
```

Auth: header `X-API-Key` obligatorio si `API_KEY` está seteada (desactivada en dev).

## Análisis LLM (supply-chain)

3 llamadas por análisis: Business → Risk → Verdict. Tier determinista (mcap ≥$200B = Tier 1,
$5-200B = Tier 2/3) + contexto XBRL compacto (P/E, P/B, P/S, EV/EBITDA reales de los estados).

Veredicto forzado y asimétrico:

- `HIDDEN BUY` — proveedor estratégico infravalorado (monopolio accidental, Tier 2/3)
- `CONTRARIAN SELL` — sobrevalorada o riesgo de suministro crítico expuesto
- `HOLD` — sólida a precio justo
- `FRAGILE ALERT` — mega-cap con dependencia externa peligrosa

Sesgo anti-hype: los Tier 1 requieren métrica XBRL infravalorada o foso no evidente para BUY;
sin datos duros → HOLD/ALERT por defecto.

Golden set (calibración, `tests/fixtures/golden_set.json`, escala oficial SIX_LEVELS).
Eval T11 (3 modelos, 6 tickers): deepseek-v4-flash 66.7% a $0.024,
qwen3-30b-a3b 66.7% a $0.090, gemini-2.5-flash 50% a $0.059 — deepseek gana en coste con igual accuracy.
Fase 40: outcome tracking mide cada veredicto contra el mercado (`score_verdicts`) y
`refresh_golden_set` propone casos validados por precio con gate humano (--write).

## Comandos

```bash
python manage.py fetch_10k --ticker MSFT          # 10-K completo + extracción NLP (Items 1/1A/3/7)
python manage.py fetch_sec_tickers                # mapa de entidades SEC: rellena cik/name/exchange
python manage.py fetch_sec_tickers --create-missing  # además crea filas para el universo SEC completo
python manage.py analyze_10k --ticker MSFT        # análisis Deep NLP + dependencias estructurales
python manage.py calibrate_tribunal --ticker MSFT # tribunal contra golden set (--batch, --model)
python manage.py screen_market --limit 100        # batida FMP: FCF > 8%, D/E < 1, growth > 10%
python manage.py screen_market --universe-file universe.txt  # plan B: universo local (cascada XBRL)
python manage.py fetch_universe                   # S&P 400 + 600 desde Wikipedia → universe_mid_small.txt
python manage.py dump_universe                    # 100 tickers aleatorios del universo SEC local → local_universe.txt
python manage.py monitor                          # Portfolio Monitor: tribunal watchlist + Telegram
python manage.py evaluate --ticker MSFT           # francontirador: tribunal + expansión de rationale
python manage.py score_verdicts                   # outcome tracking: veredictos vs mercado + alerta misses (--months 6)
python manage.py refresh_golden_set               # golden set dinámico: propone, --write añade
python manage.py sweep_sec                        # Caza Total F42: universo SEC completo, reanudable
python manage.py sweep_sec --offset 3000 --chunk 1000   # lote nocturno (n8n cron)
```

`fetch_sec_tickers` usa `company_tickers_exchange.json` de la SEC (gratis, sin key)
y solo rellena campos vacíos: no pisa metadatos enriquecidos por FMP.

## MCP (FastMCP host :8602 / interno :8002, stdio/SSE/streamable-http)

22 tools para subagentes LLM — wrappers finos sobre los services. En docker
corre con `--transport http` (endpoint `http://localhost:8602/mcp`, consumible
por opencode/Claude como MCP remoto); stdio y SSE siguen disponibles.

| Tool | Qué da |
|---|---|
| `get_ratios(ticker)` | Ratios del último anual (liquidez, márgenes, ROE/ROA, FCF) |
| `get_piotroski_f_score(ticker)` | F-Score 0-9 vs año anterior |
| `get_altman_z_score(ticker)` | Z-Score + zona (safe/grey/distress); N/A bancos |
| `get_valuation(ticker)` | P/E, P/B, P/S, EV/EBITDA, dividend yield |
| `get_latest_10k_context(ticker)` | Item 1 + 1A del 10-K limpio para LLM |
| `analyze_supply_chain(ticker)` | Análisis LLM: proveedores/clientes/riesgos |
| `get_portfolio_positions(ticker?)` | Posiciones activas (solo lectura) |
| `search_company_news(ticker)` | Radar SearXNG (hasta 7 noticias) |
| `get_latest_verdict(ticker)` | Último veredicto del Tribunal + rationale |
| `get_verdict_history(ticker)` | Historial auditable (deriva del comité) |
| `get_ingestion_health()` | Ledger estructural + corridas 24h/7d |
| `evaluate_ticker(ticker)` | ⚠️ Tribunal completo: 1-5 min, ~$0.004 |
| `get_tribunal_scorecard()` | Hit-rate y alpha mediano del comité (Fase 40) |
| `get_position_proposal(ticker)` | Sizing determinista: caps 5/3/1.5% + guardas (Fase 40) |
| `get_insider_activity(ticker, days?)` | Compras Form 4 de insiders + nota para el Quant (Fase 44) |
| `get_dividend_profile(ticker)` | Racha, payout y etiqueta aristócrata (Fase 45) |
| `get_company_brief(ticker, days?)` | ⭐ TODO el contexto del Quant en una llamada (Fase 46) |
| `get_portfolio_stress()` | Estrés de cartera: P/L, caps, Altman, ancla (F50) |
| `get_quality_trends(ticker, years?)` | Piotroski F + Altman Z multi-año con mcap histórico (F52) |
| `get_sweep_compare(days?, limit?)` | Candidatos del sweep lado a lado (F52) |
| `get_sector_rotation(months?)` | Deriva sectorial del radar por semana ISO (F52) |
| `get_upcoming_events(days_ahead?)` | Ex-divs proyectados y ventanas de filing (F52) |

Auth opcional SSE/http: `MCP_AUTH_TOKEN=<token>` en `.env` → exige
`Authorization: Bearer <token>`. Sin variable, LAN abierta como siempre.
Cliente stdio local no requiere token.

## Skills Deterministas (scoring)

Matemática pura, cero IA. `GET /api/v1/companies/{ticker}/scoring` devuelve sobre el último
anual (10-K) y el anterior:

- `piotroski_score` (0-9) — rentabilidad, apalancamiento/liquidez y eficiencia. `None` si falta
  cualquier dato crítico (nada de scores parciales engañosos).
- `altman_z_score` + `altman_zone` — Z público no financiero: safe (>2.99), grey (1.81-2.99),
  distress (<1.81). `None` ante market cap inválido o componentes ausentes.

Funciones puras en `apps/fundamentals/services/scoring.py` con defensas anti-NaN/Inf/None y
divisiones por cero blindadas.

## Portfolio

`apps/portfolio` expone las posiciones del inversor (`Position`: precio medio, acciones,
fecha de entrada, status ACTIVE/CLOSED) vía `GET /portfolio/positions` y
`/portfolio/positions/{ticker}`. Las filas se registran en el **admin Django**
(`Position` es el único modelo escribible por doctrina, Fase 73). El orquestador las lee
para evaluar margen de seguridad contra `/valuation` y `/scoring`.

La vista agregada `GET /portfolio/stress` (F50) compone la cartera activa en una tabla
por ticker — lotes DCA sumados, P/L latente a precio actual (fallback coste medio si no
hay precio), peso vs cap del nivel de veredicto (mitad en zona Altman distress), zona
Altman y upside contra el ancla de fair value. El informe semanal añade el bloque
compacto 💼 con totales y solo anomalías: brechas de cap ⚠️, posición bajo veredicto
no-BUY 🚫, distress 🚨 y cheap 💎.

## Panel visual (F51)

El admin de Django (tema django-unfold, ya montado) es la cara del motor:

- **`/admin/dashboard/` — Panorama:** portada mixta que consume el digest semanal
  (`build_weekly_report`) como única fuente: cartera con estrés F50 (P/L, peso vs cap,
  Altman, upside, anomalías ⚠️🚫🚨💎), actividad del Tribunal 7d (veredictos, drift,
  outcomes hit-rate) y salud de ingesta. Cero lógica de negocio en la vista.
- **`/admin/panorama/empresa/{ticker}/` — Detalle empresa:** brief compuesto F46 por
  secciones (veredicto, scoring, propuesta de sizing, valuación, ratios, dividendos e
  insiders, precisión del nivel) + sparkline SVG server-side de los últimos ~180
  cierres con el ancla de fair value dibujada como línea punteada (el ancla entra en
  la escala: siempre visible). Enlace "Abrir" desde el changelist de empresas.
- CRUD completo de los modelos F42-F50 registrado con listados/filtros idiomáticos:
  TribunalVerdict, VerdictOutcome, MarginAlert, IngestionRun, SweepSurvivor,
  InsiderTransaction, IngestionBlock.
- **`/admin/radar/` — Radar (F52):** candidatos del sweep últimos 7 días con P/E,
  EV/EBITDA y FCF yield lado a lado + rotación sectorial (joyas por SIC-2 y semana
  ISO de los últimos 6 meses).
- **`/admin/calendar/` — Calendario (F52):** ex-dividendos proyectados (mediana del
  hueco anual entre pagos) y ventanas esperadas del próximo 10-K (+366d) / 10-Q
  (+95d) sobre posiciones ∪ watchlist. Proyección determinista desde historial
  local — siempre marcada como estimada.

## Ballenas (F56)

Tres perfiles de dinero con credenciales, todos sobre disclosures PÚBLICOS,
modelados en `apps/whales`:

- **Superinversores (13F-HR):** roster seedeado de 13 filers (Berkshire,
  Scion/Burry, Pershing/Ackman, Baupost, Greenlight, Himalaya/Li Lu, Pabrai…).
  Ingesta: `docker compose exec web python manage.py ingest_13f
  [--filer=ALL|CIK|nombre] [--quarters=2]` — dedupe de enmiendas HR/A por
  reportDate, valores en USD enteros (SEC 2023), deltas
  NEW/ADDED/REDUCED/EXITED vía `quarters_delta`.
- **Políticos (STOCK Act):** roster de 7 legisladores. Ingesta: `python
  manage.py ingest_politicians [--politician=ALL|nombre] [--days 90]`.
  Scraper soberano curl_cffi (F56.c-v2) contra el feed interno BFF de la web —
  sin API key, sin coste. Idempotencia por `txId` (fallback SHA-1
  determinista); exchanges descartadas en v1; `raw_ref` guarda el payload
  crudo.
- **Insiders (Form 4):** ya ingestado por `ensure_data` con el parser XSL
  arreglado (56.a).
- **Consenso (56.d):** `GET /api/v1/whales/consensus/{ticker}` agrega las tres
  fuentes — cluster insider (≥2 reporteros, ≥$10k), deltas 13F positivos con
  ticker resuelto por nombre y compras STOCK Act. Flag
  `[SYSTEM FLAG: WHALE CONSENSUS]` inyectado en el módulo QUANT del Tribunal y
  bloque 🐋 en las alertas diarias. Tool MCP: `get_whale_consensus`.

## Fase 57 — Epistemología, Descubrimiento y Prudencia

Tres bloques que cierran el ciclo completo del Tribunal: juzgar sus tesis en el
tiempo, descubrir por su cuenta y proponer sin autogobernarse.

### Epistemología del veredicto (Bloque A)

- `VerdictOutcome.thesis_state` (VIGENTE/CUMPLIDA/VENCIDA/INVALIDADA): la
  causalidad teleológica de cada tesis, juzgada comparando el snapshot
  fundamental al emitir el veredicto contra la realidad presente (XBRL).
  CUMPLIDA = el precio cruza el fair_value; INVALIDADA = corrupción de
  premisas (margen −3pp, D/E +0.5 o >1.5, ingresos −5%, inventario +30%;
  reglas de deuda excluidas para SIC financiero).
- `ThesisTransition` append-only: la historia no se reescribe, se evalúa.
- `SystemEvent` (kind: thesis/score/error/proposal/discovery) + `dedup_key`
  (huella causal): registro auditable único de todo lo que el sistema juzga
  de sí mismo. El endpoint `POST /alerts/error` persiste antes de Telegram.
- Corre por `run_daily_scoring()` (WF 06, L-V 11:00).

### Descubrimiento proactivo (Bloque C)

- Grafo proveedor→cliente de los 10-Ks: `centrality_candidates()` resuelve
  cada nombre a empresa ANTES de agrupar (variantes del mismo proveedor se
  fusionan) y filtra in-degree ≥ 2 clientes distintos.
- Filtro de sustancia (FCF > 8%, D/E < 1, mcap ≤ $50B, financiero excluido) +
  filtro de ruido (SearXNG, ≥4/7 titulares = "de moda") → `DiscoveryQueue`
  con `discovery_score` determinista (jerarquía, no veredicto).
- `process_discovery_queue --limit N`: despierta al Tribunal con cap por
  corrida de 5 (protección API) y **sin techo semanal** — el top-5 semanal
  (⭐) se marca por puntuación, el resto (•) se informa igual.
- Referencia completa: `docs/descubrimiento.md`.

### Prudencia operativa (Bloque B)

- `run_prudence_monitor` (CLI/CRON): `scan_fundamental_inflections()` +
  `audit_scorecard_health()` consolidados en un Telegram silencioso si nada cruza.
- **Techo BUY** (OR): margen bruto −1.5pp acumulado en 2 trimestres (10-Q;
  fallback YoY anual con los mismos umbrales) o inventario +20% YoY con
  ingresos desacelerando → `CONSIDER_TRIM_OR_SELL`.
- **Reversión SELL** (AND estricta, veredicto >90 días): D/E < 1.0 Y margen
  +2pp Y ingresos acelerando → `RE_EVALUATE_TRIBUNAL`.
- **Scorecard guard**: fuente o modelo con hit-rate < 40% y ≥5 veredictos
  madurados → `SCORECARD_DEGRADATION`. Solo re-alerta si empeora.
- Idempotencia por huella causal (`dedup_key = grupo:entidad:acción:hash de
  señales`): condiciones idénticas jamás re-proponen, sea cual sea la cadencia.
- El sistema SOLO PROPONE (`SystemEvent.kind=PROPOSAL`): la soberanía del
  criterio es del operador — cero auto-mutaciones de prompts o umbrales.

## Fase 74 — Memoria del comité en los prompts

Cierre del bucle de aprendizaje estilo TradingAgents, versión determinista (sin
Reflector LLM): al deliberar, `past_lessons()` inyecta en **Devil y CIO** un
bloque `MEMORIA DEL COMITÉ (verificados)` — las últimas 3 tesis del ticker
(veredicto, estado de tesis VIGENTE/CUMPLIDA/VENCIDA/INVALIDADA, alpha
madurado) + 2 lecciones terminales de otros tickers (INVALIDADA primero, con
la `reason` causal de `ThesisTransition`). Una REGLA dura aparece si hay
INVALIDADA: un BUY sobre tesis invalidada exige justificar qué cambió. El
bloque viaja con los informes a la compuerta del Juez (mismos inputs).
Coste ~0 LLM: builder puro sobre `TribunalVerdict`/`VerdictOutcome`/
`ThesisTransition`; tickers vírgenes → bloque vacío, cero tokens. Las
calibraciones del golden set corren con `use_memory=False`
(reproducibilidad); veredictos `calibrate` y `UNPARSEABLE` nunca entran en
la memoria. Filtro point-in-time `as_of` diferido hasta que exista backtest.

## Fase 76 — Grounding check del RATIONALE

Anti-alucinación numérica post-hoc, patrón TradingAgents (snapshot verificado
que el analista debe citar), versión post-hoc determinista: al cerrar cada
corrida, `check_grounding()` extrae las cifras del RATIONALE y las contrasta
contra el haystack que el CIO/Juez vio realmente (4 informes + memoria).
Cifra cuya NINGUNA interpretación (dual ES/EN, unidades K/M/MM/B, tolerancia
±0.05 / 1dp) aparece en el input → `SystemEvent(kind=llm, gate=grounding)`
con el raw citado (cap 5) y conteo total. **Report-only**: jamás bloquea el
veredicto ni muta el RATIONALE almacenado (doctrina verbatim); silencio =
aprobación (sin ruido de ledger); fallo del check = warning, jamás rompe la
corrida (telemetría best-effort). Techos documentados: no verifica aritmética
derivada; la lectura dual de separadores es permissiva. Calibraciones del
golden set también emiten (telemetría honesta de calidad de grounding).
Cobertura: grounding.py 100% de líneas.

## Fase 75 — Compuerta C: réplica-debate por conflicto factual

Cierre del gap de debate identificado vs TradingAgents (bull↔bear con juez),
adaptado a nuestra doctrina: el Devil **rechaza la tesis en cada corrida por
diseño**, así que la compuerta C solo se activa cuando declara conflicto
FACTUAL (`stance="CONTRADICT"` — "tus datos están desmentidos"), no mero
rechazo thesis-level. En ese caso el Quant emite UNA réplica (refuta o
concede, ≤120 palabras, solo datos ya verificados) y el CIO — o el Juez de
compuerta A si hay escalada — sentencia con la transcripción `DEBATE
QUANT-DEVIL` (doctrina "mismos inputs"). El contrato de salida vive en
código (el export n8n del comité está en `legacy/`); `stance` ausente o
inválido → `NEUTRAL` (compat total, la compuerta jamás dispara por error).
Fallo de la réplica → degradación sin transcript, corrida continúa, evento
`replica_ok=False`. Ledger: `SystemEvent(kind=llm, gate="C")` por activación.
El transcript entra al haystack del grounding (cifras citadas de la réplica
son legítimas). Coste: +1 llamada LLM (~$0.002, 10-60s) SOLO en corridas con
conflicto factual declarado.

## Calidad

```bash
uv run ruff format . && uv run ruff check .
uv run ty check
uv run pytest -q
```

- Tipado estricto obligatorio; pragmas `# ty: ignore[...]` solo en fronteras de terceros (ORM dinámico, openbb).
- Modelos idempotentes: unique constraints a nivel DB, ingestión con `get_or_create`.
- Lógica de negocio en funciones puras (`apps/*/services/`); views solo serializan.
- Migraciones SOLO aditivas (Postgres exclusiva del backend).

## Despliegue: cambios de `.env`

Los servicios montan `.env` vía `env_file` de Compose, que solo se inyecta al **crear**
el contenedor. Tras editar `.env` NO basta `docker compose restart web`: hay que
recrear — `docker compose up -d web mcp --force-recreate`.

## Arquitectura

```
n8n (cron/orquestación) ──HTTP──▶ web (Django+Ninja) ──▶ services (puros) ──▶ openbb ──▶ SEC EDGAR / Yahoo / CBOE
                                        │   │                                        (XBRL 10-K/10-Q, precios)
                                        │   └──▶ OpenRouter (deepseek-v4-flash) ── supply-chain analysis
                                        ▼
                              Postgres (única fuente de verdad)

Workflows n8n (`n8n_workflows/`): `01_daily_ingestion` (cron 02:00),
`02_investment_committee` (tribunal multi-agente: Quant → Supply Auditor →
Geopolitical Analyst → Devil's Advocate → CIO Verdict, tools MCP vía FastMCP :8002 interno),
`03_portfolio_monitor` (El Verdugo, 23:00 diario),
`04_ticker_ingestion` (ETL manual: registra empresa + precios + financials
anuales/trimestrales + contexto 10-K) y
`05_semantic_radar` (cron 1h: RSS Yahoo por ticker → POST /api/v1/nlp/headlines),
`06_score_verdicts` (cron 10:00 diario → outcome tracking + alerta misses + vigilante de margen) y
`07_weekly_report` (lunes 10:00 → informe semanal a Telegram).

Para añadir una empresa nueva: ejecuta el workflow "Ticker Ingestion" en n8n
con payload `{"ticker": "ORCL"}`.

Notas n8n: imagen pineada `n8nio/n8n:2.34.6`; el entrypoint del servicio aplica
un parche al rate limit OAuth del SDK MCP (hardcoded 50/15min en
`@modelcontextprotocol/sdk` → 5000) para evitar el bloqueo de `opencode mcp auth`
cuando varios procesos refrescan tokens. Regla: mantener UNA sola sesión opencode
conectada al MCP de n8n a la vez.
```

Ver `TODOS.md` para el roadmap diferido.
