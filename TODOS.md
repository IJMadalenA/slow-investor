# TODOS — slow-investor

Backlog técnico con estado: [DONE] cerrado, [NEXT] siguiente bloque, [OPEN] pendiente.
Formato: What / Why / Pros / Cons / Context / Depends.

## 1. Precios de mercado — [DONE] (T10 + cierre T11)

- **What:** Endpoint de precios vía openbb-fmp con fallback openbb-cboe.
- **Why:** SEC XBRL no trae precios; valuación y scoring los necesitan.
- **Context:** Implementado en `apps/market` (DailyPrice, FMP free tier, fallback cboe para símbolos premium). yfinance desechado (inestable en entornos automatizados).

## 2. Empaquetado MCP server — [DONE] (Fase 14: FastMCP)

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

## 7. Metadatos de Company (symbol_map) — [OPEN]

- **What:** Llenar cik/name/sic/exchange de Company.
- **Why:** Hoy quedan en blanco: la respuesta de filings de SEC no incluye metadata del emisor.
- **Context:** Descargar company_tickers.json de SEC (gratis, completo) y mapear en ingestión.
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

## 12. Ingesta de Metadatos SEC (symbol_map) — [NEXT] (Fase 33)

- **What:** Comando `fetch_sec_tickers` que descarga company_tickers_exchange.json y rellena cik/name/exchange de Company en bloque.
- **Why:** Metadatos del emisor hoy dependen de FMP (rate-limited) por ticker; el mapa SEC es gratis, completo y offline.
- **Context:** `apps/filings/services/sec_tickers.py` + command en `apps/filings/management/commands/`. Default: solo empresas existentes (no sobrescribe campos poblados); `--create-missing` para poblar el mapa completo.
- **Depends:** Nada.
