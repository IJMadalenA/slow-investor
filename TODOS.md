# TODOS — slow-investor

Backlog técnico con estado: [DONE] cerrado, [NEXT] siguiente bloque, [OPEN] pendiente.
Formato: What / Why / Pros / Cons / Context / Depends.

## 1. Precios de mercado — [DONE] (T10 + cierre T11 + F34.5)

- **What:** Endpoint de precios vía openbb con degradación por eslabones.
- **Why:** SEC XBRL no trae precios; valuación y scoring los necesitan.
- **Context:** Implementado en `apps/market` (DailyPrice). F34.5: cadena yfinance → tiingo → alpha_vantage → cboe (FMP purgado del eslabón de precios por 402/429 definitivo).

## 2. Empaquetado MCP server — [DONE] (Fase 14 + F38 v0.2)

- **What:** Servidor MCP (fastmcp) que expone cada service como tool para agentes LLM locales.
- **Why:** Misión del proyecto: data engine consumible por subagentes.
- **Context:** Implementado: `mcp_server.py` con 7 tools (get_ratios, get_piotroski_f_score, get_altman_z_score, get_valuation, get_latest_10k_context, analyze_supply_chain, get_portfolio_positions), schemas Ninja reutilizados, transporte stdio + SSE (compose :8002). Verificado end-to-end con handshake real.

## 3. Capa normalizada FMP/Polygon — [OPEN]

- **What:** Métricas cross-company estandarizadas (normalización fuera de XBRL crudo).
- **Why:** XBRL SEC es tal como reporta cada empresa; comparables requieren normalización.
- **Context:** openbb-fmp ya está en deps como provider de precios; falta decidir si se usa también para métricas normalizadas.
- **Depends:** Solo si el análisis comparativo lo exige.

## 4. Redis cache — [OPEN]

- **What:** Reemplazar cache DB-file/LocMem por Redis.
- **Why:** QPS alto o múltiples workers/instancias compartiendo caché.
- **Context:** `fetch_cached` usa el cache framework de Django — cambio de backend, no de código (`ponytail:` ceiling en client.py).
- **Depends:** Solo si el QPS lo exige.

## 5. Supply-chain mapping — [DONE] (T8 + T9 + T11)

- **What:** Extracción de proveedores/clientes/riesgos de 10-K/20-F con LLM.
- **Context:** Implementado en `apps/supply_chain`: 3 llamadas LLM (Business → Risk → Verdict), tier determinista, contexto XBRL, verdicts asimétricos (HIDDEN BUY/CONTRARIAN SELL/HOLD/FRAGILE ALERT), idempotencia por filing.

## 6. Endpoint document (texto completo de filing) — [DONE] (T6)

- **What:** Extracción y sanitizado del texto 10-K/20-F.
- **Context:** Implementado: `GET /companies/{ticker}/filings/latest-10k/context` con Item 1 Business + 1A Risk Factors (con manejo de 20-F híbridos). FilingDocument persiste el texto (DB = caché).

## 7. Metadatos de Company (symbol_map) — [DONE] (Fase 33 + F33.1)

- **What:** Llenar cik/name/sic/exchange de Company.
- **Why:** Hoy quedan en blanco: la respuesta de filings de SEC no incluye metadata del emisor.
- **Context:** `apps/filings/services/sec_tickers.py` + comando `fetch_sec_tickers`: descarga company_tickers_exchange.json (formato `{"fields": [...], "data": [[...]]}`, índices derivados dinámicamente), rellena SOLO campos vacíos con bulk_update; `--create-missing` puebla el mapa completo con bulk_create(ignore_conflicts). Fallback por ticker en profile.py sigue vigente.
- **Depends:** Nada.

## 8. Motor matemático (Piotroski + Altman) — [DONE] (Fase 12)

- **What:** Piotroski F-Score (0-9) y Altman Z-Score con defensas anti-NaN.
- **Context:** Implementado en `apps/fundamentals/services/scoring.py`: funciones puras, `None` ante cualquier dato crítico ausente/NaN/Inf, divisiones por cero blindadas. Endpoint `GET /companies/{ticker}/scoring` con zona Altman (safe/grey/distress).

## 9. App Portfolio — [DONE] (Fase 13)

- **What:** Posiciones del inversor, solo lectura para el backend.
- **Context:** Implementado en `apps/portfolio`: modelo `Position` (Decimal 12,4, status ACTIVE/CLOSED, sin unique para lotes DCA). Endpoints `GET /portfolio/positions` y `/portfolio/positions/{ticker}`. Sin escritura: las filas se inyectan manualmente desde Teable.

## 10. Tribunal de inversión n8n — [DONE] (Fase 15 + F16 hardening)

- **What:** Workflow n8n multi-agente: Quant (tools MCP scoring/valuation) → Supply Auditor (tools MCP supply-chain/10-K) → Devil's Advocate → CIO Verdict.
- **Why:** Debate asimétrico que produce veredicto contundente antes de invertir.
- **Context:** `n8n_workflows/02_investment_committee.json` (13 nodos). F16: validación de payload (Code node con throw explícito ante ticker roto), Error Trigger same-workflow, timeout 300s en MCP Client Tools, directrices anti-alucinación en los 4 agentes. Modelos lmChatOpenRouter nativos (deepseek-v4-flash).

## 11. Motor de Descubrimiento — [DONE] (F32 + F32.2 + F32.3)

- **What:** Batida cuantitativa del mercado: FMP stock screener directo + degradación 402/429, universo S&P 400/600, cortafuegos matemático contra ingesta corrupta.
- **Why:** Alimentar el pipeline con candidatos deep value sin fricción manual.
- **Context:** `apps/market/services/screener.py` (screen_market, screen_from_universe, enrich_metrics) + `fetch_universe` (Wikipedia). F32.3: `_passes_firewall` descarta cap nulo/negativo o D/E negativo (NTNX/RGEN) y grounding rule anti-alucinación en los 5 agentes del tribunal (Python + JSON n8n vivo).

## 12. Fase 35: Observabilidad y Blindaje de Código — [DONE] (F35.1 + F35.2)

### Fase 35.1: Telemetría y Logging Explícito — [DONE] (F35.1)

- [x] **Observabilidad del Orquestador:** Reemplazar los fallos silenciosos (como los 85 descartes de FMP) por trazas explícitas y estructuradas. Implementar un logger en `hunt.py` y `pipeline.py` que registre cada paso del embudo (ej. `[INFO] TICKER - Superó Screener`, `[WARN] TICKER - Descartado: FCF Yield < 10%`, `[ERROR] TICKER - Ingesta fallida`).
- [x] **Trazabilidad de Errores:** Asegurar que las ramas de error emitan advertencias claras sin colgar el batch, permitiendo un debugging forense rápido si la ingesta de la SEC o de yfinance se rompe.

### Fase 35.2: Cobertura de Código Implacable (Target: 100% en Core) — [DONE] (F35.2)

- [x] **Blindaje de `pipeline.py` (24% → 100%):** Escribir tests de integración y unitarios para `ensure_data`. Mockear explícitamente las llamadas a red de OpenBB y la BD para testear los 6 pasos de la ingesta, garantizando que el flujo idempotente funciona tanto en el camino feliz (*happy path*) como en caídas de red.
- [x] **Cobertura de la CLI de Calibración (0% → 100%):** Escribir tests para `calibrate_tribunal.py`, asegurando que la matriz de confusión y el parche ideológico se evalúan correctamente.
- [x] **Cierre de ramas de error:** `document.py` y `prices.py` al 100%; defensa en frontera añadida en `ingest_prices` (filas con close ausente/cero/negativo no persisten). Todo escenario de fallo de I/O cubierto por un test.
- [x] **Garantía Anti-Spaghetti:** Los tests deben actuar como documentación viva del comportamiento esperado. Tolerancia cero a mocks genéricos; usar fixtures que simulen respuestas XBRL y JSON corruptas para validar la resiliencia de nuestros parsers.

## 13. Memoria del Tribunal — [DONE] (Fase 36)

- **What:** Persistir cada veredicto del Tribunal con sus informes para auditoría, deriva y API.
- **Why:** Sin historial no hay auditoría de recomendaciones, ni tracking de deriva, ni cartera construible desde descubrimientos.
- **Context:** Modelo `TribunalVerdict` (source hunt/monitor/evaluate/calibrate + 4 informes + coste estimado), servicio único `verdict_store.py` (nunca tumba una corrida completada), cableado en los 4 comandos, deriva en monitor ("cambio de veredicto: X → Y" en alertas Telegram) y API `GET /companies/{ticker}/verdicts[.latest]`.

## 14. Fase 37: Robustez de Ingesta — [DONE] (F37.1 + F37.2 + F37.3)

- **What:** Asentar la base: reducir el ~25% de información perdida en la frontera de ingesta (SEC + precios), medido en la batida real de 200 tickers.
- **Why:** Cada fallo silencioso es una empresa potencialmente invertible que el descubrimiento jamás evalúa. Escalar sobre un embudo que pierde 1 de cada 4 es construir sobre arena.
- **Evidence (batida 200):** 27 fallos de ingesta SEC tras 3 reintentos · 22 caps no verificables · ~76 FCF None · ONON "possibly delisted" siendo NYSE vivo · BUDA shares mal escalados (14,000 vs ~14M).

### Fase 37.1: Autopsia técnica — [DONE]
- [x] **27 fallos SEC clasificados con probes en vivo: cero rate-limits, cero transitorios, cero bugs.** SEC_VACIO ×19 (fondos cerrados, SPACs, trusts), validación SecIncomeStatement ×5 (IFRS: DB, SSYS, RGC...), NOT_FOUND ×3 (EMO, MTR, QQQ-ETF). El 100% son entidades estructuralmente no evaluables por un screener de operadoras.
- [x] **Caso ONON resuelto: la cascada de precios es inocente** (252 filas en DB vía tiingo). El descarte vino del income statement IFRS 20-F: los tres campos de shares en None → cap imposible → firewall descarta correctamente. Limitación conocida del pipeline actual; alternativa futura (decisión de producto): marketCap de FMP profile como último recurso. → Implementado en Fase 39 vía dei de SEC (FMP resultó legacy 403).

### Fase 37.2: Blindaje Estructural — [DONE]
- [x] **Ledger de excomunión**: modelo `IngestionBlock` (ticker único + reason SEC_VACIO/VALIDATION_FAILED/NOT_FOUND + detalle). `ensure_data` hace short-circuit SIN red para tickers bloqueados y registra el defecto cuando un fallo SEC se clasifica como estructural. Los transitorios (rate-limit, timeout) NUNCA se bloquean.
- [x] **Filtro BUDA**: `ingest_statements` rechaza statements con shares presentes pero < 100,000 (`CorruptStatementError`) — unidades mal escaladas. PROHIBIDO auto-escalar. Shares ausentes (caso ONON) pasan: decide el firewall de cap aguas abajo.

### Fase 37.3: Panel de Salud de Ingesta — [DONE]
- [x] **Telemetría materializada**: modelo `IngestionRun` (una fila por corrida de ensure_data: ticker, pasos OK/total, intercepciones BUDA, errores) — volúmenes exactos de éxito/fallo sin APM externo.
- [x] **Cobertura completa del embudo (37.3-bis)**: `screen_from_universe` usa el runner compartido `run_ingest_steps` — sus 5 pasos por ticker también escriben IngestionRun, alimentan el ledger de bloqueos y cuentan intercepciones BUDA. Cero duplicación: ensure_data refactorizado sobre el mismo runner.: ledger por razón + ventanas 24h/7d (corridas, exitosas, fallidas, intercepciones BUDA, statements creados). Agregaciones ORM nativas (`Count/Sum/Q`); sin índices nuevos (~24k filas, milisegundos). Lógica en `ingestion_telemetry.py`, endpoint delega.

## 15. SlowInvestor MCP v0.2 — [DONE] (Fase 38)

- **What:** Puerta MCP completa para subagentes: memoria del Tribunal, salud del embudo y deliberación costosa bajo contrato explícito.
- **Context:** +4 tools (get_latest_verdict, get_verdict_history, get_ingestion_health, evaluate_ticker con source="mcp"); auth Bearer opcional en SSE vía `MCP_AUTH_TOKEN`; hunt queda CLI-interno (decisión de producto). Server v0.2.0, instructions ampliadas.

## 16. Cap vía portada SEC (dei) — [DONE] (Fase 39)

- **What:** marketCap computable aunque el income statement no declare shares (IFRS/20-F, caso ONON).
- **Context:** `_db_metrics` cae a `dei_shares_outstanding` (`apps/filings/services/dei_shares.py`: CIK → companyconcept `dei:EntityCommonStockSharesOutstanding`, TTL 24h, nunca lanza) × último precio local. ONON verificado en vivo: cap $8.91B; los filtros de valor lo rechazan por FCF yield 3.2% — dato real, no descarte estructural. FMP profile/quote descartados: endpoints legacy 403 con este tier. El firewall de magnitud sigue decidiendo aguas abajo.

## 17. Fase 40: Outcome tracking del Tribunal — [DONE] (Fase 40)

- **What:** Cierre del bucle veredicto → cartera: cada veredicto se mide contra el mercado, la precisión del comité es auditable y el sizing es determinista.
- **Why:** La cláusula Why de la Fase 36 prometía tres cosas; dos estaban cerradas (historial ✓, deriva ✓). Faltaba la tercera: cartera construible desde descubrimientos. El sistema descubría, deliberaba y sentenciaba sin aprender de sus sentencias.
- **Evidence (batida post-F39):** 1001 tickers → 7.2% fallo ingesta, caps computables 88.2%, supervivientes HRMY/INVA entrando a un tribunal sin memoria de resultados.
- **Context:** Modelo `VerdictOutcome` (OneToOne idempotente por veredicto; alpha = retorno del ticker − equal-weight mediano del universo local; horizonte configurable, default 6 meses). Servicio único `outcomes.py` + comando `score_verdicts` (los SELL puntúan como hit si el alpha es negativo: evitar underperformance también es acertar). Scorecard por source/nivel/modelo en `GET /tribunal/scorecard` y tool MCP `get_tribunal_scorecard`. Golden set dinámico con gate humano: `refresh_golden_set --write` solo añade casos validados POR EL MERCADO (hit con |alpha| ≥ umbral); golden_set.json raíz (vocabulario muerto FRAGILE ALERT/HIDDEN BUY) incinerado — única fuente: `tests/fixtures/golden_set.json` en SIX_LEVELS. Propuesta de posición determinista (`apps/portfolio/services/proposal.py`, tool `get_position_proposal`): caps STRONG_BUY 5% / BUY 3% / SPECULATIVE_BUY 1.5%, ADD al 50% del cap, Altman distress reduce el cap a la mitad, solo lectura. Hotfix previo: footer de screen_market reportaba el universo real (limit hardcoded). Server MCP v0.3.0.
- **Depends:** Nada. OPEN #3 (normalización cross-company) y #4 (Redis) siguen condicionales.

## 18. Roadmap de expansión F41-F47 — [EN EJECUCIÓN]

Ocho ideas aprobadas post-F40, consolidadas en 7 fases (las de valor relativo y
precio objetivo fusionadas: es un mismo cálculo). Orden por ROI.

### Fase 41: El Ancla de la Realidad — [DONE]
- **What:** Valor relativo sectorial (P/E, EV/EBITDA, FCF yield vs mediana del grupo SIC) + precio objetivo determinista con `upside_pct`.
- **Context:** `apps/market/services/fair_value.py`: agrupación por SIC-2 (soberano, cubre todo el universo SEC), medianas cacheadas 24h sobre escaneo de hasta 400 empresas sin red, mínimo 8 muestras válidas (sin ancla no hay precio inventado), el ticker evaluado se EXCLUYE de su propia mediana. Fair value = mediana de 3 anclas independientes (FCF yield, P/E y EV/EBITDA sectoriales aplicados a los fundamentales); 1 ancla → warning de baja confianza; financieros (`is_financial_sic`) sin ancla por dogmática de la casa. Endpoint `GET /companies/{ticker}/fair-value`. Integrado en `get_position_proposal`: campos `fair_value_price`, `upside_pct`, `vs_sector` + warning automático "comprando sobre fair value" cuando acción BUY con upside negativo.
- **Evidence:** tests DB-seeded con sector sintético de múltiplos exactos (PE 10-18 → mediana 14; EV/EBITDA 5-13 → 9; yield 4-12% → 8%); fair_value.py 99%, proposal.py 100%.

### Fase 42: Caza total (universo SEC completo) — [DONE]
- **What:** Batida del universo SEC completo elegible (~10k entidades, no solo S&P 400/600), por lotes reanudables.
- **Why:** Las micro/small caps fuera de índices son el coto deep value real; multiplica la superficie de caza con el embudo blindado (ledger + BUDA + telemetría).
- **Context:** `full_local_universe()` en `apps/core/utils/universe.py`: enumeración COMPLETA (sin azar) de Nasdaq/NYSE con CIK, filtros estructurales compartidos con dump_universe (elegibilidad movida a su hogar natural), orden determinista por ticker. Comando `sweep_sec`: short-circuit por ledger ANTES de tocar red (corrige hueco: screen_from_universe no consultaba el bloqueo estructural), skip por telemetría fresca (`--fresh-days 7`: última corrida OK <N días = no retrabajar; crash-safe sin tablas nuevas), rebanadas `--offset/--chunk` estables para lotes nocturnos n8n, supervivientes en JSONL incremental (`--output`, flush línea a línea) + TXT plano (`--survivors-file`) para tubería directa a `hunt --universe-file`. Firewall intacto en primera campaña; ajuste de filtros pendiente de evidencia real de micro-caps.
- **Depends:** Nada.

### Fase 43: Aprendizaje autónomo — [DONE]
- **What:** `score_verdicts` en cron diario n8n + alerta Telegram cuando un outcome vence con hit=false.
- **Why:** Cerrar el bucle de mejora sin intervención manual: el comité recibe feedback de sus errores sin que nadie corra nada.
- **Context:** `run_daily_scoring()` en `outcomes.py`: vía única para CLI y n8n. `ensure_outcomes` ahora reporta `events` (solo lo madurado en ESTA corrida — los misses históricos no se re-alertan). Mensaje batch único: hits en el encabezado, ❌/✅ detalle con cap de 10 líneas, aviso de alphas no computables. Superficies: `POST /api/v1/tribunal/score` (disparo HTTP interno, patrón de la casa) + workflow `06_score_verdicts.json` **cron 10:00** (el servidor es el PC personal: rara vez encendido de madrugada) + CLI `score_verdicts` delegando en la misma función. Sin token Telegram el envío es silencioso; sin vencimientos no hay mensaje.
- **Evidence:** tests de miss real (BUY alpha negativo → evento+❌), SELL acertado (✅ sin alerta de miss), idempotencia del endpoint (segunda llamada: 0 medidos, 0 alertas), workflow validado por el test estructural de n8n.
- **Pendiente operativo:** importar `06_score_verdicts.json` a la instancia n8n viva y activarlo (fuera del diff).

### Fase 44: Convicción interna (Form 4) — [DONE]
- **What:** Ingesta de compras open-market de insiders (SEC Form 4 XML, código 'P' con precio > 0), cruce con veredictos y exposición a subagentes.
- **Why:** Directores comprando con dinero propio = señal de convicción clásica; complementa HIDDEN BUY con hechos, no promesas.
- **Context:** Modelo `InsiderTransaction` (unique accession+row_index; índice company+fecha). Servicio `apps/filings/services/insider.py`: cadena `submissions/CIK.json` (TTL 6h) → `primary_doc.xml` (TTL 30d, filing inmutable), parser stdlib ElementTree tolerante a namespaces. Filtro dogmático: SOLO código 'P'; el 'A' del brief quedó EXCLUIDO tras verificación empírica (es Grant Rule 16b-3 = concesiones exentas, no compra). Paso 7 en `ensure_data` (solo rutas deliberativas: hunt/monitor/evaluate/mcp — el sweep cuantitativo no paga el coste). Integración vía Opción A: línea CONVICCIÓN INTERNA en `_quant_data` junto al perfil sectorial (precedente `sector_note_for`). Superficies: `GET /companies/{ticker}/insiders?days=90` + tool MCP `get_insider_activity`.
- **Limitaciones v1 documentadas:** no distingue planes 10b5-1 (requiere footnotes); filings multi-owner toman solo el primer reportingOwner. `row_index` = posición real en la Table I del XML (no del subconjunto filtrado): evolucionar el filtro nunca reasigna índices ya persistidos — semántica fijada por test.
- **Evolución natural:** si el scorecard F40 correlaciona insider-buying con hits → modificador determinista en proposal.py (Opción B, basada en evidencia).

### Fase 45: Columna vertebral de dividendos — [DONE]
- **What:** Historial de pagos (ex-date, amount split-adjusted), años consecutivos de subida, payout ratio y etiqueta estilo aristócratas, inyectados al Tribunal.
- **Why:** El dividendo creciente es ~40% del retorno total a largo plazo; el sistema lo ignoraba salvo yield puntual del último FY.
- **Context:** Modelo `DividendPayment` (unique company+ex_date, patrón DailyPrice). Servicio `apps/market/services/dividends.py`: `obb.equity.fundamental.dividends(provider="yfinance")` SIEMPRE explícito (la prioridad default de openbb empieza por fmp = tier muerto 403), cache 3d, defensa en frontera amount>0. Analítica determinista: totales por año calendario; `streak_years` sobre SOLO años completos (el año en curso no juzga — anti-falso-cortador) y un año sin pagos rompe la continuidad; payout = DPS trailing 365d ÷ diluted_eps último FY (None si EPS ausente/≤0); etiquetas King≥50/Aristócrata≥25/Grower10y/5y/Novato. Paso 8 en `ensure_data` (rutas deliberativas). Línea `DIVIDENDOS:` en `_quant_data`. Superficies: `GET /companies/{ticker}/dividends` + tool MCP `get_dividend_profile`.
- **Evidence:** tests DB-seeded (racha limpia, recorte que corta, hueco que rompe continuidad, año parcial excluido), ingesta idempotente con fetcher fake (cero red), endpoint 404/200, parser tolerante a fecha/monto basura.
- **Upgrade path:** cascada de proveedores (tiingo distributions con key) si yfinance falla en producción; modificador determinista en proposal si outcome tracking valida correlación racha↔hits.

### Fase 46: Briefing compuesto — [DONE]
- **What:** Tool MCP `get_company_brief(ticker, days=90)`: ratios + scoring + valuation + fair value + último veredicto (rationale recortado) + hit-rate del nivel + propuesta de sizing + insiders + dividendos + noticias, en UNA respuesta.
- **Why:** El subagente Quant encadenaba 5-9 llamadas para armar contexto; una sola tool reduce fricción de protocolo y tokens.
- **Context:** `apps/core/services/brief.py` (app orquestadora, patrón pipeline). Contrato: solo lectura sobre DB existente — sin ingesta y sin LLM; la frescura es del flujo previo. Aislamiento por sección con `_safe()`: un fallo parcial devuelve {"error": ...} en su bloque y nunca tumba el briefing; solo ticker desconocido lanza. Economía de tokens: rationale ≤300 chars (íntegro vía get_latest_verdict). Deuda pagada: helper compartido `latest_annual_statements()` extraído a statements.py y agregado `insider_summary()` a insider.py — el tool MCP get_insider_activity delega ahora (4ª copia del ensamblado evitada). Superficies: tool MCP + `GET /companies/{ticker}/brief?days=90` (response=dict: decisión consciente, tipar el compuesto duplicaría 8 sub-schemas; precedentes /scorecard y /score).
- **Evidence:** tests de brief completo (12 secciones), rationale recortado con ellipsis, degradaciones aisladas (sin veredictos/statements/precios/SearXNG caído), endpoint 200/404.
- **Nota:** ty cazó un import roto (`apps.core.services.outcomes` inexistente — build_scorecard vive en supply_chain) que los tests no habían ejercitado aún.

### Fase 47: Informe semanal n8n — [DONE]
- **What:** Workflow lunes 10:00 → `POST /api/v1/reports/weekly` → digest Telegram: embudo 7d, veredictos con drift, outcome tracking semanal, joyas de la semana y scorecard por source.
- **Why:** Consumo pasivo del sistema: el inversor abre Telegram el lunes y sabe qué pasó sin ejecutar nada.
- **Context:** `apps/core/services/weekly_report.py`: payload + formato + envío (vía única CLI/curl/n8n). Drift semanal = primer veredicto de la ventana de cada empresa vs su último veredicto previo a la ventana. **Deuda de F42 saldada**: modelo `SweepSurvivor` (unique company+swept_at) — sweep_sec persiste ahora cada joya en DB además del JSONL; re-barridas del mismo día actualizan, no duplican. El informe es DIGEST puro: no dispara barridas (13h inviables en HTTP; los lotes --offset/--chunk siguen siendo operación manual o cron aparte). Cron lunes 10:00 (servidor personal, coherente con F43).
- **Evidence:** tests de drift BUY→SELL detectado, semana vacía silenciosa pero completa, joyas ordenadas por FCF, Telegram capturado, endpoint 200, workflow validado por el test estructural n8n.
- **Pendiente operativo:** importar `07_weekly_report.json` a la instancia n8n viva y activarlo.
- **Depends:** Nada. Roadmap F41-F47 COMPLETO.

## 19. Roadmap de endurecimiento y expansión II — [EN EJECUCIÓN]

Auditoría post-F47: el bucle completo funciona; las evoluciones con mayor valor
están bloqueadas por DATOS (outcomes madurando ~feb 2027), no por código. Este
roadmap endurece lo construido y añade capacidad determinista sin esperar datos.

### Fase 48: Micro-lote de endurecimiento — [DONE]
- **B1 [DONE]:** helper compartido `latest_statement_data(company_id, statement_type)` en statements.py (versión values_list ligera); valuation y fair_value delegan (8 call sites consolidados, 2 implementaciones eliminadas). screener._db_metrics excluido por diseño (lógica multi-periodo distinta).
- **B2 [DONE]:** cutoff de ingest_insiders alineado a timezone.now().date().
- **B3 [DONE]:** golden_set.json normalizado vía round-trip JSON (4.6KB→7.2KB una vez; opción A aprobada) — los futuros refresh_golden_set --write producirán diffs mínimos estables.
- **B4 [DONE]:** check_n8n_sync con default GET + mapa 05/06/07 (ejecutado en la auditoría n8n del día).

### Fase 49: Vigilante de margen (alertas de fair value) — [DONE]
- **What:** Job diario que computa fair value sobre la watchlist y alerta Telegram cuando el upside cruza umbrales: `cheap` ≥+25% (oportunidad) · `overpaid` ≤−10% con posición activa (aviso poseedor).
- **Why:** El sistema ya calculaba upside pero nadie lo vigilaba entre informes; cruzar el umbral de compra sin enterarse derrota el propósito del ancla.
- **Context:** Modelo `MarginAlert` en core (unique company+kind+week_start anclada a lunes — anti-spam semanal). Servicio `apps/core/services/margin_watch.py`: watchlist = unión dedupe de 3 fuentes (`watchlist.json` manual tolerante a ausencia ∪ posiciones ACTIVE ∪ último veredicto BUY_LEVELs ≤90d con last-wins por empresa — un BUY antiguo no tapa al SELL reciente). Sin precio o sin ancla → skip contado, jamás falso positivo. Superficies: `POST /api/v1/margin/check` + workflow 06 extendido (Cron → Score → Check margins), repo JSON y live sincronizados vía MCP con re-publish.
- **Evidence:** tests de unión de fuentes, cheap creado + anti-spam misma semana sin re-alerta, overpaid exige posición activa, zona neutra silenciosa, missing-data contado como skip, last-wins verificado. margin_watch.py 100%. Bug cazado durante el desarrollo por los propios tests: el seed del escenario cheap carecía de pares sectoriales (sin mediana no hay ancla — el vigilante se saltaba el ticker correctamente).
- **Pendiente operativo:** ninguno nuevo (workflow 06 ya activo en la instancia viva).

### Fase 50: Estrés de cartera — [DONE]
- **What:** `GET /portfolio/stress` + bloque compacto en el informe semanal: tabla posiciones × precio actual, P/L latente, peso actual vs cap por nivel, headroom, zona Altman, upside vs ancla.
- **Why:** La cartera se gestiona hoy posición por posición; una vista agregada revela concentración y margen global de seguridad de golpe.
- **Context:** Servicio `apps/portfolio/services/stress.py` — composición pura (positions + prices + proposal/scoring/fair_value), cero modelos nuevos. Lotes DCA del mismo ticker agregados en una fila (shares sumadas, coste medio ponderado); cap efectivo = regla exacta de proposal (`WEIGHT_CAPS_PCT` + mitad en distress Altman), así headroom del stress es lo que proposal permitiría hoy. Sin precio → valuación a coste medio con warning (P/L 0, jamás inventado); sin veredicto o nivel no-BUY → cap/headroom None; fallo de fair_value aislado por fila (patrón `_safe`). Umbral cheap reutilizado de margin_watch (fuente única). Ordenada por peso desc. Endurecimiento post-auditoría: posición activa bajo veredicto no-BUY señalada (`non_buy_holdings` + warning + línea 🚫 semanal, espíritu aviso-poseedor de F49), veredicto consultado sin re-query de Company, peso redondeado una sola vez (breach sin contradicción visual), upside unificado a 2 decimales. Superficies: `GET /api/v1/portfolio/stress` + clave `stress` en `build_weekly_report` con líneas 💼/⚠️/🚫/🚨/💎 solo-anomalías en el mensaje Telegram (sin posiciones → silencio).
- **Evidence:** 12 tests DB-seeded: matemática exacta de 2 tickers, agregación DCA, breach peso>cap, distress divide cap + flag 🚨, grey mantiene cap, sin veredicto/sin cap, SELL sin cap, fallback avg_buy, fair_value roto aislado, cheap ≥25% marcado, lote 0 acciones, cartera vacía con payload a cero; endpoint 200 + informe semanal con y sin cartera. stress.py 100%, suite 606 green.
- **Deferrals documentados (bloqueados por evidencia/datos, no por código):** backtest longitudinal (coste LLM + ausencia de datos point-in-time), optimizador multi-posición (<posiciones reales para justificarlo), parsing 10b5-1 footnotes, cascada de proveedores de dividendos, OPEN #3 normalización FMP, OPEN #4 Redis.

## 20. Roadmap F51: Panel visual híbrido — [DONE]

Sesión office-hours (agosto 2026): el cuello de botella es visibilidad, no capacidad.
Diseño aprobado: enfoque híbrido — Unfold para CRUD (ya instalado y en uso) + vistas
custom para la portada mixta y el detalle empresa. Premisas: self-hosted local,
composición pura de services existentes, cero lógica de negocio duplicada.
Alternativas descartadas por priorización (análisis extra, automatizaciones n8n finas,
tool MCP de stress, UI custom/SPA) preservadas en la sección 21.

### 51.1: Admin completo (CRUD de los modelos F42-F50) — [DONE]
- **What:** Registrar `TribunalVerdict`, `VerdictOutcome`, `MarginAlert`, `SweepSurvivor`, `InsiderTransaction`, `IngestionBlock` con list_display/list_filter/search idiomáticos de Unfold. Smoke tests staff vía Client.
- **Evidence:** 6 admins nuevos (+ `IngestionRun` de regalo, telemetría del embudo visible) con @display tickers ordenables, date_hierarchy en fechas clave y filtros por verdict/source/status/kind/reason. Smoke test parametrizado ampliado a los 5 changelists nuevos — 24 green. Commit `518a8f7`.

### 51.2: Portada mixta v2 — [DONE]
- **What:** `config/admin_views.py` consume `build_weekly_report()` como fuente única: widget cartera = tabla `stress.positions` (P/L, peso vs cap, Altman, upside), tribunal semana + drift, outcomes hit-rate, salud de ingesta. Elimina la lógica P/L manual duplicada del stub.
- **Evidence:** dashboard() reducido a composición pura (~40 líneas de vista + helpers de celdas): tabla de estrés con celdas coloreadas (peso rojo si breach, Altman naranja en distress, P/L verde/rojo), tira de totales, contador de anomalías y bloque ⚠️🚫🚨💎 heredado del stress; cards Tribunal 7d (veredictos, outcomes ✓/✗ con hit global, embudo con BUDA y statements). La lógica duplicada de latest_close/P/L del stub: eliminada. Tests: render con cartera fallback coste medio, mensaje sin posiciones, brecha STRONG_BUY visible ("sobre cap" + "100.0%") — 26 green. Commit `7f2e699`.

### 51.3: Detalle empresa — [DONE]
- **What:** Vista custom `/admin/panorama/empresa/<ticker>/`: brief compuesto F46 por secciones + sparkline SVG server-side (últimos ~180 closes) con línea del ancla fair value. Enlaces desde CompanyAdmin y portada.
- **Context:** `_sparkline_svg` pura (~30 líneas): polyline azul de cierres, ancla punteada naranja que ENTRA en la escala (lo/hi la incluyen — siempre visible aunque el precio esté lejos de su valor justo). `_kv_pairs` aplana secciones dict para plantilla (sin Nones ni anidados). URL bajo `admin.site.admin_view` (auth staff heredada), registrada ANTES de `admin/` en urlpatterns. Enlace "Abrir" vía `reverse("panorama_company")` en CompanyAdmin.list_display.
- **Evidence:** integración (200 con veredicto+rationale+sparkline, 302 sin login, 404 desconocida) + unit puro del sparkline (ancla dibujada con dasharray, escala expandida, vacío → ""). Bug cazado por el propio test: el seed sin pares sectoriales no produce ancla (trampa ya documentada en F49) — la línea del ancla se verifica en unit, no en integración. 38 green admin+filings. Commit `f5081df`.

## 21. Backlog de ideas — [IDEAS SIN PLANIFICAR]

Alternativas surgidas en office-hours (F51) que se descartaron POR PRIORIZACIÓN,
no por invalidez. Valorar cuando el panel visual esté en uso o cambien las premisas.

- **Más análisis determinista** — [CONSUMIDO por Fase 52]: tendencias multi-año
  (52.1), comparador de candidatos (52.2), rotación sectorial (52.3) y calendario
  de eventos (52.4) implementadas con sus tres superficies.
- **Más automatización n8n:** alerta de ex-dividendos próximo por posición activa
  (DividendPayment ya existe), aviso de ventana de resultados 10-K/10-Q esperada,
  clustering de insider buying multi-directivo (señal de convicción agregada),
  re-chequeo automático de tesis cuando un veredicto BUY supera N días sin refresh
  (workflow 04 dirigido). Atractor: n8n 01-07 ya cubren el ciclo; estas añaden
  proactividad fina sobre datos existentes.
- **Tool MCP `get_portfolio_stress`** — [HECHO en Fase 52]: superficie MCP de la
  vista F50 añadida junto a las herramientas de análisis.
- **Formas de UI descartadas en D4** (por si cambia la premisa single-user local):
  dashboard custom Django+HTMX (control total, más mantenimiento) y SPA React
  (desproporcionado). El híbrido elegido no cierra la puerta: las vistas custom
  podrían migrar a HTMX si crecen.

## 22. Roadmap F52: análisis determinista — [DONE]

Ronda sección 21 (agosto 2026): solo las herramientas financieras, cada una con
tres superficies (endpoint REST + tool MCP + tarjeta/vista en el panel F51).
La automatización n8n fina permanece en la cola de la sección 21.

### 52.1: Tendencias multi-año de calidad — [DONE]
- **What:** `quality_trends(ticker, years=5)` → por periodo FY común: revenue,
  net_income, Piotroski F y Altman Z + zona. Market cap histórico reconstruido
  determinísticamente (shares diluted del periodo × close más cercana al period_end
  ±30d). Superficies: GET /companies/{ticker}/trends · MCP get_quality_trends ·
  tarjeta en company_detail.
- **Evidence:** serie exacta multi-año con mcap reconstruido (Z real ≠ None), año
  sin precio cercano → Z None con fila viva, recorte de ventana years, shares sin
  precio → guard del query, ticker desconocido lanza en service y 404/422 en
  endpoint. trends.py **100%**. Commit `52ee451` + `3faa9b2`.

### 52.2: Comparador de candidatos del sweep — [DONE]
- **What:** `sweep_compare(days=7)` → supervivientes ordenados por fcf_yield con
  quick_metrics existente. GET /radar/compare · MCP get_sweep_compare · vista "Radar".
- **Context:** reutiliza `fair_value.quick_metrics` (P/E, EV/EBITDA, FCF yield —
  función pura ya existente); métricas None cuando faltan statements, fila intacta.
- **Evidence:** orden día+fcf_yield, ventana recorta, endpoint valida rangos,
  panel renderiza con datos y vacío elegante.

### 52.3: Rotación sectorial del radar — [DONE]
- **What:** `sector_rotation(months=6)` → conteos SweepSurvivor × sector_key por
  semana ISO. GET /radar/sectors · MCP get_sector_rotation · segunda tabla de "Radar".
- **Bug cazado:** el `Meta.ordering` (`-fcf_yield`) se colaba en el GROUP BY de la
  agregación y partía cada grupo en filas unitarias; además el conteo ignoraba
  `row["n"]`. Fix canónico: `.order_by()` limpia ordering + suma `row["n"]`. Test
  de semilla violó unique (company, swept_at) al simular dos joyas mismo
  ticker+día — corregido con segundo ticker.
- **Evidence:** buckets semanales exactos multi-sector/multi-semana, validación de
  parámetros, vacío elegante. radar.py **100%**. Commit `aa72184`.

### 52.4: Calendario de eventos próximos — [DONE]
- **What:** `upcoming_events(days_ahead=45)` sobre posiciones ∪ watchlist:
  ex-dividendo proyectado (mediana del hueco entre pagos, siempre estimated=true)
  y ventana esperada del próximo filing (10-K +366d / 10-Q +95d, ±14d). GET
  /calendar/upcoming · MCP get_upcoming_events · página admin "Calendario".
- **Evidence:** pagador regular proyecta a fecha exacta (assert del banker's
  rounding documentado), ventanas dentro/fuera de horizonte, fantasma saltado,
  empresa sin pagos no genera ex-div, watchlist manual restaurada en finally,
  endpoint valida rango. calendar.py **100%**. Commit `7d61f2b`.
- **Nota de proceso:** prek bloqueó un commit por errores `ty` en tests (union
  `date | None` sin estrechar) — corregido con asserts narrowing antes de atributos.
- **Endurecimiento post-auditoría:** (1) `_historical_market_cap` prometía la close
  *más cercana* al period_end pero tomaba la más antigua de la ventana — ahora
  elige min-distancia entre el último precio ≤ period_end y el primero > period_end;
  (2) `sweep_compare` con `-fcf_yield` en Postgres ponía NULLs primero (candidato
  sin statements encabezaba la tabla) — `F(...).desc(nulls_last=True)`; (3)
  `quality_trends` re-mergeaba el periodo previo en cada iteración — merge único
  por periodo. Tests de regresión que fallan con el código original para los tres.
  Suite 641 green, trends/radar/calendar 100%. Commit `fix:` posterior a `5603afd`.

## 23. Deuda técnica conocida — [VIGILAR]

Deudas aceptadas conscientemente en auditorías post-fase. Revisar cuando el
contexto cambie (volumen de datos, usuarios, rendimiento percibido).

- **D1 (F51):** La portada `/admin/dashboard/` ejecuta el pipeline completo en cada
  carga (scorecard full-scan + fair_value por posición con cache 24h compartida).
  Instantáneo con <1k outcomes; cachear payload 5-15 min con django cache cuando pese.
- **D2 (F51):** `build_scorecard()` carga todos los outcomes MATURED a memoria por
  llamada — crece con el outcome tracking (~feb 2027). Mismo upgrade path que D1.
- **D3 (F51):** Badge de veredicto `UNPARSEABLE` se pinta rojo en company_detail —
  cosmético, etiqueta neutra sería correcta.
- **D4 (F51):** Las anomalías de cartera se renderizan en dos superficies (HTML de
  portada y texto Telegram del informe semanal) desde la misma fuente (`stress`
  lists) — si cambia el formato de una, vigilar divergencia con la otra.
- **D5 (pre-F47):** Líneas 54/86-89 de weekly_report.py sin cobertura de tests.
  Cubrir cuando se toque ese módulo por otra razón.
- **D6 (F41):** Escaneo sectorial de fair_value en cold-cache hasta 400 empresas ×
  4 queries — ceiling ya anotado con `ponytail:` en fair_value.py, cache 24h
  compartida con margin_watch.

## 24. Dogfood MCP post-F52 — [DONE]

Consumo real de las 5 tools nuevas vía protocolo (fastmcp Client), no wrappers.

- **Sonda live contra la instancia viva (:8002):** 22 tools tras restart del
  contenedor (hallazgo #1: el bind-mount actualiza el archivo pero el proceso
  Python importa al arranque — cambios de tools exigen `docker compose restart mcp`).
  Latencias: stress/sweep/rotación 3-6ms · trends 37ms · upcoming 135ms · brief F46
  control 1.5s. Cartera real vacía → estado vacío elegante; calendar detectó la
  ventana estimada del 10-Q de NVDA con datos reales.
- **Hallazgo #2 (fix incluido):** `get_quality_trends(NUE)` devolvía F/Z None en
  todos los años sin explicar por qué — los statements reales del parser SEC no
  traen `total_current_assets/liabilities`, `total_gross_profit`,
  `total_operating_income` para esa empresa. El None defensivo era correcto pero
  la tool era muda. Fix: `missing_critical_fields()` en scoring.py (fuente única)
  y campo `data_gaps` por fila en trends — un subagente ahora ve "Z=None porque
  faltan X".
- **Hallazgo #3 (semántica fastmcp 3):** los errores de tool llegan al consumidor
  como excepción `ToolError` envuelta ("Error calling tool ...: <mensaje>"), no
  como resultado con flag. Documentado en el smoke.
- **Smoke permanente:** `tests/test_mcp_protocol.py` — Client in-memory contra
  `mcp_server.mcp`: registro de las 5 tools, shapes con seeds no vacíos, error
  controlado de ticker desconocido. Requiere `transactional_db` (las tools corren
  en otro hilo via anyio y solo ven datos commiteados). Commit `a942f4a`.
- **Infra:** server ahora sirve streamable-http (`--transport http`, endpoint
  `/mcp`) además de stdio/SSE; auth bearer extendida a http; registrado en
  opencode.json como MCP remoto `slow-investor` — disponible como agente nativo
  desde la próxima sesión de opencode.

## 25. Hardening del Admin post-report — [DONE]
Report del usuario: portada 500, Filing Documents sin acceso, todo editable.

- **500 en /admin/dashboard/ (producción):** doble causa. (1) El contenedor `web`
  ejecutaba código STALE — el traceback ni siquiera coincidía con el fuente actual
  (Django muestra el .py nuevo con bytecode viejo). (2) El stub antiguo hacía
  `float(row["close"])` sin guard y hay 2 cierres NULL entre los 674k precios
  reales. Fix: `docker compose restart web` + test de regresión con la forma
  exacta del dato que mataba (posición + último close NULL → 200).
- **Filing Documents sin acceso:** el ticker era texto plano (Unfold 0.104 no
  tiene `link=` en `@display` — lo canónico es `list_display_links`). Ahora el
  ticker es clicable al changeform y ambas listas (Filing y FilingDocument)
  tienen columna SEC con enlace directo al documento (`source_url`, target blank).
- **Todo editable:** base `ReadOnlyModelAdmin` en apps/core/admin.py aplicada a
  los 17 modelos ingestados (filings, fundamentals, market, portfolio,
  supply_chain, core): `has_add_permission=False` + todos los campos readonly vía
  `get_readonly_fields`. Borrar se conserva para higiene; User/Group siguen
  editables.
- **Lección de tests:** el crash solo existía en producción porque ningún test
  sembraba la forma real del dato (close NULL). Los tests de vistas deben cubrir
  las formas DEGRADADAS de los datos, no solo el happy path.
- Commits: `fix:` admin hardening. Suite 666 green.
- **Post-report (2):** calendar/radar daban TemplateDoesNotExist y el dashboard
  cargaba "plano": `./templates` NO estaba montado en el contenedor web — servía
  el templates/ congelado en la imagen (dashboard viejo sin estilos, páginas
  nuevas inexistentes). Fix: volumen `- ./templates:/app/templates` +
  `up -d --force-recreate web` (restart no relee cambios de compose). Verificado
  con get_template() dentro del contenedor para las 4 plantillas. Commit `75985ff`.

## 26. Puerto nerv-ui (@mdrbx/nerv-ui) al admin — [EN EJECUCIÓN — Fase 1 NEXT]

- **What:** Portar los patrones visuales y funcionales de la librería
  [@mdrbx/nerv-ui](https://github.com/mdrbx/nerv-ui) (React, 48 componentes,
  Tailwind + Framer Motion) al admin Django Unfold. Sus tokens son el origen de
  los nuestros (#FF9900, #39FF14, #0A0A0A, Oswald/Fira Code/Barlow Condensed) —
  el puerto es retint + reconversión a CSS/Templates/SVG server-side. Sin React
  (restricción del panel), sin JS (Framer Motion → estático/CSS).
- **Why:** Componentes NERV canónicos (Gauge, MagiSystemPanel, StatusStamp,
  PhaseStatusStack…) que elevan Panorama/company_detail de "tablas con tema" a
  "consola de operaciones". Gramática del repo (DESIGN-REFERENCES.md): bordes
  finos, marcos anidados, labels pegados al chasis, densidad, mono para datos,
  gauges tipo instrumento — ya es nuestro lenguaje.
- **Context:** Repo clonado en `/tmp/opencode/nerv-ui` (inspección). Puerto
  mapeado a datos existentes de las 4 vistas custom (`config/admin_views.py`).
- **Depends:** Nada. Fases secuenciales.

### Fase 1 — Primitivas CSS en `apps/core/static/css/nerv_unfold.css` — [DONE]

9 patrones BEM-lite (`.nerv-*`, modificadores `--alert/--ok/--warning/--danger/--idle`),
sin JS, verificados con computed styles + screenshots vs `screenshots/` del repo:

1. `.nerv-panel` (Card/TerminalDisplay): bg `#000`, border 1px `#555`; header
   flex con 3 dots cuadrados 8×8 (rojo/naranja/verde), title Oswald .75rem bold
   uppercase tracking .2em orange, meta mono derecha; body padding 1rem mono.
   Variantes de borde: `--alert` (#FF2B1D), `--video` (orange), `--hud` (steel).
2. `.nerv-terminal` (TerminalDisplay): titlebar bg `#1A1A1A` + body scrollable
   (max-height 400px) Fira Code verde `#00FF00` con text-glow, prompt `>` orange,
   cursor-blink `step-end 1s`, line numbers opcionales.
3. `.nerv-phase` (PhaseStatusStack): filas grid `[64px 1fr 48px]` gap 3px, borde
   `rgba(224,224,224,.08)`, bg `rgba(0,0,0,.7)`; barra h-12px con marker central
   orange/60 + fill por status (ok 100%/warning 68%/danger 48%/idle 24%) con
   hatch `repeating-linear-gradient` 6/7px; value mono 9px right.
4. `.nerv-gradbar` (GradientStatusBar): label 10px Oswald tracking .22em +
   sublabel 9px mono; track h-12px con zonas stepped (hard stops) + marcador de
   valor (línea 1px) + zone labels absolute 8px mono.
5. `.nerv-segment` (SegmentDisplay simplificado — 7-seg SVG = upgrade path):
   label 12px Oswald tracking .2em; caja `linear-gradient(180deg,#0A0A0A,#050505)`
   + border `{color}30` + `box-shadow: 0 0 20px glow, inset 0 0 10px #000/.8`;
   dígitos Fira Code bold ~2rem.
6. `.nerv-stamp` (StatusStamp): Oswald bold uppercase tracking .18em, borde
   doble (pseudo `::before` -6px, opacity .8) + `text-shadow: 0 0 14px glow`,
   rotación -4°; variantes refused #FF2B1D / approved #00FF00 / pending #FF9900.
7. `.nerv-alert` (PatternAlert/EmergencyBanner): panel con radial-glow rojo
   `rgba(255,43,29,.55)` + banner full-width con chevrons.
8. `.nerv-pilot` (PilotCard sin imagen): scanline interno sutil (18/19px),
   hairlines top/bottom white/10, header con plate (meta/title/detail) + filas
   de campos grid `[1fr auto auto]` bg `rgba(0,0,0,.46)`.
9. `.nerv-skeleton` (Skeleton): bloque `rgba(255,255,255,.04)` con pulse
   1.7s ease-in-out + flicker overlay steps(2) 2.6s; `none` en reduced-motion.

Añadir a `:root`: `--nerv-mid-gray: #555555`, `--nerv-green: #00FF00`.
Convención: esquinas 0 (reset brutalista ya global), sin sombras exteriores
salvo glow canónico del patrón.

### Fase 2 — SVG server-side en `config/admin_views.py` — [DONE]

1. `gauge_svg(value, label, unit, color, vmin, vmax, threshold, below_is_bad,
   size, show_ticks)` — puerto del `Gauge` needle: arco 220° (start 160°,
   cx 50 cy 44 r 31), 13 ticks (mayores cada 3), aguja + hub, caja de valor,
   min/max labels, zona de umbral `rgba(255,0,0,.12)`, breach→rojo (con
   `below_is_bad` para métricas "más es mejor"), None→"". + `_arc_path()` +
   `GAUGE_COLORS`.
2. `bars_svg(values, labels, width, height, color, anchor)` — barras base 0,
   marco hairline, labels bajo eje, ancla punteada naranja.
3. `.nerv-gauge` CSS (label del gauge) en `nerv_unfold.css`.
4. Contexto nuevo: dashboard (funnel_gauge ok% thr90↓, hitrate_gauge thr50↓,
   pl_gauge −50..+100, verdict_bars por nivel con SIX_LEVELS canónicos y
   colores buy=verde/sell=rojo/TOXIC=magenta) + company_detail (piotroski_gauge
   0-9 thr3↓, altman_gauge 0-8 thr1.81↓, upside_gauge −50..+100).
5. Verificación: 17 asserts Python (XML válido, clamp, breach, arco 160°,
   13 ticks, caja valor, None-safe) + specimen visual (5 gauges + 2 series,
   viewBox OK) + smoke real 200 en dashboard/radar/calendar/detail con datos
   reales (ok_pct 86→gauge 2612B; None→""). Suite pytest no ejecutable en este
   entorno (postgres local ≠ credenciales; sin pytest en deps runtime del
   contenedor) — cubierto por smoke in-container.

### Fase 3 — Composición en vistas — [DONE]

- Panorama (`dashboard.html` reescrito): fila de 5 `.nerv-segment--sm` (stats)
  → grid 2col [CARTERA // STRESS: segmentos tickers/anomalías + pl_gauge |
  INGESTION FUNNEL 7D: funnel_gauge + segmentos BUDA/+STMTS] → tabla portfolio
  unfold → `.nerv-alert` de anomalías con tags mono `[CAP]/[VERDICT]/[ALTMAN]/
  [CHEAP]` (emojis eliminados, anti-decoración) → TRIBUNAL // 7D (hitrate_gauge
  + verdict_bars + outcomes ✓/✗ mono) → VERDICT DRIFT como `.nerv-terminal`
  (prompt `>`, sin emoji).
- company_detail: `.nerv-pilot` header (plate SUBJECT REGISTER + stamp veredicto
  `--sm`: BUY*→approved / SELL|TOXIC→refused / resto→pending; rationale en body)
  → fila DIAGNÓSTICO con piotroski_gauge + altman_gauge + upside_gauge.
- radar: secciones envueltas en `.nerv-panel` (CANDIDATES // 7D, ROTATION // 6M);
  sin gradbar (rotación categórica — fake data prohibido).
- calendar: `.nerv-panel` NEXT FILING WINDOW con `.nerv-segment` T-MINUS
  (server-side, rojo si ≤7d) — Python: contexto `next_filing` (+4 líneas);
  EX-DIVIDENDS y FILING WINDOWS en paneles.
- CSS extra: `.nerv-stamp--sm`, `.nerv-segment--sm`, `.nerv-alert__body/__line/__tag`.
- Verificación: smoke real 200 ×4 vistas con asserts HTML (9 segmentos, 3 bars
  por nivel, funnel gauge ok%86, pilot+stamp TOXIC en XTNT, condicionales None
  ausentes correctamente); screenshots 1440px ×4 (`/tmp/opencode/nerv_f3_*.png`);
  py_compile + ruff + manage.py check OK.

### Fase 4 — Verificación — [DONE]

Entorno host corregido: `database_url` default `5433` (antes `5432` colisionaba
con postgres del sistema). `manage.py check` OK + `ruff` OK + suite `pytest`
**666 passed** (parcheados 3 asserts por capitalización NERV: `CARTERA`/`CANDIDATES`/
`ROTATION`/`EX-DIVIDENDS` con fallback case-insensitive). Browse computed styles
por patrón y screenshots ya verificados en Fases 1-3/5. CSS `nerv_unfold.css`
1363 líneas / 98 `.nerv-` selectores — `gzip -c | wc -c` ~18KB.

### Fase 5 — Inmersión EVA total — [PLANIFICADA · Grupo A NEXT]

Auditoría post-F3: lo actual es "tema NERV sobre admin"; el objetivo es
"consola NERV con admin dentro". Hallazgos técnicos verificados:

- **Camera-overlay grammar** extraída (`nerv-ui/src/app/globals.css:192-300`):
  plates doble borde + meta/title/detail, live-dot pulsante, cross-markers ✕ —
  CSS puro portable a `.nerv-pilot` y headers de panel.
- **MagiSystemPanel** (estructura leída): BALTHASAR trapezoide superior +
  CASPER/MELCHIOR columnas; estados idle/computing/accepted/rejected. Mapeo
  honesto: logs de jueces desde `quant_context` del brief (si ≥2 chunks).
- **Login override**: `templates/admin/login.html` extendiendo
  `unfold/layouts/unauthenticated.html` (block content libre; bodyclass lleva
  clase `login`).
- **Favicon**: `UNFOLD["SITE_FAVICONS"]` (loop en skeleton `<head>`).
- **Noto Sans JP falta** en imports — necesario para kanji real.
- **Sidebar titles**: strings directos en settings (unicode ok sin |safe).
- Typewriter CSS-only posible vía `@keyframes steps()` + delays escalonados.

Grupos:

**A — Identidad ceremonial [DONE]:**
1. Login = terminal MAGI: boot sequence typewriter CSS-only (líneas escalonadas,
   cursor blink), cmd-block (`from/to/cmd` + stamp PENDING), id-block, error →
   banner 警告 REFUSED, fondo negro puro, form manual NERV (labels orange
   uppercase, inputs mono).
2. Bilingüe institucional: import Noto Sans JP + var `--font-kanji`; sidebar
   titles con kanji reales (Dashboard 監視 · Filings 書類 · Portfolio 資産 ·
   Supply Chain 供給 · Core 基盤 · Auth 人事 · Radar 電探 · Calendar 日程).
3. Favicon SVG institucional (hoja estilizada orange/red sobre negro) +
   `SITE_FAVICONS`.
- Implementado: login.html MAGI (boot typewriter CSS steps + cmd-block + stamp
  PENDING + form manual + banner 警告 REFUSED en error — verificado con
  credenciales malas); kanji en 9 títulos de sidebar (監視 書類 基礎 市場 資産
  供給 人事 電探 日程); Noto Sans JP como fallback per-glyph en los 3 stacks
  (latin primario, JP para glifos ausentes — fonts.check true); favicon hoja
  orange/red. Fallback reduced-motion: .bootline width:auto sin animación.
  Screenshots: /tmp/opencode/nerv_f5_login_refused.png,
  nerv_f5_admin_kanji.png.

**B — Gramática cámara/HUD [DONE]:** camera-overlay port (`cam-plate` doble
borde + `cam-live relay` + 2 `cam-cross` en pilot, variantes red/cyan/green);
MagiSystemPanel port (`.magi` 3 columnas: Panorama `MAGI // OUTCOME SCORECARD`
top-3 fuentes con N/HITS/HIT RATE/ALPHA y disposition ACCEPTED≥50/REJECTED/
STANDBY — condicional a datos; company_detail `MAGI // QUANT CONTEXT` con
SECTOR PROFILE/INSIDER/DIVIDEND desde quant_context, footer SYNCED); estados
escalonados reales con strip `SYSTEM STATE : {NOMINAL 平常|CAUTION 注意|ALERT
警告|CRITICAL 緊急}`: dashboard critical si P/L≤−25% o ≥2 breaches · alert si
breaches/distress · caution si anomalías; detail critical si TOXIC o Z≤1.1 ·
alert si SELL/WEAK_SELL o Z<1.81 · caution si warnings. CSS: `.state-*`
desciende sobre `.nerv-panel` (bordes/header/`critical-flash` 0.5s). Skip
declarado: trapezoide BALTHASAR (decorativo). Verificado: XTNT → state-critical
real; specimen computed (borders/animation/grid 3-col); screenshots
nerv_f5b_{dashboard,detail}.png.

**C — Detalles instrumentales [DONE]:** hex-grid scanner (`.hex-grid` 40px, 24 celdas clip-path polygon — 2 `.alert` — como capa absoluta `opacity:.10` detrás de ROTATION // 6M); hazard stripe etiquetado (`.hazard-stripe` -45deg 20/40px + `__label` Bebas) renderizado solo en `state-critical` (dashboard: *MAGI INTERVENTION REQUIRED*, detail: *EVA LAUNCH REQUIRED*); phosphor flicker global (`body {animation: phosphor .08s infinite}`, 0.97 opacity, reduced-motion→none); measurement overlay (`.measurement-overlay` con grid 80px + 2 `.crosshair` esq. + `.scale-bar` bajo cada gauge — CARTERA P/L, FUNNEL OK %, TRIBUNAL HIT RATE en dashboard; PIOTROSKI/ALTMAN/UPSIDE en detail). Verificado: `bodyAnim=phosphor` ✓, radar 24 hex + 2 alert border rojo ✓, dashboard `state-nominal` sin hazard / detail `state-critical` con hazard ✓, crosshairs 2×gauge + scale-bar + magi 3-col, screenshots `nerv_f5c_{radar,dashboard,detail}.png`.

**F — Volocímetro vivo + paneles equilibrados [DONE]:** fix aguja
double-rotate (se dibujaba al ángulo Y además rotate inline → quitado; ahora
apunta exacta: 349.2° esperado vs 350.1° observado con wobble ±2.7°);
wobble volocímetro (sin/cos compuestos, deriva suave consistente, nunca cruza
umbrales) vía `data-wobble`/`data-vmin`/`data-vmax` + bloque en
nerv_waveform.js compartiendo rAF; activo en FUNNEL/HITRATE/P-L gauges.
CARTERA // STRESS rellena con datos reales: grid [segmentos | P/L gauge +
dl COSTE BASE/P-L LATENTE (color por signo)/TOP HOLDING (ticker · peso ·
veredicto, ya ordenado desc desde stress)]. INGESTION FUNNEL `justify-evenly`
(BUDA/+STMTS centrados). TRIBUNAL // 7D: `_verdict_columns_svg()` sustituye 3
SVGs monocromo por columnas proporcionales REALES al count (3:2:1 verificado),
count grande encima, label bajo barra, `.vbar-breathe` scaleY 1→1.06 +
drop-shadow glow que respira, delays escalonados 0.45s — reduced-motion la
mata. Verificado en browser: wobble matrices distintas a 900ms,
proporcionalidad exacta, `manage.py check`+ruff OK, screenshots
nerv_f5f_dashboard.png.

**E — Animaciones fluidas [DONE]:** waveform reescrita como loop
seamless (`.wave-track` translateX 0→−50% sobre path duplicado `translate(800)`,
viewBox 800×120 con Q asimétricos — sin stroke-dasharray/teleport); stagger
real cyan 3.2s (+nerv-glow compuesto 2.5s, drop-shadow glow), green 4.8s
reverse, amber 6.1s. JS vanilla nuevo
`apps/core/static/js/nerv_waveform.js` (~45 líneas): `<canvas>` 600×120
`requestAnimationFrame` con sin+cos/noise por capa (amp 22/16/10, alpha
1/.6/.45, shadowBlur 6), respeta `prefers-reduced-motion`, fallback SVG/CSS si
JS off; cargado vía `{% block extrastyle %}` en dashboard; activación por
`data-canvas` (`svg` se oculta cuando canvas toma el control). Gauge:
caja valor agrandada y centrada (`rect x=22 y=57 56×16`, texto font-size 11
letter-spacing .8, y=68.5 — viewBox intacto), aguja `.needle` con
`transition transform 1.1s cubic-bezier(.2,.8,.2,1)` origin 50px 44px y
`data-value="{value}"` en wrapper para count-up futuro. Fix cascada: regla
huérfana `.waveform-pulse` pisaba el shorthand del track cyan — eliminada.
Verificado: HTML 3 wave-tracks ×2 paths copia ✓ · server CSS fresco ✓ ·
browser computed cyan `wave-slide 3.2s + nerv-glow 2.5s`, green reverse,
amber normal ✓ · canvas activo y SVG oculto ✓ · caja 90px + texto 11px +
needle transition 1.1s + data-value 86.0 ✓ · screenshots
nerv_f5e_dashboard.png.

**D — Ceremonial opcional [DONE]:** error pages `403.html`/`404.html` extendiendo `admin/base_site.html` con cmd-block (`from: MAGI DIRECTIVE // GEFRONT-CMD` + `to: OPERATOR TERMINAL` + `cmd: ACCESS/ROUTE` + stamp `REFUSED`/`NOT FOUND` rotado -5°, borde 4px + banner 警告/未検出); classroom/dashboard neons. Waveform `SYNC WAVEFORM // DIAGNOSTIC` en Panorama: tira `height:120px`, borde cyan 30%, 3 paths SVG seno con `stroke-dasharray 600` + `waveform-drift 4s linear infinite` (cyan/green/amber), timecode overlay. `command-block` + `waveform-container` + drift en `nerv_unfold.css` (~70 líneas). Verificado: `403.html`/`404.html` render con `command-block` + REFUSED/NOT FOUND ✓, dashboard wave (3 paths + timecode + drift `waveform-drift` dash 600px) ✓, screenshots `nerv_f5d_dashboard.png`, ruff + check OK.

Límites declarados: sin React/Framer (animaciones complejas fuera); sin JS
(countdowns server-side); legibilidad primero (scanlines ≤6%, AAA,
reduced-motion). No haría: sonido, video, splash que retrase acceso.

## 26. Vista "Evaluar" MAGI (F53.A) — [DONE]

- **What:** `GET/POST /admin/evaluate/` — se introduce un ticker y el sistema
  ejecuta el flujo completo de evaluación de forma síncrona (ingesta → Tribunal
  5 roles LLM → veredicto persistido) y renderiza la deliberación como panel
  MAGI: 4 módulos MELCHIOR/BALTHASAR/CASPER con replay typewriter client-side
  (~14ms/línea, cursor parpadeante, pausa entre módulos), estampado final del
  CIO con rationale, modelo y coste estimado, y enlace directo al Panorama.
  Ticker bloqueado estructuralmente → línea ERR estilo terminal sin gastar ni
  un céntimo. Tabla de memoria del Tribunal debajo siempre visible.
- **Estética:** integra el sistema nerv-ui ya existente en el repo
  (`nerv_unfold.css` cargado vía UNFOLD["STYLES"], clases .magi*, estados de
  sistema con kanji), no CSS nuevo paralelo — solo ~40 líneas page-scoped para
  la variante 2×2, cursor y estampado. Tema EVA global del admin: decisión
  consciente previa, permanece como está (ya validado por el usuario).
- **Arquitectura:** flujo extraído a `apps/core/services/evaluation.py`
  (lección F1): CLI `evaluate`, esta vista y futuros consumidores comparten UNA
  implementación. Contrato canónico de métricas = pares (label, value)
  (`metrics_pairs`) que alimenta tanto a rich como a `expand_rationale`;
  `metrics_lines` deriva las líneas "label: value" del módulo QUANT. La vista es
  fina: valida, llama al service, mapea colores de veredicto.
- **Síncrono explícito:** bloquea el request 1-5 min con autorización expresa
  del usuario ("sobra paciencia"); runserver multihilo sirve el resto del admin
  mientras dura la deliberación. Sin JS todo queda estático visible.
- **Evidence:** 6 tests nuevos (login wall, formulario+coste, POST stubbed con
  4 codenames+estampado+enlace, bloqueo estructural con flujo REAL sin LLM,
  happy path del service con persistencia source="evaluate", short-circuit sin
  red). evaluate.py 94% cobertura. Suite 672 green. Deploy verificado:
  plantilla resuelve dentro del contenedor y /admin/evaluate/ 302→login.

## 27. MAGI v2 — F53.A-bis — [DONE]

- **Feedback del usuario:** 4 cajas con la última larguísima, markdown sin
  render, falta un resumen claro de decisión. Petición: 3 recuadros con nodo de
  conclusión y ejecuciones re-visualizables.
- **Nodo de conclusión:** `tribunal.synthesize_conclusion()` — una llamada LLM
  extra (~$0.001-0.004, total evaluación <1¢) que comprime los informes técnicos
  en 4 líneas fijas: DECISIÓN / POR QUÉ / RIESGO CLAVE / INVALIDACIÓN. El Abogado
  del Diablo entra al prompt con peso explícito ("must be weighed") y su texto
  íntegro vive en Panorama/TribunalVerdict. Degradación elegante: si falla el
  nodo, la caja muestra el rationale del CIO con etiqueta FALLBACK.
- **Mapa 3×1:** MELCHIOR-1 QUANT (métricas+banderas+avisos) · BALTHASAR-2
  ENTORNO (supply[:5] + geo[:5] fusionados con separador) · CASPER-3 RESUMEN DE
  DECISIÓN. `_split_report` pela markdown (#/**/`/tablas) — fin del ruido en
  estética terminal.
- **Ejecuciones persistentes + replay:** migración aditiva
  `TribunalVerdict.conclusion`; cada evaluación persiste su memo; MEMORIA DEL
  TRIBUNAL pasa a tabla con botón REPLAY ▶ → `/admin/evaluate/?verdict=<pk>`
  re-renderiza la ceremonia completa desde datos históricos (módulo QUANT
  reconstruido de rationale, conclusión o fallback para rows antiguas).
- **Evidence:** 10 tests de vista/service incluidos happy path con conclusión,
  fallback LLM caído, replay histórico con strip verificable, forma exacta de
  los 3 módulos. Suite 678 green · evaluation.py 95% · ty/ruff limpios.
