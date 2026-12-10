<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/hero.svg">
    <img alt="slow-investor: motor de inversión deep value con un tribunal multi-agente que mide sus veredictos contra SPY" src="./docs/assets/hero-mobile.svg" width="840">
  </picture>
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Django 5.2" src="https://img.shields.io/badge/django-5.2-092E20?style=flat-square&logo=django&logoColor=white">
  <img alt="PostgreSQL 16" src="https://img.shields.io/badge/postgresql-16-4169E1?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="Más de 1.600 tests" src="https://img.shields.io/badge/tests-1.600%2B-2ea043?style=flat-square">
  <img alt="25 herramientas MCP" src="https://img.shields.io/badge/MCP-25%20tools-6f42c1?style=flat-square">
  <img alt="Estado: investigación, compras congeladas" src="https://img.shields.io/badge/status-research%20%C2%B7%20buys%20frozen-e3b341?style=flat-square">
</p>

**Un motor de inversión deep value que se mide contra el S&P 500.**
Ingesta de filings SEC, scoring determinista, tribunal multi-agente y medición de cada veredicto contra SPY. Si no demuestra alpha, no escala: se congela y se audita.

> **Este README no vende una rentabilidad.** El sistema está en investigación y, a la fecha del último informe, no bate a SPY. Ese resultado incómodo es parte del producto: un motor que solo publica aciertos no es un motor de inversión, es marketing.

## Qué es

`slow-investor` es un **backend de investigación fundamental** para una cartera personal. No es una app de trading ni un chatbot que opina sobre acciones. Es un pipeline reproducible que convierte datos primarios en decisiones auditables y, después, mide si esas decisiones sirvieron.

| Es | No es |
|---|---|
| Un motor API-first de análisis fundamental y filings SEC. | Una señal de compra, un fondo o asesoramiento financiero. |
| Un tribunal multi-agente con veredictos de seis niveles y rationale trazable. | Un LLM al que se le pide "analiza esta empresa" sin datos duros. |
| Un laboratorio de medición: point-in-time, benchmark SPY y alpha con intervalo de confianza. | Una promesa de alpha o un backtest de escaparate. |
| Un sistema local-first: Postgres, n8n, SearXNG y FinBERT en tu máquina. | Un SaaS que depende de una API opaca para decidir. |

## El bucle

1. **Ingesta.** SEC EDGAR/XBRL (10-K, 10-Q, Form 4, 13F), precios ajustados, dividendos, earnings y titulares RSS. Todo aterriza en Postgres.
2. **Scoring determinista.** Piotroski F-Score, Altman Z-Score, ratios, valor intrínseco (DCF/Graham) y flags de riesgo calculados en Python, no por el LLM.
3. **Tribunal.** Quant, Supply Auditor, Geopolitical Analyst, Devil's Advocate y CIO deliberan con los mismos informes. Un Juez resuelve las compuertas de escalada.
4. **Veredicto.** Seis niveles, `temperature 0.0`, rationale con grounding numérico y registro append-only de la tesis.
5. **Táctica.** Sizing risk-first, blueprint de entrada/stop/objetivo, broker paper y ledger shadow. El fair value actúa como techo.
6. **Outcome.** Cada veredicto madura contra SPY; la memoria del comité y el monitor de prudencia alimentan la siguiente ronda.

<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/pipeline.svg">
    <img alt="Pipeline: fuentes SEC y de mercado alimentan Postgres, el scoring determinista y el Tribunal; la decisión pasa a tácticas y broker paper, y el outcome vuelve al scoring" src="./docs/assets/pipeline-mobile.svg" width="840">
  </picture>
</p>

*Fig. 1 — De datos primarios a outcome medido. El retorno del outcome vuelve al scoring y a la memoria del comité.*

## Arquitectura

El sistema se organiza en cuatro capas. La regla es que la lógica de negocio no vive en el workflow, ni en la view, ni en el prompt.

| Capa | Piezas | Frontera |
|---|---|---|
| **Clientes** | n8n, agentes MCP, admin de Django | Disparan trabajo; no implementan decisiones. |
| **Borde** | API Django-Ninja, servidor FastMCP | Serializan, autentican y validan; delegan. |
| **Dominio** | `apps/*/services/`: fundamentales, Tribunal, tácticas, ballenas, descubrimiento | Lógica pura y testeable, sin saber quién la llama. |
| **Adaptadores** | openbb, OpenRouter, FinBERT, SearXNG, Alpaca | Aíslan lo externo; el dominio no depende de un proveedor. |

Postgres es la única fuente de verdad. `TribunalVerdict`, `ThesisTransition`, `SystemEvent` e `IngestionRun` forman un ledger append-only: la historia se añade, no se reescribe. n8n puede fallar y reintentar; el comité se invoca por `POST /tribunal/evaluate` y la decisión no está escondida en un nodo. La única mano que registra cartera es la del operador en el admin.

<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/architecture.svg">
    <img alt="Arquitectura en cuatro capas: n8n, agentes MCP y admin entran por la API Django-Ninja y FastMCP; los servicios puros del dominio usan adaptadores de openbb, OpenRouter, FinBERT y Alpaca; Postgres es la única fuente de verdad" src="./docs/assets/architecture-mobile.svg" width="840">
  </picture>
</p>

*Fig. 2 — Arquitectura. Clientes, borde, dominio y adaptadores; Postgres como fuente de verdad. El dominio no depende de n8n, del LLM ni del broker.*

## El Tribunal

El núcleo no es un prompt largo: son **cinco roles con información distinta** y un Juez que solo entra cuando hay una razón explícita.

| Rol | Responsabilidad |
|---|---|
| **Quant** | Métricas, valuación, calidad del negocio y señales duras del snapshot XBRL. |
| **Supply Auditor** | Proveedores, clientes, concentración y riesgo estructural de la cadena de suministro. |
| **Geopolitical Analyst** | Riesgo país, regulación, aranceles y exposición geográfica. |
| **Devil's Advocate** | Rechaza la tesis por diseño. Si detecta un conflicto factual, dispara la compuerta C. |
| **CIO** | Propone el veredicto final y el rationale que queda almacenado. |
| **Juez** | Decide las compuertas A (confianza baja), B (riesgo de capital) y C (debate Quant-Devil). |

La doctrina es explícita:

- **Mismos inputs.** Quant, Supply y Geo corren en paralelo; Devil y CIO reciben los mismos informes. El Juez audita con la misma evidencia.
- **Cero cifras inventadas.** El grounding check contrasta cada número del rationale contra el haystack que vio el modelo. Report-only: no bloquea el veredicto, pero deja telemetría honesta.
- **Flags en Python.** `VALUE TRAP`, `DOMINANT BUNKER`, `VOLATILE HYPERGROWTH` y los perfiles sectoriales se calculan en código, no con heurística de prompt.
- **Memoria del comité.** Las últimas tesis del ticker y las lecciones de tesis invalidadas viajan en el prompt del Devil y del CIO. Un BUY sobre una tesis invalidada exige justificar qué cambió.
- **Auditoría append-only.** `TribunalVerdict`, `ThesisTransition` y `SystemEvent` registran qué se juzgó, cuándo y por qué. La historia no se reescribe.

<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/tribunal.svg">
    <img alt="Flujo del Tribunal: Quant, Supply y Geo informan al Devil's Advocate, que pasa la tesis al CIO; el Juez emite el veredicto de seis niveles y puede escalar de vuelta al CIO" src="./docs/assets/tribunal-mobile.svg" width="840">
  </picture>
</p>

*Fig. 3 — El Tribunal. Las compuertas A, B y C son la válvula de escape hacia el Juez.*

### Escala de veredictos

| Nivel | Lectura |
|---|---|
| `STRONG_BUY` | Búnker financiero, dominio competitivo y precio con margen de seguridad. |
| `BUY` | Tesis sólida con evidencia suficiente. |
| `SPECULATIVE_BUY` | Atractivo, pero con datos incompletos o riesgo relevante. |
| `WEAK_SELL` | La tesis se deteriora; no hay margen para mantener. |
| `SELL` | Valor destruido o riesgo de suministro crítico. |
| `TOXIC` | Quiebra, fraude o single point of failure letal. |

No existe `HOLD`. El sistema está obligado a mojarse.

## Patrones agénticos

El comité no es un prompt con cinco nombres y un Juez de adorno. Es una composición de patrones que limitan lo que un LLM puede hacer y hacen visible el desacuerdo.

| Patrón | Dónde vive | Qué evita |
|---|---|---|
| **Fan-out / fan-in** | Quant, Supply y Geo en paralelo; Devil recibe y contrasta | Un único punto de vista. |
| **Revisión adversarial** | El Devil rechaza por diseño; si hay conflicto factual, dispara C y el Quant replica una vez | Sesgo de confirmación. |
| **Compuertas de escalada** | A confianza baja, B riesgo de capital, C conflicto Quant-Devil; el Juez solo entra con causa | Coste y latencia sin motivo. |
| **Memoria + grounding** | Tesis previas y lecciones en los prompts del Devil y del CIO; grounding numérico report-only | Repetir errores e inventar cifras. |

Los cuatro se encadenan en la misma corrida: el fan-out alimenta al Devil, la compuerta C abre la réplica, el Juez decide y la memoria vuelve al prompt. No hay autoaprendizaje que reescriba prompts, umbrales o cartera. La memoria es contexto, no un fine-tune. El grounding check no bloquea el veredicto: deja telemetría para auditar. El sistema propone; el operador decide.

<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/patterns.svg">
    <img alt="Cuatro patrones agénticos: fan-out/fan-in de Quant, Supply y Geo hacia Devil; revisión adversarial con compuerta C; compuertas A, B y C hacia el Juez; memoria y grounding en el bucle de veredicto y outcome" src="./docs/assets/patterns-mobile.svg" width="840">
  </picture>
</p>

*Fig. 4 — Patrones agénticos. Paralelismo, revisión adversarial, compuertas de escalada y memoria con grounding: cuatro límites al LLM, no cuatro adornos.*

## Qué lo hace distinto

- **Determinismo antes que opinión.** Métricas y flags se calculan en Python; el LLM interpreta, no inventa contabilidad. Los veredictos son reproducibles con los mismos datos.
- **Point-in-time de verdad.** El precio base de una señal es el último cierre anterior o igual al veredicto, no el cierre del día. Sin mirar al futuro.
- **Grounding numérico.** Si una cifra no aparece en los informes que vio el modelo, queda registrada como sospechosa. La telemetría es parte del resultado.
- **Coste controlado.** Routing de tres niveles en OpenRouter: percepción, operativo y frontera. Una deliberación ronda los **$0,004** y tarda 1-5 minutos.
- **Soberanía local.** Postgres, n8n, SearXNG y FinBERT corren en la máquina. Las claves externas son opcionales; el sistema degrada con fallbacks.
- **Un solo lugar para escribir cartera.** Las posiciones se registran en el admin de Django. Ni el LLM ni un endpoint mutan la cartera por su cuenta.

## Capa táctica

La decisión no termina en el veredicto. La capa táctica convierte una tesis en un ticket con riesgo acotado y después lo audita.

| Pieza | Qué hace |
|---|---|
| `TradeBlueprint` | Entrada, stop, objetivo y tamaño. Riesgo por trade del 0,5%, máximo 10 posiciones y cap sectorial del 25%. |
| `ShadowTrade` | Ledger paralelo para medir la estrategia sin ejecutar capital. |
| `TradeAutopsy` | MAE/MFE y clasificación del stop con ventana contrafactual. |
| `backtest_v2` | Walk-forward 2023-2026 sobre 300 empresas, con slippage de 5 pb y datos point-in-time. |
| Alpaca paper | Espejo de posiciones, trailing y órdenes OCO. Opcional; el sistema funciona sin broker. |

El backtest v2 tampoco supera a SPY en ningún tramo. Por eso, desde el **16 de noviembre de 2026**, las compras nuevas están congeladas (`TACTICAL_BUY_PAUSED=true`). Salidas, trailing, sincronización, OCO, ingesta, Tribunal y medición siguen operativos.

## Ciclo de vida de una tesis

Un veredicto es una hipótesis con fecha. El sistema la mide con precios point-in-time y la convierte en una transición de estado, no en una narrativa que se puede reescribir.

| Estado | Criterio | Lectura |
|---|---|---|
| `VIGENTE` | Dentro del horizonte de 6 meses y premisas intactas | La tesis sigue viva. |
| `CUMPLIDA` | El precio cruzó el fair value | Convergencia con el valor intrínseco. |
| `VENCIDA` | Horizonte superado sin reconocimiento del mercado, fundamentales intactos | El mercado no acompañó; no es lo mismo que estar equivocado. |
| `INVALIDADA` | Las premisas originales se corrompieron | La tesis se rompió; la lección viaja al siguiente prompt. |

Cada salto se registra en `ThesisTransition` (append-only). El outcome alimenta la memoria del comité y el monitor de prudencia; la siguiente deliberación recibe las lecciones, no una versión editada del pasado. El KPI oficial se mide a 63 sesiones contra SPY; a menor plazo hay ventanas de 15 y 30 sesiones con intervalo de confianza.

<p align="center">
  <picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/lifecycle.svg">
    <img alt="Ciclo de vida de una tesis: veredicto, outcome point-in-time, ThesisTransition append-only y memoria; estados VIGENTE, CUMPLIDA, VENCIDA e INVALIDADA; KPI a 63 sesiones contra SPY" src="./docs/assets/lifecycle-mobile.svg" width="840">
  </picture>
</p>

*Fig. 5 — Ciclo de vida. La tesis se mide, se clasifica y vuelve como memoria; el veredicto no es el final del proceso.*

## Otras capas

- **Ballenas.** 13F de superinversores, compras de políticos vía STOCK Act y Form 4 de insiders. El consenso se agrega por ticker y se inyecta en el módulo Quant y en las alertas diarias.
- **Descubrimiento.** El grafo proveedor-cliente extraído de los 10-K resuelve variantes del mismo proveedor, filtra ruido y encola candidatos con un score determinista. El Tribunal decide después.
- **Prudencia.** El monitor detecta inflexiones fundamentales (techo BUY, reversión SELL) y degradación del scorecard. Solo propone: no muta prompts, umbrales ni cartera por su cuenta.

## Estado real

Último informe canónico: **16 de noviembre de 2026**. Benchmark: SPY con cierre ajustado. Alpha = retorno del ticker menos retorno de SPY en la misma ventana de sesiones.

| Horizonte | n | Alpha mediano | IC 95% de la mediana |
|---|---:|---:|---:|
| 15 sesiones | 363 | **−2,32 pp** | [−3,09; −0,90] |
| 30 sesiones | 280 | **−3,10 pp** | [−4,39; −1,73] |
| 63 sesiones (KPI oficial) | 0 | pendiente | — |

**Lectura sin maquillaje:**

- El sistema **no bate a SPY** en ninguna ventana medible. El intervalo de confianza excluye cero en 15 y 30 sesiones.
- Acierta más detectando perdedores que ganadores: las señales de venta aciertan 64,7%; las de compra, 39,4%.
- De 43 trades cerrados, la mediana fue **−4,68%** y el acierto del 27,9%.
- El scorecard interno anterior (+0,29 pp) comparaba contra el universo local, no contra SPY. Corregir ese sesgo explicó casi 3 pp de la diferencia.
- El KPI de 63 sesiones no tenía muestra suficiente en el último informe: el historial de veredictos empieza el 23 de agosto de 2026.

**La decisión operativa:** no descongelar por optimismo. El siguiente paso es que madure el KPI de 63 sesiones y decidir con evidencia si la línea cuantitativa merece otra iteración o se abandona. La infraestructura sigue viva para medir, no para aumentar exposición.

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.12, Django 5.2 LTS, Django-Ninja |
| Datos | PostgreSQL 16, openbb 4.7: SEC/XBRL, yfinance, CBOE, FMP; fallbacks Tiingo y Alpha Vantage |
| LLM | OpenRouter con routing por rol: `deepseek-v4-flash` (percepción), `deepseek-v4-pro` (operativo), `kimi-k3` (frontera) |
| NLP | FinBERT local en GPU (`ProsusAI/finbert`) para sentimiento de titulares |
| Orquestación | n8n; el comité se invoca por API, no se esconde en un nodo |
| Observabilidad | Loki, Promtail y Grafana; ledger propio en `SystemEvent` e `IngestionRun` |
| Calidad | Ruff, Ty (tipado estricto), prek, pytest + pytest-django (1.600+ tests) |
| Panel | Django admin con django-unfold: panorama, empresa, radar, calendario y cartera |

## Quickstart

Requisitos: Docker, Docker Compose y [uv](https://docs.astral.sh/uv/). Las claves externas son opcionales para arrancar; el sistema tiene defaults de desarrollo.

```bash
uv sync
uv run prek install -f
cp .env.example .env

docker compose up -d --build
docker compose run --rm web python manage.py migrate
docker compose run --rm web python manage.py createsuperuser  # opcional: admin
```

La migración es explícita: el proyecto no aplica migraciones automáticamente al arrancar. El esquema es aditivo y Postgres es la única fuente de verdad.

| Servicio | URL local | Nota |
|---|---|---|
| API | http://localhost:8600 | `/health`, `/api/docs` (OpenAPI) |
| Admin | http://localhost:8600/admin/ | Panorama y registro de posiciones |
| MCP | http://localhost:8602/mcp | 25 herramientas para agentes |
| n8n | http://localhost:5681 | Orquestación y cron |
| Grafana | http://localhost:3002 | Observabilidad |
| Postgres | localhost:5433 | Host; interno `db:5432` |
| NLP / Kronos | 8601 / 8603 | Servicios internos de sentimiento y timing experimental |

Primer veredicto (cuesta tiempo y unos centavos):

```bash
docker compose exec web python manage.py evaluate --ticker MSFT
```

Para añadir una empresa al universo, ejecuta el workflow de ingesta en n8n con `{"ticker": "ORCL"}` o usa `fetch_10k` / `POST /companies/{ticker}/ensure-data`. Antes de operar, revisa `docs/manual-operador.md`.

## API

La API es el contrato principal. Todo lo que hace el sistema se puede invocar sin pasar por el admin. Si `API_KEY` está seteada, manda `X-API-Key`; `/health` queda fuera.

| Dominio | Endpoints representativos |
|---|---|
| Empresas y filings | `GET /companies/{ticker}`, `GET /companies/{ticker}/filings`, `GET /companies/{ticker}/filings/latest-10k/context`, `POST /companies/{ticker}/ingest` |
| Fundamentales | `GET /companies/{ticker}/financials`, `/ratios`, `/scoring`, `/trends` |
| Valuación | `GET /companies/{ticker}/valuation`, `GET /companies/{ticker}/fair-value` |
| Tribunal | `POST /tribunal/evaluate`, `GET /companies/{ticker}/verdicts`, `/verdicts/latest`, `GET /tribunal/scorecard`, `GET /tribunal/stale-buys` |
| Cartera y táctica | `GET /portfolio/positions`, `/portfolio/stress`, `GET/POST /companies/{ticker}/trade-blueprint`, `GET /tactics/blueprints` |
| Ballenas | `GET /whales/consensus/{ticker}`, `GET /companies/{ticker}/insiders`, `/dividends` |
| Radar y calendario | `GET /radar/compare`, `/radar/sectors`, `/calendar/upcoming`, `/universe` |
| Operación | `GET /health/ingestion`, `POST /nlp/headlines`, `/alerts/daily`, `/reports/weekly`, `/margin/check` |

<details>
<summary>Ver la lista completa de endpoints</summary>

```text
GET  /health
GET  /health/ingestion
GET  /api/v1/companies/{ticker}
GET  /api/v1/companies/{ticker}/filings?form_type=&start=&end=
GET  /api/v1/companies/{ticker}/filings/latest-10k/context
GET  /api/v1/companies/{ticker}/financials?statement=&period=
GET  /api/v1/companies/{ticker}/ratios
GET  /api/v1/companies/{ticker}/scoring
GET  /api/v1/companies/{ticker}/valuation
GET  /api/v1/companies/{ticker}/fair-value
GET  /api/v1/companies/{ticker}/trends?years=5
GET  /api/v1/companies/{ticker}/prices?start=&end=
GET  /api/v1/companies/{ticker}/insiders?days=90
GET  /api/v1/companies/{ticker}/dividends
GET  /api/v1/companies/{ticker}/brief
GET  /api/v1/companies/{ticker}/verdicts
GET  /api/v1/companies/{ticker}/verdicts/latest
GET  /api/v1/companies/{ticker}/supply-chain
GET  /api/v1/companies/{ticker}/trade-blueprint
GET  /api/v1/portfolio/positions
GET  /api/v1/portfolio/positions/{ticker}
GET  /api/v1/portfolio/stress
GET  /api/v1/tactics/blueprints
GET  /api/v1/tribunal/scorecard
GET  /api/v1/tribunal/stale-buys?stale_days=30
GET  /api/v1/whales/consensus/{ticker}?days=90
GET  /api/v1/radar/compare?days=7
GET  /api/v1/radar/sectors?months=6
GET  /api/v1/calendar/upcoming?days_ahead=45
GET  /api/v1/universe
POST /api/v1/companies/{ticker}/ingest
POST /api/v1/companies/{ticker}/ensure-data
POST /api/v1/companies/{ticker}/financials/ingest
POST /api/v1/companies/{ticker}/prices/ingest
POST /api/v1/companies/{ticker}/supply-chain/analyze
POST /api/v1/companies/{ticker}/trade-blueprint
POST /api/v1/tribunal/evaluate
POST /api/v1/tribunal/score
POST /api/v1/nlp/headlines
POST /api/v1/nlp/radar-scan
POST /api/v1/alerts/daily
POST /api/v1/alerts/error
POST /api/v1/reports/weekly
POST /api/v1/margin/check
GET  /api/docs
```
</details>

## MCP

El servidor MCP (FastMCP) expone el motor a agentes como opencode o Claude. Es la puerta para que un agente consulte datos y delibere sin conocer el ORM.

- **Transportes:** HTTP en `http://localhost:8602/mcp`, además de stdio y SSE.
- **Auth:** si `MCP_AUTH_TOKEN` está seteada, exige `Authorization: Bearer <token>`. Sin la variable, la LAN queda abierta como en desarrollo.
- **Herramientas:** 25 wrappers finos sobre los services; ninguno contiene lógica de negocio propia.

| Tool | Devuelve |
|---|---|
| `get_company_brief(ticker)` | Todo el contexto del Quant en una llamada. |
| `get_intrinsic_value(ticker)` | Ancla intrínseca DCF/Graham y upside. |
| `get_trade_blueprint(ticker)` | Ticket táctico con sizing y guardas. |
| `evaluate_ticker(ticker)` | Tribunal completo (1-5 min, ~$0,004). |
| `get_tribunal_scorecard()` | Hit-rate y alpha mediano del comité. |
| `get_whale_consensus(ticker)` | Consenso de insiders, 13F y políticos. |
| `get_portfolio_stress()` | P/L, caps, Altman y ancla de la cartera. |
| `get_ingestion_health()` | Ledger de ingesta y ventanas 24h/7d. |

<details>
<summary>Ver las 25 herramientas</summary>

`get_ratios`, `get_piotroski_f_score`, `get_altman_z_score`, `get_valuation`, `get_latest_10k_context`, `analyze_supply_chain`, `get_trade_blueprint`, `get_intrinsic_value`, `get_portfolio_positions`, `get_portfolio_stress`, `get_quality_trends`, `get_sweep_compare`, `get_sector_rotation`, `get_whale_consensus`, `get_upcoming_events`, `search_company_news`, `get_latest_verdict`, `get_verdict_history`, `get_ingestion_health`, `get_tribunal_scorecard`, `get_position_proposal`, `get_insider_activity`, `get_dividend_profile`, `get_company_brief`, `evaluate_ticker`.

</details>

## Automatización

n8n orquesta; no decide. Los workflows versionados en `n8n_workflows/` son:

| Workflow | Cuándo | Qué hace |
|---|---|---|
| `01 · Ingesta del Universo` | L-V 09:00 | Filings, estados, precios, 10-K, insiders y dividendos. |
| `02 · Radar Semántico V2` | L-V 09:30 | Titulares RSS, sentimiento FinBERT y joyas del sweep. |
| `03 · Outcome Scoring + Llenadas` | L-V 10:00 | Mide veredictos vencidos y sincroniza fills del broker. |
| `04 · Alertas Diarias` | L-V 10:30 | Ex-dividendos, filings próximos, BUYs caducados y ballenas. |
| `05 · Recheck de Buys` | L-V 11:00 | Re-delibera hasta 5 BUY sin refresco en 30+ días. |
| `06 · Reporte Semanal` | Lun 11:30 | Digest Telegram: embudo, drift, outcomes, scorecard y cartera. |

El comité se invoca con `POST /tribunal/evaluate`; los exports históricos del comité viven en `n8n_workflows/legacy/`. La regla de oro: n8n puede fallar y reintentar, pero la lógica de negocio vive en `apps/*/services/`.

## Comandos

| Comando | Para qué |
|---|---|
| `evaluate --ticker MSFT` | Tribunal completo + expansión del rationale. |
| `monitor` | Tribunal de watchlist + digest Telegram. |
| `score_verdicts` | Outcome tracking contra el mercado. |
| `evaluate_alpha --horizon 63` | Alpha point-in-time vs SPY con bootstrap. |
| `fetch_intrinsic_anchors` | Anclas DCF/Graham para la capa táctica. |
| `generate_trade_blueprints` | Blueprints risk-first desde veredictos BUY. |
| `shadow_ledger` / `run_trade_autopsy` | Ledger shadow y autopsia de trades. |
| `backtest_v2` | Walk-forward de la estrategia táctica. |
| `screen_market --limit 100` | Screener FCF, deuda y crecimiento. |
| `sweep_sec` | Caza total del universo SEC, reanudable. |
| `ingest_13f` / `ingest_politicians` | Ballenas: 13F y STOCK Act. |
| `calibrate_tribunal` / `refresh_golden_set` | Calibración y golden set dinámico. |

`python manage.py <comando> --help` muestra las opciones. Hay más de 40 comandos de ingesta, medición y mantenimiento.

## Calidad

```bash
uv run ruff format . && uv run ruff check .
uv run ty check
uv run pytest -q
```

- Tipado estricto obligatorio. Los `# ty: ignore[...]` se reservan para fronteras de terceros (ORM dinámico, openbb).
- Lógica de negocio en funciones puras (`apps/*/services/`); las views solo serializan.
- Modelos idempotentes: unique constraints en DB e ingesta con `get_or_create`.
- Migraciones solo aditivas. Postgres es exclusivo del backend.
- 1.600+ tests; los caminos de dinero, riesgo y medición tienen cobertura propia.

## Operación y observabilidad

La aplicación se vigila en tres circuitos separados. No comparten el mismo camino: un fallo de n8n no puede tapar una caída de la API, y una alerta de logs no depende de que el workflow de error esté vivo.

<picture>
    <source media="(min-width: 1012px)" srcset="./docs/assets/monitoring.svg">
    <img alt="Monitorización en tres circuitos: los logs de los contenedores pasan por Promtail y Loki hasta Grafana, que alimenta los dashboards y las reglas de alerta; la salud se consulta con healthchecks, /health y /health/ingestion; los errores de n8n pasan por el Error Handler a SystemEvent y Telegram" src="./docs/assets/monitoring-mobile.svg" width="840">
</picture>

*Fig. 6 — Monitorización. Los logs se centralizan en Loki y se consultan en Grafana; la salud se mide con healthchecks y el ledger de ingesta; los errores de n8n se relevan a `SystemEvent` y Telegram.*

| Circuito | Señal | Salida |
|---|---|---|
| **Logs** | `stdout/stderr` de los contenedores de compose; Promtail los descubre por `docker.sock` y los etiqueta por servicio y stream. | Loki 3.4 los indexa; Grafana 13.2 sirve los dashboards **Salud de Flujo** y **Logs**. |
| **Salud** | `GET /health` comprueba la DB; los `healthcheck` de Docker vigilan DB, web, n8n, NLP, Kronos y Loki; `GET /health/ingestion` agrega el ledger. | `depends_on: service_healthy` gatea el arranque de n8n y Grafana; el ledger muestra bloqueos y ventanas de 24h/7d. |
| **Errores** | El workflow `99 · Permanente · Error Handler` llama a `POST /api/v1/alerts/error`. | `SystemEvent` conserva la auditoría; Telegram recibe el aviso. |

Grafana evalúa el grupo `logs-errors` cada minuto: más de 5 errores reales de Django en 5 minutos, o más de 3 de n8n, sostenidos 2 minutos, disparan el contact point `n8n-relay`; el workflow `11 · 24/7 · Relay Grafana` entrega el aviso por Telegram.

- **Salud de ingesta:** `GET /health/ingestion` agrega `IngestionRun` y ventanas de 24h/7d.
- **Ledger:** `SystemEvent` registra tesis, scores, errores, propuestas y descubrimientos con `dedup_key`; las condiciones idénticas no re-alertan.
- **Alertas:** Telegram para el digest diario/semanal, margen, misses del Tribunal y anomalías de cartera.
- **Panel:** `/admin/dashboard/` (Panorama), `/admin/panorama/empresa/{ticker}/` (detalle), `/admin/radar/` y `/admin/calendar/`.
- **Despliegue:** `.env` se inyecta al crear el contenedor. Tras editarlo, no basta `restart`: `docker compose up -d web mcp --force-recreate`.

## Documentación

| Documento | Contenido |
|---|---|
| [`DESIGN.md`](DESIGN.md) | Doctrina, escala de veredictos, flags y reglas de diseño. |
| [`docs/manual-operador.md`](docs/manual-operador.md) | Ciclo diario, workflows, incidentes y qué mirar cuando algo falla. |
| [`docs/alpha-first/baseline.md`](docs/alpha-first/baseline.md) | Metodología y resultados de alpha vs SPY. |
| [`docs/alpha-first/backtest_v2.md`](docs/alpha-first/backtest_v2.md) | Walk-forward de la estrategia táctica. |
| [`docs/descubrimiento.md`](docs/descubrimiento.md) | Grafo proveedor-cliente y cola de descubrimiento. |
| [`TODOS.md`](TODOS.md) | Roadmap, auditorías y deuda técnica diferida. |

## Aviso

Proyecto personal de investigación y paper trading. **No es asesoramiento financiero, no gestiona capital de terceros y no emite señales de compra o venta.** Los resultados pasados no garantizan resultados futuros; el sistema puede estar equivocado y, de hecho, su propia medición lo demuestra. No hay licencia de reutilización declarada: el repositorio se publica como referencia. Si algo te sirve para aprender, verifica cada número.
