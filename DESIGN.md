# DESIGN.md — slow_investor

Decisiones arquitectónicas e ideológicas del Tribunal. Antes de "arreglar" un
veredicto en una sesión de calibración, leer la sección 1.

## 1. Firma Ideológica del Tribunal (Value Extremista)

El Tribunal está calibrado a propósito con un sesgo de inversor value
purista. Es una decisión de diseño, NO un bug. Protegemos el capital a costa
del costo de oportunidad: la función de pérdida es asimétrica por diseño.

- **FP grave (comprar zombies) = error inaceptable.** Objetivo 0%.
- **FN (perder upside) = error aceptado.** Es oportunidad perdida, no capital
  destruido. Presupuesto: hasta 15% de la muestra.

La firma ideológica castiga sistemáticamente:

1. **Múltiplos altos** — ASML, TSLA: una prima de valoración sin growth
   probado se trata como riesgo, no como inercia.
2. **Quema de caja histórica** — UBER, SPOT: el FCF negativo acumulado pesa
   más que la narrativa de hipercrecimiento (la capa de flags permite
   SPECULATIVE_BUY cuando el 5Y CAGR lo justifica).
3. **Dependencia gubernamental / SPOF** — LMT: concentración de cliente
   (F-35 ~27% de ingresos) y puntos únicos de fallo se castigan aunque el
   balance sea sólido.
4. **Deuda de media** — WBD: la generación de caja bruta se trata como
   salvavidas, pero la deuda estructural capa el veredicto.

Divergencias conocidas con el consenso growth del golden set (batch F26):
ASML, UBER, SPOT, LMT, WBD. No se parchean con prompt ni umbrales. El
mecanismo de evolución es el Radar Semántico (F28): la matriz de sentimiento
mediático (Tóxico + FCF Masivo = Oportunidad Asimétrica; Tóxico + Declive
CAGR = Trampa Confirmada) ajusta los veredictos con datos nuevos sin tocar
reglas.

## 2. Reglas duras del Tribunal

- Escala oficial de 6 niveles: STRONG_BUY | BUY | SPECULATIVE_BUY |
  WEAK_SELL | SELL | TOXIC. "HOLD" NO existe.
- Temperature 0.0: los veredictos son deterministas dados los mismos datos.
- Flags deterministas ([SYSTEM FLAG]) en Python, nunca heurística de prompt:
  - VALUE TRAP / DOMINANT BUNKER / VOLATILE HYPERGROWTH (derivatives.py).
  - Matriz de sentimiento (F28): crisis de RR.PP. vs trampa confirmada.
- Restricciones sectoriales (sector_profile.py) tienen prioridad ABSOLUTA
  sobre reglas generales del CIO.
- Datos: XBRL local para derivadas (CAGR, FCF); el LLM nunca calcula
  contabilidad. Fundamentals: sec→fmp. Precios: yfinance→tiingo→alpha_vantage→cboe
  (F34.5: FMP purgado de la cadena de precios por 402/429 definitivo).
- Tiingo y Alpha Vantage solo sirven precios en openbb 4.7 (verificado).
- Grounding rule (F32.3): los 5 agentes tienen prohibido inventar, inferir o
  calcular métricas propias; citan SOLO las del informe cuantitativo verificado
  y nunca pueden contradecirlas (ej. margen operativo positivo ≠ negativo).
  Vive en los system prompts (tribunal.py + JSON n8n), no en heurística Python.
- Esquema n8n aislado (F34.7): solo `apps/core/adapters/n8n_adapter.py` conoce
  el export (nodes/options/systemMessage/placeholders). El dominio consume
  roles (`quant/supply/geo/devil/cio`) y tokens canónicos
  (`{ticker}/{quant}/{supply}/{geo}/{devil}`).
- DAG de ejecución (F34.6): quant/supply/geo corren en paralelo
  (ThreadPoolExecutor, I/O puro); devil y CIO seriales por dependencia de
  datos. Los workers abren conexión DB propia: los datos deben estar
  commiteados antes de la fan-out.
- Telemetría del embudo (F35.1): LOGGING en base.py emite
  `[LEVEL] TICKER - evento` por stderr para el namespace `apps` (INFO).
  Screener registra la razón de cada descarte (WARN), pipeline traza cada
  paso de ingesta (INFO OK / ERROR fallo), hunt marca Superó Screener,
  Veredicto, SKIP y ERROR. La tabla rich queda para humanos; el log es la
  pista forense.
- MCP v0.2 (Fase 38): la puerta de subagentes expone memoria (veredictos),
  salud (panel F37.3) y deliberación (evaluate_ticker, source="mcp", docstring
  con latencia/coste). Hunt NO se expone: descubrimiento masivo queda interno.
  Auth Bearer opcional por env; sin env, LAN abierta.
- Panel de salud de ingesta (Fase 37.3): `IngestionRun` registra cada
  corrida de ensure_data; `GET /health/ingestion` agrega ledger estructural
  + ventanas 24h/7d con ORM puro. Sin APM externo hasta que los números
  exijan lo contrario.
- Memoria del Tribunal (Fase 36): toda salida real de run_tribunal se
  persiste (TribunalVerdict: source + veredicto + rationale + 4 informes +
  coste). SKIP/ERROR no se registran. La escritura vive SOLO en
  verdict_store.py; un fallo de DB nunca tumba una corrida completada.
- Guardas de magnitud en el firewall (F34.10, hallazgo de la batida real):
  además de los controles de signo, `marketCapTTM < $5M` o
  `fcfYieldTTM > 50%` = datos corruptos (shares mal escalados en XBRL,
  caso BUDA: cap de $125K produjo un STRONG_BUY falso con FCF yield
  2319%). Sin datos verificables no hay inversión — tampoco con datos
  verificables absurdos.
- Capa de servicios canónica (F34.6): `ensure_data` vive en
  `apps/core/services/pipeline.py` y el ranking del descubrimiento en
  `apps/core/services/ranking.py`. Los comandos Django son transporte tonto:
  orquestan, pintan con rich, no contienen reglas de negocio. Los tests
  parchean la ruta del servicio, nunca la del comando.

## 3. Infraestructura NLP (F28)

- Motor GPU: contenedor `nlp_engine` (Dockerfile.nlp, torch cu128 para
  Blackwell sm_120), FastAPI en 8001, FinBERT fp16, pesos en volumen
  `nlp_models` (HF_HOME=/models).
- Django consume `NLP_ENGINE_URL` (default http://nlp_engine:8001) y agrega
  con EMA (halflife 48h) + multiplicador de volumen logarítmico.
- n8n workflow 05_semantic_radar: RSS Yahoo por ticker (cron 1h) → POST
  /api/v1/nlp/headlines con X-API-Key.
