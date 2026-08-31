# Manual del Operador — slow_investor

> Documentación de uso personal: qué hace el sistema, cómo usarlo cada día,
> y dónde mirar cuando algo falla. Para desarrollo, ver README y TODOS.

---

## 1. El sistema en un párrafo

slow_investor es un motor de inversión *deep value* que ingesta datos de la
SEC (filings, estados financieros, precios, insiders, dividendos), los
procesa con matemática determinista (Piotroski, Altman, valuación) y un
Tribunal LLM multi-agente, y entrega veredictos de compra/venta con
propuestas de sizing. Todo corre local en Docker: Django + Postgres + n8n +
FinBERT (GPU) + Teable. Sin servicios de pago ni claves de terceros.

---

## 2. Ciclo operativo automático

El sistema funciona solo. Esto es lo que corre cada día sin intervención:

| Hora | Qué corre | Qué hace |
|---|---|---|
| 02:00 | WF 01 · Universe Ingestion | Ingesta completa del universo activo (~32 tickers): filings, estados financieros, precios, 10-K, insiders, dividendos |
| 06:00 (cada 3 días) | WF 05 · Semantic Radar v2 | Escanea titulares RSS del universo → sentiment FinBERT → joyas del sweep |
| 10:00 | WF 08 · Daily Alerts | Sincroniza cartera desde Teable → envía alertas Telegram (ex-dividendos, filings próximos, BUYs caducados, ballenas 🐋) |
| 10:00 | WF 06 · Outcome Scoring | Mide veredictos del Tribunal vencidos contra el mercado · margin watcher |
| 10:30 | WF 09 · Recheck Stale Buys | Re-delibera (hasta 5) posiciones BUY sin refresh en 30+ días — presupuesto ≤5/semana |
| Lunes 10:00 | WF 07 · Weekly Report | Digest Telegram semanal: embudo, drift de veredictos, outcomes, joyas, scorecard por fuente, cartera |
| Domingo 18:00 | WF 11 · Ciclo de Valor y Táctica | **Cadena causal**: 1) anclas intrínsecas (DCF+Graham) → 2) SOLO si tiene éxito, blueprints tácticos Risk-First cruzando veredictos BUY con las anclas nuevas |
| Domingo 19:30 | WF 12 · Descubrimiento Proactivo | Cola de descubrimiento (cap 5 evaluaciones del Tribunal MAGI) |
| Miércoles 22:00 (quincenal) | WF 10 · Monitor de Prudencia | Inflexiones fundamentales (techo BUY, reversión SELL) + salud del scorecard — pasa solo en semanas ISO impares |

**La cadena causal del valor (WF 11).** El Motor Táctico (Blueprints) **NUNCA se
ejecuta antes de calcular las Anclas Intrínsecas**. Sin ancla no hay techo
fundamental, y sin techo el Cruce Teleológico (TP técnico ≤ fair_value) no tiene
contra qué validar: el nodo de blueprints solo corre si el de anclas terminó con
éxito. Así se garantiza que toda orden táctica nazca con su margen de seguridad
fundamental.

**Cómo leer los abortos "falta de ancla fundamental"** (y sus primos "falta de
margen de seguridad", "límite de calor de cartera"): son una **medida de
protección del capital, no un bug**. El sistema solo materializa una orden donde
existen simultáneamente (1) un veredicto BUY vigente, (2) un valor intrínseco
cuantificado que sirve de techo y (3) asimetría ≥1:1.5. Si falta cualquiera de
los tres, la operación se deniega y queda registrada en `SystemEvent`
(kind=tactics). Un aborto masivo (como el visto cuando el corpus no tenía
anclas) significa "el mercado no ofrece nada comprable bajo nuestra doctrina" —
exactamente lo que un escudo disciplinario debe decir.

**Si la PC estaba apagada** a la hora de un workflow: no se recupera — pero
08/09 corren a diario, así que solo se retrasa 24h (09 tenía problema semanal,
ya corregido a diario). Los WF 10/11/12 son idempotentes por `dedup_key`: la
siguiente corrida semanal/quincenal repone lo perdido sin duplicar alertas.

---

## 3. Panel Admin NERV (`http://localhost:8600/admin/`)

### Pantallas de análisis

| Pantalla | URL | Para qué |
|---|---|---|
| **Panorama** | `/admin/dashboard/` | Portada: cartera (P/L, peso vs cap, anomalías ⚠️🚫🚨💎), Tribunal 7d, salud de ingesta |
| **Radar 電探** | `/admin/radar/` | Joyas del sweep semántico con P/E, EV/EBITDA, FCF yield lado a lado + rotación sectorial |
| **Calendario 日程** | `/admin/calendar/` | Ex-dividendos proyectados y ventanas de filing de tu universo (estimado) |
| **Evaluar 判定** | `/admin/evaluate/` | Introduce un ticker → Tribunal MAGI completo (~2 min, ~$0.004). Veredicto + 4 módulos + rationale |
| **Whales 鯨** | `/admin/whales/` | Top Convicción 90d, Flujo Partidista (D vs R), Últimos Movimientos ≥$100k, Rosters (56 políticos + 13 superinversores) |
| **Monitor 診断** | `/admin/monitor/` | Salud de ingesta: KPIs, eventos, empresas problemáticas |
| **Rendimiento 成績** | `/admin/performance/` | Scorecard del Tribunal: hit-rate por fuente, alpha por horizonte |
| **Supply Chain 供給** | `/admin/supply-chain/` | Explorador de cadenas de suministro por empresa |
| **Panorama Empresa** | `/admin/panorama/empresa/{ticker}/` | Ficha completa: veredicto, scoring, sizing, valuación, ratios, dividendos, insiders, sparkline con ancla |

### CRUD de datos

Los modelos ingestado son **solo lectura** (los escribe el pipeline, no tú).
Las posiciones de cartera se inyectan desde Teable (sync automático 10:00).
Borrar sí está permitido para higiene de datos.

**Empresas**: cada fila tiene enlace "Panorama" → ficha de análisis completa.
**Insider Transactions**: badge de lag de publicación (verde/ámbar/rojo).
**Tribunal Verdicts**: filtros por veredicto, fuente, fecha; enlace a cada
empresa.

---

## 4. Workflows n8n (`http://localhost:5681`)

### Activos (disparan solos)

| # | Nombre | Horario | Función | Si falla |
|---|---|---|---|---|
| 01 | Universe Ingestion | Diario 02:00 | GET `/universe` → POST `ensure-data` por ticker. Ingesta completa: filings, statements, precios, 10-K, insiders, dividendos | 24h después reintenta solo (diario) |
| 05 | Semantic Radar v2 | Cada 3d 06:00 | GET `/universe` → titulares RSS Yahoo → POST `/nlp/headlines` → sentiment FinBERT. Alimenta joyas y sweep | Se retrasa 3 días (pérdida mínima) |
| 06 | Outcome Scoring | Diario 10:00 | POST `/tribunal/score` mide veredictos vencidos vs mercado · POST `/margin/check` detecta cheap/overpaid | 24h después |
| 07 | Weekly Report | Lunes 10:00 | POST `/reports/weekly` → Telegram: embudo 7d, drift, outcomes, joyas, scorecard | Se pierde esa semana (re-lunes) |
| 08 | Daily Alerts | Diario 10:00 | POST `/portfolio/sync-teable` → POST `/alerts/daily` → Telegram: ex-divs, filings, BUYs caducados, ballenas | 24h después |
| 09 | Recheck Stale Buys | Diario 10:30 | GET `/tribunal/stale-buys` → hasta 5 re-deliberaciones POST `/tribunal/evaluate` (presupuesto 429 server-side) | 24h después |
| 10 | Monitor de Prudencia | Miércoles 22:00 (quincenal, semanas ISO impares) | POST `/supply-chain/prudence-monitor`: inflexiones (techo BUY, reversión SELL) + scorecard guard | Error Handler WF 99 → Telegram técnico |
| 11 | Ciclo de Valor y Táctica | Domingo 18:00 | POST `/fundamentals/ingest-anchors` → SOLO si OK → POST `/tactics/generate-blueprints`. Cadena causal inquebrantable | Error Handler WF 99 |
| 12 | Descubrimiento Proactivo | Domingo 19:30 | POST `/supply-chain/process-discovery` (cap 5 evaluaciones Tribunal) | Error Handler WF 99 |
| 99 | Error Handler | (Error Trigger) | Captura fallos de 10/11/12 → POST `/alerts/error` → SystemEvent + Telegram técnico | — |

**Nota Telegram**: el canal de Telegram vive en Django (`send_telegram_alert`).
Los endpoints de orquestación emiten sus digests con silencio doctrinal: solo
hay mensaje cuando hay novedad (anclas nuevas, blueprints generados/obsoletos,
propuestas de prudencia, joyas del discovery). Corridas sin novedad = silencio
absoluto.

### Manuales (disparas cuando quieres)

| # | Nombre | Función |
|---|---|---|
| — | Botón **Evaluar** del admin | Tribunal completo multi-agente (alternativa a la CLI `manage.py evaluate`) |
| — | Comandos CLI vía única | `manage.py evaluate / hunt / fetch_10k / analyze_10k / …` — los mismos servicios que consumen los endpoints |

Los workflows legacy 02/03/04 fueron **archivados** (cierre al orquestador):
sus JSON quedan en `n8n_workflows/legacy/` como historial.

### Qué mirar si un workflow falla

1. **n8n UI** → Executions → mira el error del nodo que falló.
2. **Panel Monitor** (`/admin/monitor/`) → salud de ingesta + empresas problemáticas.
3. **Logs del contenedor**: `docker compose logs web --since 10m`.
4. **BUDA rejects**: si hay `corrupt_rejections` en IngestionRun, los XML corruptos se descartaron limpiamente (no es bug).

---

## 5. MCP Tools (22 herramientas para subagentes LLM)

Expuestas vía FastMCP en `http://localhost:8602` (SSE) / `:8600/mcp` (HTTP).
Cualquier sesión de OpenCode puede llamarlas como herramientas nativas.

### Análisis por empresa

| Tool | Qué devuelve |
|---|---|
| `get_company_brief(ticker)` | ⭐ TODO en una llamada: veredicto, scoring, valuación, fair value, propuesta de sizing, dividendos, insiders, noticias |
| `get_ratios(ticker)` | Liquidez, márgenes, ROE/ROA, FCF |
| `get_piotroski_f_score(ticker)` | Piotroski F (0-9) del último anual |
| `get_altman_z_score(ticker)` | Altman Z + zona (safe/grey/distress) |
| `get_valuation(ticker)` | P/E, P/B, P/S, EV/EBITDA, dividend yield |
| `get_quality_trends(ticker, years)` | Piotroski + Altman multi-año con mcap histórico |
| `get_supply_chain_analysis(ticker)` | Proveedores/clientes/riesgos (LLM) |
| `get_insider_activity(ticker, days)` | Compras insider agregadas |
| `get_dividend_profile(ticker)` | Racha, payout, etiqueta aristócrata |

### Veredictos y portfolio

| Tool | Qué devuelve |
|---|---|
| `get_latest_verdict(ticker)` | Último veredicto del Tribunal |
| `get_verdict_history(ticker, limit)` | Historial de veredictos |
| `get_tribunal_scorecard()` | Precisión histórica por fuente/nivel/modelo |
| `get_position_proposal(ticker)` | Propuesta de sizing con caps |
| `get_portfolio_positions(ticker?)` | Posiciones activas |
| `get_portfolio_stress()` | Vista agregada de la cartera |
| `evaluate_ticker(ticker, model?)` | ⚠️ Tribunal completo (~$0.005, 1-5 min) |

### Ballenas y calendario

| Tool | Qué devuelve |
|---|---|
| `get_whale_consensus(ticker, days)` | Consenso insiders + 13F + políticos |
| `get_sweep_compare(days, limit)` | Joyas del sweep con métricas |
| `get_sector_rotation(months)` | Deriva sectorial del radar |
| `get_upcoming_events(days_ahead)` | Ex-divs y filings proyectados |
| `get_ingestion_health()` | Salud del embudo |
| `get_10k_context(ticker)` | Texto del último 10-K (para LLM) |

---

## 6. API REST (resumen rápido)

Base: `http://localhost:8600/api/v1/` — auth por `X-API-KEY` (opcional local).

### Análisis (GET)

```
GET /companies/{ticker}/brief              # contexto cuant completo
GET /companies/{ticker}/scoring            # Piotroski + Altman
GET /companies/{ticker}/trends?years=5     # scores multi-año
GET /companies/{ticker}/valuation          # P/E, P/B, P/S, EV/EBITDA
GET /companies/{ticker}/fair-value         # ancla sectorial
GET /companies/{ticker}/ratios             # ratios fundamentales
GET /companies/{ticker}/dividends          # perfil de dividendos
GET /companies/{ticker}/insiders           # transacciones Form 4
GET /companies/{ticker}/verdicts           # historial de veredictos
GET /companies/{ticker}/verdicts/latest    # último veredicto
GET /companies/{ticker}/supply-chain       # cadena de suministro
GET /companies/{ticker}/prices             # precios diarios
GET /companies/{ticker}/financials         # statements XBRL
GET /whales/consensus/{ticker}             # consenso de ballenas
GET /tribunal/scorecard                    # precisión del Tribunal
GET /tribunal/stale-buys?days=30           # BUYs caducados
GET /tribunal/score                        # outcomes medidos
GET /portfolio/positions                   # cartera activa
GET /portfolio/stress                      # estrés de cartera
POST /nlp/radar-scan                       # radar semántico V2 completo (2-4 min):
                                           # universo → RSS Yahoo → 48h → FinBERT.
                                           # El WF 5 de n8n solo dispara este POST.
## MCP de GlitchTip (IA)

GlitchTip expone su MCP en `http://localhost:8604/mcp` (17 herramientas:
issues, eventos, performance, alertas, monitores). Instalado SOLO en este
proyecto vía `opencode.json` (servidor `glitchtip`, tipo remote). Auth por
OAuth 2.0: opencode abre el navegador en el primer uso (`opencode mcp auth
glitchtip` para forzarlo); login con el usuario de GlitchTip. El compose
publica `GLITCHTIP_ENABLE_MCP: "True"` y `GLITCHTIP_DOMAIN:
"http://localhost:8604"` — sin el dominio, el discovery OAuth anuncia URLs
internas del contenedor y el flujo desde el host no puede completarse.

## Nomenclatura de workflows n8n (orden de ejecución)

| # | Workflow | Ejecución |
|---|----------|-----------|
| 01 | Ingesta del Universo | L-V 10:00 |
| 02 | Radar Semántico V2 | L-V 10:30 |
| 03 | Outcome Scoring del Tribunal | L-V 11:00 |
| 04 | Alertas Diarias | L-V 14:00 |
| 05 | Recheck de Buys Caducados | L-V 14:30 |
| 06 | Reporte Semanal | Lun 16:00 |
| 07 | Monitor de Prudencia (quincenal) | Mié 22:00 |
| 08 | Ciclo de Valor y Táctica | Dom 18:00 |
| 09 | Descubrimiento Proactivo | Dom 19:30 |
| 10 | Relay GlitchTip (webhook) | 24/7 |
| 11 | Relay Grafana (webhook) | 24/7 |
| 99 | Error Handler (permanente) | 24/7 |

Los exports en `n8n_workflows/` e `infrastructure/n8n/` comparten el
numeración (`01_lv1000_universo.json` … `99_error_handler.json`); el campo
`meta.slow-investor-id` es el ID estable del workflow en n8n.

GET /radar/compare                         # joyas del sweep
GET /radar/sectors                         # rotación sectorial
GET /calendar/upcoming                     # eventos próximos
GET /health/ingestion                      # salud del embudo
GET /universe                              # universo activo
```

### Operaciones (POST)

```
POST /companies/{ticker}/ensure-data       # ingesta completa idempotente
POST /companies/{ticker}/ingest            # solo filings
POST /companies/{ticker}/prices/ingest     # solo precios
POST /companies/{ticker}/financials/ingest # solo statements
POST /tribunal/evaluate                    # Tribunal síncrono (source=n8n)
POST /tribunal/score                       # medir outcomes
POST /margin/check                         # cheap/overpaid
POST /alerts/daily                         # alertas Telegram
POST /portfolio/sync-teable                # sync cartera
POST /reports/weekly                       # informe semanal
POST /fundamentals/ingest-anchors          # F59: anclas intrínsecas (WF 11 paso 1)
POST /tactics/generate-blueprints          # F58: blueprints Risk-First (WF 11 paso 2)
POST /supply-chain/process-discovery       # F57-C: cola de descubrimiento (WF 12)
POST /supply-chain/prudence-monitor        # F57-B: monitor de prudencia (WF 10)
POST /alerts/error                         # captura de errores de n8n (WF 99)
```

---

## 7. Guía de uso

### Evaluar una empresa nueva

1. **Admin → Evaluar 判定** → escribe el ticker → INICIAR DELIBERACIÓN
2. Espera 2-5 min → verás el panel MAGI con los 4 módulos y el veredicto
3. Click en **PANORAMA ↗** para la ficha completa de la empresa
4. Telegram te avisará si la empresa cae en cheap/overpaid en los próximos días

### Revisión diaria (2 min)

1. Telegram: lee las alertas de las 10:00 (ex-divs, filings, ballenas 🐋)
2. Si algo te interesa → Admin → Panorama Empresa → análisis completo

### Revisión semanal (10 min)

1. Telegram lunes: informe semanal completo (embudo, drift, outcomes, scorecard)
2. Admin → Panorama: revisa anomalías de cartera (⚠️🚫🚨💎)
3. Admin → Rendimiento: hit-rate del Tribunal por fuente

### Consultar a los subagentes (OpenCode)

Cualquier sesión de OpenCode con el MCP configurado puede responder preguntas
como "¿cuál es el consenso de ballenas sobre NVDA?" usando las tools
directamente — sin que tú abras el panel.

---

## 8. Resolución de problemas

| Síntoma | Dónde mirar | Acción |
|---|---|---|
| No llegan alertas Telegram | n8n → WF 08 Execution | Verifica el nodo que falló; si `sync-teable` falla, las alertas salen igual |
| Panorama carga vacío | Admin → Monitor 診断 | Revisa embudo de ingesta; ejecuta `ensure-data` manual si hace falta |
| Evaluar da "bloqueo estructural" | TODOS §37.2 | El ticker tiene defecto conocido (SEC vacío, financieras); no se puede evaluar |
| Evaluar da "ingesta incompleta" | Panel Monitor → IngestionRun | Mira qué paso falló; re-intenta tras corregir la causa |
| Precios desactualizados | WF 01 Execution en n8n | Verifica que corrió a las 02:00; re-ejecuta manual |
| Scoreboard con n=0 | Normal hasta ~feb 2027 | Los outcomes necesitan 90 días de maduración |
| Admin no muestra cambios | `docker compose restart web` | Settings y URLs se leen una vez por proceso |

---

## 9. Datos y fuentes

| Fuente | Qué aporta | Coste |
|---|---|---|
| SEC EDGAR | Filings, 10-K, statements XBRL, Form 4 insiders, 13F | Gratis (User-Agent de la casa) |
| Yahoo Finance RSS | Titulares por ticker (radar semántico) | Gratis (RSS público) |
| Teable | Cartera de posiciones (inyectada, sync bidireccional) | Local self-hosted |
| Capitol Trades (scraper) | Transacciones del Congreso (STOCK Act) | Gratis (scraper soberano) |
| OpenRouter | LLM para Tribunal MAGI (~$0.005/evaluación) | Pago por uso (ínfimo) |
| FinBERT local (GPU) | Sentiment de titulares | Gratis (local) |

---

*Documento generado para uso del operador. Última actualización: Fase 56.e.9 (agosto 2026).*
