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

## 36. Auditoría Integral y Erradicación de Deuda Técnica (Fases 0-G)
**[COMPLETADA Y SELLADA — dictamen final en docs/audit_report_v1.md]**

Protocolo por fase: lectura forense → hallazgos [CRÍTICO/HIGH/MEDIUM/LOW] → fix TDD
in-situ (CRÍTICOS/MEDIOS/HIGH) → gates completos → sellado. LOW encolados a Fase G.
Orden aprobado: A (Core/DB) → B (Ingesta) → C (Fundamentales) → D (Táctico) →
E (Descubrimiento/Tribunal) → F (Orquestación/API) → G (Consolidación).

**Cierre global (firma del operador)**: 41 hallazgos · 0 CRITICAL · 27 corregidos
in-situ con TDD · 11 diferidos a Fase G (inventario fiel en docs/audit_report_v1.md;
la tabla de cierre de Fase F reportó 9 por error de recuento) · 3 verificados sin
cambio · doctrinas consolidadas en el dictamen. 1085 → 1137 tests. Dictamen
emitido; el proyecto queda operativo en producción total, pendiente solo Fase G
(mantenimiento diferido, sin riesgo activo).

### Fase 0 — Línea Base — [COMPLETADA Y SELLADA]
- Baseline: 1085 tests · ty/ruff/format limpios · hallazgo #0-1 (drift Kind) heredado a Fase A.

### Fase A — Núcleo, Base de Datos e Integridad Transaccional — [COMPLETADA Y SELLADA]
- **A-1 (MEDIUM) [FIXED]**: drift SystemEvent.kind sin migración → `0007_alter_systemevent_kind`
  generada y aplicada; `makemigrations --check` limpio.
- **A-2 (HIGH) [FIXED]**: carrera de heat en `blueprint.py` — `heat_used()` leído fuera de la
  transacción; dos generadores concurrentes violaban PORTFOLIO_HEAT_MAX_PCT (792 > 600 demostrado
  en test rojo). SELECT FOR UPDATE insuficiente con cero pólizas vivas → advisory lock
  transaccional (`pg_advisory_xact_lock`) + re-sizing bajo lock + `_HeatAbortError` con aborto
  registrado fuera de la transacción. Test de carrera con ThreadPoolExecutor + barrera.
- **A-3 (MEDIUM) [FIXED]**: `causal._transition` check-then-act fuera del atomic; ThesisTransition
  sin UNIQUE permitía historia contradictoria (VIGENTE→CUMPLIDA y →INVALIDADA a la vez, demostrado
  en rojo). Fix: `select_for_update` del outcome + re-lectura bajo lock + sync de la instancia
  del caller. Test de carrera con barrera tolerante.
- **A-4 (MEDIUM) [FIXED]**: N+1 en `whales_overview` — insiders y políticos por-ticker (+4
  queries/ticker; 63→83 demostrado). Fix: `_insider_signals_batch`/`_politician_signals_batch`
  (1 query/fuente + `select_related`). Test de invarianza de queries con CaptureQueriesContext.
- **A-5 (MEDIUM) [FIXED]**: `send_telegram_alert` no capturaba `ValueError` de `resp.json()` con
  200-hostil (HTML de proxy) → crasheaba comandos de cron. Fix + tests (body hostil y timeout).
- **A-6 (LOW→fix inmediato) [FIXED]**: `hmac.compare_digest(str, str)` lanza TypeError con header
  no-ASCII → 500 en vez de 401. Fix: comparación en bytes (`latin-1`/`utf-8`) + tests.
- Gates finales: 1092 tests (+7: 2 de carrera, 1 de invarianza de queries, 4 de resiliencia) ·
  ty/ruff/format limpios · migraciones al día.

### Hallazgos encolados a Fase G (decisión de doctrina / documentación)
**CIERRE (Fase G - Triviales)**: A-8, A-9, B-9 y D-6 RESUELTOS en el micro-sprint
de cierre (migración 0009, doctrina de borrado documentada, shape hostil con
diagnóstico en sec.py, coerción en atr()). El inventario condicional queda en 7.
- **A-7 (LOW, Technical Debt)**: `FloatField` en valores financieros — `InsiderTransaction`
  (shares/price/total_value), `DividendPayment.amount`, `VerdictOutcome` (base/final/returns/alpha),
  `MarginAlert.upside_pct`, `SweepSurvivor` (ratios). Doctrina Decimal vs float64 (~1e-15 rel.,
  inofensivo en la práctica). Conversión = migración multi-app invasiva → decidir en G.
- **A-8 (LOW)**: `SystemEvent.dedup_key` con `db_index=True` + `unique=True` (índice redundante).
- **A-9 (LOW, Architecture)**: `MarginAlert.company` CASCADE vs `SystemEvent.company` SET_NULL —
  semántica de borrado inconsistente sin justificación documentada.
- **A-10 (LOW)**: carrera teórica de `update_or_create` en `margin_watch.py:127` contra su UNIQUE
  (single-cron hoy; n8n no toca este path).

### Fase B — Motor de Ingesta (SEC/OpenBB/Red) — [COMPLETADA Y SELLADA]
- **B-1 (MEDIUM) [FIXED]**: caché diferencial en `fetch_cached` — payload vacío
  ([]/{}/"") se cachea con TTL de protección 60s (`EMPTY_RESULT_TTL`), payload
  válido conserva TTL del proveedor. Un 429 transitorio escondido tras un vacío
  ya no queda congelado 1h; el próximo cron re-interroga la fuente.
- **B-2 (MEDIUM) [FIXED — DECISIÓN DOCTRINAL]**: restatements. Doctrina de
  CONGELACIÓN aprobada por el operador: la historia contable jamás se reescribe
  (el sistema operó con la verdad pública disponible en la ingesta original; el
  fair_value histórico conserva su justificación empírica). `get_or_create` se
  mantiene, pero si la fila existe y el payload nuevo difiere en variables
  críticas (`CRITICAL_DIFF_FIELDS`: revenue, net_income, assets, liabilities,
  OCF, capex, EPS, shares, cash, debt) se emite `SystemEvent(kind="restatement")`
  con dedup por huella SHA-1 del diff (re-corridas idénticas no duplican).
  Nuevo Kind → migración `0008_alter_systemevent_kind`.
- **B-3 (MEDIUM) [FIXED]**: `ingest_prices` — coerción unificada OHLCV
  (`_ohlcv`): fila con campo no coercible ("n/a") se omite con warning y la
  serie continúa; antes un solo campo corrupto abortaba el resto del año.
  None se permite (downstream filtra isnull); bool rechazado explícito.
- **B-4 (MEDIUM) [FIXED]**: `classify_failure` — NOT_FOUND ahora por
  `status_code` HTTP de la causa (status_code propio o de `.response`),
  eliminado el substring `"404" in msg` que podía excomulgar un ticker por un
  mensaje tipo "valor 40400 fuera de rango". ContentTypeError sigue por NOMBRE.
- **B-5 (LOW→in-situ) [FIXED]**: guard BUDA con coerción estricta — shares
  como string ("5000") ya no lo burlan.
- **B-6 (LOW→in-situ) [FIXED]**: `to_json_safe` serializa Decimal → float
  (NaN/inf → None); JSONField ya no explota con Decimals del proveedor.
- B-7/B-8/B-9 (LOW: filing form_type duplicable, document fetch single-shot,
  shape hostil sin diagnóstico) encolados a Fase G.
- Gates: 1108 tests (+16) · ty/ruff/format limpios.

### Fase C — Fundamentales y Valoración Intrínseca — [COMPLETADA Y SELLADA]
- **C-2 (MEDIUM) [FIXED — DECISIÓN DOCTRINAL]**: obsolescencia epistemológica.
  Doctrina de DEGRADACIÓN aprobada por el operador: ancla con period_end de
  más de 540 días (18 meses, `ANCHOR_MAX_AGE_DAYS`) es arqueología financiera,
  no verdad del negocio — se trata como AUSENTE (`intrinsic_anchor` → None) y
  el motor táctico aborta, igual que sin ancla. `obsolete_anchor()` expone la
  ancla descartada y `fair_value()` emite warning explicativo ("vieja ≠
  ausente"). Test: fact de hace 730 días → fair_price None + warning.
- **C-1 (MEDIUM) [FIXED]**: print debug `DBG3` (con f-string roto encima)
  eliminado sin piedad de `sector_medians`; test de higiene (capsys, stderr y
  stdout limpios).
- **C-3 (LOW→in-situ) [FIXED]**: `_dec` con coerción estricta — strings
  numéricos ("2.5") ya no degradan el fact a NULL; basura ("n/a") sigue en
  None; Decimal pasa intacto.
- **C-4 (LOW→in-situ) [FIXED]**: `dcf_value` rechaza curva degenerada
  (`discount <= terminal_growth` → None) antes de dividir en la terminal
  Gordon.
- **C-5 [DOC]**: frontera de presentación Decimal→float→Decimal vía str
  documentada en el docstring de `fair_value()` (round-trip exacto a 4dp).
- **C-6 (LOW)** encolado a Fase G (cold-cache sectorial ~1.600 queries/sector;
  cache 24h lo mitiga).
- Verificado sin cambios: Graham protegido de sqrt negativo, DCF con equity
  negativo → None, Piotroski sin año previo → None (no puntos silenciosos),
  denominadores cero en Altman → None, trends con data_gaps.
- Gates: 1115 tests (+7) · ty/ruff/format limpios.

### Fase D — Motor Táctico (Risk-First) — [COMPLETADA Y SELLADA]
- **D-1 (MEDIUM) [FIXED — doctrina Guardián de Ejecución]**: máquina de estados
  INMUTABLE del order_status — `TradeBlueprint.clean()` con tabla de transiciones
  (null→PLACED/CANCELLED/REJECTED; PLACED→FILLED/CANCELLED/REJECTED;
  FILLED/CANCELLED/REJECTED terminales sin reversión; póliza STALE congelada).
  `save_model` del admin audita CADA cambio humano en SystemEvent(kind=tactics)
  con payload from/to (sin dedup: cada mutación es una acción humana distinta).
  Tests: transiciones legales aceptadas, terminales congelados (ValidationError),
  STALE congelado, cambio del operador en el ledger.
- **D-2 (MEDIUM) [FIXED — doctrina Volatilidad Veraz]**: `atr()` aborta limpio
  (None → aborto del blueprint) ante velas imposibles: low > high, low/high/prev_close
  <= 0. Un dato imposible es peor que un dato ausente: jamás contamina la RMA.
- **D-3 (LOW→in-situ) [FIXED]**: ATR congelado UNA vez (Decimal 4dp ROUND_DOWN)
  alimenta sizing Y almacenamiento — propiedad de auditoría: recomputar el SL
  desde la fila reproduce el SL persistido (test de propiedad).
- **D-4 (LOW→in-situ) [FIXED]**: `_floor_ratio` con denominador <= 0 → 0 (jamás
  ZeroDivisionError).
- **D-5 (LOW→in-situ) [FIXED]**: transición STALE + epitafio en ledger comparten
  transacción — un crash jamás deja una póliza muerta sin evento.
- **D-6 (LOW)** encolado a Fase G (contrato puro de atr() con strings).
- Verificado sin cambios: serie corta → aborto limpio, ATR=0 → abort, stop_distance
  <= 0 → abort, shares < 1 → abort (+CheckConstraint DB), TP/SL jamás invertidos,
  ROUND_DOWN + división entera exacta, red de ArithmeticError de asimetría.
- Gates: 1126 tests (+11) · ty/ruff/format limpios.

### Fase E — Descubrimiento, Grafo y Tribunal MAGI — [COMPLETADA Y SELLADA]
- **E-1 (MEDIUM) [FIXED]**: `_extract_json` en `llm.py` — aísla el primer objeto
  {...} balanceado (fences ```json, prosa alrededor, llaves literales en strings
  no rompen el balanceo). El CIO que rebela tras pagar 4 roles ya no pierde la
  deliberación por un fence.
- **E-2 (MEDIUM) [FIXED]**: content None del provider → ValueError reintentable
  (verificado: route.call_count == retries); `TypeError` añadido al except —
  jamás escapa del loop ni del contrato (TribunalError, LLMError) de
  evaluate_and_record.
- **E-3 (MEDIUM) [DECISIÓN DOCTRINAL — opción B]**: atomicidad epistemológica
  documentada en el docstring de `_run_analysts`: si un rol falla
  irremediablemente, la deliberación COMPLETA se aborta y los informes de los
  demás se descartan. Un Juicio es un evento atómico en el tiempo; jamás se
  mezclan actas de dos sesiones. Coste aceptado y presupuestado por
  deliberación (COST_PER_TICKER), no por rol.
- **E-4 (MEDIUM) [FIXED]**: set canónico de veredictos (`CANONICAL_VERDICTS` =
  BUY_LEVELS ∪ SELL_LEVELS) validado en `_parse_cio_output` pre-persistencia —
  HOLD/MAYBE/etc → TribunalError; UNPARSEABLE se conserva como sentinela
  auditable. Fixtures de test que usaban HOLD como palabra arbitraria migradas
  a SELL (canónico).
- **E-5/E-6 (LOW)**: sin fix (max_tokens truncaría rationale; eventos DISCOVERY
  sin dedup son historia por diseño). Encolados como notas a Fase G.
- Verificado sin cambios: SearXNG fail-open total (502/503/timeout/HTML → []),
  cap de discovery matemático server-side (min(limit, 5)), REJECTED terminal
  (M2), causal terminal bloqueado (Fase A), record_verdict jamás lanza,
  scorecard con división protegida, emit_proposal con dedup por huella.
- Gates: 1135 tests (+9) · ty/ruff/format limpios.

### Fase F — Orquestación, APIs y CLI — [COMPLETADA Y SELLADA]
- **F-1 (MEDIUM) [FIXED]**: single-flight en `process_discovery_queue` —
  `pg_advisory_lock` de SESIÓN (no de transacción: la deliberación hace
  llamadas LLM de minutos y jamás debe retener locks de DB). El re-fetch de
  candidatos es DENTRO del lock: el segundo invocante espera, encuentra los
  candidatos ya EVALUATED y retorna stats limpios. Sin doble gasto LLM, sin
  veredictos duplicados, sin Telegram doble. Cubre CLI y endpoint (vía única).
- **F-2 (LOW→in-situ) [FIXED]**: single-flight en `run_anchor_ingestion`
  (`SINGLE_FLIGHT_ANCHORS`) — sin cómputo redundante ni digest duplicado.
  Nuevo módulo `apps/core/services/singleflight.py` (lock de sesión con
  liberación en finally y muerte automática al crash del worker).
- **F-3 (LOW) [DOC]**: doctrina registrada en `evaluate_view` — la única vista
  mutante del admin NO usa atomic a nivel macro: las llamadas a red/LLM no
  retienen locks; la atomicidad vive en los servicios subordinados (ingesta
  resumible por ítem, record_verdict atómico). Double-submit tolerado como
  historia append-only.
- **Cierre de concurrencia**: endpoints 4/4 encapsulan fallos en HttpError(500)
  con logger.exception (verificado); prudence-monitor inmune por dedup de
  huella; generate-blueprints inmune por advisory lock de A-2.
- **admin_views (vectores limitados)**: N+1 auditados — select_related presente
  en _recent_verdicts_table/_shared_counterparties/radar/performance; whales
  saneado en A-4; única mutación = evaluate_view (F-3); UUID hostil en GET
  capturado.
- Gates: 1137 tests (+2) · ty/ruff/format limpios.

## 47. Fase X: Saneamiento de Escala y Divisas + Capacidad Ampliada — [COMPLETADA Y SELLADA]
- **Guardián de parto** `_anchor_scale_guard` (en `upsert_valuation_fact`,
  antes de derivar cualquier modelo): (1) moneda ≠ USD → ancla inhabilitada
  DIVISA_NO_USD_SIN_CONVERSION (política firmada: sin ratio ADR/FX verificado
  no hay comparabilidad; conversión = upgrade documentado); (2) shares del
  statement vs dei SEC >10x/<0.1x → SHARES_CORRUPTED; (3) mcap implícito
  (shares×precio) vs referencia (dei×precio primario; FMP fallback
  individual) → MKT_CAP_CORRUPTED; (4) **X-bis sin red**: P/S físico —
  los filers que etiquetan 'miles' coinciden consigo mismos (statement Y
  portada dei corruptos por igual: WMG 1.069 en ambos) y solo se delatan
  contra su propio revenue (P/S <0.05 o >200 → imposible). Purga: derivación
  a NULL + DATA_CORRUPTED + motivo (facts congelados se conservan, F59).
- **Ejecutado en producción**: 3 pases del comando `sanitize_valuation_facts`
  → 97 divisa + 22 escala (dei-mismatch) + 15 P/S-imposible = **134 anclas
  purgadas de 1685**. Certificados: WMG, BRK-B, SWBI, HUBG, KT, NTNX →
  DATA_CORRUPTED. DT/TSM/MO/AAPL (universo vigilado) intactos ✓.
- **Certificación del ranking**: post-saneamiento, apto=1495; **cero
  Ratio<0.01 y cero fair values >$1M** (antes: WMG $3.8M por acción, ratios
  0.00). 48 filas con descuentos >95% quedan EXCLUIDAS del ranking por
  prudencia (pasaron los 4 guardianes — micro-caps sospechosas o deep value
  real: NIVF/SKIN/SOHU a revisar en próximas semanas).
- **Capacidad ampliada firmada**: FEED 20 análisis · deadline 22 min ·
  DRAIN 10 MAGI (timeout n8n 30 min intacto). WF09 descripción actualizada.
- Lección FMP: cuota diaria agotada (429) durante el saneamiento → el P/S
  guard (X-bis) cubrió la clase self-consistent sin red; re-run del comando
  con --with-fmp-reference cuando la cuota renueve (idempotente).
- Tests: tests/test_intrinsic_sanitation.py (8): divisa, shares-mismatch,
  frontera 11x, mcap, P/S self-consistent, comando, caps.
- Gates: 1217 passed · ty/ruff/format limpios · makemigrations --check OK.

## 50. CALENDARIO v2 (Fase 61) — [COMPLETADA]
- **Bug corregido:** la vista ignoraba las ventanas ABIERTAS (`start >= today`
  excluía las en curso). Ahora el héroe prioriza la ventana abierta
  (`start <= hoy <= end`, T-MINUS 0 + badge EN VENTANA // 進行中 + LED rojo);
  sin abiertas, el próximo filing como antes. En prod: WMT 10-Q abierta
  (08-18 → 09-15) protagoniza, antes la tapaba NFLX a 35 días.
- **Orden de accionabilidad:** tabla filings ordenada abiertas-primero
  (la que antes cierra), luego por días.
- **Días-hasta por evento** (columna EN) en ambas tablas.
- **has_position en filings** (antes solo en dividends): posición activa con
  filing próximo = riesgo de refresh de tesis, marcada en naranja.
- **Estética v2:** tablas cal-table (muere el doble header "CALENDARIO" de
  las tablas Unfold), título comprimido, jerarquía de cabeceras (cuadros
  solo en el héroe de cuenta atrás, LED ok/warn/bad en los paneles de
  dato), tickers enlazados a Panorama, filas activas resaltadas.
- Tests: test_admin_views.py +2 (héroe en ventana, flag posición) +1
  actualizado. 1233 passed · gates limpios.

## 51. EVALUAR v2 — Memoria del Tribunal (Fase 61) — [COMPLETADA]
- **Memoria NERV:** tabla trib-table (muere el doble header "EVALUAR" de
  Unfold), columnas EN (edad relativa hoy/Nd) · Ticker (link Panorama) ·
  Veredicto con paleta NERV (verde/cian/naranja/rojo por nivel) ·
  **OUTCOME** (nuevo): PENDING ámbar, HIT/MISS con alpha coloreado
  (is_hit ya existente: BUY alpha>0, SELL alpha<0), UNMEASURABLE/— dim.
  Una query extra sobre las 20 filas.
- **Doctrina cabeceras:** MEMORIA sin cuadros + LED ok/warn. MAGI TRI y
  ERROR conservan lo suyo (ceremonia intacta).
- **Honestidad:** standby muestra 待機 (en espera), no 審議中 (deliberando).
- **Reloj 7-seg estático:** dígitos de ancho FIJO 0.58em — el "1" estrecho
  del DS-Digital hacía bailar el reloj.
- **Limpieza muerta:** `badContent` JS sin uso; `VERDICT_BADGE_CLASS` dict +
  `result.verdict_class` computados pero jamás leídos → eliminados.
- Tests: test_admin_evaluate.py +2 (memoria v2, HIT/MISS con alpha real).
  Lección: auto_now_add ignora created_at en create — update por queryset.
- 1235 passed · gates limpios.

## 52. WHALES v2 (Fase 61) — [COMPLETADA]
- **Bug de comunicación corregido (GS "$0"):** el buying power ignoraba a
  los políticos (compran en TRAMOS legales). Ahora se estiman por punto
  medio del tramo (`_parse_amount_mid`, estándar de la casa) y el render
  marca `~$` como estimado con tooltip explicando la fórmula. GS: $0 →
  ~$2.4M — el ranking Top Convicción ganó significado.
- **Feed unificado:** fechas de fuentes distintas ya no se mezclan sin
  etiqueta — 13F NEW muestra `13F · 2026Q3`, STOCK Act mantiene ISO.
  Side NEW en cian; ≥$100k en la meta del panel.
- **Bucket sin partido:** "?" gigante → `S/P` (sin partido) con tooltip.
- **Estética v2:** 4 secciones sueltas → 3 paneles NERV con jerarquía
  (héroe TOP CONVICCIÓN con cuadros vivos + LED; FLUJO PARTIDISTA y
  ROSTERS limpios con LED; MOVIMIENTOS como terminal). Fuera esquinas
  redondeadas y paleta Tailwind (#a855f7/#059669) → tokens NERV
  (--nerv-purple/--data-green/--alert-red). Título comprimido.
- Tests: test_whales_admin.py +3 (estimación político ≥$750k + marca ~$,
  S/P para filers sin partido, estructura v2 sin tarjetas redondeadas) y
  2 actualizados a los títulos nuevos. 1243 passed · gates limpios.

## 52-bis. Viewport del operador + WHALES ajuste final (Fase 61) — [COMPLETADA]
- **Dato clave de diseño:** el operador navega a MEDIA PANTALLA con zoom
  125% → viewport efectivo ≈ 768px CSS (≈614px de contenido tras el
  sidebar del admin). TODAS las verificaciones visuales de ahora en
  adelante se hacen a 768×820 emulados (chrome-devtools emulate), no a
  1700px — era por esto que "yo veía" layouts que el operador no.
- Rosters: celdas a UNA línea con nombre corto (`_short_name`: nombre +
  un apellido; segundo apellido → inicial; "David J. Taylor" intacta) y
  contador al extremo derecho. Badge de partido mínimo (1.35rem).
- Héroe Top Convicción: minmax 21rem → 16.5rem = 2 columnas REALES a
  768px (antes caía a 1 por el auto-fill).
- Rosters a dicts en la vista (`_short_name` precomputado, ty: ignore en
  annotates). Tests: +1 (short names), context test a claves de dict.
- 1244 passed · gates limpios.

## 49. [BACKLOG] Campaña Caza Total real (Opción C de RADAR v2)
- **Cuándo:** cuando la cuota diaria FMP renueve (estaba 429 durante Fase X).
- **Qué:** ejecutar `manage.py sweep_sec` completo (campaña por lotes
  `--offset/--chunk`) para poblar `SweepSurvivor` de verdad. Hoy la tabla
  está a 0 filas: CANDIDATES//7D, ROTATION//6M, JOYAS del dashboard y la
  sección de joyas del Telegram leen de ella y están siempre vacíos.
- **Re-visitar** `_passes_filters` del firewall con la evidencia de micro-caps
  (TODOS §42: "ajuste de filtros pendiente de evidencia real").
- RADAR v2 (§48) ya muestra la fuente primaria (anclas certificadas); el
  sweep pasa a fuente secundaria cuando esta campaña produzca datos.

## 48. RADAR v2 (Fase 61) — [COMPLETADA]
- **Fuente primaria nueva:** `anchor_candidates()` en
  apps/market/services/radar.py — ranking P/FV sobre ValuationFact con los
  guardianes Fase X (USD sin conversión, mcap implícito 5M-5T, fv en
  [0.05x, 20x] del precio, purgadas excluidas). 2 queries, sin cache
  (ponytail: dict de precios en memoria).
- **Panel héroe CAZA // ANCLAS SANAS:** top 12 con precio, FV, ratio,
  margen % coloreado y enlace a Panorama. LED de estado por panel.
- **Hex-grid data-driven:** fuera las 24 celdas decorativas hardcoded;
  ahora una celda por sector (SIC-2, top 12) con barra de intensidad
  relativa al máximo. La tabla semanal ISO se conserva debajo.
- **Jerarquía de cabeceras:** cuadros solo en el héroe; LED ok/warn en los
  tres paneles (warn = sin datos). Tablas NERV locales (radar-table).
- Estados vacíos actualizados: referencian `sweep_sec` + backlog §49
  (ya sin el "workflow 05" inexistente).
- Tests: test_analysis_tools.py +5 (ranking, purgadas/moneda, rangos,
  latest-fact-wins, render). Gates limpios.

## 46. Drill de Estrés y Densidad + Diagnóstico de Carnicería — [COMPLETADA · HALLAZGO MAYOR ABIERTO]
- **Micro-fix telemetría confirmado en producción** (commit 2b4746a previo):
  Kind.DISCOVERY_CYCLE + try/finally en run_discovery_cycle; server reiniciado.
- **Drill de densidad (empírico)**: las 5 megacaps (AAPL/MSFT/GOOGL/NVDA/INTC)
  NO generan intersección — sus 10-K deliberadamente no nombran proveedores
  (AAPL genéricos, MSFT/GOOGL vacíos, INTC sin Item-1 suppliers). NVDA ya era
  estrella (21 menciones reales). Con AMD (8 proveedores nombrados) la
  intersección apareció: **TSMC in_degree=2 (NVDA+AMD) y Samsung in_degree=2**
  → resueltas y clasificadas por el scanner con motivo real: TSM 'veredicto
  reciente' (protección de re-evaluación ✓) y sustancia 'market cap fuera de
  rango ($10.8T)' — el filtro doctrinal ≤$50B funciona. Samsung sin identidad
  US (correcto: sin ADR SEC). El motor NO es un callejón: captura presas
  cuando el corpus nombra.
- **Diagnóstico de carnicería (veredicto: NO es burbuja — es el código/datos)**:
  universo masivo = 1.679 empresas con ancla (sweep/discovery corpus). Las
  anclas del corpus masivo son basura dimensional por DOS enfermedades:
  (a) shares corruptos por unidad en statements (WMG 1.069 vs 125M reales,
  BRK-B 941K, SWBI 44.933 vs 44M, HUBG 61K vs 33M — 'miles' sin escalar) y
  (b) moneda local tratada como USD (KT: FCF en KRW → fv $52K/acción; 97
  facts con currency≠USD). Los descuentos 'cheap' del ranking (>700% upside)
  son físicamente imposibles como oportunidades: 100% bugs de escala.
  El min(DCF,Graham) NO es el culpable en datos bien escalados (DT, TSM, MO,
  GM, VLO, STLD, CVS — anclas sanas); la enfermedad es la INGESTA a escala.
- **Fase X propuesta (disparador firmado, pendiente de aprobación)**:
  validación de shares vs dei_shares (SEC) en upsert_valuation_fact
  (mismatch >10× → sin ancla inventada), normalización de moneda del 20-F
  (statements KRW/TWD/EUR → USD antes del DCF/Graham), y re-auditoría del
  corpus masivo con restatement doctrine. Ruido añorneo: dei_shares 404 en
  CIKs no-SEC (fallback M1 existente, tolerable).
- Gates: 41 tests discovery verdes tras drill · árbol limpio.

## 45-bis. Drill W-5 y Fix del Matcher Fuzzy — [COMPLETADA Y SELLADA]
- **Bug cazado por el drill**: el fuzzy matching por SUBSTRING crudo de F57
  casaba identidades falsas — 'wistron' ⊃ 'tron' → Tron Inc. y
  'aerosySTEMs' ⊃ 'stem' → Stem Inc. habrían encolado presas con identidad
  equivocada. Fix: `fuzzy_name_match` por TOKENS (frontera de palabra,
  subset ⊆). Test de regresión con los 4 casos reales. Mapa re-verificado:
  FN, MU, TSM, DLB, IMAX, CAH correctos; 'sk hynix' ambiguo ×2 (ADRs
  duplicadas en DB — información, no ruido).
- **Drill W-5 en vivo** (primer ciclo real, 514s): EXPANSIÓN 0 (los nombres
  pendientes eran ambiguos — doctrina: no inventar identidad); FEED con cap
  semanal agotado por el propio ciclo disparado vía endpoint (el smoke curl
  lanzó una corrida completa en el server — el lock single-flight hizo al CLI
  esperar su turno y retornar stats limpios: doctrina F-1 funcionando en
  producción); SCAN 0 grupos centrales (corpus de 19 claves, todas con 1
  cliente — el in-degree ≥2 necesita semanas de feed); DRAIN 0 (cola vacía).
  Corpus 29→37 menciones (+8 del feed).
- Telemetría inmutable (Cierre W): cada corrida del ciclo deja SU fila
  SystemEvent (kind=discovery_cycle, payload=stats completo con to_json_safe,
  sin dedup — los NULL no colisionan), por ÉXITO y por FALLO (try/finally en
  la capa de servicio: cubre endpoint n8n, CLI y futuros llamadores). Un
  timeout de n8n a los 29 min ya no borra el reporte. Best-effort: jamás
  rompe el ciclo. Kind nuevo + migración 0010. UUIDs ya sanitizados en
  to_json_safe (json.py) — fix de frontera compartida. Pendiente operativo
  de la lección CERRADO.
- El descubrimiento está VIVO (mecánica completa, cerraduras activas) pero
  hambriento: necesita feeds semanales para acumular in-degree ≥2. Primera
  ventana de presas realistas: cuando el feed acumule proveedores compartidos.

## 45. Fase W: Permeabilidad del Descubrimiento — [COMPLETADA Y SELLADA]
- Diagnóstico: el descubrimiento estaba estructuralmente muerto —
  run_discovery_scanner() tenía CERO llamadores (nadie llenaba la cola),
  29 SupplierMentions de corpus manual, resolución cerrada a empresas ya
  ingeridas (0 candidatos en vivo), DiscoveryQueue a 0 filas para siempre.
- CICLO MAESTRO (`run_discovery_cycle`, endpoint /supply-chain/discovery-cycle
  + CLI discovery_cycle, bajo single_flight de sesión re-entrante):
  EXPAND → FEED → SCAN → DRAIN.
- EXPAND: `expand_graph` da IDENTIDAD (get_or_create + enrich) a proveedores
  con >=2 clientes resueltos vía SEC company_tickers (match exacto
  normalizado; ambigüedad → unresolved, jamás se inventa empresa). La
  ingesta pesada ocurre perezosamente en el DRAIN (evaluate_and_record).
- FEED: `feed_graph` analiza ≤10 10-K/semana (cap semanal: extractions 7d)
  del universo activo sin extracción supply-chain, con deadline monotónico
  de 12 min; anti-fan-out: empresas creadas en la corrida excluidas.
- SCAN: `needs_data_ids` — 'sin statements completos' en recién creadas no
  es sustancia fallida sino ingesta pendiente: se encolan con bandera y el
  DRAIN las alimenta (las conocidas siguen rechazadas como siempre).
- DRAIN: cap 5 MAGI (existente). Cerraduras: cap semanal LLM, anti-fan-out,
  crecimiento ≤80 menciones/semana, drain 5. Convergencia lineal garantizada.
- WF 09: draft divergente del 9:30 eliminado; nodo apunta a discovery-cycle
  (timeout 30 min); publicado (versionId==activeVersionId cotejado); export
  JSON sincronizado con meta.slow-investor-id.
- Tests: tests/test_discovery_cycle.py (11): resolver SEC exact/miss,
  expand (crea/no inventa), feed (cap, selección, anti-fan-out, deadline),
  needs_data solo frescas, ciclo E2E con idempotencia, endpoint+CLI, lock.
- Gates: 1206 passed (+11) · ty/ruff/format limpios.

## 44. Suite E2E de Integración + Drill en Vivo (Fase V) — [COMPLETADA Y SELLADA]
- **Suite permanente** `tests/test_integration_e2e.py` (5 tests): cruza las tres
  capas (Datos → Tribunal → Táctica) con mocks SOLO en la frontera del ancla
  (fair_value_fn); veredicto vía record_verdict real, outcome real, backtest
  causal real, motor táctico real. Escenarios: A Golden Path (GENERATED +
  OCO 3 piernas + techo fair value + idempotencia), B Trampa de Valor (0
  blueprints + SystemEvent de margen), C Obsolescencia (>540d, fair_value
  REAL sin mock → aborto 'sin ancla fundamental'), D Rechazo del Tribunal
  (TOXIC ignorado: 0 blueprints, 0 abortos, tesis nace VIGENTE).
- Eficiencia de tabla y pureza causal (decisión del operador): los abortos
  NO crean fila ni estados nuevos (no existe ABORTED_BY_RISK) — SystemEvent
  documental + dossier; INVALIDADA es exclusivo de la corrupción de premisas.
- **Drill en vivo efímero** (shell -c, sin rastro en el repo): MO, GM, VLO,
  STLD, CVS — anclas FY2025 frescas calculadas, Tribunal MAGI real (5 x ~$0.004),
  motor táctico. Resultado: los 5 RECHAZADOS por el Tribunal (WEAK_SELL/SELL);
  el motor no los procesa (fuera de BUY_LEVELS). La vieja economía a precios
  de agosto-2026 no es deep value según el comité. Coste total ~$0.02.
- Gates: 1195 passed (+5) · ty/ruff/format limpios · árbol limpio.

## 43. Fase U: Desbloqueo del Flujo Táctico — [COMPLETADA Y SELLADA]
- **U-1 (bug doctrinal corregido)**: `_classify` declaraba CUMPLIDA a tesis
  BUY que NACÍAN sobre el ancla (nunca cruzaron nada) → el 100% del universo
  BUY moría al nacer y el plano táctico era estructuralmente inalcanzable.
  Ahora CUMPLIDA solo al vencimiento del horizonte (MATURED); la tesis nacida
  sobre el ancla permanece VIGENTE y el precio lo juzga la capa táctica
  (margen de seguridad). Test: nacimiento sobre ancla → VIGENTE.
- **U-2 (corrección de datos, append-only)**: 17 tesis PENDING erróneamente
  CUMPLIDA reabiertas a VIGENTE con fila ThesisTransition documental
  (CUMPLIDA→VIGENTE, corrección doctrinal Fase U). 17 BUY VIGENTES: embudo vivo.
- **U-3 (gap de cadencia cerrado)**: `ensure_outcome_for_verdict()`
  idempotente + wiring en `ensure_blueprint` → EVALUAR → Blueprint el mismo
  día sin esperar al cron de las 10:00. Outcome terminal jamás se reabre.
- **U-4 (drill TSM punta a punta, en vivo)**: tesis VIGENTE ✓ · motor batch
  genera 21 eventos de aborto CON MOTIVO REAL ("falta de margen de seguridad:
  TP X supera fair value Y" / "sin ancla fundamental") ✓ · ingesta TSM: SEC
  aún no publica FY2025 en companyfacts (20-F presentado 2026-04-16 en DB;
  upstream sin propagar — límite externo) · recalc-anchor funciona (fv $404.35
  Graham, DCF $554.10, pero period 2024-12-31 = 608d > 540 → obsolescencia
  epistemológica) · aborto final TSM legítimo: "sin ancla fundamental". Heat 0.
- Doctrina: min(DCF, Graham) SE MANTIENE (decisión del operador durante debug).
- Gates: 1190 passed (+4) · ty/ruff/format limpios.
- Pendiente operativo: re-visitar TSM cuando SEC propague FY2025 en
  companyfacts (re-ingesta → recalc-anchor → blueprint).

## 42. MCP de GlitchTip (proyecto) — [COMPLETADA Y SELLADA]
- `GLITCHTIP_ENABLE_MCP=True` + `GLITCHTIP_DOMAIN=http://localhost:8604` en el
  compose (el dominio es imprescindible: sin él el discovery OAuth publica
  localhost:8000 interno y el flujo desde el host muere).
- Servidor `glitchtip` (remote, http://localhost:8604/mcp) en `opencode.json`
  del PROYECTO (no global). Auth OAuth 2.0 sin token estático: opencode
  detecta el 401, se registra dinámicamente (RFC 7591, verificado en vivo:
  client_id emitido) y abre el navegador en el primer uso.
- 17 herramientas: issues/eventos (resolver desde chat), performance,
  alertas y monitores.

## 41. Sidebar del Admin Completa — [COMPLETADA Y SELLADA]
- Pólizas 戦術 (icono shield) en la sección Dashboard + secciones nuevas:
  Tribunal 法廷 (veredictos, outcomes, transiciones, discovery), Táctica 戦術
  (trade blueprints), Whales 鯨 (filers, transacciones, 13F), Sistema 機構
  (eventos, alertas de margen, corridas de ingesta).
- Accesos añadidos a secciones existentes: insiders y bloqueos (Filings),
  anclas intrínsecas (Fundamentals), supervivientes del sweep (Market).
- Los 15 changelists + 9 vistas custom de la sidebar verificados a 200.
- Gates: 1187 passed · ty/ruff/format limpios.

## 40. Dossier Táctico en el Admin (Fase T) — [COMPLETADA Y SELLADA]
- Motivo: DT (veredicto BUY) sin póliza ni explicación — el aborto táctico era
  silencioso para el operador. Ahora el porqué de NO comprar es contenido de
  primera clase (banner ERROR/WARNING en el dossier, nunca silencio).
- T-1 servicios: `ensure_blueprint(ticker)` (vía por-ticker del motor batch,
  misma generate_blueprint: lock, heat, ATR congelado) + `last_abort_reason()`
  + `recalc_anchor()` (recálculo FORZADO por ticker, fila congelada, review F59).
- T-2 endpoints: `POST /companies/{ticker}/trade-blueprint` (409 con el motivo
  del aborto) y `POST /companies/{ticker}/recalc-anchor`.
- T-3 pantallas NERV: `/admin/polizas/` (libro de pólizas + barra de heat) y
  `/admin/tactica/empresa/<ticker>/` (dossier completo: póliza con SL/TP/OCO
  copiable, propuesta F40, ancla con upside, calor de cartera, libro de
  eventos tácticos). Acciones POST nativas del admin: recalcular ancla y
  generar póliza (con messages del framework).
- T-4 botones: EVALUAR (celda veredicto → `📐 BLUEPRINT ↗` solo para niveles
  de compra), Panorama (`📐 TÁCTICA ↗` siempre), Panel de mando (`Pólizas`).
- Verificado en vivo: POST blueprint DT → 409 "sin veredicto de compra
  vigente" (su outcome está CUMPLIDA — honestidad doctrinal, no silencio).
- Gates: 1186 passed (+20, tests/test_tactics_dossier.py) · ty/ruff/format limpios.

## 39. Renombrado de Workflows n8n por Orden de Ejecución — [COMPLETADA Y SELLADA]
- Los 12 workflows renombrados al esquema `NN · Horario · Nombre` (orden
  temporal real): 01 L-V 10:00 Ingesta · 02 L-V 10:30 Radar · 03 L-V 11:00
  Scoring · 04 L-V 14:00 Daily · 05 L-V 14:30 Recheck · 06 Lun 16:00 Weekly ·
  07 Mié 22:00 Prudencia · 08 Dom 18:00 Valor · 09 Dom 19:30 Discovery ·
  10 24/7 Relay GlitchTip · 11 24/7 Relay Grafana · 99 Permanente Error Handler.
- El rename por metadata NO despublica (cotejado: versionId == activeVersionId
  en 01/08/99) — IDs intactos, errorWorkflow intacto.
- Exports renombrados en el repo con la misma numeración + campo name
  sincronizado; tests estructurales actualizados (set + selectores por orden).
- Gates: 1166 passed · ty/ruff/format limpios.

## 38. Radar Semántico V2 Completo (Opción B) — [COMPLETADA Y SELLADA · review aplicada]
**Review de cierre (9 hallazgos → 8 corregidos in-situ, 1 INFO)**: H-1 telemetría
best-effort (un fallo del epílogo jamás pierde la corrida ni viola 'nunca lanza');
H-2 whitelist de ticker en frontera (`^[A-Za-z0-9.\-]{1,16}$` — watchlist.json es
editable, un ticker malformado jamás toca la red); H-3 retry 1x ante 503 de Yahoo;
H-4 cap 30 titulares más recientes por ticker (batch GPU acotado); H-5 limpieza
del payload de telemetría; H-6 4 ramas antes descubiertas ahora cubiertas;
H-7 sin sleeps de producción en la suite; H-9 `capped_to`→`processed` (semántica
honesta). H-8 INFO: desambiguación de docstring vs market/services/radar.py.
Cobertura de radar.py: **100%** (era 88%). Radar drill re-verificado tras los fixes.
- **Deuda funcional detectada y erradicada**: el WF 5 era un esqueleto — el
  nodo "RSS Yahoo por ticker" era un stub (console.log sin fetch), los filtros
  eran passthroughs y el POST enviaba tickers pelados sin titulares (422 del
  API + onError continueRegularOutput = fallo silencioso marcado verde). El
  radar nunca había analizado un titular.
- **Opción B aprobada por el operador**: el ciclo completo vive en Django.
  `apps/nlp/services/radar.py`: `fetch_yahoo_headlines` (RSS 2.0 parseado con
  stdlib ET, UA browser, verificado 200/18 items en vivo), filtro 48h
  (`_fresh_window_headlines` — titular sin fecha parseable se descarta: sin
  fecha no hay decaimiento EMA), `scan_universe` bajo single-flight
  (`SINGLE_FLIGHT_RADAR`), cap 200 tickers (universo real 33), sleep 1s entre
  feeds, SystemEvent SCORE por sesión. Refactor DRY: `persist_sentiment`/
  `to_polarity` extraídos a services/sentiment.py (compartidos con
  /nlp/headlines).
- **Endpoint `POST /nlp/nlp... /api/v1/nlp/radar-scan`** (contrato orquestado:
  200 con stats, 500 limpio con logger).
- **WF 5 simplificado a 2 nodos** (cron → POST radar-scan, timeout 900s),
  publicado y cotejado activeVersion. Guard anti-stub en tests.
- **Drill real en vivo**: 33 tickers → 24 analizados (FinBERT real), 9 sin
  titulares frescos (filtro 48h drástico ✓), 0 fallos, 41.6s.
- Gates: 1157 tests (+13) · ty/ruff/format limpios.

## 37-bis. Observabilidad — Fase 3: Logs Centralizados (Stack PLG) — [COMPLETADA Y SELLADA]
- Loki 3.4 (TSDB, retención 30d, sin puertos) + Promtail 3.4 (docker_sd vía
  docker.sock ro, labels container/service/compose_project/stream) + Grafana 11.5
  (host:3002, datasource Loki autoprovisionado).
- Configuración declarativa en `infrastructure/observability/` (loki-config,
  promtail-config, grafana-datasources) — cero clicks en cada arranque.
- Panel de Mando con 5 centinelas (Grafana añadido) + test.
- Pipeline verificado en vivo: `{service="web"}` devuelve logs de Django con
  labels indexadas. Superficie host: 3001/8604/3002. Promtail descubre
  contenedores compose nuevos automáticamente (refresh 5s).

## 37-ter. Observabilidad — Fase 4: Dashboard Declarativo + Alertas de Logs — [COMPLETADA Y SELLADA]
- Grafana pineado a `13.2.0` (reproducibilidad del provisioning).
- Dashboard "Slow Investor — Logs" provisionado (6 paneles: tasa ERROR,
  volumen por servicio, logs web/n8n/db/glitchtip; variable compose_project).
- Alertas provisionadas (`grafana-alerting.yml`): contact point `n8n-relay`
  (webhook → n8n, doctrina sin secretos en Grafana) + reglas `logs-errors`
  anti-ruido (web >5 ERROR/5m · n8n >3, `for: 2m`).
- Workflow n8n `14 - Alertas Grafana` (webhook /grafana-alert → Telegram vía
  $env, onError continue, centinela 99). Exports + tests estructurales
  (set +14, guard provisioning declarativo).
- **Lección de red (2ª vez, misma raíz)**: quien EMITE webhooks debe estar en
  `slow_investor_default` — el recreate de grafana sin la red daba
  `bad address 'n8n'` en la entrega; aplicada y documentada en
  docs/observabilidad-fase4.md.
- **Drill end-to-end en vivo**: 6 líneas ERROR inyectadas vía push API de Loki
  → regla firing → alertmanager → n8n-relay → WF 14 (2 ejecuciones success) →
  Telegram. Gates: 1144 tests (+2) · ty/ruff/format limpios.

## 37. Observabilidad — Fase 2: GlitchTip + Panel de Mando — [COMPLETADA Y SELLADA]
- Stack GlitchTip (db/redis/web/worker) en `docker-compose.observability.yml`,
  project name `slow-investor-observability`, volúmenes anclados por nombre real
  (Kuma conserva su config). Puerto host **8604** (8080 ocupado por otro stack
  del host). `SECRET_KEY` correcta para GlitchTip v6.
- Django: `sentry-sdk` con doctrina DSN-opcional (`SENTRY_DSN` en `.env`;
  sin DSN el sistema no reporta; `traces_sample_rate=0`).
- Panel de Mando en el índice del admin (Kuma, GlitchTip, n8n, Teable) +
  test de render.
- **Workflow n8n 13 - Alertas GlitchTip**: webhook `POST /glitchtip-alert`
  → Telegram vía `$env.TELEGRAM_BOT_TOKEN/CHAT_ID` del contenedor (sin
  credencial n8n), `onError: continueRegularOutput` (el fallo del envío jamás
  rompe la recepción). Webhook verificado en vivo: ejecución success.
- **Auditoría de los 11 workflows n8n**: los 6 legacy (1/5/6/7/8/9) sin
  Error Handler → `errorWorkflow` aplicado a TODOS (10/11/12/13/99 + 6 legacy);
  y desalineación draft/activeVersion (crons refinados sin publicar: la lección
  del activeVersion de nuevo) → drafts publicados. Horario escalonado final:
  10:00 ingesta · 10:30 radar · 11:00 scoring · 14:00 daily · 14:30 recheck ·
  lunes 16:00 weekly · miércoles 22:00 prudencia · domingo 19:30 discovery.
- Exports sincronizados (11 JSONs) + tests estructurales (set, centinela
  global, relay GlitchTip). Gates: 1142 tests (+1) · ty/ruff/format limpios.
- **Lección DNS flap (verificada en vivo)**: Kuma arrancando antes que los
  servicios monitorizados puede recibir del DNS upstream un `127.0.53.53`
  cacheado (colisión TLD .web) → ECONNREFUSED fantasma. Cura: recrear Kuma o
  esperar TTL (autocurado). Documentada en docs/observabilidad-fase1.md.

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

## 18. Roadmap de expansión F41-F47 — [DONE]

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

## 19. Roadmap de endurecimiento y expansión II — [DONE]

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

## 20.bis F54: Alertas diarias n8n — [DONE]

- **What:** 3 automatizaciones finas del backlog (sección 21) en UN digest
  diario: (1) ex-dividendos próximos SOLO de posiciones activas (la watchlist
  no es actionable), (2) ventanas de resultados 10-K/10-Q próximas, (3)
  veredictos BUY caducados ≥30d sin re-deliberación (solo el veredicto más
  reciente cuenta; SELL/TOXIC fuera — el avisador de poseedores del semanal
  cubre venta). Vía única `run_daily_alerts()` — patrón F43/F47.
- **Context:** `apps/core/services/daily_alerts.py` (build → formato →
  Telegram, silencio si vacío, cap 10 líneas/sección con "…+N más").
  Superficies: `POST /api/v1/alerts/daily` + workflow
  `08_daily_alerts.json` cron 10:00 + CLI `daily_alerts` (--days,
  --stale-days). Servicio puro: solo lectura BD + `upcoming_events`
  (existente) — cero LLM, cero red externa.
- **Evidence:** 12 tests (stale: edad exacta/fresh/SELL/lada-gana/orden;
  filtro posiciones; silencio vacío; render secciones; cap; envío
  capturado; endpoint 200) + test estructural n8n ampliado al set 08.
  Bug cazado en el propio test: `_capped` mezclaba marcador str con items
  dict → refactor a tupla (visibles, ocultos). Suite 737 green. Smoke real:
  WMT 10-Q ventana activa → Telegram enviado.
- **Pendiente operativo:** importar `08_daily_alerts.json` a la instancia
  n8n viva y activarlo (fuera del diff).

### F54.bis — Despliegue: puertos personalizados + Teable — [DONE]

- **Qué:** esquema de puertos host rango 86xx (evita choques con stacks
  genéricos 8000/8080/8081): web 8600 · nlp_engine 8601 · mcp 8602 · teable
  8603. n8n queda en 5681 (preexistente; cambiarlo invalidaría los tokens
  OAuth MCP registrados en su DB). db 5433 sin cambio.
- **Regla clave:** solo cambian los mapeos HOST; los puertos INTERNOS de
  container intactos → workflows n8n (`http://web:8000`), healthchecks
  internos y NLP_ENGINE_URL no requieren cambios.
- **Referencias actualizadas:** compose (PUBLIC_ORIGIN teable),
  TEABLE_URL (admin_views + settings sidebar), assert test_admin, README
  (tabla puertos + líneas MCP), opencode.json (MCP 8602 — requiere reinicio
  de opencode para aplicar).
- **Root cause Teable caída:** container Exited(1) por P1001 "Can't reach
  database at db:5432" — race del arranque inicial (migró antes de que db
  aceptara pese a depends_on healthy). Fix operativo: recrear el service
  (`compose up -d teable`). En vivo: 307 → /signin, botón Panorama apunta a
  8603 verificado en render. Si reaparece en boots fríos, añadir
  restart: unless-stopped a teable.
- Suite 737 green.

### F54.ter — Makefile usuarios locales (Teable/Django) — [DONE]

- **Qué:** Makefile nuevo con `teable-user` y `superuser` (credenciales por
  defecto sobreescribibles vía variables).
- **Por qué así:** Teable community no soporta desactivar login ni SSO/OIDC
  (función Enterprise) — unificar con el Admin Django no es viable sin
  licencia. La vía práctica: usuario local vía API `POST /api/auth/signup`
  (sin verificación de email en local, respuesta directa con el user).
- **Idempotencia:** 409 "already registered" → mensaje "Ya existe", no error.
- **Evidence:** admin@ creado + signin 200; target con vars creó qa@ y signin
  200; superuser Django creado vía shell.
- **Usuario definitivo:** el usuario real del propietario ya existía
  (admin_is@localhost.com — el UI de signup de Teable parece cerrado pero la
  API no: por eso "no podía crear"). Defaults del Makefile apuntan a él.
- **Limpieza:** sin endpoint de borrado en la build community (404 en
  DELETE /api/user/*) → cirugía directa en tabla `users` de la Postgres
  compartida (única FK: `account` con CASCADE). Borrados admin@ y qa@;
  robots de sistema intactos. Verificado: signin admin_is 200, teable 307.

### F54.quater — Teable ↔ Django: sync de cartera por API — [DONE]

- **Configuración Teable (usuario admin_is):** space "Slow Investor" (owner) ·
  base "Portfolio" · tabla "Positions" (Ticker, Average Buy Price, Shares,
  Entry Date TZ Europe/Madrid, Status ACTIVE/CLOSED — espejo de
  portfolio_position). Base shell huérfana del usuario borrado eliminada por
  DB. Access token "slow-investor-sync" (scopes space/base/table/record READ
  — solo lectura; expira 2037) creado por API; has_full_access=true vía DB
  (la API self-host no rellena base_ids y el texto crudo da 500).
- **Integración:** Teable CE NO monta BDs externas (oficial) — el flujo es:
  usuario registra trades en Teable → `make sync-positions`
  (manage.py sync_teable_positions / POST /api/v1/portfolio/sync-teable)
  hace upsert determinista por (ticker, entry_date). Empresas no ingeridas y
  filas inválidas se saltan con detalle. Posiciones borradas en Teable NO se
  tocan en Django (seguridad de cartera — cerrar/borrar a mano en Admin).
- **Credenciales:** .env (fuera de git): TEABLE_TOKEN / TEABLE_API_URL
  (http://teable:3000 interno) / TEABLE_TABLE_ID. Compose pasa las 3 a web;
  settings expone attrs Env.
- **Defecto real cazado end-to-end:** Teable devuelve fechas ISO UTC — el
  2026-08-01 Madrid llega como 2026-07-31T22:00Z y el parser ingenuo desfasaba
  un día. Fix: conversión a TZ del campo (Europe/Madrid) + test de regresión.
- **Evidence:** 6 tests (upsert determinista, CLOSED, skips, sin config,
  endpoint, TZ) · suite 743 green · ruff clean. E2E real: registro AAPL
  190/10/2026-08-01 en Teable → Position en Django (visible en stress/
  Panorama). Record de prueba borrable desde la UI de Teable.

### F55 — CIERRE DEL LOOP OPERATIVO (backend + n8n) — [PLANIFICADA · SIGUIENTE SESIÓN]

- **Objetivo:** pasar de operación manual a ciclo autónomo: la cartera
  registrada en Teable entra sola en Django, las alertas trabajan sobre esa
  cartera fresca, y los veredictos BUY caducados se re-deliberan sin
  intervención. Todo con superficies ya existentes o incrementos mínimos.
- **Premisa de sesión:** frontend/admin/interfaz está CERRADO (F51-F54 +
  NERV + 743 tests). Esta fase es 100% backend + n8n, sin tocar plantillas.
- **Pendiente operativo previo (fuera del diff):** importar 06/07/08 a la
  instancia n8n viva y activarlos — 55.1 asume 08 activo.

#### 55.1 — Sync de posiciones automático — [trivial]
- **Qué:** nodo HTTP extra en `08_daily_alerts.json` ANTES del nodo de alertas:
  `POST /api/v1/portfolio/sync-teable` (endpoint ya vivo, F54.quater). Así las
  alertas ex-div/posiciones usan la cartera del día, no la última sync manual.
- **Backend:** cero código nuevo. Solo editar el JSON del workflow + test
  estructural (nodo httpRequest con method explícito, onError continue).

#### 55.2 — Endpoint determinista de candidatos a re-chequeo — [backend pequeño]
- **Qué:** `GET /api/v1/tribunal/stale-buys` → lista {ticker, verdict,
  age_days} ordenada por edad desc. REUSO EXACTO de `_stale_buys()` de
  daily_alerts — ANTES de codificar, extraer la función a
  `apps/supply_chain/services/tribunal.py` (su hogar natural) e importarla
  desde ambos sitios; prohibido duplicar la regla de 30d.
- **Auth:** patrón de la casa API_KEY (como workflow 05).

#### 55.3 — Auto-disparo del re-chequeo (n8n) — [backend + workflow]
- **Endpoint nuevo:** `POST /api/v1/tribunal/evaluate` {ticker, model?} — vía
  única `run_tribunal` + `record_verdict` (misma ruta que `evaluate_now` del
  admin, sin la capa de vista). CUIDADO: coste LLM ~$0.004-0.008/llamada y
  latencia 1-5 min → timeout 300s en el nodo n8n, API_KEY obligatoria,
  telemetría IngestionRun como los otros disparos.
- **Workflow `09_recheck_stale_buys.json`:** cron semanal (sábado 10:00,
  coherente con servidor personal) → GET stale-buys → Code node cap N=5
  primeros por edad (presupuesto LLM ≤ ¢2/semana) → loop HTTP POST evaluate.
  onError continueRegularOutput + resumen Telegram opcional.
- **Alternativa descartada:** convertir 02/04 (manualTrigger) a webhook —
  duplicaría lógica de orquestación; el endpoint REST es el patrón de la casa.
- **Nota:** `run_tribunal` ya es la vía del MCP tool evaluate_ticker (línea
  mcp_server.py:438) — no hay lógica nueva de Tribunal.

#### 55.4 — Backfill CompanySentiment (10,367 empresas) — [independiente, prioridad media]
- **Qué:** comando batch `sentiment_backfill` contra nlp_engine GPU: lotes de
  N tickers, checkpoint persistente (IngestionBlock-like ledger o --fresh-days
  patrón sweep_sec) para reanudar sin re-trabajo, cero llamadas externas
  (titulares ya en BD? verificar fuente de news — si hay que scrapear,
  reusar searxng interno).
- **Por qué cola:** Monitor lo marca como gap informativo (no_sentiment) pero
  nada del loop operativo depende de él hoy. Documentado para no perderlo.

- **Orden:** 55.1 → 55.2 → 55.3 → 55.4 (el loop primero; el backfill es
  independiente).
- **Verificación:** test estructural n8n ampliado a 09 · suite green · smoke
  real del ciclo completo (editar fila en Teable → esperar cron o curl →
  alerta Telegram con cartera fresca → stale-buys refleja veredicto nuevo
  tras re-evaluación).

## 21. Backlog de ideas — [IDEAS SIN PLANIFICAR]

Alternativas surgidas en office-hours (F51) que se descartaron POR PRIORIZACIÓN,
no por invalidez. Valorar cuando el panel visual esté en uso o cambien las premisas.

- **Más análisis determinista** — [CONSUMIDO por Fase 52]: tendencias multi-año
  (52.1), comparador de candidatos (52.2), rotación sectorial (52.3) y calendario
  de eventos (52.4) implementadas con sus tres superficies.
- **Más automatización n8n:** [3 de 4 CONSUMIDAS por F54 — ex-div de
  posiciones, ventana de resultados, BUY stale]. Quedan: clustering de insider
  buying multi-directivo (señal de convicción agregada) y auto-disparo del
  re-chequeo (workflow 04 dirigido en vez de solo alerta). Atractor: n8n 01-08
  ya cubren el ciclo.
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
- **D7 (F56.a):** El checkpoint de `insider_backfill` solo salta empresas CON
  transacciones — las empresas sin compras P (todas las mega-caps del universo,
  demostrado empíricamente) se re-procesan en cada corrida. Mitigado por caches
  (XML 30d, submissions 6h): el retrabajo real son queries + 1 JSON por empresa.
  Si el coste se nota al escalar, ledger de "procesada" (patrón IngestionBlock).
- **D8 (F56.d, RESUELTA):** `quarters_delta` marca UNKNOWN_BASELINE cuando el
  filer no tiene filas en el trimestre previo — implementado en 56.e.2 con
  test, el consenso lo lista con transparencia pero NO lo cuenta como señal
  de compra confirmada (whale_count lo excluye).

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

**AD — F6.A Rendimiento del Tribunal [DONE]:** /admin/performance/ —
kpi tiles (MADURADOS/HIT RATE/ALFA MED/PENDIENTES/PRÓXIMA MED.), oracle
scorecard por fuente (LED verde hit≥50 · rojo <50 · gris n=0), tabla por
nivel con bars_svg hit-rate, tabla por modelo LLM, PRÓXIMAS MADURACIONES
(pendientes ordenadas, fecha estimada = created_at + 6m vía add_months),
empty-state honesto (0 madurados hoy: 6 PENDING, primera medición est.
2027-02-23, scoring vía n8n score_verdicts). Contexto 'empty' añadido.
Menú: "Rendimiento 成績" icono analytics tras Monitor 診断 (glifo 18px
verificado). Reuso: build_scorecard + add_months + bars_svg (cero
duplicación). Verificado: 5 tiles, 6 pendientes, banner espera, icono glifo.
Suite 49 green. nerv_performance.png.

**AC — Terminal limpia + tiempo persistido + info real [DONE]:**
1. Táctico decorativo eliminado (CODE:473/PRIORITY/EX_MODE/FILE en ambos
paneles) + CSS .magi-tactical fuera.
2. Reloj antiguo chrono-digits y batería 20-seg eliminados (markup+CSS+JS).
3. Reloj EVA: align-self start + margin-top (centrado-alto del hueco);
   dígitos normalizados (.eva-digit inline-block min-width .52em centered —
   el 1 ya no se compacta, todos iguales como 7-seg real).
4. duration_ms PERSISTIDO: migración 0006 (TribunalVerdict.duration_ms,
   PositiveBigIntegerField nullable) — medida real en evaluate_now
   (perf_counter alrededor de run_tribunal) pasada a record_verdict.
   SESSION: pk[:8] del veredicto (determinista, no random — usuario apuntó
   que el UUID ya existía como pk). _replay_result pasa duration_ms +
   sector/sic/exchange + session_id=pk8; evaluate_now también sector/sic/
   exchange en su dict. Veredicto bajo el kanji ahora GRANDE (0.95rem
   bold orange, sin 'DECISIÓN:'). data-elapsed en eva-clock → JS
   freezeElapsed: reloj congelado en el tiempo real de la sesión. Verificado:
   replay AAPL con duration_ms de prueba 147350 → display '02:27:35'
   congelado ✓ (dato limpiado después). Session pk8 ✓. Suite 49 green.
   Migraciones 0006+0007 aplicadas.

**AF — Kanji+etiqueta como conjunto subido [DONE]:** ambos con
translateY(-0.45rem) — el bloque kanji+nombre sube junto (~7px), más centrado
verticalmente dentro de cada figura. Verificado: transforms activos en ambos,
label bottom 26.9px, suite 49 green. nerv_magi_5af_labels.png.

**AG — Memoria: enlaces + empresa + memoria completa [DONE]:**
_recent_verdicts_table(limit=20): col EMPRESA nueva (nombre real o —),
ticker como link cyan al PANORAMA de la empresa (reverse panorama_company);
botón MEMORIA COMPLETA ↗ en header → changelist nativo TribunalVerdictAdmin
(hereda tema NERV, tiene search por ticker, date_hierarchy y ahora filtros
dropdown ChoicesDropdownFilter(verdict) — fix E115: DropdownFilter es
SimpleListFilter, no sirve sobre campo real; source queda plano). Verificado:
20 filas, empresa 'The Boeing Company', links /admin/panorama/empresa/BA/
correctos, suite 49 green. nerv_memoria_af.png.

**AF — Chip CASPER-3 rojo en venta [DONE]:** en SELL/TOXIC el chip de
cabecera de CASPER-3 (RESUMEN DE DECISIÓN, emisor del veredicto) se tiñe
accent-red; MELCHIOR/BALTHASAR reportan verde. Fix de asignación: clase
`chip-decision` por codename (era por posición — caía en MELCHIOR). Verificado
en replay XTNT TOXIC: [MELCHIOR verde, BALTHASAR verde, CASPER rojo].
Suite 49 green.

**AE — Etiquetas pegadas + conjunto centrado [DONE]:** labels bottom
9%→15% (pegadas a los kanjis); .magi-tri translateY(-0.5rem) — el conjunto
sube ~8px, más centrado en el panel. Verificado: label bottom 15% ✓,
transform activo ✓, suite 49 green. nerv_magi_5ae_labels.png.

**AD — Parpadeo errático + etiquetas [DONE]:** durations no-armónicas
0.29/0.43/0.36s con delays NEGATIVOS (−0.11/−0.29/−0.53s, arrancan a mitad de
ciclo → jamás sincronizan, caos MAGI auténtico) — capturado en screenshot con
CASPER rojo 否定 mientras los otros verdes 承認. Etiquetas .magi-shape__label
bajo cada kanji: CASPER • 3 (izq) · BALTHASAR • 2 (centro) · MELCHIOR • 1
(der) — asignación fiel al original TomaszRewak (grid-areas verificados en su
style.css); Oswald .82rem tracking .28em, rgba negro .52 sobre figura activa
/ rgba blanco .38 en standby. Suite 49 green. nerv_magi_5ad_labels.png.

**W-bis — Líneas SVG escalables + reloj centrado [DONE]:** bug en pantalla
completa: viewBox con coords px fijas (1246×366) desalineaba las diagonales al
escalar el triángulo. Fix definitivo: viewBox '0 0 100 100' +
preserveAspectRatio none + coords en % + `vector-effect:
non-scaling-stroke` (grosor constante 14px sin importar escala). Verificado
en 1440 y 1920: strokes fijos, líneas proporcionales, composición intacta.
Reloj EVA centrado-alto del hueco izquierdo (margin-top 2.7rem tras
calibración visual iterativa del usuario).

**AB — Reloj terminal EVA 7-seg [DONE]:** port del screensaver
Wandmalfarbe/evangelion-clock-screensaver (repo del usuario — es DIGITAL
7-segmentos, no analógico): fuente DS-Digital (bold TTF 24KB) bundle local
en apps/core/static/fonts/ds-digital/ + @font-face; 6 dígitos .eva-digit
(HH MM SS rellenos del elapsed del chrono) en el hueco superior IZQUIERDO
del triángulo (espejo del kanji estado); color sincronizado con umbrales
(green/orange/red por clase eva-state-*) + glow text-shadow; colons blink
1s step-end (keyframes originales del repo), reduced-motion off. Solo en
VOTING (JS del submit reparte MMSScc en los 6 spans). Verificado: fuente
DS-Digital loaded (document.fonts.check true — falso-negativo inicial por
lazy-load), digits corriendo 00:57:70, suite 49 green. nerv_eva_clock_final.png.

**AA — Cronómetro Evangelion [DONE]:** port de nerv-ui CountdownTimer
(modo stopwatch, no countdown): display MM:SS:cc mono bold tabular (header del
panel, id magi-clock), umbrales verde<60s · naranja 60-180s · rojo≥180s (con
chrono-urgent flicker 0.25s steps, respeta prefers-reduced-motion), barra
batería 20 segmentos (chrono-battery, primera iteración: los primeros 25%
verdes, 25-75% naranjas, últimos 25% rojos, progreso hasta espera 5min=300s).
Solo en modo VOTING (replay estático, sin cronómetro). Verificado en browser:
00:33:05 corriendo, 2 segmentos verdes a ~25s, clases umbral verificadas por
CSS directo (red = rgb(255,43,29) + anim chrono-urgent), battería visible.
Bug de test: dispatchEvent submit requería ticker lleno (validación nativa).
Suite 49 green. nerv_chrono_20s.png.

**Y — Chaflán MAGI canónico (definición) [DONE]:** término del proyecto
definido: CHAFLÁN (chamfer) — corte angular que convierte cada figura en
polígono no-rectangular (laterales pentágonos 1 chaflán, central hexágono 2
chaflanes). Pendiente canónica: caída 44% del alto sobre recorrido 35% del
ancho (44/35). Fix: chaflán central defectuoso caía 42.4% (57.6%→100%,
pendiente 1.211) vs laterales 44% (1.257) → central re-angulada a 56% (caída
44%) en clip externo+interno; JS relink ajustado 0.788→0.78 (centro de chaflán
(56+100)/2). Verificado: 4 pendientes idénticas medidas en px
[0.5695,0.5694,0.5694,0.5695] allEqual ✓ · jsHitCenter ✓ · suite 49 green.
Chips decorativos sin tocar (escala menor, declarado). Término registrado:
pendiente canónica del chaflán = 44/35.

**O — Figuras iguales + líneas del centro del corte [DONE]:** grid a
`2fr/0.35fr/1.3fr/0.35fr/2fr` → las 3 figuras EXACTAMENTE iguales (402px
verificadas · balth 1.3+0.7=2fr — antes 359px vs 402 de las laterales);
cortes en paralelo enfrentados (pieza acoplable); líneas SVG recalculadas para
partir del PUNTO MEDIO de cada corte (casper (351,190)→balth-izq (492,152) ·
balth-der (754,152)→melch (894,190) · horizontal (422,227)→(824,227));
kanji status subido a `align-self:start` + margin-top 0.4rem (statusY 2%,
despegado de la figura). Revisado visualmente: composición triangular con las
tres piezas del mismo tamaño y uniones desde el centro de los cortes. Suite 49
green. nerv_magi_5p.png.

**N — Conectores SVG + kanji a la esquina [DONE]:** diagonales rotadas
(position:absolute width:170%) sustituidas por SVG overlay
(`.magi-bars`, viewBox 0 0 1246 366, preserveAspectRatio none, z0):
2 líneas diagonales 14px balthasar↔casper/balthasar↔melchior +
1 horizontal 12px case↔melch borde a borde (360px reales) — conectan
exactamente de figura a figura. Kanji estado + DECISIÓN movidos del centro al
hueco superior DERECHO (`.magi-tri-status`: grid 6/7 row 1/2, verificado
[77..86%, 15..35%], coloreado por tema: buy #52e691 / cond #56c271 / sell
accent-red / error gris). Centro estrecho (0.4fr/0.9fr/0.4fr) acerca laterales.
Revisado visualmente: 3 líneas nítidas, kanji arriba-derecha. Suite 49 green.
nerv_magi_5o2.png.

**M — Acople de cortes + sin stubs [DONE]:** cortes de Balthasar
re-angulados a la MISMA pendiente px que las laterales (drop 57.6%/run 35% ≈
44%/35% equivalencia en 2fr → formas "acoplables" de una sola figura
separada); diagonales-stub ELIMINADAS (el corte acoplado las sustituye — z0
ya no tenía sentido); queda como único conector la horizontal 10px tras el
kanji. Aspect 3.4/1 + filas minmax(140,1fr) sin fila final 20px → vacío bajo
figuras reducido a 34px (solo el título central). Laterales suben -2.1rem
para acoplarse a los cortes. Revisión visual con visión: triángulo compacto,
cortes coherentes, sin stubs. Suite 49 green. nerv_magi_5n.png.

**L — Rim-clip + conexiones pulidas [DONE]:** rim naranja ahora sigue el
contorno CLIPPEADO (clip-path del shape EXTERIOR — antes solo el inner clippeado
dejaba cuadrantes naranjas rectangulares detrás, el "chaleco"); box-shadow inset
descartado (sigue border-box, no el clip). Laterales con transform
translateY(-1.4rem) + balth +0.6rem → escalón sutil sin solape, conjunto
equilibrado (heights 198×3, balthCenterOff=0px, laterals ±402px); conexiones 8px
(diagonales ±54° z0 + horizontal tras kanji). Revisión VISUAL con DeepSeek V4
Flash Vision (nuevo modelo con soporte de imagen — verifiqué el screenshot de
centrados y rims): confirmado sin chalecos, líneas visibles, composición
triangular fiel. Fix: checks con getBoundingClientRect().left offset (bug de
assert). Screenshots nerv_magi_5m.png; suite 49 green.

**K — Proporciones finales [DONE]:** figuras reducidas y a la misma altura
(213×3 — aspect 2.8/1, filas minmax 140/1.5fr); laterales invaden el centro
subiendo 44px (margin-top −2.75rem compensado con margin-bottom igual para no
estirar el stretch del grid); conexiones diagonales ±52° en las columnas-gap
REBAJADAS a z0 (bajo laterales z1 y balth z2) — solo visibles en el hueco
negro, ya no cortan las figuras. Verificado en browser: alturas iguales,
risePx −44, líneas bajo figuras, hline naranja; screenshot
nerv_magi_tri_final.png; suite 49 green.

**J — Triángulo persistente + alturas iguales [DONE]:** figuras a la MISMA
altura (261×3 — balth fila única centrada, sin escalón de doble fila);
conexiones rehechas: 2 diagonales ±38° cruzando el escalón balth↔laterales
(en columnas 2-4/5-7, spanning ambas filas) + horizontal naranja al centro del
title — legibles, no flotando. Panel de figuras PERSISTENTE en la página
(arriba del form, siempre visible): `#magi-tri-panel` con `data-tri-state`:
standby (formas grises + kanji 待機 + INSERTA TICKER) → voting (JS del submit
conmuta el estado: flash verde↔rojo desincronizado + 審議中 blink + EX_MODE
VOTING + sesión/cronómetro en la meta) → resultado server-rendered
(buy=承認 verde · sell=否定 rojo · cond=状態 hatch · error=誤差 gris/rojo;
kanji central = verdict_kanji + DECISIÓN: veredicto). Eliminado el `<template>`
+ clonado — menos JS, cero duplicates. Bug de checks: cs() ignoraba el
pseudo-elemento (falsos normal/transparent). Verificado en browser: standby
(待機 gris, orden panel→form→memoria ✓), voting simulado (flashing ✓, 否定 en
swap, shichuu orange), replay XTNT sell (panel #a41413 否定 + DECISIÓN: TOXIC
✓); screenshots nerv_magi_{voting_v2,sell_v2}.png; suite 49 green.

**I — Distribución fiel + roles [DONE]:** figuras a tamaño IDÉNTICO
(402/402/402px — balthasar ya no abarca 5 columnas: centro 3-6 líneas
correctas), escalón real Balthasar arriba (y=206) / laterales abajo (y=507),
grids por NÚMEROS DE LÍNEA (grid-template-areas descartado: este Chromium de
browse descarta valores válidos de areas — probado con bisect, `case`/`title`
/ `.` fallaban de forma inconsistente); parpadeo rápido y desordenado
(duraciones .44/.52/.47s, delays 0/.13/.29s → fases derivan); orden de página:
figuras → form → resumen (deliberación+veredicto) → memoria (form movido
antes del runtime; voting se inserta sobre el form); subtítulos de ROL bajo
cada nombre (QUANT ANALYST / ENTORNO·SUPPLY+GEOPOLÍTICO / RESUMEN DE DECISIÓN
— del servicio, gris #555 mono). Verificado: width equality, stagger,
connRots, formBeforeResult, roles visibles en replay XTNT; screenshots
nerv_magi_{replay_order,triangle_v2}.png; suite 49 green.

**H — Triángulo MAGI fiel [DONE]:** voting panel reescrito al grid del
original TomaszRewak (columnas 20px|2fr|.5fr|1fr|.5fr|2fr|20px, filas
minmax 2fr/1.4fr/1.3fr): BALTHASAR arriba-centro (2 filas), CASPER izq-abajo,
MELCHIOR der-abajo, título 審議中 en el hueco central inferior con la conexión
horizontal naranja 10px cruzando por detrás (::before z-1) y 2 diagonales
±54° en las columnas-gap. Rim naranja: marco #ff8d00 padding 2px + inner con
clip-path (truco del original). Clips asignados fielmente: CASPER izq notch
derecho (0 0,65% 0,100% 44%…), MELCHIOR der notch izquierdo (35% 0,…), —
swap corregido del bug detectado por el usuario; chips del panel de resultados
re-asignados igual. aspect-ratio 2.2/1 (~566px alto). Iteraciones: line-numbers
grid-area desalineados → template-areas con 7 tokens. Verificado en browser:
balthTop/cen ✓, laterales abajo ✓, conns rotadas naranja ✓, h-line ✓, flash ✓,
clips ✓; screenshot nerv_magi_triangle.png; suite 49 green.

**G — MAGI deliberación en /admin/evaluate/ [DONE]:** puertos estéticos de
itorr/magi (flash step-end 承認/否定 con delays .1/.22/.34s, 審議中 blink) y
TomaszRewak/MAGI (clip-path trapezoidales auténticos, taxonomía
合意/拒絶/状態/誤差, header CODE:473 FILE:{ticker}_MAGI_SYS PRIORITY:AAA);
fshiori/magi descartado (motor multi-LLM redundante — el Tribunal real ya lo
hace). Inline voting panel: `<template>` clonado por JS al submit → 3 shapes
trapezoidales flashing verde↔rojo itorr + strip 審議中 + SESSION hex + cronómetro
vivo mm:ss; button disabled anti-double-submit; reduced-motion → shape neutro.
Veredicto tiñe todo vía `data-verdict` calculado en `evaluate_view` (buy→合意
verde+glow · cond SPECULATIVE_BUY→状態 hatch 56deg texto negro · sell/TOXIC→拒絶
rojo+flash · error→誤差): kanji watermark gigante (opacity .055) tras panel y
stamp (content pseudo), chips trapezoidales por columna teñidos por tema,
statuses honestos con flags reales del servicio (WARN/[SYSTEM FLAG + tema
negativo → 否定 REJECTED). Meta-grid amplía espacio muerto (duración/modules/
PANORAMA ↗). Verificado en browser: XTNT TOXIC→sell (拒絶, statuses REPORTED
columnas limpias), RDDT SPECULATIVE_BUY→cond (狀態 hatch), voting simulado:
magi-flash delays correctos, swap 承認↔否定 confirmado (c1 #52e691 → c2
#a41413), screenshots nerv_magi_{sell,voting}.png; suite admin 49 passed.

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

## 28. ADMIN TOOLS — Rendimiento / Monitor / Supply Explorer — [DONE]

Construidas, testeadas y desplegadas por la sesión F54 (commits d963f14 + 6c6020e); esta marca sella las secciones que quedaron en PLANIFICADA por descuido.

Tres páginas nuevas del admin para estudiar y monitorizar el sistema, con la
misma estética nerv-ui (tokens NERV ya normalizados). Fork TheGreatGildo
(https://github.com/TheGreatGildo/nerv-ui) aporta 4 componentes HTML/CSS puros
nuevos no presentes en mdrbx: `event-log` (log con severidad/timestamp),
`metrics-grid` (celdas KPI label/value/sub/highlight/zero), `magi-oracle`
(fuentes con LED + estado AGREE/DISAGREE) y `data-table`/`vault-card`.
Clonado en /tmp/opencode/nerv-ui-gildo. Port visual con nuestros tokens
(no lib instalable), mismo patrón que fases anteriores.

### F6.B (primera) — MONITOR DE INGESTA — [DONE]

Evidence: implementada tal cual el plan — /admin/monitor/ con KPI tiles, event-log de warnings, tabla de empresas problemáticas; tests en tests/test_admin_views.py (commit 6c6020e). El gap "CompanySentiment faltante" que listaba quedó cerrado por el piloto del backfill F55.4 (46+6 empresas puntuadas).

- **Objetivo:** salud operativa antes de gastar en LLM. Evita evaluaciones a
  ciegas que fallan por ingesta incompleta (`EvaluationError: ingesta
  incompleta`).
- **Endpoint:** `/admin/monitor/` en config/admin_views.py + template
  monitor.html (bloque extrastyle local como evaluate.html).
- **Datos reales (verificados):**
  * Recencia DailyPrice por empresa (última fecha vs hoy → huecos)
  * Último Statement balance/FY por empresa; empresas sin XBRL
  * CompanySentiment faltante (FinBERT)
  * block_ledger: apps.filings.services.block_ledger.blocked_reason() por
    ticker → SPOFs/bloqueos estructurales
  * Warnings de pipeline.ensure_data_detail (WARN INGESTA ya declarados en
    módulo QUANT — misma fuente)
  * Conteos globales: filings/filings10k/statements/prices por ventana 30d
- **Layout nerv-ui:** fila de KPI tiles (metrics-grid port) arriba
  (EMPRESAS OK/WARN/BLOCKED + conteos 30d) · debajo event-log port para
  warnings agrupados por empresa con severidad (BLOCKED=rojo, WARN=naranja,
  OK=verde ausente) · tabla data-table de empresas problemáticas con link a
  Panorama.
- **Interactividad:** input filtro por ticker (client-side JS mínimo,
  reutiliza patrón eva-clock); link REEVALUAR → /admin/evaluate/ prefill.
- **Verificación:** browser asserts (KPIs numéricos == queryset counts),
  empresa conocida incompleta aparece en warn list, suite green, screenshots.

### F6.C — EXPLORER SUPPLY CHAIN — [DONE]

- **Pantalla:** /admin/supply-chain/ + menú "Supply Chain 供給" (icono hub,
  glifo 18px verificado). KPI tiles ×5: PROVEEDORES (8, sub compartidos ≥2) ·
  CLIENTES (19) · EN CARTERA (0, dim-zero — posiciones NocoDB aún no
  inyectadas) · SISTÉMICAS (0) · PROVEE+CLIENTE (0).
- **Tabla unificada** con filtro client-side TODOS/PROVEEDORES/CLIENTES
  (badges naranja/cyan, 27 filas), filas expandibles al click (vault-detail)
  con empresas dependientes linkadas a Panorama. Severidad por nº
  dependientes únicos: HIGH ≥3 · MED 2 · LOW 1 (LED red/amber/green).
- **Hallazgos de datos:** cero contrapartes compartidas hoy (Carl Zeiss SMT
  5 menciones = 1 empresa ASML — menciones son por-filing, granulares);
  27/27 extractions tienen risk high → severidad derivada por risk descartada
  (ruido universal), regla por n. Stopphrases filtran nombres genéricos
  (unnamed/multiple sources/...) — 11→8 proveedores.
- **Diferencia semántica en pantalla:** PROVEEDOR = insumos aguas arriba;
  CLIENTE = concentración de demanda aguas abajo (leyenda visible).
- **Cleanup heredado:** dup path performance en urls.py y dup item Monitor
  en SIDEBAR eliminados. Suite 49 green · nerv_supply_chain.png.
  ponytail: agregación en memoria (29+25 filas); severidad re-visitar si
  dataset crece.
- **Fix suite:** 3 tests evaluate con mocks record_verdict sin duration_ms
  ni pk (herencia F5.AC) — firmas actualizadas → 678 passed full suite.

### F6.C — EXPLORER SUPPLY CHAIN — [PLANIFICADA HISTÓRICA → implementada, ver DONE arriba]

- **Objetivo:** riesgo sistémico cruzado — proveedores compartidos entre
  posiciones de cartera (ej. SPOF Belgrade/Montana afectando varias).
- **Endpoint:** `/admin/supply-chain/` + template.
- **Datos reales:** SupplierMention/CustomerMention/RiskMention agregados por
  proveedor normalizado (¿campo name? verificar modelo — agrupar lowercase);
  cruce con Portfolio positions actuales; flag SPOF ya existe en pipeline
  warnings ("Puntos Únicos de Fallo identificados" en supply_report BALTHASAR).
- **Layout:** data-table principal de proveedores (nombre · nº empresas
  dependientes · nº en cartera · severidad riesgos) → vault-card detail al
  click (JS toggle client-side) con las empresas afectadas linkadas a Panorama.
  Event-log opcional de últimas menciones nuevas.
- **Componentes:** data-table + vault-card port; severidad con tokens rojo/
  naranja existentes.
- **Verificación:** proveedor único-fuente conocido (Belgrade/Montana de XTNT)
  aparece; links correctos; suite + screenshots.

### F6.A — RENDIMIENTO DEL TRIBUNAL — [DONE]

Evidence: /admin/performance/ con magi-oracle port del scorecard por fuente (LED hit/miss), bars_svg alpha por horizonte y metrics-grid de KPIs — consumiendo build_scorecard() real; tests en test_admin_views.py (commit 6c6020e). Los re-chequeos automáticos (source=n8n, F55.3) alimentan ahora este scorecard.

- **Objetivo:** saber si el Tribunal acierta, por fuente y horizonte.
- **Endpoint:** `/admin/performance/` + template.
- **Datos reales:** build_scorecard() ya calcula hit_rate/alpha por fuente;
  VerdictOutcome (MATURED/PENDING/UNMEASURABLE) con fechas de maduración;
  desglose BUY_LEVELS vs SELL_LEVELS.
- **Layout:** magi-oracle port para scorecard por fuente (LED verde hit /
  rojo miss / nombre fuente / alpha medio) · bars_svg server-side (ya
  existente en Fase 2) para alpha por horizonte 30/60/90d · metrics-grid para
  KPIs globales (hit rate total, alfa medio, n medidos, pendientes).
- **Nota:** Panorama ya muestra scorecard semanal compacto (F5.J MAGI //
  OUTCOME SCORECARD) — esta página es la versión histórica completa con
  horizontes y maduración pendiente (información nueva, no duplicada).
- **Verificación:** assert contra VerdictOutcome.count por estado; screenshot
  comparado con build_scorecard directo.

### Orden de ejecución sugerido

F6.B → F6.A → F6.C (B desbloquea confianza operativa; A cierra el loop de
feedback del Tribunal; C es analítica avanzada).

### F5.BA — Menú lateral: Monitor [DONE]

Item "Monitor 診断" (icono monitoring, link /admin/monitor/) añadido al grupo
"Dashboard 監視" tras Evaluar 判定 — auditoría de huérfanas: Monitor era la
única (panorama detalle y changelist tribunal son accesibles por enlaces).
Verificado: item presente en sidebar expandida, icono glifo 18px (no texto
crudo), click navega a /admin/monitor/. Fix: sección INGESTA usaba contexto
renombrado (ingestion_week) — valores vacíos corregidos (filings 7d=
2,118,566 · precios=4,212, títulos y ventana renombrados a SEMANAL).
nerv_menu_monitor.png · suite 49 green.

### Orden de ejecución sugerido

F6.B → F6.A → F6.C (B desbloquea confianza operativa; A cierra el loop de
feedback del Tribunal; C es analítica avanzada).

### F6.T — SUITE DE TESTS DEL ADMIN — [DONE]

- **tests/test_admin_views.py** (nuevo, 47 tests, 8 clases): red de seguridad
  completa para las vistas custom — hasta F6.A/C solo existían browser QA.
- **Mapa de cobertura (en docstring del módulo):** TestAuthAccess (7 URLs
  parametrizadas → 302 login) · TestSvgGenerators (gauge None/clamps/breach/
  wobble/fallback, bars empty/None/zeros/negativos-clamped/anchor/labels,
  verdict columns, arc >180°, sparkline guards, kv_pairs) · TestRadarView ·
  TestCalendarView · TestMonitorView (escalera severidad completa BLOCKED>
  CRITICAL>STALE>NOSTMT>OK, ventanas acumulativas, gaps) · TestPerformanceView
  (banner honesto, PENDING→due=add_months, MATURED→scorecard BD real) ·
  TestSupplyChainView (casefold merge + ceiling documentado, cartera
  ACTIVE/CLOSED, severidad 1/2/3, stopphrases, kinds separados) ·
  TestEvaluateErrorPaths (replay inexistente, POST con RuntimeError→FALLO
  INESPERADO + caplog, param malformado sin inyección).
- **2 defectos reales cazados por la suite:** (1) bars_svg generaba <rect
  height> negativo con valores negativos → clamp max(0, h) 1 línea; (2)
  _monitor_payload filtraba Filing.created_at con datetime naive (RuntimeWarning
  x4) → timezone.now().
- **No testado (decisión):** build_weekly_report raising en dashboard (fail-fast,
  servicio con tests propios) · QA visual (browser QA por fase).
- Suite completa 725 passed · ruff clean · check OK.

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

## 28. Fase 55: Cierre del loop operativo — [DONE]

De operación manual a ciclo autónomo: Teable → cartera fresca → alertas →
re-deliberación de tesis caducadas, sin intervención humana.

- **55.1 Sync en el ciclo diario:** workflow 08 reescrito — cron 10:00 →
  `POST /portfolio/sync-teable` (onError continue) → `POST /alerts/daily`.
  Las alertas ex-div ahora trabajan sobre la cartera del día. Test estructural
  del orden cron→sync→alertas. Importado y PUBLICADO en n8n viva.
- **55.2 `GET /tribunal/stale-buys`:** regla 30d extraída a
  `tribunal.stale_buys()` (hogar natural, única fuente — daily_alerts importa);
  endpoint con validación de rango. Daily-alerts tests migrados al nuevo hogar.
- **55.3 `POST /tribunal/evaluate` + workflow 09:** vía ÚNICA
  `tribunal.evaluate_and_record(ticker, model, source)` — extraída del tool MCP
  (que ahora delega con source='mcp'); el endpoint REST persiste con
  source='n8n' para separar el auto-ciclo en el scorecard. 422 ingesta/bloqueo
  sin gastar LLM, 502 fallo Tribunal. Workflow `09_recheck_stale_buys.json`:
  sábado 10:00 → stale-buys → Code cap 5 por presupuesto (≤¢2/semana) → loop
  POST síncrono (timeout 300s, onError continue). Importado y PUBLICADO.
  Correcciones ty heredadas de F54 (relación inversa + sort oracle).
- **55.4 `sentiment_backfill`:** comando batch — universo activo
  (build_watchlist), titulares vía SearXNG interno, score vía nlp_engine GPU.
  Checkpoint natural = fila existente (reanudable gratis; --force re-analiza;
  --limit para el piloto; --sleep SearXNG-politeness). Sin titulares → sin fila
  (reintento natural); motor caído → sigue con el resto.
- **Smoke E2E:** endpoints vivos en producción (:8600 — puertos F54; el :8000
  del host lo ocupa otro proyecto, hallazgo operativo documentado). stale-buys
  200 []; evaluate con ticker fantasma 422 sin gastar un céntimo.
- **Evidence:** suite 753 green · ty/ruff limpios. Commits: F54 heritage
  (d963f14, 6c6020e) · 55.1 (4883ca6) · 55.2+55.3 (72e990e, b153266) ·
  55.4 (e818e15).

## 29. 55.3-bis: trigger diario + presupuesto server-side — [DONE]

- **Motivo:** n8n NO re-dispara ejecuciones perdidas por máquina apagada
  (scheduleTrigger sin catch-up) — con trigger semanal, un sábado apagado
  perdía la semana entera de re-chequeo. Patrón de encendido del usuario:
  entre semana siempre, findes variables.
- **Fix:** workflow 09 a trigger DIARIO 10:30 (después del sync/alertas de
  10:00). Corre gratis cuando no hay nada que hacer (stale-buys vacío → 0 items
  → loop no ejecuta). El presupuesto LLM (≤5/semana) pasa a ser SERVER-SIDE:
  `N8N_WEEKLY_BUDGET` + `n8n_budget_exhausted()` guard en el endpoint SOLO para
  source='n8n' (429); manual/MCP sin tope. El Code node queda como segunda
  barrera (corta el ciclo al ver el 429).
- **Evidence:** 754 green · tests de 429 en el 5º, ventana móvil 7d (fuera de
  ventana no cuenta), service sin guard para source manual · workflow actualizado
  y REPUBLICADO en n8n viva (id oIYLCSlinNyZDmoG, activeVersion 3dde777d).

## 30. Fase 56: Perfiles de ballenas — Superinversores · Políticos · Insiders — [DONE]

Ampliación del universo de señales: tres perfiles de dinero con ventaja
informacional o credenciales, todos sobre disclosures PÚBLICOS (STOCK Act /
13F / Form 4 — legal de ingestar). Decisión de diseño aprobada: fuente
políticos = Capitol Trades API gratuita (fallback documentado a scrape House
Clerk); escalonado 4 subs con commit usable por sub; integración en Tribunal
como flag del módulo QUANT + alertas 🐋 + scoreboard de correlación por filer
(patrón outcome F43). Caveats honestos: 13F es trimestral +45d y solo largos —
corroboración, no trigger; políticos 30-45d de delay; Insiders es la señal con
base académica (Cohen/Malloy/Pomorski JFE 2012: cluster buying ≥2 insiders
predice alpha).

### 56.a — Datos de insiders primero (prerrequisito) — [DONE]
- **Realidad verificada:** InsiderTransaction tenía 0 filas; el parser (F34)
  rechazaba el 100% de los Form 4 como "XML corrupto" (logs RDDT: mismatched tag).
- **Auditoría empírica (3 iteraciones, la verdad antes que la asunción):**
  118 primaryDocument de RDDT+AAPL+MSFT+NVDA+CAT+KO — todos terminan en .xml
  (hipótesis .html REFUTADA). Iteración 2: descarga real de los 28 Form 4 de
  RDDT → 0/28 parsean, bytes iniciales = `<!DOCTYPE html>` — el primaryDocument
  trae prefijo `xslF345X06/` (viewer XSLT de EDGAR; el auditor v1 solo buscaba
  X03). Iteración 3: URL sin prefijo → `ownershipDocument` real (9.8KB).
- **Fix:** `_resolve_form4_xml_url()` — strip del segmento `xslF[^/]+/` (genérico
  X03/X05/X06...), y si el doc no es .xml (primaries .html raros) resuelve vía
  index.json del accession (cache 30d, inmutable). Parser recibe XML real o
  skip silencioso; nunca lanza.
- **Backfill:** comando `insider_backfill` (gemelo de sentiment_backfill) —
  universo activo, checkpoint natural (dedupe accession+row), --limit/--sleep
  0.2s/--force, sobrevive a fallos de ingesta.
- **Reporte métrico exacto (--limit 20, universo real):** 20 empresas ·
  **394 Form 4 vistos · 0 fallos de parseo (antes: 100%)** · 0 transacciones P
  creadas — REAL, no bug: verificado que el parser lee códigos correctamente
  (CAT 15/15 docs, distribución 100% código 'A' grants — excluido por diseño) y
  que los mega-caps del universo (AAPL/NVDA/CAT/KO/MSFT) no registran compras
  open-market en 90d (los insiders venden S / reciben grants A). El
  cluster-buying vive en small-caps — sinergia directa con el sweep semántico
  (workflow 05): las joyas del radar son exactamente donde aparecerán los
  clusters en su Panorama.
- **Evidence:** 12 tests nuevos (resolución xsl/variantes/subdirs, index.json,
  fallos silenciosos, E2E con cache-key limpia, comando con limit/checkpoint/
  force/fallo). insider.py 98% · insider_backfill.py 98%. Suite 765 green.
  Commits: bd5caab · 5592212 · 8b6fbc7.
  --limit. Verificación numérica: "X de N empresas del universo activo tienen
  compras P en 90d" — si es miserable, parar y replantear.

### 56.b — Superinversores vía 13F — [DONE]
- **Implementado tal cual el plan + 3 hallazgos de la ejecución real:**
  1. **Redirect 301 por CIK padded:** EDGAR archive 301-redirecta
     `data/0001709323/...` → `data/1709323/...` y httpx no sigue redirects —
     las URLs de archive llevan el CIK como int crudo (el submissions JSON sí
     acepta padded).
  2. **Reverse FK:** ty no resuelve `filer.holdings_13f` — conteo vía manager
     directo (lección ya aprendida en F54 con tribunal_verdicts).
  3. **Unidades: la sabiduría convencional estaba obsoleta.** El "×1000"
     (13F en miles de USD, pre-2023) inflaba Berkshire a $101 TRILLONES.
     Verificado contra la fila real (ALLY 12.5M shares = $577M → $46/acción):
     la actualización técnica 2023 de la SEC cambió `value` a DÓLARES ENTEROS.
     Re-ingesta: 721 filas actualizadas a valores reales (Berkshire ~$102B ✓).
- **Ingesta real (13 filers, 2 trimestres):** 721 filas · Berkshire 58
  posiciones $101.9B · Fundsmith 41/$13.6B · Pershing 11/$13.7B (Q1 — su HR
  Q2 aún no publicada) · Fairfax 32/$2.6B · Himalaya 8/$3.7B (PDD +$820M,
  BRK.B +$554M, NEW Tencent Music) · Scion 8/$1.4B con latest 2025Q3 (sin
  filings recientes — real). Deltas NEW/ADDED/REDUCED/EXITED vivos.
- **Gap conocido:** Oaktree, Gotham y Akre devuelven 0 — sus 13F se fichan
  bajo CIKs de agentes distintos o sin filings recientes en submissions;
  revisión de CIKs en ronda futura (no bloquea 56.c/56.d).
- **Endurecimiento post-auditoría 56.b:** docstring de unidades sincronizado
  con la realidad SEC-2023 ( mentía tras el fix del x1000); frontera dura
  replicada del Form 4 (regex de accession, names con traversal filtrados,
  hermética — un test golpeaba la SEC real yahora es mockeado); docstring
  huérfano reordenado + ET a nivel de módulo; dedupe HR/A por PRIORIDAD de
  tipo (la enmienda gana aunque su filing sea anterior al HR original) y
  limitación documentada: quarters_delta asume trimestre contiguo — filers
  que omiten un trimestre clasifican continuado como NEW (D8 potencial si
  56.d lo sufre). Suite 791 green · whales 97-100% cobertura.
- **Evidence:** 18 tests (dedupe HR/A, namespace, SH/PRN, unidades, delta
  matrix NEW/ADDED/REDUCED/EXITED, comando ALL/CIK/nombre/filtro, wrappers
  HTTP, fallos silenciosos, CIK malformado). whales ≥96% coverage. Suite 787
  green. Commits: b0b6ea3 · 77f5cc5 · ce684bc.
- **Modelos (`apps/whales`):** WatchedFiler(name, cik, kind=superinvestor|
  politician, active) · Filer13FHolding(filer, quarter, issuer_ticker,
  issuer_name, shares, value_usd) — unique(filer, quarter, issuer).
- **Roster seed editable en admin:** Berkshire (Buffett, CIK 1067983), Scion
  (Burry), Pershing Square (Ackman) + ~10 más. Compra = delta positivo
  trimestre sobre trimestre.
- **Ingesta:** EDGAR JSON directo (User-Agent de la casa); OpenBB form_13f como
  alternativa. Comando `ingest_13f --filer=ALL|name` con checkpoint por
  trimestre. Tests: seeds, delta compra/venta, roster editable.

### 56.c — Políticos vía Capitol Trades — [DONE]
- **Implementado tal cual el plan refinado + 2 adaptaciones estructurales
  aprobadas:** cik nullable (los políticos no filan en EDGAR; múltiples NULLs
  en la unique (kind,cik) son legales en Postgres) + external_id para el
  politicianId del proveedor (se auto-asigna al primer match por nombre).
- **Ingesta:** fetch paginado (≤3 páginas × 100) de la ventana --days, mapper
  puro tolerante (buy/sell→BUY/SELL; exchange y sin-ticker descartados con
  contador; txId del proveedor o SHA-1 determinista de
  (político,ticker,fecha,side,amount)), match por NOMBRE normalizado contra el
  roster (desconocidos contados, jamás filers inventados), upsert idempotente
  por transaction_id y raw_ref con el payload crudo para depurar drifts del
  schema del proveedor.
- **Paths defensivos testeados:** sin CAPITOL_TRADES_API_KEY →
  skipped_no_key sin red · red caída → fetch_failed sin lanzar (cazado por
  test: faltaba envolver fetch_trades) · dedupe de filas idénticas del
  proveedor (segundo upsert de la misma fila no infla contadores) · filas sin
  reportDate ignoradas · CIK malformado en el modelo rechazado por full_clean.
### 56.c-v2 — Cambio de proveedor: scraper soberano curl_cffi — [DONE]

- **Motivo (verificado empíricamente):** los dumps S3 de Stock Watcher están
  MUERTOS (403 AccessDenied en ambos buckets) y la clave Quiver del usuario no
  cubre el dataset de Congreso (403 "Upgrade your subscription" en
  /beta/live/congresstrading). Capitol Trades sí tiene feed interno accesible.
- **Descubrimiento del feed:** api.capitoltrades.com NO EXISTE (DNS negativo
  con httpx Y curl_cffi); la web es Next.js y el feed vive en el BFF
  `bff.capitoltrades.com/trades` (NEXT_PUBLIC_BFF_URL encontrado en los chunks
  /_next/). httpx genérico recibe 429/503 → curl_cffi impersonate="chrome124"
  salta la barrera.
- **Schema real verificado (12 filas live):** `_txId` numérico · `txType`
  lowercase ('purchase'/'sell') · `issuer.issuerTicker` con sufijo de mercado
  ('TKNO:US') · `txDate`/`pubDate` · `value` numérico (techo del tramo) ·
  `owner` ('spouse'/'self') va a raw_ref · `politician.firstName/lastName`.
- **Contrato refinado:** scraper devuelve None = roto vs [] = vacío legítimo;
  el adaptador distingue fetch_failed de ok_empty. Dedupe por transaction_id
  tras el mapping (filas duplicadas del proveedor no disparan upserts extra).
- **Purga completa:** CAPITOL_TRADES_API_KEY fuera de servicio, comando, .env,
  docker-compose y README. Dep añadida: curl_cffi (impersonación TLS).
- **Ejecución real:** 12 transacciones capturadas, mapeadas 12/12 — todas de
  Richard BlUMENTHAL (el más activo del periodo y NO en el roster de 7). Los 7
  del roster no han reportado en 90d → 0 ingested es el resultado CORRECTO.
  Opción de valor inmediato: añadir Blumenthal al roster (1 fila en admin) y
  re-correr.
- **Evidence:** 24 tests en test_politicians.py (mapper schema-real, paginación
  hasta página corta, dedupe, matching, exchange/no-ticker/sin-nombre/sin-fecha
  descartados, scraper None vs [], forense en storage/debug con chdir tmp,
  OSError de dump tolerado, raising del scraper tragado en profundidad, command
  sin filas y con filtro). whales 95-100% cobertura. Suite 814 green.
  Commits: 3757a88 · ccdc0f8.
- **Evidence:** 14 tests · politicians service 98% · models 100% · suite 805
  green · ty/ruff limpios. Commits: d211a43 · 66b3f4f · 52c73f0.
- **Requisito operativo del usuario:** clave API gratuita de capitoltrades.com
  → `.env CAPITOL_TRADES_API_KEY`. Sin ella, 56.c se construye pero no corre.
- **Modelo:** FilerTransaction(filer→politician, ticker, side BUY/SELL, date,
  amount_range texto — el STOCK Act declara rangos, no cifras, raw_ref).
  Dedupe por transaction_id externo.
- **Ingesta:** pull del roster político (Pelosi, Crenshaw, Trump, +10).
  Tests con API mockeada: mapeo, dedupe, sides, rangos.
- **Fallback futuro documentado:** scrape House Clerk (JSON-ish) / Senate EFD
  (PDFs, doloroso) — soberanía total si Capitol Trades muere.

### 56.d — Consensus + alertas + Tribunal + scoreboard — [DONE]
- **`GET /whales/consensus/{ticker}`:** por perfil — nº filers
  comprando/vendiendo en 90d, $ total (insiders exacto, 13F delta, políticos
  rango medio), fresco ≤ ventana. Service `insider_clusters(days=90,
  min_reporters=2, min_value=10_000)` con bonus por rol senior (CEO/CFO/
  Presidente > officer > 10% holder) — defaults aprobados.
- **Alertas:** sección 🐋 en build_daily_alerts cuando hay cluster insider o
  compra 13F/política relevante en cartera ∪ watchlist.
- **MAGI:** flag `[SYSTEM FLAG: WHALE CONSENSUS ×N]` en el módulo QUANT para
  que el CIO lo pese en las re-deliberaciones de F55.
- **Scoreboard stub:** por filer — señales generadas y retorno 30d medio
  (patrón outcome F43). Correlación formal cuando haya muestra.
- **Fuera de alcance:** Quiver de pago, scrape Senate EFD, ingesta de TODO el
  Congreso (piloto roster ~15 filers), señal tiempo-real.

### 56.d — Consenso, Tribunal, alertas y scoreboard — [DONE]
- **Resolver de ticker 13F:** el 13F no trae ticker — `resolve_issuer_ticker()`
  cruza issuer_name contra Company.name normalizado (punto final fuera, sufijos
  societarios pelados, nombre COMPLETO con prioridad sobre el limpio para no
  caer en micro-caps homónimas como la APPLE real ≠ Apple Inc. — bug cazado en
  vivo). Backfill: 268/419 holdings con ticker resuelto (132 tickers).
- **`get_whale_consensus(ticker, days=90)`:** consenso cruzado — insiders con
  cluster (≥2 reporteros, ≥$10k), deltas 13F positivos de holdings con ticker
  resuelto, compras STOCK Act. `total_buying_power` = insiders+13F (los
  políticos declaran RANGOS legales, no exactos — documentado).
- **Tribunal MAGI:** `whale_note()` inyectada en `_quant_data` junto a
  conviction_note — `[SYSTEM FLAG: WHALE CONSENSUS xN]` con la directiva de
  obediencia ya existente en el system prompt del CIO.
- **Alertas:** bloque 🐋 en las alertas diarias (cartera U watchlist con señal).
- **Superficies:** `GET /api/v1/whales/consensus/{ticker}` (router apps/whales
  — primera versión con prefijo vacío dio 404, cazado en test) · tool MCP
  `get_whale_consensus` · `scoreboard.py` stub por filer (alpha/retorno a 30/90d
  diferido por falta de precios point-in-time — patrón VerdictOutcome cuando
  madure).
- **Roster F56.d:** +8 políticos (Blumenthal, Fallon, Lofgren, Whitehouse,
  Hickenlooper, Hern, Manning, Meuser) → migración 0007. Ingesta real: 12
  transacciones de Blumenthal en FilerTransaction.
- **Consenso real:** 52 tickers con señal · 132 tickers 13F resueltos ·
  Berkshire BAC $558M · Fundsmith APP $358M/UBER $645M/TSM $548M · Himalaya
  BRK-B $554M/TME $55M · Pabrai KASPI NEW.
- **Evidence:** 14 tests en test_whale_consensus.py (matriz 3 fuentes, parcial,
  vacío, reglas de cluster por reporteros/capital/ventana, nota MAGI completa,
  endpoint 200/422, scoreboard). whales 95-100% cobertura. Suite 826 green.
  ty/ruff limpios. Commits: 03e71b1 · f6dc877 · 6c6a753 · 7f57723.

## FASE 56 — CIERRE DEFINITIVO — [DONE]

Las tres ballenas están vivas (insiders Form 4 · superinversores 13F ·
políticos STOCK Act vía scraper soberano), el consenso cruza las fuentes por
ticker, el Tribunal MAGI pesa la señal con [SYSTEM FLAG], las alertas diarias
incluyen el bloque 🐋 y el scoreboard prepara la correlación por filer.
Evoluciones bloqueadas por datos: alpha por señal (precios point-in-time),
políticos fuera de ventana (el feed trae 12 trades/90d — todos Blumenthal).

### 56.e.8: Capa de administración y Panorama de Ballenas — [DONE]
- **`apps/whales/admin.py`:** 3 ModelAdmins ReadOnly de alta densidad —
  WatchedFilerAdmin (badges de tipo/partido con format_html, chamber_state
  mono, active_toggle booleano, total_signals como hipervínculo filtrado al
  changelist correspondiente, notes_preview con tooltip; annotate tx_count +
  holding_count con distinct=True — cero N+1) · FilerTransactionAdmin
  (select_related + Subquery de Company por ticker anotada → enlace directo
  al admin de Company con match, CUSIP/huérfano sin enlace · side BUY/SELL
  translúcido · disclosure_lag verde ≤15d/ámbar 16-30d/rojo >30d ·
  date_hierarchy) · Filer13FHoldingAdmin (ticker→Company o CUSIP fallback,
  valor/acciones alineados a la derecha en mono).
- **Overview `/admin/whales/` (Whales 鯨 en sidebar):** Top Convicción 90d
  (consenso por ticker, cluster marcado), Flujo Partidista 90d
  (compras/ventas/tickers por partido), Últimos Movimientos Relevantes
  (≥$100k STOCK Act). Template con estética NERV (mono, translúcidos).
- **Bugs cazados:** inyección de import dentro de función por replace
  múltiple; register de admin silenciosamente no-op durante setup() —
  resuelto moviéndolo a WhalesConfig.ready(); Filer13FHolding sin campo
  ticker → Subquery parametrizada (issuer_ticker); fixture Scion duplicada.
- **Evidence:** 10 tests (200s changelist+change ×3, enlaces cruzados con y
  sin Company, badges D/R/I y BUY/SELL, lag ámbar/rojo, N+1 con
  django_assert_max_num_queries(60), overview auth+contenido+flujo
  partidista). Suite 853 green · ty/ruff limpios. Commits: f... admin ·
  2908efd overview · 6c6a753 route fix (56.d) · docs c44b90f.

### 56.e.8-bis: Whales 鯨 v2 por feedback de usuario — [DONE]
- **Feedback:** faltaba el listado de personas vigiladas; tickers sin enlaces;
  Top Convicción vertical y pobre (solo contadores, sin nombres).
- **Overview v2:** Top Convicción en grid 2-col con NOMBRES de filers por
  fuente (👤 insiders · 🏦 13F · 🏛 STOCK Act, truncados con tooltip) · ticker
  enlaza al PANORAMA de la empresa (`/admin/panorama/empresa/{ticker}/`, la
  vista de análisis rica) cuando Company existe — batch de 1 query, cero N+1 —
  + icono 🔭 a transacciones filtradas · nueva sección **Rosters 鯨**: chips de
  56 políticos (badge partido D/R, cámara·estado mono, contador de señales,
  enlace al change view) y 13 superinversores (badge 13F, nº posiciones, 🔭 a
  holdings filtrados) — annotate tx_count/holding_count, ordenados por
  actividad.
- **Bug cazado:** chip hardcodeado sin `/change/` — URL canónica con
  `{% url 'admin:whales_watchedfiler_change' %}`; paréntesis literal en
  filtro Django (default:"—") rompía el parseo del template.
- **Sidebar:** verificado EN CONTENEDOR post-restart (settings se leen una vez
  por proceso — lección operativa).
- **Evidence:** 16 tests (context ticker_links/rosters, render Panorama link +
  chips + nombres de whalers). Suite 859 green · ty/ruff limpios. Commit
  1190fb1.

### Endurecimiento post-auditoría 56.d
- **B1 (N+1 real):** las alertas diarias recomputaban quarters_delta por
  filer POR TICKER (~8.000 queries/corrida). Nuevo
  `_superinvestor_signals_batch(tickers)`: deltas computados UNA vez por filer
  (2 queries/filer ≈ 400 queries totales) y agrupación en memoria.
  `get_whale_consensus` delega para un ticker.
- **B2:** fallback del resolver de ticker 13F con order_by determinista.
- **B3:** micro-cobertura — cota superior del endpoint (366→422), SELL político
  excluido, EXITED 13F no es compra, resolver con nombre vacío, scoreboard a
  cero, warmup del site tolerante a fallos, non-JSON del BFF con forense.
- **B4:** D8 promovida a ACTIVA en §23 (el test de EXITED la destapó en vivo:
  con un solo trimestre todo clasifica NEW).

### 56.e.7: Comité Top-25 con metadatos institucionales — [DONE]
- **0008 esquema:** WatchedFiler + party/chamber/state/notes (blank defaults —
  superinvestors quedan vacíos).
- **0009 datos:** seed idempotente de los 25 con update_or_create por
  name__iexact. Verificado en BD: 8 actualizados (ya existían por seeds
  previos) · 17 creados · roster político total 56.
- **Bug real cazado en la ingesta post-migración:** el feed rotó a McCormick
  ("David" vs "Dave" del roster, y politicianId=None en esa tanda) → 12
  unknown. Fix: fallback por APELLIDO único en el roster (tercer nivel tras
  external_id y nombre completo) + test de la variante. Re-ingesta: 12/12
  ingested, unknown 0. FilerTransaction total: 24.
- **Evidence:** 34 tests en test_politicians.py (25 con metadatos spot-check,
  idempotencia con FakeApps shim, lastname fallback). Suite 843 green ·
  ty/ruff limpios. Commits: modelo+tests / seed-metadata separados.


## 31. Fase 56.e: Roster top-15% del Congreso + deuda activa + alpha v1 — [DONE]

Cambio de escala del perfil Políticos: en vez de un roster curado a mano, el
top por actividad real. Hallazgo habilitante: la página /trades de Capitol
Trades incrusta un widget con 213 políticos y su `countTrades` histórico
(McCaul 4.449, Cisneros 1.464, McClain 1.444, Gottheimer 1.278, Blumenthal
866, Tuberville 461…) — el ranking es calculable, no inventable. Top 15% =
32 políticos.

### 56.e.1: Descubrimiento y seed del top 15% — [DONE]
- **Parser:** `extract_top_politicians(html)` sobre el RSC payload de
  www.capitoltrades.com/trades → [{external_id=politicianId, name=fullName,
  count_trades}] × 213. Fixture de test con HTML real capturado.
- **Servicio:** `top_politicians(percent=15)` — descarga con curl_cffi
  (mismo patrón del scraper), rankeo por count_trades desc, corte al
  percentil. Página bloqueada → lista vacía (nunca lanza).
- **Comando:** `seed_top_politicians --percent 15` — upsert en WatchedFiler
  (kind=politician, cik=NULL, external_id=politicianId desde el seed) +
  informe {nuevos, ya-presentes, total_roster}. Los 15 del seed curado
  original permanecen.

### 56.e.2: D8 — UNKNOWN_BASELINE — [DONE]
- **What:** `quarters_delta` marca UNKNOWN_BASELINE cuando el filer no tiene
  filas en el trimestre previo (no distinguible continuado vs nuevo).
- **Consenso:** listado con transparencia pero SIN sumar a whale_count ni a
  total_buying_power. Tests: filer que omite trimestre, semántica normal con 2.

### 56.e.3: Matching por external_id + --pages — [DONE]
- **What:** match del trade contra el roster PRIMERO por external_id
  (politicianId, asignado desde el seed) con fallback nombre normalizado.
  Comando `ingest_politicians --pages N` (default 10): el 90d del top-32
  necesita más de 3 páginas (~12 filas/página). Sleep de cortesía por página.

### 56.e.4: Alpha v1 en el scoreboard — [DONE]
- **What:** `_signal_returns(ticker, signal_date)` — entry = cierre más
  cercano a la fecha de señal (±7d, lección 56.b) → retorno +30d con estado
  matured/pending. `filer_scoreboard()` gana signals_matured y
  avg_return_30d por filer político.
- **Informe real:** las 7 compras 13F de Scion 2025Q3 ya están maduras —
  PLTR +5.31% · NVDA -7.30% · PFE +5.47% · MOH +21.06% · SLM -4.02% ·
  BRKR +9.73% → **4/6 positivas, media ≈ +5%** (n pequeño, primera muestra).
- **Lección:** el "bloqueado por datos" era parcial — los precios históricos
  SÍ estaban; lo único que faltaba era que el tiempo pasara.

### 56.e.5: D3 cosmético — [DONE]
- **What:** UNPARSEABLE explícito en VERDICT_BADGE_CLASS → gris neutro
  (bg-gray-600) — el naranja heredado ya no era rojo puro pero queda sellado.

### 56.e.6: Ejecución real y cierre — [DONE]
- **Seed top 15%:** 24 nuevos + 6 ya presentes → roster político = 39
  (30 con external_id).
- **Ingesta real (--pages 10):** fetched 12 · 12 updated (idempotencia
  verificada — created 12 en la corrida previa) · unknown 0.
- **Nota:** el feed BFF solo expone ~12 filas recientes por página y las
  90d contienen solo actividad de Blumenthal — el resto del top-32
  aparecerá conforme publiquen. El Alpha 13F ya opera sobre 721 holdings.
- **Evidence:** 31 tests en test_politicians.py (parser fixture real, percent
  cut, seed idempotente con adopción por nombre, UNKNOWN_BASELINE D8, alpha
  matured/pending, scoreboard con alpha). Suite 840+ green · ty/ruff limpios.
  Commits: 663515c · d2ba2e3 · 88e2e4a · f46b524 · 728334c · 192135d ·
  c8167f8.

### 56.e.9: Corrección n8n + automatización del radar — [DONE]
- **Auditoría n8n:** WF 09 en vivo MALFORMADO — el update MCP anterior anidó el
  nuevo daily-10:30 bajo parameters.parameters dejando el sábado-semanal como
  rule EFECTIVO (el modo de fallo que se quería evitar). WF 01 nunca se
  reconstruyó (hardcode ['AAPL','MSFT','ASML'], sin precios/insiders/
  dividendos). WF 05 inactive.
- **Backend descubierto pendiente:** GET /universe y POST /ensure-data del
  plan F53 no existían — implementados ahora. active_universe() (apps/core/
  services/universe.py): build_watchlist U veredictos <180d U sweep <90d, con
  tolerancia a fuentes caídas (32 tickers reales). ensure-data = wrapper fino
  de pipeline.ensure_data (bloqueo estructural sin red, telemetría incluida).
- **WF 09 fixed en vivo:** rule reemplazado a nivel /rule (everyDay 10:30
  efectivo verificado), sentinel D8 activo en Cap node, republicado.
- **WF 01 rebuild:** "1 - Universe Ingestion" — cron 02:00 → GET /universe →
  Split → splitInBatches(1) → POST ensure-data (timeout 600s) → resumen.
  Creado y PUBLICADO; el viejo hardcodeado DESPUBL ICADO.
- **WF 05 v2:** cron cada 3 días 06:00 → GET /universe → Split Tickers →
  pipeline RSS. Creado, PUBLICADO y activo; el viejo (50 hardcodeados, 1h)
  ARCHIVADO.
- **Verificación real:** universe = 32 tickers (watchlist 23 + veredictos 26
  + sweep 0) · ensure-data NVTX bloqueado → ok=False sin gasto · re-ingesta
  política: +3 McCormick (GS $750k totales en 90d) · FilerTransaction 27.
- **Evidence:** 864 passed · ty/ruff limpios. Commits: 2127cab (endpoints) ·
  983ebb2 (WF01) · e3318f7 (radar v2) · d1f3c10 (mini-lote admin review).

- **Horarios L-V 10:00-17:00:** todos los triggers cambiados a días laborables
  en horario de trabajo — 01 ingesta 10:00 · 05 radar L/X/V 10:30 · 06 scoring
  11:00 · 08 alertas 14:00 · 09 re-check 14:30 · 07 informe lunes 16:00.
- **Error alert endpoint:** POST /alerts/error → Telegram con workflow, nodo,
  error y ticker. Infraestructura send_telegram_alert existente reutilizada.
- **Fix task-runner (reporte usuario):** WF 04 "Ingestion Summary" crasheaba
  con `TypeError: node.first is not a function` — el nuevo JS Task Runner de
  n8n no soporta la API legacy `$node["X"].first()` ni `$("X").item`. Fix:
  `$(step).first().json` canónico en WF 04 + misma corrección en el legacy WF
  03. Blindaje: test estructural que rechaza `$node[` y `.item` sin `$()` en
  cualquier jsCode commiteado. WF 04 actualizado en vivo (manual).
- **Bugs cazados por tests:** adopción por nombre faltante en el seed
  (Pelosi duplicada), flag `failed` sin inicializar, matcher de entry por
  close más cercano (lección 56.b re-aplicada), trade_date/paginator.


## 35. Entrega al Orquestador (n8n) — [COMPLETADA Y SELLADA]

### Higiene [DONE]
- 4 workflows legacy archivados en n8n (1 Daily SEC Ingestion viejo, 2 Investment Committee,
  3 Portfolio Monitor, 4 Ticker Ingestion). Sus JSON en `n8n_workflows/legacy/` (historial).

### Endpoints de orquestación (vía única comando CLI + HTTP) [DONE]
- POST /fundamentals/ingest-anchors · /tactics/generate-blueprints ·
  /supply-chain/process-discovery · /supply-chain/prudence-monitor — wrappers finos sobre los
  mismos servicios que los comandos CLI. Sin auth (red interna Docker, patrón de la casa).
- Telegram con silencio doctrinal en el ciclo de valor: mensaje solo con novedad (anclas
  nuevas / blueprints generados u obsoletos). 8 tests de superficie + digests.

### Workflows n8n [DONE] (JSON canónicos en infrastructure/n8n/)
- **WF 11 - Ciclo de Valor y Táctica** (dom 18:00): ingest-anchors → SOLO si OK →
  generate-blueprints. Orden causal inquebrantable: sin ancla no hay techo fundamental y el
  Cruce Teleológico no tiene contra qué validar.
- **WF 12 - Descubrimiento Proactivo** (dom 19:30): process-discovery (cap 5 Tribunal).
- **WF 10 - Monitor de Prudencia** (mié 22:00, quincenal determinista): nodo Code de paridad
  de semana ISO — corre solo en semanas impares (en pares devuelve 0 items y la cadena muere).
- **WF 99 - Error Handler** (compartido, DRY): Error Trigger → POST /alerts/error →
  SystemEvent + Telegram técnico. Vinculado vía settings.errorWorkflow a 10/11/12.
- Los 4 creados vía MCP (SDK → validate → create → publish) y exportados como JSON de control.
- Desviación documentada: n8n no tiene credencial Telegram (solo OpenRouter/OpenAI) — los
  digests Telegram los emite Django (canal existente), n8n queda como disparador + captura
  de errores.

### Gates de cierre [DONE]
- 1074 passed (suite completa) · ty/ruff/format limpios · árbol limpio · cero migraciones
  pendientes · cero TODO/FIXME en el código · rama única master.
- El sistema está listo para operar orquestado: ingesta diaria → veredictos → anclas →
  blueprints → prudencia → descubrimiento → informes. La soberanía sigue siendo del operador.

#### Review de la entrega al orquestador — remediación completa [DONE]
- **#1 (bug real, confirmado con datos)**: el gate quincenal del WF 10 calculaba mal la
  semana ISO en 67% de los miércoles (105/157 en 2025-2027): anclaba en el MIÉRCOLES en vez
  del jueves de la semana ISO y usaba ceil contra el 4 de enero. La cadencia seguía siendo
  quincenal pero la paridad no era la firmada y en fronteras de año podía disparar dos
  miércoles seguidos. Fix: fórmula canónica (jueves + UTC + round contra el primer jueves),
  aplicada en vivo y export, validada 0/157 desajustes + test espejo Python contra
  isocalendar para todos los miércoles 2025-2027.
- **#2 (Error Handler mudo)**: si error.message era undefined, JSON.stringify omitía la clave
  y ErrorAlertIn (error: str requerido) respondía 422 → el handler moría sin alertar. Fix:
  jsonBody con fallbacks String(... ?? ...) en vivo y export + test estructural.
- **Hallazgo del cotejo**: setNodeParameter con path /parameters/jsCode ANIDÓ un sub-objeto
  parameters.parameters en vez de sobrescribir (el runtime seguía ejecutando la fórmula
  vieja), y activeVersion seguía apuntando a la publicación anterior. Fix: updateNodeParameters
  replace=true + re-publish de WF 10 y WF 99, verificado en activeVersion.
- **#3**: except Exception sin rastro → logger.exception + _fail() en los 4 endpoints.
- **#4**: _notify() best-effort (la notificación jamás tumba trabajo ya persistido, con test
  de Telegram explotando → 200), tests 500 de discovery/prudencia, espejo Python del gate.
- **Lección de proceso**: cotejar SIEMPRE activeVersion tras update de workflows n8n, y
  re-publicar tras cualquier setNodeParameter/updateNodeParameters.
- Gates: 1085 passed (+6) · ty/ruff/format limpios.
## 34. Fase 59: Epistemología del Valor Intrínseco — [COMPLETADA Y SELLADA]

Ancla autocontenida (DCF + Graham) que da visión al Motor Táctico de F58. Diagnóstico previo:
el 0/25 de anclas era un defecto del mecanismo de medianas (`sic__startswith("unknown")` no
matchea SIC vacío) — la ancla intrínseca es inmune por diseño: el valor deriva del negocio.

### Parámetros firmados
- DCF: g=3%, r=10%, tg=2.5%, horizonte 10 años. Graham: sqrt(22.5 x EPS x BVPS tangible).
- **net_debt estricta (corrección innegociable del operador)**: SOLO deuda financiera
  (LP + CP + leases capitalizadas) - caja. total_liabilities PROHIBIDO: el pasivo operativo
  no tiene coste de capital. Claves ausentes = 0, jamás aproximación con pasivo total.
- fair_value = min(modelos válidos): la prudencia gana. Ambos inválidos → None → aborto.
- BVPS = (total_equity - goodwill - intangibles) / shares. Todo Decimal, ROUND_DOWN a 4dp.

### Paso 1 — Modelo ValuationFact [DONE]
- apps/fundamentals (colocalizado con Statement): unique (company, period_end), facts crudos
  congelados (get_or_create), campos calculados reprocesables, CheckConstraint fair_value > 0.
- Hallazgo: Index dentro de Meta.constraints crashea Django 6.1 → va en Meta.indexes.

### Paso 2 — Matemática pura [DONE]
- dcf_value: test de perpetuidad EXACTO (g=0, tg=0 → FCF/r) valida la matemática.
- graham_value con sqrt Decimal. calculate_intrinsic_value: min + warnings por modelo inválido.
- extract_facts_from_statements puro: mapeos verificados contra el JSONB real (29964 balances
  con esquema SEC uniforme). 100% cov.

### Paso 3 — Extracción idempotente + integración [DONE]
- upsert_valuation_fact: facts congelados (la historia no se reescribe), ancla reprocesable
  con force=True. Cero red con corpus existente (assert con mock).
- Red solo si falta corpus: ingest_statements existente (cascada SEC→FMP). Shares: income →
  basic → DEI (caché 24h).
- fair_value() reemplazada POR COMPOSICIÓN: ancla intrínseca prioritaria (model=intrinsic_*,
  as_of_period), medianas sectoriales como fallback. 7 consumidores sin cambios. La ancla
  intrínseca aplica TAMBIÉN a financieras (Graham es el modelo clásico de bancos).
- Backfill SIC vía EDGAR submissions API (fetch_sic_from_edgar, caché 7d) — lección GS F57.
- Guard muertos eliminados; tests: extract sin statements, failed sin shares/CIK, force recompute.

### Paso 4 — Superficies y smoke real [DONE]
- manage.py fetch_intrinsic_anchors (--limit, --force), endpoint /companies/{t}/intrinsic-value,
  /tactics/watched-companies, MCP tool get_intrinsic_value, admin ReadOnlyModelAdmin.
- MCP tool con ValueError (convención), api_intrinsic.py e intrinsic.py al 100% cov.
- **Smoke real: 23/26 empresas con ancla (antes 0/25)** — 10 DCF, 13 Graham. Los 3 sin ancla
  (AMC/BA/LUMN) tienen corpus insuficiente. Upsides fuertemente negativos = doctrina: el
  mercado paga múltiplos que el ancla conservador no soporta; el Motor Táctico solo operará
  donde exista asimetría real.
- Suite: 1057 passed (+38) · ty/ruff/format limpios.

#### Review post-implementación de la Fase 59 — remediación completa [DONE]
- **#1 (consistencia del ledger)**: force=True recalculaba el ancla desde statements
  re-ingeestados sobre una fila con facts congelados antiguos → la fila mentía sobre su propia
  derivación. Fix: el cálculo SIEMPRE desde las columnas congeladas de la fila + test con
  statements re-expresados (re-expresión del negocio jamás altera facts; ancla reproducible).
- **#2 (recuperabilidad)**: fila fair_value=NULL saltaba para siempre en el engine (DEI caído
  de forma transitoria = pérdida permanente del ancla). Fix doble: skip solo con
  fair_value__isnull=False, y upsert rellena SOLO huecos (NULL→valor) sin reescribir facts
  congelados. Test de recuperación DEI.
- **#3 (procedencia en REST)**: FairValueOut descartaba model/as_of_period (ninja filtra claves
  no declaradas) → campos añadidos + test REST.
- **#4 (cobertura)**: fetch_sic_from_edgar (5 tests: happy/CIK vacío/inválido/upstream caído/sin
  clave SIC), comando (2), admin display, currency desde reported_currency del statement.
- **Menores**: asserts → guards con pragma (doctrina F58 -O), logger.exception en el catch-all
  del engine (los bugs dejan rastro), extract_facts con query única (3 .get() → 1 filter),
  admin staticmethod consistente.
- Aceptado documentado: redondeo del ancla bajo contexto Decimal 28d — error máximo 1e-4 sobre
  un ancla de magnitud ~100; irrelevante incluso como techo de TP. ponytail: aritmética entera
  solo si el ancla llegara a dimensionar directamente.
- profile.py conserva gaps de cobertura PREEXISTENTES (_fetch_sec_tickers_map, enrich_company
  except) — fuera del alcance de F59 (regla quirúrgica).
- Gates: 1068 passed (+11) · 100% cov intrinsic.py/api_intrinsic.py/comando · ty/ruff/format
  limpios · smoke real: 23 saltadas + 3 re-intentables, TSM con model+as_of_period.
## 33. Fase 58: Motor de Ejecución Táctica y Gestión de Riesgo (Risk-First) — [COMPLETADA Y SELLADA]

Plan aprobado por el operador con parámetros firmados: RISK_PCT 1.0% · ATR(14) ×2.0 ·
PORTFOLIO_HEAT_MAX_PCT 6.0% · equity = cartera activa valorada con fallback a
TACTICAL_NOMINAL_EQUITY · TIF entrada DAY / OCO GTC · fair_value None = aborto.

### Paso 1 — Modelo TradeBlueprint [DONE]
- apps/tactics (app nueva: portfolio es SOLO-lectura-humana; el blueprint es sistema-generado).
- OneToOne a VerdictOutcome (PROTECT). Insumos congelados + derivados del riesgo +
  microestructura LIMIT+OCO (oco_spec JSON con entry/stop/limit legs).
- 5 CheckConstraints a nivel DB: SL < entrada, stop > 0, TP ≥ entrada, TP ≤ fair_value,
  shares ≥ 1. Filas solo GENERATED: los abortos viven en SystemEvent, no como filas.
- Django 6.1: CheckConstraint usa condition= (no check=).

### Paso 2 — Subsistema 1: ATR de Wilder [DONE]
- services/atr.py puro: TR = max(H-L, |H-prevC|, |L-prevC|) con gaps; semilla aritmética
  + RMA. None si < period+1 velas o falta OHLC (ausencia de dato no es corrupción).
- Serie hand-computada en tests (5 casos). 100% cov.

### Paso 3 — Subsistemas 2-5: sizing geométrico puro [DONE]
- services/sizing.py sin ORM: SL = entrada - k·ATR (inmutable, derivado — nadie lo
  manipula); TP = entrada + 1.5R; REGLA MAESTRA: TP > fair_value → aborto por falta de
  margen de seguridad; sizing = floor(riesgo/distancia); frenos por cap de nivel
  (WEIGHT_CAPS_PCT reutilizados vía level_cap_pct extraída a proposal.py, DRY con
  guard Altman) y por calor de cartera (heat 6%).
- Decimal + ROUND_DOWN en toda la matemática monetaria; jamás redondear arriba.
- Asimetrías como asserts: riesgo realizado ≤ presupuesto, ≤ hueco de calor, ≤ cap.
- 100% cov; hallazgo de auditoría propia: guard de stop inalcanzable eliminado,
  branches de aborto todos testeados.

### Paso 4 — Orquestador blueprint.py [DONE]
- equity_base(): cartera activa a último cierre → fallback TACTICAL_NOMINAL_EQUITY.
- heat_used(): suma de capital_at_risk de blueprints vivos (excluye CANCELLED/REJECTED).
- generate_blueprint(): elegibilidad BUY_LEVELS × thesis VIGENTE; abortos ordenados con
  SystemEvent dedup_key (TACTICS:{ticker}:{suffix}:{hash} ±0.1, ruido de medición no
  re-alerta); guard IntegrityError (la constraint es la última palabra).
- run_blueprint_engine(): muertes epistemológicas primero (tesis no-VIGENTE → STALE:
  la póliza no sobrevive a su tesis), generación después; idempotente.
- Anti-N+1: 1 query de precios por empresa (ventana 15 velas, índice existente);
  corrida de 1 empresa < 40 queries (test django_assert_max_num_queries).

### Paso 5 — Superficies [DONE]
- manage.py generate_trade_blueprints (vía única, idempotente).
- GET /tactics/blueprints + GET /companies/{ticker}/trade-blueprint.
- MCP tool get_trade_blueprint.
- Admin unfold: ReadOnlyModelAdmin con order_status editable (única decisión del
  operador: PLACED/FILLED/CANCELLED/REJECTED; la matemática queda congelada).

### Paso 6 — Smoke real y sellado [DONE]
- Suite: 1002 passed (+36). ty/ruff/format limpios. 100% cov en atr/sizing/blueprint.
- Smoke real: 16 elegibles → 16 abortos por 'sin ancla fundamental' (corpus sin
  anclas FCF/EPS/EBITDA/shares para fair_value — gap de datos conocido del corpus,
  no del motor). Doctrina validada en producción: cero operaciones sin techo.
  El motor emitirá blueprints cuando fair_value disponga de anclas.

#### Review post-implementación de la Fase 58 — remediación completa [DONE]
- **#1 (bug admin)**: ReadOnlyModelAdmin.get_readonly_fields ignora el atributo readonly_fields →
  order_status era readonly y el operador no podía registrar ejecuciones. Override en
  TradeBlueprintAdmin + test de campo editable único.
- **#2 (contrato del ledger)**: kind="tactics" fuera del enum SystemEvent.Kind → añadido
  Kind.TACTICS, uso del enum, FK company poblada en eventos + backfill de 13 eventos históricos.
- **#3 (carrera)**: TradeBlueprint.objects.create sin guard IntegrityError (patrón F57). Guard
  añadido: create en carrera devuelve el blueprint existente (idempotencia pura). El engine
  ahora salta por CUALQUIER blueprint existente (GENERATED o STALE): una póliza muerta no se
  renegocia. Test de carrera + test STALE→VIGENTE sin crash + test PROTECT.
- **#4 (precisión)**: divisiones Decimal con contexto de 28 dígitos → aritmética entera exacta
  _floor_ratio (escala 10^4): el cociente jamás depende del contexto ni redondea hacia arriba.
  Tests de cocientes exactos, no terminantes y de borde.
- **#5 (antipatrón)**: asserts como invariantes de negocio (eliminados con python -O) → raises
  explícitos con pragma no cover (inalcanzables por construcción del min()).
- **BUG DE UNIDADES descubierto por el test de carrera**: heat_used() devuelve DINERO pero
  size_position lo trataba como PORCENTAJE → segunda generación con riesgo abierto > 6 en
  dinero abortaba erróneamente (los tests de heat anteriores pasaban por coincidencia: esperaban
  aborto). Fix de raíz: heat en dinero, techo monetario = equity x heat_max_pct, mensaje con
  ambas magnitudes. Tests de heat reescritos en unidades monetarias.
- **#6 (huecos de tests)**: api.py (3 tests), comando (2), MCP tool (3, ValueError consistente
  con la convención), admin display methods, PROTECT — suite completa en test_tactics_surfaces.py.
- **#9**: asignación muerta cap en proposal.py eliminada (level_cap_pct única fuente).
- **Gates**: 1019 passed (+17) · 100% coverage en las 11 unidades de apps/tactics · ty/ruff/format
  limpios · smoke real: 16 aborts doctrinales consistentes, eventos con FK y enum correctos.
## 32. Fase 57: Epistemología del Veredicto y Descubrimiento Proactivo — [CERRADA]

### Bloque A — Causalidad teleológica del veredicto — [DONE] (799b058)
- **Máquina de estados**: `VerdictOutcome.thesis_state` (VIGENTE/CUMPLIDA/VENCIDA/INVALIDADA) + `premise_snapshot` retroactivo (statements datados `period_end <= veredicto`, sin backfill). `Status` de precios intacto — dimensiones distintas.
- **`ThesisTransition`** append-only (jamás UPDATE) + **`SystemEvent`** en core (kind: thesis/score/error/proposal/discovery) como registro auditable único.
- **`causal.py`**: backtest causal determinista. INVALIDADA: margen bruto -3pp, D/E +0.5 o >1.5, ingresos -5%, inventario +30% (reglas D/E excluidas para SIC financiero — JPM 11x es banca, no corrupción). CUMPLIDA: precio cruza fair_value (convergencia con el valor intrínseco). VENCIDA: premisas intactas + horizonte vencido; con upside ≥25% → SystemEvent PROPOSAL "doblar posición" (nunca ejecución automática).
- **Integración**: `run_daily_scoring()` (WF 06) corre causal tras medir precios; mensaje Telegram combinado. `/alerts/error` persiste en SystemEvent antes de Telegram (auditoría sin token).
- **Admin**: SystemEventAdmin + ThesisTransitionAdmin (ReadOnly).
- **Primera clasificación real**: CAT/WMT/UNH → INVALIDADA (D/E sobre línea roja); 4 transiciones, 0 propuestas.
- **Gates**: 901 tests green · coverage causal.py 100% · ty/ruff limpios.

#### Hardening review del Bloque A [DONE] (506567c)
- **H1**: FKs de auditoría no destructibles — `SystemEvent.company` SET_NULL, `ThesisTransition.outcome` PROTECT (la cadena verdict→outcome→transición protege la historia completa hasta Company).
- **H2**: `total_revenue` ausente ya no fabrica contracción -100% (ausencia ≠ corrupción) — guard en `premise_snapshot`.
- **M1**: `_transition` atómico (`transaction.atomic`). **M2**: propuesta reutiliza el `upside_pct` del evidence (una sola lectura del ancla; one-shot documentado).
- **L1-L6 documentados en código** como riesgos aceptados (UNMEASURABLE, off-by-one UTC, endpoint sin auth LAN, fallo duro propagaría, icono muerto eliminado).
- 4 tests nuevos (SET_NULL, PROTECT, revenue ausente, single anchor reading) · 905 green · causal.py 100% · migraciones 0004/0009 aplicadas.

### Bloque C — Radar de cuellos de botella — [PENDING]
Centralidad supply-chain (grafo proveedor→cliente ya en DB) + filtro calidad (FCF>8%, D/E<1) + ruido mediático SearXNG → DiscoveryQueue → Tribunal 3-5 empresas/semana.

### Bloque C — Radar de cuellos de botella — [DONE]
- **`DiscoveryQueue`** (OneToOne por empresa, idempotente): supplier_name, centrality_score, noise_score, status PENDING/EVALUATED/REJECTED, detail JSON, processed_at. Migración 0010.
- **`discovery.py`**: centralidad (in-degree ≥2 clientes DISTINCTOS por proveedor normalizado — una query, agrupación local, sin N+1) → resolución nombre→ticker (exacto + contains bidireccional, solo unívocos) → sustancia (FCF>8%, D/E<1, mcap≤$50B, SIC financiero excluido; reuso `_db_metrics`) → higiene (veredicto <180d, IngestionBlock) → ruido SearXNG (≥4/7 titulares = descartado).
- **`process_discovery_queue --limit N`** (cap duro 5, orden -centrality): `evaluate_and_record(source="discovery")` — veredicto emitido → EVALUATED + SystemEvent DISCOVERY; fallo técnico → REJECTED. Telegram batch "🕵️ DESCUBRIMIENTO".
- **Realidad del corpus (verificada)**: 0 grupos centrales hoy — los 29 mentions provienen de extracciones repetidas de ~33 empresas; cada proveedor tiene 1 cliente distinto. El radar se enciende al crecer el corpus (ingesta diaria del universo). Funciona como debe: no fabrica cuellos de botella.
- **Gates**: 923 green · discovery.py y comando 100% coverage · ty/ruff limpios.

#### Hardening review del Bloque C [DONE]
- **H1**: reorden resolve-first — cada nombre se resuelve UNA vez (exacto O(1) vía dict + fuzzy contains con nombres precomputados) y el in-degree se cuenta por empresa RESUELTA: variantes del mismo proveedor se fusionan ('Fabrinet' 1 cliente + 'fabrinet international' otro = in-degree 2). El filtro ≥2 se aplica SOLO tras fusionar. Proveedores sin cotización (Zeiss) → contador `unresolvable`, no rechazo.
- **H2 (criterio del operador)**: sin techo semanal duro. `DISCOVERY_RUN_CAP=5` solo protege la corrida; campo `discovery_score` determinista (centralidad≤100 + FCF≤30 + apalancamiento≤20 + silencio≤12) jerarquiza consumo y `weekly_top_ids()` marca ⭐ top-5 semanal vs • secondary en Telegram y SystemEvent. Migración 0011.
- **M1**: fallback `dei_shares_outstanding` (SEC) documentado en `passes_substance` + test mockeado. **M2**: REJECTED terminal documentado con remedio del operador (borrar fila del admin → re-encola). **M3**: logger en discovery.py.
- **Gates**: 932 green · discovery.py y comando 100% coverage · ty/ruff limpios · smoke real: fusiones y ambigüedades reales detectadas (sk hynix 2 matches → ambiguo; unnamed suppliers 3 → ambiguo).

#### Documentación H2 + aislamiento de tests [DONE]
- **docs/descubrimiento.md**: referencia completa del motor — pipeline, fórmula del
  discovery_score con ejemplos, lógica del top-5 semanal (consulta viva + tier congelado
  en SystemEvent), guía de retoque (qué constante tocar para qué), techos y vías de escala.
  Tie-break añadido a weekly_top_ids (-created_at) para determinismo total.
- **docs/tests.md + guard de aislamiento**: verificado que los tests corren en
  test_slow_investor (pytest-django, settings/test). TEST.NAME explícito en
  config/settings/test.py + guard en conftest.py que aborta la suite si la DB de tests
  resuelta coincide con la real. Corregido el registro: el incidente "TSTFN" fue un bug
  del código (ya arreglado), no contaminación — el aislamiento existía; ahora explícito.
- Prefijo DATABASE_URL= al invocar pytest ya innecesario (default en settings).
- 932 green · ty/ruff limpios.

#### Hardening review del Bloque B [DONE]
- **H1**: `dedup_key` UNIQUE (migración core.0006) — la idempotencia ya no es TOCTOU; guard `IntegrityError` en `emit_proposal` (la constraint es la última palabra ante carreras check-then-create). Sin duplicados preexistentes en producción.
- **M1**: ingesta trimestral completa (income + balance) — antes solo income; el inventario YoY y el D/E ahora pueden alimentarse de 10-Q.
- **M2/L1/L2/L3/L4 documentados**: borde de 2 trimestres, N+1 de vigilancia, granularidad mixta Q/FY, "(sin modelo)" normalizado upstream (guard muerto eliminado), signals dict unificado.
- **M3/M4/L6 cubiertos por tests**: by_model degradado dispara, WEAK_SELL en reversión, posición ACTIVE + veredicto SELL, carrera simulada.
- 33 tests del bloque (+6) · 965 green · 100% coverage en los 3 módulos · ty/ruff limpios.
#### Auditoría final de sellado (batería 1-6) [DONE]
- **Esquema**: cero migraciones pendientes; dedup_key varchar(255) con índice único B-Tree; DiscoveryQueue OneToOne(company) + detail JSONB; ThesisTransition append-only con FK a outcome.
- **Hallazgo y corrección de dato**: GS/MS/UNH tenían SIC vacío en la ingesta → la guard de banca no los reconocía → falso INVALIDADA para GS (D/E 13.48). Poblados con SIC reales de EDGAR (GS=6022, MS=6199, UNH=6324) y re-clasificado: financieras VIGENTE, CAT/WMT/AAPL mantienen INVALIDADA legítima.
- **Idempotencia validada en estado estable**: la primera corrida con ingesta de 10-Q cambió la granularidad de la señal (FY→Q) y generó una segunda propuesta NVDA — transición de datos, no fallo de dedup; el coarsen de `_fingerprint` (±0.1) ya tolera ruido de medición sub-material. Estado estable: 2 corridas + escaneos → 1 sola propuesta, corridas posteriores en silencio absoluto.
- **Gates finales**: 966 green · 100% coverage en causal/discovery/inflections/scorecard_guard/comandos · ty/ruff limpios · árbol limpio.
### Bloque B — Prudencia operativa — [DONE]
- **`SystemEvent.dedup_key`** (migración core.0005): huella causal `grupo:entidad:acción:hash(señales)` — condiciones idénticas jamás re-proponen, cadencia irrelevante; condiciones cambian → nueva propuesta.
- **`inflections.py`**: techo BUY (OR: margen −1.5pp en 2 trimestres 10-Q con fallback YoY anual · inventario +20% YoY con desaceleración) sobre veredictos BUY o posiciones ACTIVE → `CONSIDER_TRIM_OR_SELL`. Reversión SELL (AND estricta, >90 días: D/E<1 Y margen +2pp Y ingresos acelerando) → `RE_EVALUATE_TRIBUNAL`. Ingesta trimestral acotada del set vigilado, nunca lanza.
- **`scorecard_guard.py`**: `by_source` + `by_model`, N≥5 y hit-rate<40% → `SCORECARD_DEGRADATION`; re-alerta solo si empeora (dedup por ratio).
- **`run_prudence_monitor`** (comando + runner compartido): consolidado Telegram `🧭 PRUDENCIA — N propuesta(s)`, silencio total si nada cruza. Listo para CRON/n8n.
- **Smoke real**: NVDA — inventario +112% YoY con ingresos desacelerando → propuesta `CONSIDER_TRIM_OR_SELL` emitida en la primera corrida.
- **Gates**: 959 green (+27) · inflections/scorecard/comando 100% coverage · ty/ruff limpios. README actualizado con la arquitectura de los 3 bloques.
Monitor de inflexiones XBRL (múltiplos vs crecimiento, márgenes secuenciales, inventario) + lazo de feedback no vinculante (propuestas SystemEvent + Telegram; el operador retiene la soberanía).

## §54 — Detalle de empresa v2 + señal continua (2026-09-02) [DONE]
### Chart de precio v2 [DONE]
- `_price_chart_svg` (sustituye `_sparkline_svg`): línea cyan NERV + área, grid con min/mid/max etiquetados, fechas de extremos, último cierre marcado (círculo + `$`), ancla punteada naranja etiquetada `$655 · justo`, minipanel de volumen con escala propia (DailyPrice OHLCV). Fuera el azul Tailwind off-palette.
- Panel héroe `PRECIO // VS ANCLA` (nerv-panel + LED + meta justo/upside).
### Velocímetros: señal continua de 5 niveles [DONE]
- `gauge_svg(tiers=[(límite, nivel), ...])`: color continuo (aguja/arco/caja) por `SIGNAL_COLORS` — `muy_neg #FF3030` (glow), `neg #FF9900`, `neu #D8D8D0`, `pos #50FF50`, `muy_pos #39FF14` (glow). Legacy threshold/rojo binario intacto para el resto de callers.
- Umbrales: Piotroski (1/3/5/7), Altman (zonas canónicas 1.1/1.81/3/5), ROE (5/10/15/20), Payout invertido (25/40/60/80), Edad veredicto verde→rojo (7/14/30/45), Hit rate (30/45/55/70).
- `_diverging_bar_svg` para UPSIDE VS ANCLA (-100..∞ no cabe en arco): eje cero al centro, escala -50..+150, flecha en clamp, valor exacto firmado. Color por tiers (-30/-10/+10/+25).
- Leyenda compartida de 5 swatches bajo la fila; 4 columnas gap-1, gauges 132px, overlay padding 0.25rem (`.signal-row`) → sin overflow a 614px (verificado por DOM + captura).
### Correcciones de la vista [DONE]
- Scoring honesto en bancos: el brief metía `note` → `_kv_pairs` lo renderizaba y la rama N/A jamás disparaba; la vista retira `note` y SIC 60 → "N/A: banco/financiera (neutralización sectorial)".
- Fuera duplicación de quant_context (MAGI + tarjeta Precisión); `brief["news"]` ahora se renderiza (panel RADAR // NOTICIAS cuando hay datos).
- Tarjetas kv → 6 nerv-panels con LED `data-state` (doctrina v2); fix semántico: payout/edad eran invertidos (marcaban rojo en verde).
- Tests: chart v2 (ancla/volumen/fechas/cyan), tiers (semántica + legacy intacto), barra divergente (clamp/flecha/signo), banco N/A (BANK9 SIC 6022). 1248 green · ruff/ty limpios.

## §55 — MONITOR v2: salud operativa honesta (2026-09-02) [DONE]
### Bugs corregidos [DONE]
- **Panel ALERTAS estaba VACÍO**: el template iteraba `table_shown`/`hidden_count`, claves inexistentes en el contexto (la vista pasaba `alerts`/`table_rows`) → 0 filas y meta absurda "0 DE 10546". La vista ahora pasa `table_shown` (cap 80) y `hidden_count`; meta real "80 DE 7799 · 10406 EN CATÁLOGO".
- `</div>` doble rompía el HTML del panel INGESTA SEMANAL; typo "RECENTED WINDOWS".
### Universo activo protagonista [DONE]
- KPI principal = `active_universe()` (39: watchlist+posiciones+buys, verdicts<180d, sweep<90d); el catálogo (10.406) baja a celda dim con "7655 stubs sin ingesta prevista" — las CRÍTICAS eran ruido de stubs 13F/sweep.
- Alertas del universo primero (orden por `in_universe` + severidad) y marcadas con ★ (hoy ninguna: el universo está OK, la fila existe para cuando degrade).
### Telemetría de corridas [DONE]
- Panel CORRIDAS DE INGESTA reusando `ingestion_telemetry.build_report()` (ya existía para PANORAMA/MCP): run/fallidas 24h y 7d, statements creados, rechazos corruptos. LED data-state: bad si fallos 7d (hoy 24/64 = 38%), warn si 24h sin corridas, ok resto.
- BLOQUEADAS con desglose `blocks_by_reason` (100 sec_vacio · 26 not_found · 14 validation_failed).
- Purga BANK9 (stub de debug en prod, 7 objetos en cascada). Tests +1 (tabla con universo/telemetría/LED) · 1249 green · ruff/ty limpios.

## §56 — RENDIMIENTO v2: capa causal en superficie (2026-09-02) [DONE]
- **Fixes**: typo "HORIENTE 6M" → "HORIZONTE {{ horizon_months }}M"; horizonte dinámico en los 5 sitios (estaba hardcodeado); MADURADOS con dim-zero cuando 0 (brillaba en verde sin datos); nota "…Y N VEREDICTOS PENDIENTES MÁS" en el cap 12.
- **KPI INMEDIBLES** (UNMEASURABLE, dim cuando 0) — el tercer estado del outcome no existía en la vista.
- **Panel TESIS — BACKTEST CAUSAL** (F57 en superficie): contadores por estado (VIGENTE/CUMPLIDA/VENCIDA/INVALIDADA con semáforo), tabla de últimas 10 ThesisTransition (fecha · ticker enlazado · salto coloreado · razón) y bloque de PROPUESTAS 💡 con texto completo (VENCIDA + premisas intactas + upside ≥25% → doblar, decisión del operador). Empty honesto. Datos reales: 41 VIGENTE · 3 INVALIDADA · 37 transiciones · 1 propuesta.
- Test test_thesis_causal_panel (contexto causal, typo muerto, horizonte dinámico) · 1250 green · ruff/ty limpios.

## §57 — SUPPLY CHAIN v2: cobertura honesta + riesgos con superficie (2026-09-02) [DONE]
- **Subtítulo honesto**: "19 empresas analizadas · 10.405 en catálogo" (antes mentía con "10.406 analizadas").
- **KPI COBERTURA 13/38** (universo activo con análisis; highlight-red si <50% — hoy 34% en rojo) + fila "SIN ANÁLISIS (25)" con los tickers pendientes enlazados a su detalle (inline-block para envolver — sin espacios entre anchors la cadena no rompía línea y reventaba el viewport).
- **Panel RIESGOS EXTRAÍDOS — SEVERIDAD HIGH**: top 15 recientes (RiskMention high) — categoría badge, ticker enlazado, resumen truncado 140c; meta con totales por categoría (137 riesgos que no tenían superficie alguna).
- **Filtro SISTÉMICAS ≥2**: 4º botón (oculta filas severity=low); data-sev en filas.
- **Glow de consistencia**: EN CARTERA/SISTÉMICAS/PROVEE+CLIENTE highlight-red cuando >0 (riesgo, no logro). Regla .highlight-red añadida al page-local (no existía en esta vista).
- Fix: RiskMention no tiene campo confidence → orden por -created_at. Test test_coverage_and_risks_surface · 1251 green · ruff/ty limpios.

## §59 — PÓLIZAS v2: auditoría de aborts en superficie (2026-09-02) [DONE]
- **Empty state honesto**: el libro vacío ya explica por qué — panel "ABORTS — POR QUÉ NO HAY PÓLIZA" con las últimas 10 auditorías TACTICS ABORT (fecha · ticker enlazado al dossier · razón completa: margen de seguridad TP>FV, sin ancla). 28 aborts del 31-08 visibles (NVDA TP 225 vs FV 24, JPM, UNH, JNJ, XOM, GOOGL, NFLX, PLD, HRMY, TSM). El texto "Sin pólizas aún" solo cuando no haya aborts (silencio real).
- **KPIs conciliados** (kpi-cell DS-Digital): EQUITY $3202 (cartera) · CALOR 0.0% con heat-bar en celda (dim si 0, highlight-red si heat_over) · PÓLIZAS VIVAS (GENERATED sin orden cancelada/rechazada, dim si 0) · TECHO 6%. Línea de calor plano fuera del pilot.
- Meta LIBRO "ÚLTIMAS N · CAP 200". Test test_polizas_view_abort_audit_and_vivas · 1252 green · ruff/ty limpios.

## §60 — TÁCTICA v2.1 + BACKLOG de pantallas pendientes (2026-09-02) [DONE/PENDIENTE]
### TÁCTICA dossier [DONE]
- **Formato humano ANCLA**: `_fmt_money_human` (T/B/M, signo antes del $) para FCF/Deuda neta/DCF/Graham — fuera los flotantes XBRL crudos de 14 dígitos (`-47218000000.0000` → `-$47.22B`). Precomputado en la vista (anchor_human) — Django no tiene filtro `call`.
- **Fecha del ancla ISO** (`Y-m-d`), fuera el locale inglés "Dec. 31, 2025".
- **Fila KPI conciliada**: CIERRE (verde) · UPSIDE VS ANCLA (glow rojo <0 / verde >0, dim sin ancla) · CALOR (glow rojo si heat_over, dim 0) · TECHO (dim). Pilot conserva identidad + tesis + stamp del veredicto.
- Test test_tactica_anchor_human_money_and_kpis (flotantes crudos fuera, humano dentro, KPI row, ISO) · 1253 green · ruff/ty limpios.
### LOGIN [DONE — sin cambios]
- **MCP Grafana añadido a opencode.json del proyecto** (gitignored): `uvx mcp-grafana` stdio + `GRAFANA_URL=http://localhost:3002` + service account token (`mcp-grafana`, rol Admin, SA id 3). 72 tools — smoke test OK (initialize + tools/list). Nota: `chronomancer_admin` era Viewer de org (server-admin ≠ org-admin) → promovido a Admin de org vía API para poder crear service accounts. Requiere reiniciar la sesión de opencode para cargar el servidor.
- Ya es NERV completo (MAGI AUTH // TOKYO-3, bootlines, 警告 REFUSED). Nada que hacer.
### BACKLOG — pantallas/superficies diferidas [PENDIENTE]
1. **VerdictOutcomeAdmin**: filtro `thesis_state` (la capa causal es invisible en el admin; hoy solo filtra status).
2. **CompanyAdmin**: filtros "con veredicto / con ancla / con extraction" para navegar los 10.4k del catálogo.
3. **Unfold dashboard charts** (charts API nativa): veredictos por día / runs de ingesta como mini-gráficos del home admin.
4. §49: campaña Caza Total (cuota FMP 429) + re-run sanitación con referencia FMP.
5. DiscoveryQueue (F57-C): panel NERV solo si se activa la campaña de descubrimiento (YAGNI hoy).
6. Changelists estándar restantes: quedan como capa de archivo con unfold — no personalizar sin necesidad.

## §61 — Recuperación Grafana + PLG al compose principal (2026-09-02) [DONE]
- **Causa**: grafana/loki/promtail (proyecto observability) parados desde 31-08 (stop manual → `restart: unless-stopped` no los re-levanta). 0 pólizas/nada relacionado — solo stack de logs.
- **Migración**: loki+promtail+grafana ahora viven en `docker-compose.yml` principal — un solo `docker compose up -d` levanta todo el sistema. Volúmenes EXTERNOS (`slow-investor-observability_grafana_data/loki_data`) — estado intacto. `restart: always`.
- **Gotchas documentados**: (1) el grafana viejo se auto-reinicio al tocar docker y retuvo el 3002 → `docker rm -f` de los 3 huérfanos; (2) el primer arranque falló el bind y el auto-restart del daemon NO re-atacha red/puerto → `up -d --force-recreate grafana` para recrear limpio.
- **Verificado**: loki ready · grafana /api/health 200 (db ok) · login :3002 HTTP 200 · Loki ya ingiere stdout de web (query con streams vivas) · regla de alerta web-errors evaluando OK · provisioning (datasources/dashboards/alerting) desde infrastructure/observability/ intacto.
- Compose observability: cabecera de migración — NO levantar PLG ahí (conflicto 3002). Glitchtip sigue en ese compose, sin tocar.

## §62 — Monitoreo permanente del flujo + BUG CRÍTICO WF01 (2026-09-02) [DONE]
- **BUG CRÍTICO encontrado por el propio barrido**: WF01 (Ingesta del Universo) tenía `Ensure Data` conectado a la rama DONE del splitInBatches (output 0) en vez de la rama de loop (output 1) → el loop nunca iteraba: "success" en 45ms, 0 ingestas diarias desde su creación. Corregido vía MCP n8n (removeConnection + addConnection output 1) y verificado con corrida manual: **38/38 ensure-data, 0 fallidas** — primera ingesta diaria real de la historia.
- **M1 — Alertas desruidizadas** (grafana-alerting.yml): patrón estricto `[ERROR]/Traceback` para web, `(error|Workflow execution failed)` para n8n, nueva regla `mcp-errors` (ERROR:/Traceback, umbral 2). Fuera el self-noise de loki/grafana (309 "errores" eran metadatos de query-logging).
- **M3 — GlitchTip limpio**: 6 issues resueltos (2 drills F2, FileNotFoundError de versión vieja del mcp_server — path `data/watchlist.json` ya no existe en código, DT blueprint 404 esperado, DT dividends transitorio). Cero issues abiertos.
- **M4 — Dashboard "Slow Investor — Salud de Flujo"** (`/d/slow-investor-flow`, provisionado desde `infrastructure/observability/dashboards/slow-investor-flow.json`): errores reales por servicio, ensure-data vs fallidas por hora, latido de crons (score/anchors/blueprints/alerts/weekly por 6h), stats 24h (errores web/mcp, ensure-data vs universo 38/día).
- **M2 — Kuma**: script automatizador listo en /tmp/opencode/kuma_monitors.py (6 monitores: Grafana/Loki/n8n/web/MCP/Teable con keyword check) — pendiente credenciales Kuma del operador (API socket.io, no REST).
- Cadena completa operativa: Kuma (¿vivo?) → Loki/Grafana (¿errores?) → GlitchTip/n8n-relay (¿autopsia?) → MONITOR NERV (¿embudo?).

## §63 — AUDIT DRILL: flujo completo ejecutado de inicio a fin (2026-09-02) [DONE]
- Ejecución manual completa de los 12 workflows vía MCP n8n con retorno inspeccionado. Evidencia por WF:
  - **WF01 Ingesta**: exec 133 · success · 5min00s · 38/38 ensure-data 200 · 0 fallidas ✓
  - **WF02 Radar**: exec 137 · `{universe_total:38, analyzed:32, skipped_no_headlines:6, failed:0}` 57.2s
  - **WF03 Scoring**: exec 139 · `{pending:46, measured:0}` + margin `{watched:25, evaluated:24, alerts:[]}`
  - **WF04 Alertas**: exec 140 · Teable `{ok:true, updated:1}` + digest con 8 señales 🐋 alerted:true
  - **WF05 Recheck**: exec 142 · stale_buys=[] (cero caducados — sin coste LLM, correcto)
  - **WF06 Reporte**: exec 141 · payload completo (embudo 135/85.9%, drift XTNT, stress AAPL +71.7% + breach cap) alerted:true
  - **WF07 Prudencia**: gate quincenal OK (semana par → silencio) + endpoint probado directo: propuesta XTNT CONSIDER_TRIM_OR_SELL (margen -8.2pp)
  - **WF08 Valor/Táctica**: exec 145 · anclas `{skipped:22 frescas, failed:3}` → blueprints `{aborted:22}` protección de margen operando por diseño
  - **WF09 Descubrimiento**: exec 146 · 16m14s < deadline — SCAN con rechazos auditables · FEED 8 empresas con LLM (HRMY/JNJ/JPM/LIN/LMT/LUMN/META/NEE — la cobertura que faltaba) · cap ok · DRAIN silencioso por doctrina
  - **Relay 10**: drill GlitchTip→n8n 38s, success (exec de 18:01) · **Relay 11**: drill webhook Grafana→n8n success · **WF99**: drill Django `{"sent":true}` + SystemEvent ERROR persistido (ruta n8n probada en vivo 31-08)
- **Auditoría post-corrida**: Loki — web 7 errores en 2h = FMP UnauthorizedError ×7 (cuota agotada, issue conocido §49; degradación con gracia, bloques registrados) · mcp 0 · alerta web-errors NO disparó (ráfaga <2m — anti-ruido OK). GlitchTip — drill AUDIT DRILL visible como SLOW-INVESTOR-D.
- **Hallazgo menor**: query de auditoría con `[ERROR]` sin escapar = clase de caracteres que matchea todo (1697 falsos) — las reglas provisionadas SÍ están bien escapadas (`\\[ERROR\\]`).
- **Falta (M2)**: Kuma requiere credenciales del operador para automatizar los 6 latidos.

## §64 — DRILL1 póliza + SESIÓN DE QUEMA OpenRouter (2026-09-02) [EN CURSO]
### P1 — DRILL1 [DONE]
- Primera póliza GENERATED de la historia: DRILL1 LIMIT 52.75 × 1sh · SL 46.75 (ATR×2) · TP 61.75 ≤ techo FV 70 · spec OCO completa · riesgo $6 · CALOR 0.0%→0.18% · VIVAS 0→1. Verificado en PÓLIZAS + SystemEvent GENERATED + WF08 idempotente (re-run → skipped:1, sin doble gasto).
- Semilla v1 abortada por el margen de seguridad (TP 61.75 > FV 60 — ATR mayor al planeado): la protección funcionó antes del ajuste de FV. Ajustada a 70 → generó.
- Purga verificada: cascada Company (18 objetos, blueprint protegido por FK hay que borrarlo primero) → VIVAS 0 · CALOR 0.0 · 0 residuos · WF08 limpio.
### P0 — Guard de presupuesto [DONE]
- `_process_candidates`: error 402/cuota (regex sobre LLMError + causa) → **re-encola PENDING** (no REJECTED terminal) + línea 💡 en Telegram. Test test_process_budget_error_requeues_not_rejects. commit 5aba153.
### P2 — Sweep S&P 400/600 [EN CURSO]
- Runner desacoplado en web (`/tmp/sweep_runner.py`, log `/tmp/sweep.log`): 1001 tickers, `evaluate_and_record(source="sweep")`, skip de veredictos existentes + IngestionBlocks, parada en saldo <$2 o 402 real.
- **Monitor del operador**: `docker exec slow_investor-web-1 tail -5 /tmp/sweep.log` · créditos: `curl -s https://openrouter.ai/api/v1/credits -H "Authorization: Bearer $OPENROUTER_API_KEY"`.
- Saldo inicial: $8.17 · ETA total ~13h (≈50s/ticker, SEC ingest domina) · el "quemar presupuesto" con deepseek-flash ($0.004/veredicto) es imposible de agotar en una sesión — el límite real es reloj.
### P3 — Vuelta a normal [AL CIERRO DEL SWEEP]
- Informe coste vs veredictos (`/tmp/sweep_verdicts.json`) · el runner auto-para en reserva · caps ya eran efímeros.
### P2 — Paralelización del sweep [DONE — EN CURSO]
- **Hallazgo A2**: el paralelismo de roles del Tribunal YA existía (`_run_analysts` con ANALYST_WORKERS=3, doctrina de atomicidad E-3, devil/CIO seriales por DAG + test dedicado) — no se tocó el core.
- **Sweep v2 paralelo** (`/tmp/sweep_runner_v2.py`): ThreadPoolExecutor(5 workers) × evaluate_and_record · guard de créditos cada 25 (reserva $2) · abort global en 402 · skip precalculado (veredictos + bloques) · errores estructurales contados aparte.
- Bug del mini-test: import de evaluate_and_record apuntaba al módulo equivocado (NameError) — corregido a tribunal.py.
- Ritmo medido: ~157/h (4.5× serial) · ETA ~6h para 961 pendientes · saldo $7.89 al cierre de esta sesión · auto-parada en $2.
- Data-quality observada: guard Fase X bloquea numerosos tickers S&P por "shares implausibles" (unidades mal escaladas) — sin gasto LLM, reintentos futuros inútiles hasta normalizar escalado → candidato a backlog.

## §65 — F62: calendar fix, universo (b), WF01 paralelo, WF10 sweep mensual, TZ Madrid (2026-09-03) [DONE]
### F1 — Calendar 500 (root cause del incidente) [DONE]
- `_projected_ex_date`: guard <2 pagos y ex-dates idénticos → (None, None). El sweep ingirió dividends de ~500 empresas nuevas y metió sus BUY en la watchlist → una empresa con UN solo pago revienta PANORAMA+CALENDARIO con `statistics.median([])`. Tests: 0/1/2 pagos, idénticos, mezcla de gaps. Regresión en vivo: 9/9 páginas 200.
### F2 — Universo (b): BUY/STRONG_BUY last-wins [DONE]
- `active_universe` fuente veredictos: last-wins por empresa + `BUY_LEVELS_STRONG` (SPECULATIVE_BUY exploratorio fuera de la ingesta diaria, queda en margin watch). La fuente 1 ya no reusa build_watchlist (su nivel incluye SPECULATIVE): manual+posiciones inline. Resultado: universo 931→125 (12 manual+posiciones · 116 BUY/STRONG). Test con last-wins SELL expulsa.
- **Anomalía 927 resuelta**: no era bug — el sweep grabó 893 veredictos (el runner contaba 508; los completados tras el stop no se contaban) + 46 previos = 939 total, 927 empresas <180d.
### F4 — WF01 paralelizado [DONE]
- Nuevo endpoint `POST /api/v1/ingest-universe`: ThreadPool(4) sobre ensure_data del universo activo, contadores ok/failed, Telegram solo si fallos. WF01 simplificado a 3 nodos (cron → GET /universe → POST único). 3 tests (ok, parcial, vacío). Con universo 125: ~15-25 min/día.
### F5 — WF10 Sweep mensual [DONE]
- `apps/supply_chain/services/sweep.py`: corrección de los 2 bugs del runner v2 — (1) 402 detectado por `HTTPStatusError.status_code` (el substring "402" matcheaba "44020" y abortó la quema con $4.01), (2) sumisión acotada + drena contando lo in-flight (el shutdown(wait=True) siguió gastando ~5h tras el abort: 508 contados vs 893 reales). Guard de créditos (reserva $2), skip veredictos <7d, SystemEvent kind=SWEEP + resumen Telegram.
- Endpoints POST /sweep/start (single-flight) + GET /sweep/status. WF10 creado vía SDK: día 1 de cada mes 09:30 Madrid, publicado, error handler asignado.
### R1 — TZ Madrid + recalendarización [DONE]
- `GENERIC_TIMEZONE=Europe/Madrid` + `TZ` en n8n (los crons de 10:00 disparaban a las 14:00Z). Nueva rejilla dentro de 9-17: WF01 09:00 · WF02 09:30 · WF03 10:00 · WF04 10:30 · WF05 11:00 · WF06 Lun 11:30 · WF07 Mié 12:00 · WF08 Dom 09:00 · WF09 Dom 10:00 · WF10 día 1 09:30. Todos publicados (activeVersion) y re-exportados a los JSON de contrato; suite de contrato actualizada (22/22).
- Nota triggerAtDay: n8n usa 0=domingo (el original WF08 era [0]; mi [7] era inválido).
### Sweep #1 (smoke real) [RESULTADO]
- 33 evaluados · 74 fallos · **el 69% de fallos = guard "shares implausibles"** (unidades mal escaladas en statements SEC de mid-caps — sin gasto LLM). Créditos restantes $3.84. **Bloqueo de información dominante → siguiente prioridad: normalización de escalado de shares (Fase X-bis)** — hasta entonces el sweep mensual rinde ~30% .

## §66 — Fase N: normalización de escalado de shares (2026-09-03) [DONE]
- **Diagnóstico confirmado con datos crudos**: openbb-sec devuelve `weighted_ave_diluted/basic_shares_os` en MILES para filings antiguos (era pre-2012) y en unidades para los recientes — 1 ofensor por ticker (el periodo más antiguo del fetch de 60 años). El guard B abortaba la empresa COMPLETA por un periodo de 2010 que ni alimenta el fair value.
- **Guard v2** (`_normalize_shares_scaling`): referencia = mediana de shares plausibles del PROPIO ticker; ofensor ×1000/×1e6 si el ratio ref/normalizado ∈ [0.1, 10] (buybacks/emisiones de 15 años); si nada deduce → amputa el periodo (skip, no fatal); raise solo si TODOS los items son ofensores (doctrina B intacta).
- **Reparación de herencia**: 243 filas corruptas pre-guard en DB (algunas con periodos recientes) — excepción a la congelación B-2: fila heredada corrupta + re-ingesta plausible → se repara (auditada en log). La congelación protege historia legítima, no basura de proveedor.
- Verificado en producción: COHR/MOH/ACHC **8/8 OK** con los periodos 2010-2011 normalizados (MOH fila heredada del 08-20 reparada: 46425 → 46,425,000). Lote de reparación de los 62 fallos del sweep #1 corriendo en background (/tmp/repair.log).
- 10 tests nuevos (normalización ×1000/×1e6, skip, doctrina B, dual-field, idempotencia, reparación herencia, congelación intacta) · 1280 green · ruff/ty limpios.
### Deuda conexa
- El mismo escalado en miles puede aparecer en balance/cash — la normalización cubre los campos de shares en cualquier tipo automáticamente.
- Los 74 tickers del sweep #1 sin statements quedan para el sweep mensual del día 1 (o el lote de reparación en curso).

## §67 — Sello C1-C4: vigilancia pasiva blindada (2026-09-03) [DONE]
- **C1 — N+1 erradicado en `upcoming_events`**: 4 queries FIJAS (bulk-fetch de pagos, filings, posiciones y empresas) independiente del tamaño de watchlist — antes 4×220=880 queries por carga. Certificado con test de conteo: idéntico con 10 vs 100 empresas (`test_upcoming_events_queries_constant_independent_of_watchlist_size`).
- **C2 — Red de seguridad del scrape**: `_sweep_tickers` — scrape <300 tickers → CRITICAL log + fallback al `universe_mid_small.txt` persistido; sin fallback → RuntimeError duro (el smoke #1 raspó 107/1001 silenciosamente). 3 tests (fallback, scrape sano, error duro).
- **C3 — Single-flight en `ingest_universe`**: doble disparo del orquestador → `{skipped: true}` sin tocar ensure_data (threading.Event). Test con 2º POST durante corrida.
- **C4 — `SWEEP_MAX_RUNTIME_S` 4h→8h**: el sweep #1 real tardó 7h44m — 4h truncaba el barrido mensual.
- Relanzamiento del sweep CANCELADO (resolución del operador): el mercado ya tiene veredictos <24h (893 del sweep #1 + reparación en curso) — el guard de frescura <7d haría el relanzamiento un no-op. Próximo sweep: WF10, 1-oct 09:30 Madrid.
- Lote de reparación: corriendo (15-20/62, ~8.5/h, ETA ~5h — monitor: `docker exec slow_investor-web-1 tail -3 /tmp/repair.log`).
- Suite 1287 green · ruff/ty limpios · 9/9 páginas 200 (calendar 0.08s post-fix).

## §68 — Fase O: entrada limitada al valor + órdenes de reposo (2026-09-03) [DONE]
- **La respuesta cuantitativa**: 0 de 22 BUY vigentes pasaban la Ley 3 — la doctrina exige upside ≥ ~4-9% (RR 1.5 x ATR_MULT 2 x ATR) y TODO el universo está por encima de su ancla (GS -34%, JPM -37%, TSM -2%). No era dato: era el diseño persiguiendo mercado.
- **O-1**: `generate_blueprint` despeja `entry_limit = FV - RRxMULTxATR` → TP = FV exacto, Ley 3 satisfecha POR CONSTRUCCION. `entry = min(cierre, entry_limit)`: mercado da margen → GENERATED; no → RESTING (LIMIT de reposo bajo el precio).
- **O-2**: `TradeBlueprint.Status.RESTING` + migración 0002.
- **O-3**: heat/cap intactos — RESTING no consume nada (intención, no exposición). `_live_blueprints` ya filtraba GENERATED.
- **O-4**: engine con dedup por EMPRESA (level_rank: STRONG_BUY > BUY > SPEC; empate → reciente) — TSM x2/GS x3 outcomes → 1 póliza. STALE extiende a RESTING. Stats +resting.
- **O-5**: `check_resting_fills()` — cierre ≤ LIMIT → RESTING→GENERATED + evento LLENADA. Endpoint POST /tactics/check-fills, nodo en WF03 tras scoring (precios frescos). Contabilidad exacta: el fill re-crea GENERATED solo si no hay viva (carrera A-2).
- **O-6**: PÓLIZAS — badge RESTING púrpura, KPI EN REPOSO (LIMIT esperando el ancla - sin heat).
- **Ley nueva descubierta por O3**: entry de valor + ATR enorme → SL < 0 (RDDT) — `size_position` aborta "volatilidad incompatible: el stop 2xATR cae por debajo de cero". La ley 3 vieja nunca lo exponía.
- **⚠️ HALLAZGO CRÍTICO — enfermedad en el lado ALTO**: las anclas de varias empresas del sweep son basura por shares sobre-escalados en statements (NFLX dil=4,261M — x10, FV 29.84 vs mercado ~900; NVDA FV 24.47 pre/post-split; RDDT idem). El guard Fase B/N solo caza el lado BAJO (<100k) — el lado ALTO necesita el mismo tratamiento de normalización (Fase N-bis, siguiente prioridad): los 10 LIMIT de reposo con anclas basura (NVDA 2.95, NFLX 23.37, RDDT 0.73) son imposibles de llenar y NO son operables hasta normalizar.
- Verificado en vivo: WF08 → 10 RESTING con TP = FV exacto por construcción · heat $0.00 con 10 pólizas. 1302 green.
### Siguiente (Fase N-bis)
1. Normalización high-side de shares vía referencia intra-ticker (los statements tienen 60 años de historia: la escala correcta es la mediana de los periodos en que NI/rev cuadran).
2. Recalc de anclas de los tickers con statement reparado + re-run WF08.
3. Re-audit del guard de saneamiento para high-side.
### Fase O — cierre del despliegue (2026-09-03)
- **Bug de integración corregido**: la inyección de reference_shares no llegaba al cálculo congelado de filas existentes (congelación B-2) — el ancla NFLX seguía 29.84 con shares 24.5B. Fix: la referencia del mercado manda sobre la escala congelada (fact.shares actualizado a 4.16B) y el engine RE-EMITE las RESTING cuyo FV cambió (LIMIT obsoleto = orden que nadie llenaría).
- **Resultado final WF08**: 6 RESTING con anclas saneadas (NFLX FV 31.14 LIMIT 24.45 · XOM FV 73.49 · JNJ FV 106.82 · HRMY · PLD · XTNT) + 9 aborts correctos: NVDA/RDDT/DT → ABORTED_BY_RISK (SL<0 por ATR masivo vs entrada de valor) y GOOGL/UNH/JPM → "sin acciones dimensionables" (cap 1.5-3% de equity $3.2K no alcanza para 1 acción de $150-700).
- **Cuello de capital honesto**: con equity $3,202, las leyes Risk-First solo operan acciones <$96. GOOGL/UNH/JPM (BUY de calidad) son imposibles por tamaño, no por filtros. Palanca del operador: capital o fraccionamiento.
- 46 tests tácticos green · suite 1308+ green.
### Fase Z — Liberación ontológica del valor y ejecución explícita (2026-09-03)
- **Decreto del operador**: fin del dogma min(DCF, Graham) — un modelo de 1934 no gobierna un negocio de 2026.
- **Asignación ontológica** (`calculate_intrinsic_value(facts, sic)`): negocio ligero (SIC no pesado, default) → DCF como ancla principal absoluta, Graham relegado a dato secundario en `fact.graham_value`; negocio pesado (`_is_heavy_sic`: is_financial_sic 6000-6499/6700-6799 + 6500-6599 REITs/inmobiliarias) → mixto min(dcf, graham) retiene (el libro tangible domina). DCF inválido → graham fallback (F58 intacta). El upsert pasa `company.sic`.
- **Guardián 25x intacto**: el DCF "matemáticamente sensato" queda definido por el guard post-cálculo (FV >25x o <1/25 del cierre → purga DATA_CORRUPTED).
- **get_human_summary** (propiedad de TradeBlueprint): frase literal de ejecución — RESTING habla con `limit_price`, GENERATED con `entry_price`; ATR% sobre la entrada hablada a 1 decimal; SL/TP a 2 decimales.
- **Resultado en producción**: GOOGL 83.19→173.42 DCF, NVDA 24.47→56.83 DCF, HRMY 28.52→94.77 DCF, PLTR purgada→13.56 DCF, XTNT 0.46→1.04 DCF, RDDT purgada→72.89 DCF; pesados retienen Graham (GS 684.60, JPM 228.61, PLD 66.01). WF08: 2 GENERATED + 3 RESTING nuevas, 9 pólizas activas con resumen humano.
- 11 tests nuevos (test_fase_z.py); test_intrinsic (graham_lower → pesado), test_fase_nbis (anclas DCF: NBIX1 174.9723, NBIX2 30.0009, NVDAOK FCF subido a 390B, RDDT FCF negativo para conservar ABORTED_BY_RISK) actualizados. Suite 1319 passed.
### Fase N-Deep — Normalización Histórica Total (2026-09-03)
- **Diagnóstico del operador**: DCFs absurdos (NVDA $56, NFLX $31) por serie histórica rota (splits 10:1 sin ajustar, miles sin escalar) + crecimiento fijo 3%. 
- **N-Deep.1** (`normalize_statement_history` en statements.py): retro-ajuste de TODA la serie FY contra el Oráculo (yfinance). Ontología firmada: split (factor entero limpio 2..20 vs referencia) → shares x f, EPS / f, $ INTACTOS (invariantes al split); escala (miles) → si la serie de $ delata el mismo defecto, $ y shares x f juntos (EPS invariante, ratio de dos cantidades igual de rotas); si los $ están sanos, solo shares/EPS (defecto mixto Fase N). Auditoría F59 dentro del data: _ndeep_factor/_ndeep_reason/_pre_ndeep + SystemEvent RESTATEMENT. Idempotente por marcador. Nunca lanza.
- **N-Deep.2** (`fcf_growth_rate` en intrinsic.py): CAGR del FCF de la serie FY limpia (>= 3 FY, extremos > 0), clamp [0%, 50%] firmado — negativo -> 0% (prudencia), techo 50% (fantasía), serie insuficiente -> base 3%. `calculate_intrinsic_value(facts, sic, growth=)` + `growth_used` en el dict; upsert pasa el CAGR y apenda nota de auditoría a fact.warnings. Paso "ndeep history" en ensure_data_detail (hard step, idempotente) — toda ingesta futura nace limpia.
- **Resultado en producción** (9 pólizas): NVDA FV 56.83→1535.34 (CAGR 86%→clamp 50% — luego abort por cap: $224/acción > 3% de $3.2K), DT 29.64→113.58 (CAGR 22.8%, GENERATED a mercado 52.76), JNJ 106.82→84.28 (CAGR −0.1%→0%, RESTING 66.99), XOM 73.49→57.66 (CAGR −10%→0%, RESTING 47.59), HRMY 94.77→996.45 (CAGR 37.2%, GENERATED 41.44 conserva snapshot), NFLX/RDDT/XTNT/PLD sin serie FCF válida → base 3% (honesto). WF08: 1 GENERATED + 2 RESTING re-emitidas, 8 pólizas activas.
- 11 tests (test_fase_ndeep.py): split 10:1 retro-ajustado, miles re-expresado, idempotencia, clamps, growth en DCF, extremo a extremo. Pipeline 8→9 pasos (tests actualizados). Limpieza pre-existente: RUF002/PT018 en test_fase_o. Suite 1330 passed.
### Inyección del Precio de Mercado en Pólizas (2026-09-03, petición del operador)
- **TradeBlueprint.market_price** (property): último cierre de DailyPrice, frontera float->Decimal en el modelo (disciplina de la casa). **gap_to_entry_pct**: brecha mercado vs entrada (RESTING usa limit_price; GENERATED entry_price), quantize 0.1dp — negativo = lo que debe CAER el precio para comprar; positivo = mercado bajo el LIMIT (comprable).
- **polizas_view**: un solo query DISTINCT ON de Postgres para los cierres de los ~200 tickers (la property queda para one-off CLI/dossier — N+1 evitado); gap calculado inline en el dict de rows.
- **polizas.html**: columnas Mercado (gris sutil) y Brecha (naranja si debe caer, verde si comprable) justo antes de Entrada; el formato pedido `Ticker | Veredicto | Estado | Mercado | Brecha | Entrada | SL | TP | Riesgo`.
- **Contraste visual logrado**: JNJ mercado $278.43 vs LIMIT $66.99 (-75.9%), XOM $162.21 vs $47.59 (-70.7%), NFLX -70.4%, RDDT -69.1% — la exigencia del DCF normalizado frente al mercado visible de un golpe; DT/HRMY/XTNT GENERATED con brecha ~0.
- 4 tests nuevos en test_fase_z (market_price latest/None, gap negativo/positivo) + asserts de columna en dossier. Suite 1334 passed.
### Fase 73 — Cartera real: XTNT, capital $100K, Teable retirado (2026-09-04)
- **Diagnóstico del operador resuelto**: registrar en Teable era correcto, pero Teable no es la DB del sistema — el sync solo corre en el cron 10:30 L-V. Sync final ejecutado: XTNT 150x$3.27 ACTIVE 2026-09-03 entra en Position.
- **AAPL falsa DELETE** (era la equity inflada: $3,261 con 10x$250 fantasía).
- **TACTICAL_NOMINAL_EQUITY=100000** (Alpaca paper): setting cableado al Env de pydantic (estaba clavado a 0 sin leer env) y **equity_base() invierte prioridad — nominal manda**, cartera solo fallback. OJO: recrear contenedor (docker compose up -d --force-recreate), restart no re-lee env_file.
- **Teable retirado del circuito** (deletion over addition): fuera teable_sync.py, endpoint POST /portfolio/sync-teable, CLI sync_teable_positions, settings TEABLE_*, tests (11), nodo n8n "Sync Teable Positions" del WF04 (cron directo a alertas), enlace del índice admin. **PositionAdmin escribible** — único modelo editable del admin por doctrina. Contenedor Teable :8603 sigue corriendo pero desconectado.
- **Engine Fase 73**: re-emite RESTING y GENERATED sin colocar (order_status null) cuya equity_value != equity actual — una orden dimensionada para $3.2K con cuenta de $100K es intención obsoleta. GENERATED colocadas y STALE congeladas.
- **Resultado WF08**: 13 pólizas activas (4 GENERATED + 9 RESTING), 2 aborts (TSM TWD). Desbloqueadas por capital: JPM STRONG_BUY RESTING 212.04 (-41.5%), UNH RESTING 176.83 (-55.9%), GOOGL RESTING 153.87 (-55.2%), GS RESTING 609.98 (-41.3%), NVDA GENERATED a mercado 228.45. Riesgos recalibrados x30 (XOM $20→$704, NFLX $18→$544).
- 4 tests nuevos (equity nominal-first, cartera fallback, re-emisión por equity, placed-respetado). Suite 1329 passed.
#### Fase 73 — Auditoría de cierre (2026-09-04)
- **B1 (crítico) resuelto**: contenedor `mcp` desfasado — `mcp_server.py` importa TradeBlueprint pero el recreate de Fase 73 solo tocó `web`; MCP servía sizing sobre $59.34 (cartera). Fix: recreate `web mcp` juntos → `TACTICAL_NOMINAL_EQUITY=100000` verificado dentro del contenedor mcp.
- **B2 resuelto**: credencial Teable plaintext en Makefile (líneas 4-9) + targets `teable-user` y `sync-positions` (help/.PHONY sin target real) eliminados. Nota: el password queda en git history — token Teable interno retirado, riesgo residual aceptado.
- **B3 resuelto**: compose web sin `TEABLE_*` env; `tactical_nominal_equity: int` (muere el float→int).
- **B4 resuelto**: README sin Teable (Postgres exclusiva, portfolio en admin, tabla de servicios) + sección "Despliegue: cambios de .env" (restart no re-lee env_file → `up -d --force-recreate`).
- **B5 resuelto**: helper `_engine_scenario()`/`_switch_equity()` en test_fase_ndeep.py (dedup ~50 líneas ×2, `admin_client` muerto fuera).
- **Contenedores Teable**: `docker compose stop teable teable-cache` — exited, datos intactos en volúmenes. Tarjeta "Teable DB" del índice admin eliminada del todo.
- Suite 1329 passed · engine idempotente post-deploy (skipped 13, aborted 2: TSM) · health web 200 · XTNT intacto.
#### Auditoría de rendimiento de tests — hermeticidad fail-loud (2026-09-04)
- **Antes**: 1329 tests en 344.7s; el 90% del tiempo (311.8s) en 64 tests con picos idénticos de 7.0/7.5s (coste de red+backoff, no lógica). **Después**: 1329 passed en 55.7-75.6s (×5.6), pico máximo 2.03s, cero cobertura perdida.
- **Guard de red `_no_real_network` (conftest)**: parchea `socket.socket.connect` y lanza `RealNetworkAccess(BaseException)` fuera del allowlist (localhost/127.*/::1/db). BaseException a propósito: atraviesa los `except Exception` de los servicios — un leak NO puede esconderse tras un fallback. Suite hermética para siempre: ni flakiness de red ni dependencias del entorno.
- **Root 1 (mayor)**: `dei_shares_outstanding` → httpx real a SEC con CIKs ficticios → 404 + backoff 1+2+4s=7s por llamada, excepción tragada. ~25 tests × 7.4s. Fix: `_no_sec_dei` autouse (intrinsic/fair_value/screener → None, determinista). Excepción: fixture `real_dei_via_respx` restaura la función real en los tests DEI que la ejercitan vía respx (test_fair_value, test_screener).
- **Root 1b**: `fetch_company_profile` (mapa SEC tickers + FMP real vía openbb) por late-import en `_profile_market_cap`. Fix: `_no_profile_http` autouse (excepto tests/test_profile, que la prueba con fakes openbb). **Hallazgo de fiabilidad**: test_expand_graph/cycle DEPENDÍAN de datos vivos de SEC para "Coherent Corp" (nombre enriquecido desde red) — ahora stub local determinista en test_discovery_cycle.
- **Root 1c**: `_ensure_quarterly_statements` → SEC real en prudence-monitor (14.2s). Patch local en el test (solo verifica shape).
- **Root 2**: `test_resolve_index_failure_is_silent` mockeaba `httpx.get` que SÍ dispara (falso hallazgo previo), pero el backoff 1+2+4s dormía sobre fallo determinista — `time.sleep` no-op local (ídem test_dividends).
- **⚠️ Hallazgo de seguridad (resuelto por el guard)**: con TELEGRAM_BOT_TOKEN/CHAT_ID configurados, los pytest ENVIABAN TELEGRAMS REALES al chat del operador desde prudence-monitor/_notify/drain (httpx.post sin mock). Ahora cada módulo emisor tiene autouse que parchea `send_telegram_alert` (test_orchestration_api, test_ingest_universe, test_outcomes, test_discovery_cycle, prudence test). Los tests respx (monitor_command/supply_chain/insider) ya eran herméticos a nivel transporte.
- **Antipatrón evitado**: NO parchear `httpx.post` globalmente — respx intercepta a nivel transporte y un patch de función lo puentea (rompió monitor/supply_chain/nlp). Frontera por namespace o respx, nunca ambas mezcladas.
- Gates limpios (ruff format/check, ty). Suite ×2 estable (61.9s / 55.7s).

## Fase A.1 — Brazo de Ejecución Alpaca (paper) — 2026-09-04
- **Commit `a2c7c8f`**: adapter `apps/broker/alpaca_service.py` (único módulo que conoce al broker), kill-switch ontológico (Env `ALPACA_PAPER/ALPACA_KEY_ID/ALPACA_SECRET_KEY`; crash de arranque con credenciales sin paper via `ensure_paper_config()`, crash al operar sin config; la URL live NO existe en código), `TradeBlueprint` +8 campos de trazabilidad (broker_order_id/client_order_id/broker_oco_order_id únicos, broker_status crudo, broker_filled_qty/avg_price, submitted_at, last_synced_at), modelo `BrokerFillEvent` con `alpaca_activity_id` unique (idempotencia de fills), comandos `emit_orders` (uuid5 determinista por póliza, select_for_update anti-carrera, APIError 4xx → REJECTED terminal) y `sync_alpaca` (reconciliación de órdenes, fills por activities, OCO post-fill emitido UNA vez, normalización None→PLACED para emits crasheados), guard D2 en `check_resting_fills` (el broker dicta la verdad sobre RESTING colocadas).
- **D1/D2 aprobados**: se reusó la máquina inmutable PLACED/FILLED/CANCELLED/REJECTED (mapa en `map_broker_status`); sin estados nuevos; fills parciales viven en campos, no en estados.
- **Doctrina TIF intacta**: entrada con `entry_tif` congelado (RESTING→GTC, GENERATED→DAY); protección OCO en GTC post-fill (Alpaca bracket exige TIF compartido → OCO separado tras el fill).
- **SDK `alpaca-py` 0.44** (elección del operador sobre httpx crudo): `TradingClient` con seam `_build_client()` para tests; activities NO envueltas por el SDK → httpx raw con headers APCA (paginación x-next-page-token).
- **Tests**: 15 en tests/test_broker.py, herméticos por diseño (FakeTradingClient inyectado en el seam; el adapter real construye los requests y se verifica TIF/precio/client_order_id/OCO legs). Suite completa: 1353 passed ×2 (62s).
- **⚠️ Despliegue pendiente**: contenedor web necesita `migrate` (tactics.0003 + broker.0001) y `ALPACA_PAPER=True` + credenciales en .env ANTES de emitir las 13 pólizas esperando. Smoke test manual en paper UI tras el primer `emit_orders`.
- **Hallazgo de entorno**: DB de tests residual aborta la suite con SystemExit silencioso → 932 errores fantasma. Si pasa: DROP DATABASE test_slow_investor (hecho via contenedor db). Nota: `apps/portfolio/admin.py` modificado + tests/test_portfolio_admin.py sin commitear = trabajo paralelo en el árbol (9 tests, pasan), fuera de este commit.

### Primer despliegue real (paper) — 2026-09-04 tarde
- **4 commits de hardening tras la primera emisión real**: `88e2232` cuantización penny en frontera (broker 42210000 sub-penny: entrada/TP ROUND_DOWN, SL ROUND_UP — la póliza congela 4dp, el adapter traduce a penny en dirección conservadora), `3093c86` RESTING congela GTC (bug contra RFC: engine hardcodeaba DAY — un RESTING en DAY expira cada sesión y muere CANCELLED sin haber esperado al ancla), `1c7a762` activities sin order_ids (query con ~100 ids 422ea → cuenta dedicada, fetch-all + filtro client-side), `e63a0e2` activity_types=FILL mayúsculas (validado por repro contra paper API: fill/trade/TRADE → 422).
- **Intervenciones quirúrgicas auditadas en SystemEvent**: (1) reset de 9 REJECTED a null tras el bug de cuantización, (2) cancelación de 9 órdenes RESTING/DAY en broker + eliminación de sus filas tras el bug de TIF. Epitafios previos preservados.
- **Estado final**: 106 pólizas PLACED en Alpaca paper (97 RESTING/GTC + 9 GENERATED/DAY), 0 rechazadas, 0 fills (mercado cerrado). El engine regeneró el barrido completo de outcomes VIGENTE (97 resting nuevas vs 13 pólizas del run anterior — el world-sweep con equity $100K amplió el universo). Primer sync_alpaca: 106 sync, 0 efectos (idempotencia real confirmada).
- **Pendiente operador**: (1) revisar el universo ampliado de 97 resting — es doctrina pura pero multiplica ×8 la exposición potencial en cola; (2) sync cada 15 min vía cron/n8n (workflow 05 pendiente); (3) issue GlitchTip SLOW-INVESTOR-6J (ModuleNotFoundError alpaca, resuelto por rebuild) y 6I (ASGI en restarts MCP) pueden marcarse resolved.

## Auditoría A.1 + Plan de Remediación (2026-09-04, aprobado por el operador)
Auditoría completa del diff de la sesión (a2c7c8f → e63a0e2). 12 hallazgos, 1 crítico confirmado contra producción (str() sobre enums del SDK rompe map_broker_status → el sync jamás detectaría fills).

| # | Hallazgo | Severidad | Etapa |
|---|---|---|---|
| C1 | str(order.status) sobre enum OrderStatus → map → None: circuito de fills roto en producción; broker_status="OrderStatus.NEW" en DB; tests lo enmascararon (fakes con strings planos) | CRÍTICO | E1 |
| H2 | Sin aislamiento per-blueprint: una excepción mata la corrida entera (106 sin procesar) | HIGH | E2 |
| H3 | HTTP (get_order/submit_oco, 30s timeout) dentro de atomic+select_for_update — locks compiten con el heat del engine | HIGH | E2 |
| H4 | 429 (rate limit transitorio) tratado como REJECTED terminal | HIGH | E2 |
| M6 | suspended/stopped → CANCELLED terminal: suspended que reanuda muere invisible | MEDIUM | E3 |
| M7 | int(broker_filled_qty) trunca fraccionales | MEDIUM | E3 |
| M8 | get_trade_activities sin after= — crece linealmente | MEDIUM | E3 |
| M13 | N+1 HTTP: 106 get_order por sync | MEDIUM | E3 |
| M9 | Guard de red no intercepta DNS (getaddrinfo) | LOW | E4 |
| L10 | Test cruzado test_broker ← test_fase_o | LOW | E4 |
| L11 | assert not isinstance desaparece con python -O | LOW | E4 |
| L12 | occurred_at como string ISO crudo | LOW | E4 |
| M5 | **Lifecycle del OCO sin monitorear** (TP/SL fill no reconciliado; póliza queda FILLED eterna) → primer ítem de Fase A.2 (feature del RFC, no defecto) | SCOPE | A.2 |

Plan aprobado: 5 etapas recursivas dev+verify, commit por etapa. Etapas 1-2 arreglan lo crítico/high, 3 los medium, 4 los low, 5 deploy + verificación real end-to-end + cierre.

### Plan de remediación EJECUTADO (2026-09-04) — 6 commits
| Hallazgo | Fix | Commit |
|---|---|---|
| C1 enums SDK | `status_str()` canónico + fakes con `OrderStatus` real; verificado en producción (`broker_status='new'`) | E1 |
| H2 aislamiento | fase-red / fase-tx / fase-OCO separadas; `except` per-blueprint → SystemEvent ERROR + continue | E2 |
| H3 red en locks | `get_order` y `submit_oco` FUERA de `atomic()`; re-entrega OCO segura por dedup `client_order_id:oco` | E2 |
| H4 429 terminal | `REJECT_TERMINAL_STATUS = {400, 404, 422}`; 429/5xx → ERROR + skip (reintenta cron) | E2 |
| M6 suspended | → PLACED (se sigue vigilando) | E3 |
| M7 fraccionales | OCO qty Decimal-as-string (sin truncar) | E3 |
| M8 activities | `after=` 30 días (margen 2880x sobre cron) | E3 |
| M13 N+1 | `get_orders_all()` batch — 1 HTTP por sync | E3 |
| M9 DNS | guard `getaddrinfo` en conftest → **expuso leak SearXNG real de brief** (verde por accidente de entorno: el hostname ni resolvía en host); fix `_no_searxng` autouse | E4 |
| L10 acoplamiento | `tests/tactics_helpers.py` compartido (test_fase_o y test_broker importan de ahí) | E4 |
| L11 assert | `BrokerProtocolError` explícito | E4 |
| L12 string-datetime | `parse_datetime` + guard | E4 |
| M5 lifecycle OCO | **Pendiente Fase A.2** (feature del RFC: reconciliar fills del OCO, cierre de póliza, P&L real) | A.2 |

Suite: 1361 passed ×2 (~50s). Gates limpios. Sync real: 106/0 errores, broker_status canónico.

### Auditoría Ronda 2 — remedio del remedio (2026-09-04) · `9ffb296`
La reestructura E2/E3 dejó 5 cabos; todos cerrados:
- **B1** (medio-alto): el truncado `int(broker_filled_qty)` seguía vivo en el call-side del sync — el fix fraccional de E3 era código muerto. Ahora el Decimal viaja íntegro al adapter.
- **B2** (medio): **rollback distribuido** — si el engine borra la póliza entre submit y save (ventana normal), la orden quedaba huérfana viva en el broker (llenaría sin OCO ni registro). Ahora: `cancel_order(order.id)` + evento ERROR con dedup `BROKER:orphan:{order_id}`.
- **B3** (medio): tormenta de ledger — `_isolation_error` creaba eventos crudos sin dedup (96/día si una póliza persiste rota; 106 de golpe si cae el batch). Nuevo `apps/broker/events.py`: `record_error` con dedup_key `BROKER:{ticker}:{step}:{fingerprint}` (patrón Fase 57-B) + evento AGREGADO único en fallo de batch.
- **B4** (bajo): `get_orders_all` sin paginación (cliff en 500 órdenes) → cursor `until` sobre created_at, protocolo página-llena (el SDK de órdenes no expone page_token).
- **B5** (bajo): orden purgada por Alpaca (~90 días) = silencio eterno → evento ERROR "ya no existe en el broker", sin cambio de estado.
- **B7**: comentario de early-binding en test_news (el stub _no_searxng no lo silencia por el import a nivel módulo — no convertir a import tardío).
- **B8 (veredicto del operador)**: el dashboard de Alpaca es SOLO LECTURA para el humano. No se mapea `replaced` ni se persigue `replaced_by` — YAGNI: cero código para un acto de insubordinación contra el sistema. Django es la única fuente de verdad.

Tests nuevos: 5 (orphan-cancel, dedup entre corridas, agregado de batch, orden ausente, paginación 1001 en 3 llamadas). Suite: **1366 passed ×2** (~50s). Sync real: 106/0 errores.

### Auditoría Ronda 3 — perímetro sellado (2026-09-04)
- **F1**: red de órdenes desconocidas en el sync (fase 1.5) — consecuencia operativa de la ley B8: toda orden de la cuenta pertenece al sistema; una abierta sin blueprint = huérfana → evento ERROR con dedup `BROKER:unknown:{order_id}`, jamás auto-cancel (carrera emit→save). Verificado en producción: 0 desconocidas (perímetro limpio).
- **F2**: paginación blindada contra empates de timestamp (`until = oldest - 1µs` + dedup por id).
- **F3**: ley fundacional B8 escrita en el docstring del adapter (dashboard Alpaca = solo lectura; Django única fuente de verdad).
- **Trabajo paralelo `00c1984` auditado** (admin row actions): limpio — sin SQL crudo, CSRF/permisos Django, messages framework.
- Suite: **1368 passed**. Gates ×3 limpios. **Perímetro sellado sin cabos.** Única línea abierta: M5 → Fase A.2 (lifecycle OCO, feature del RFC).

## Fase A.2 — El Vigía y el Escudo (2026-09-04) · `e3e267d`
- **M5 resuelto**: ciclo de vida OCO en `run_sync` (fase 2) — para pólizas FILLED con OCO: `broker_oco_status` trazado; OCO `filled` → resolución idempotente (guard `oco_resolved_at is None` + dedup `BROKER:oco:{oco_id}`): identificación de pierna por order_type (TP=limit, SL=stop vía `nested=True` en get_orders_all), `exit_price` (filled_avg_price, fallback limit/stop), P&L real vs entrada en el evento (📈/🛑). OCO `canceled/expired/rejected` → ERROR (posición sin escudo). **Doctrina intacta: jamás toca Position** — registro manual del operador con el evento delante.
- **Q2 (cero discrepancias)**: `apps/broker/services/sync.py::run_sync()` única implementación; `sync_alpaca` (CLI) y `POST /api/v1/broker/sync` (n8n) comparten canal Telegram exacto — resumen solo con ejecuciones (FILL/SALIDA/huérfanas), silencio absoluto en corridas mudas. Import tardío de send_telegram_alert (el autouse del conftest cubre todos los tests).
- **Workflow 11 publicado**: `11 · cada 15 min · Vigía Alpaca` (cq9f0pAUaQ88Fl4c) — Schedule 15 min incondicional → POST /broker/sync (timeout 600s), `errorWorkflow` 4akp3N42xDOWxbS2 (crash → Telegram). Verificado con ejecución manual: success, HTTP 200, synced 106. (El "05" doctrinal estaba tomado por Recheck de Buys.)
- **MCP Alpaca**: `uv add --dev alpaca-mcp-server` (2.3.1) + config en opencode.json local (no trackeado): `uv run alpaca-mcp-server` con ALPACA_API_KEY/SECRET_KEY + ALPACA_PAPER_TRADE=true. Boot validado. **Requiere reiniciar OpenCode para cargar los tools.**
- Suite: **1376 passed** (38 broker). Gates ×3 limpios. Endpoint 200 real (`{'synced': 106, ...}`).

### Cierre F4-2 (2026-09-04) — el último camino silencioso
- Fill fraccional (<1 acción) sin OCO posible → evento ERROR con dedup (`BROKER:{ticker}:fill_fraccional_sin_escudo:{fingerprint}`) + línea de alerta al operador: "posición DESNUDA". Idempotente (2 corridas → 1 evento, test). Con esto, **cero caminos silenciosos** ante exposición: fill, salida OCO, OCO cancelado, orden ausente, orden desconocida y fill fraccional — todo delata en ledger + Telegram.
- Suite: **1377 passed**. Gates ×3 limpios. **Fase A.2 funcionalmente completa.**

### Fase A.2+ — Cartera Espejo (2026-09-04)
- Decreto del operador: SOLO LECTURA. `run_mirror()` cruza posiciones Alpaca vs blueprints FILLED agrupados por ticker (HRMY 35+35→70) con precio medio ponderado y OCOs vivos. Cero escrituras probadas con CaptureQueriesContext (tests + smoke en producción: 0 consultas de escritura).
- Anomalías exhibidas, jamás corregidas: `unknown` (posición Alpaca sin blueprint = compra manual) y `mismatched` (blueprint FILLED sin posición = salida sin resolver).
- Superficie: `GET /api/v1/broker/positions` + CLI `positions_alpaca` (mismo servicio, patrón Q2). Smoke real: 6/6 posiciones reconciliadas, 0 desconocidas, 0 sin posición.
- Suite: **1380 passed**. Gates ×3 limpios.

### Fase A.2+ bis — Espejo en PANORAMA (2026-09-04)
- Panel `BROKER // ALPACA · ESPEJO` full-width bajo el grid CARTERA//STRESS: tabla Ticker/Qty/Precio medio/Ahora/P&L/OCO/Match + posiciones manuales del operador (`manual`, sin blueprint) + anomalías SIN POSICIÓN + meta con conteos y P&L agregado. Best-effort: broker caído → "ESPEJO INDISPONIBLE", dashboard nunca muere (test).
- Hallazgo de hermeticidad: el constructor de TradingClient resuelve DNS y el .env real carga ALPACA_PAPER=True en todos los tests → autouse `_no_alpaca` en conftest (stub del seam `_build_client`, fail-loud conservado); los tests de broker inyectan fake encima (última escritura gana).
- Suite: **1382 passed**. Gates ×3 limpios. Smoke real: 200 + 6 posiciones + P&L en vivo.

### Fase A.2+ tris — Paneles del espejo (2026-09-04)
- `get_positions()` proyecta 3 campos nuevos de Alpaca: `unrealized_plpc` (P&L % nativo), `market_value`, `cost_basis` → `run_mirror` los expone en rows y unknown.
- Dashboard: `BROKER // DISTRIBUCIÓN` (pesos por market_value, meta $ total paper) y `BROKER // P/L LATENTE` (mismo `_pl_diverging`, escala -50..+100 compartida con el manual) — clonados del vocabulario visual ROW 2, bajo la tabla del espejo. Incluyen compras manuales del operador (`unknown`). Desaparecen si el broker cae.
- Suite: **1382 passed**. Gates ×3 limpios. Smoke real: 200, meta $14,077, TOTAL +0.1% ($14.53 vivo).

### Fase B.1 — El Latido y el Tesoro Real (2026-09-04)
- **Brecha 3 cerrada (heartbeat)**: `run_heartbeat()` (lectura pura, 0 escrituras probadas con CaptureQueriesContext) audita DB + pólizas vivas + fills del día + OCOs + Alpaca. Telegram 🟢 diario (import tardío, best-effort); caída → endpoint 500 → errorWorkflow n8n → alerta propia: doble cobertura del silencio. Endpoint `POST /broker/heartbeat`. **Workflow 12** (`IQDqPBjxzmTnL2cF`) cron 23:00, publicado, exec manual verificada (success 1.2s).
- **Oráculo de Capital (Riesgo Cero)**: `get_account()` proyecta equity/cash/buying_power/last_equity en Decimal (anti-dict como el resto). Solo display: meta del espejo del dashboard (`EQUITY $X · BP $Z`). El motor de sizing aún no lee de aquí — conexión en B.3.
- Smoke real: 104 pólizas vivas · 7 OCOs · 13 fills hoy · EQUITY $99,968.59 · BP $168,901.02.
- Suite: **1389 passed**. Gates ×3 limpios.

### Hardening B.1 — Auditoría forense (2026-09-05)
- **V3 erradicado**: los 4 campos de TradeAccount son `Optional[str]` (verificado contra el SDK) y `Decimal('nan')/('inf')` parsean como válidos → `_account_money()` estricto: None/vacío/no-parseable/**no-finito** → `BrokerProtocolError` con el campo nombrado (repr truncado 40ch). Jamás InvalidOperation crudo ni NaN envenenando la aritmética de B.3.
- **V5 sellado**: 4 tests del abismo — campos faltantes (equity None, bp ""), non-finite (nan, inf), `httpx.ReadTimeout` propagado + endpoint 500, `OperationalError` de DB propagado + endpoint 500. La doble cobertura del silencio queda probada en todos los vectores.
- Veredictos de auditoría: V1 correcto por doctrina (fail-loud, jamás 🟢 falso), V2 ORM limpio (4 COUNT indexados, 1/día), V4 sin fuga (claves en headers, red interna, consistencia de la casa). Corrección de récord: `1e999` es matemáticamente FINITO (is_finite=True) — el rechazo no-finito aplica a nan/inf.
- Suite: **1393 passed**. Gates ×3 limpios. Latido real re-verificado tras el hardening.

### Fase B.2 — Conciencia de Cartera (2026-09-05)
- **Migración tactics.0006**: `TradeBlueprint.position` (FK SET_NULL) — la forma (póliza) enlaza su materia actuada (lote Position). Reversibilidad probada por test (down 0005 → up 0006).
- **Asimilación** (`_assimilate_position`): el lote nace con el escudo — en emisión OCO (fase 3) y retroactiva (fase 2) para fills heredados; idempotente por FK-null guard + persiste su propio FK (hallazgo: `_watch_oco` puede early-return sin save — el FK jamás muere en memoria). F4-2 intacto: desnudo delata, jamás asimila.
- **Extinción**: OCO resuelto → lote CLOSED + evento con P&L cerrado (doctrina B.2 reemplaza el registro manual de A.2 por decreto del operador).
- **Heat DRY**: `heat_used()` (y su re-chequeo bajo advisory lock) excluye `oco_resolved_at` — riesgo liberado = lote cerrado, computado desde la forma del blueprint.
- **Coexistencia**: lote manual del operador (sin póliza) + lotes autónomos (enlazados) en la misma tabla — la cartera del dashboard (CARTERA // STRESS) vive de Position: ahora poblada.
- **Certificación L2 previa**: close() idempotente + try/finally en 3 entry points + 1 construcción por vista del dashboard + snapshot único del oráculo (agregación condicional, 4→2 statements).
- Suite: **1401 passed**. Gates ×3 limpios. Smoke real: 7/7 FILLED asimilados (HRMY 2 lotes) + 1 lote manual coexistiendo.

### Ronda 5 — Mitigación total (2026-09-05)
- **A1 erradicado**: guard de propiedad en los 3 wrappers — solo cierra quien crea; el servicio inyectado del dashboard vive hasta su finally propio (tests de no-cierre en sync+mirror).
- **B4-3 erradicado**: `_live_blueprints()` cuenta FILLED sin resolver sin importar la táctica (unión Q) — la póliza RESTING que el broker llena antes del chequeo diario consume cap desde el primer sync (test). Producción: heat=1075.91 = riesgo real completo.
- **Auto-reparación probada**: fill sin avg_price → OCO nace (qty es verdad), lote espera jamás inventado; el ciclo siguiente con precio reportado asimila solo.
- **B4-2 (decretado)**: colisión con lote manual ACTIVE del mismo ticker → asimilación procede + evento dedup `CARTERA:colision:{ticker}` (caps podrían duplicar; decide el operador). Test: 2 lotes coexisten, 1 sola advertencia.
- Suite: **1406 passed**. Gates ×3 limpios.

### Ronda 6 — Auditoría del ciclo post-B.2 (2026-09-05)
- **R6-1 erradicado**: el espejo agrupaba TODOS los FILLED incluidos los resueltos → la primera salida real delataría "SIN POSICIÓN" en falso para siempre. Ahora: resuelta = historia con su evento inmutable (filtro `oco_resolved_at__isnull=True` + test).
- **Cobertura simétrica**: latido no cierra servicio inyectado (test) + `finally` del latido libera la sesión incluso al morir (assert en test de propagación).
- **Verificado limpio**: radio de `_live_blueprints` (solo heat ×2), extinción idempotente, advertencia de colisión con dedup por ticker (el caso "operador registra manual DESPUÉS" es responsabilidad del operador por decreto — anotado), reconciliación actualiza avg_price en cada corrida (base de la auto-reparación), dashboard degradación anidada.
- Suite: **1408 passed**. Gates ×3 limpios.

### Fase B.3 — Sizing Aristocrático y Canibalismo Táctico (2026-09-05)
- **Dosis aristocrática** (`dynamic_risk_pct`, buckets doctrinales congelados): base por nivel (STRONG 1.5 / BUY 1.0 / SPEC 0.5) × margen DCF (≥40%×1.25, ≥25%×1.10, <15%×0.90) × momentum 20d (>15%×1.20, <0×0.85, sin datos×1.00) → clamp único [0.50, 2.00] + quantize 2dp (hallazgo: multiplicación Decimal acumula escala y viola max_digits). Persistida en `blueprint.risk_pct` (lo usado = lo auditado) + parts del evento.
- **Ordo amoris del sacrificio**: tesis muerta (0) > peor nivel > mayor distancia precio↔LIMIT (bug cazado: el primer parche invertía el orden — las vivas morían antes). Sacrificio MÍNIMO (mata lo justo), pool RESTING vivas, cancel 404-tolerante, re-marca atómica + evento CANNIBALIZED dedup por orden.
- **Ledger de liquidez local**: UNA lectura de get_account por corrida; cancels suman local, submits restan local — cero re-polls. Déficit no cubrible → evento ESCASEZ (dedup diario) + emisión diferida.
- **Decreto diferido puro**: submit fallido tras sacrificio → víctimas quedan muertas (jamás :can2), pérdida delatada (record_error "quedan muertas por decreto"); la liquidez liberada persiste y el ciclo siguiente emite (test del ciclo completo).
- **R7-1 integrado**: el circuito STALE cancela la orden GTC zombi (capital retenido sin justificación) antes de marcar STALE — cancel-then-mark idempotente, self-healing probado (broker caído → retry → purga completa), stats["zombies"].
- Suite: **1422 passed**. Gates ×3 limpios. Smoke real: engine genera con dosis aristocrática (1 GENERATED + 10 RESTING + 35 abortos doctrinales), perímetro íntegro.

### Curación L3-1 + Fase B.4 — Escudo Dinámico (2026-09-05)
- **L3-1 (colisión de realidades) erradicado**: `get_order()` post-cancel clasifica la verdad material — fill parcial → `FILLED` (jamás CANCELLED), el Vigía lo escuda (OCO+lote) en el ciclo siguiente; el ledger libera solo lo NO llenado; el reconcile del Vigía ahora trata `canceled + filled ≥ 1` como FILLED (cubre también fills parciales naturales); 422 "already filled" aborta sacrificio/purga sin mutilar (tests ×4).
- **B.4**: `run_trailing()` — avance ≥ 2×ATR (TRAIL_TRIGGER) sobre entrada real → SL = precio − 2×ATR, TP = precio + RR×distancia; **trinqueto innegociable**: new_sl > sl_price Y new_tp > tp_price (ambos, jamás uno solo, jamás hacia abajo). OCO re-emitido con **cid versionado por cadena** (`:oco:{old}`) — bug cazado: cid estático devolvería el OCO cancelado por dedup de Alpaca (escudo fantasma). Fallo de re-emisión → error dedup + re-qualificación (retry acotado ×2); 422 al cancelar OCO = salida ya ocurrida → delega al Vigía. Rollback de OCO huérfano (patrón B2).
- **Evolución doctrinal 0007**: `tactics_sl_below_tp` reemplaza `tactics_sl_below_entry`; muere `tp_respects_fair_value` — las leyes de planificación vivían en la DB; ahora las leyes vivas son la Ley 3 del sizing (generación) y el trinquete (vida). Smoke: 7 evaluados, 0 avanzados (el trinquete duerme hasta su suba).
- **Workflow 13** (`fl9afWqwLJlWeaZA`): sábado 06:00 → POST /broker/trailing, errorWorkflow casa, publicado, exec manual SUCCESS (390).
- Suite: **1434 passed**. Gates ×3 limpios.

### Juicio Final — Nivel 4 (2026-09-05)
- **V1 decretado (b)**: el DCF es el muro de la ENTRADA (Tribunal + descuento ≥15%); el escudo táctico gobierna la salida — TP sin clamp, las ganancias se dejan correr hasta que el trinquete dictamine el fin de la tendencia. Sin cambios de código (doctrina confirmada).
- **L4-1**: guard anti-tormenta 429 — un 429 en cualquier operación aborta la corrida ENTERA (los cancels fallidos jamás desnudan: escudos vivos) con evento dedup; el submit en 429 falla sin quemar el retry (auto-penalización prohibida). El diferido del ciclo siguiente cura.
- **L4-2**: auto-re-escudo del Vigía — OCO huérfano re-emitido en fase 3.5 con sl/tp vigentes y cid versionado por cadena (`:oco:{old}`); delata (SIN ESCUDO) y cura (🔒 RE-ESCUDO) en el mismo pase; rollback de huérfano bajo carrera; fallo → error dedup + reintento el próximo ciclo. La desnudez permanente ya no existe: se delata y se cura en ≤15 min.
- **Nota Arquitectónica Post-4-meses (decreto)**: siguiente gran iteración = **Portfolio Volatility Targeting** — transición del dimensionamiento individual aislado a un modelo de volatilidad dirigida de cartera donde la matriz de covarianza dictará el peso relativo de posiciones conservadoras frente a agresivas. El riesgo es un problema de cartera (correlación de activos), no de islas.
- Suite: **1438 passed**. Gates ×3 limpios. Smoke: trailing 7 evaluados, vigía 104 sync con re_shielded armado.

### Auditoría Holística + Dictamen de Inmunidad (2026-09-05)
- **L5-2 erradicado**: el token de Telegram jamás toca logs/Sentry — el helper registra solo `type(exc).__name__` (el exc de httpx arrastra la URL con el bot-token); test caplog fuerza ConnectError y afirma el log limpio (reload del módulo para esquivar el stub autouse _no_telegram).
- **L5-1 erradicado**: purga por edad — orden ABIERTA sin dueño con `created_at` > 10 min (ORPHAN_PURGE_GRACE_MINUTES) = huérfano de crash → auto-cancel + evento `ORPHAN_PURGED:{id}` dedup; joven → delata-only (ley B8 protege la ventana de vuelo); fallo de cancel → delata y reintenta (self-healing probado). El OCO huérfano eterno ya no existe.
- **L5-4 (decreto YAGNI)**: duplicación consciente aceptada — el patrón cancel+clasificar vive en sacrificio y purga STALE; el patrón submit-OCO+verificación-carrera+rollback vive en trailing y re-escudo (~60 líneas). Los dominios evolucionan distinto; abstraer ahora acoplaría lo que debe quedar suelto.
- **Inmunidades demostradas**: heartbeat (lectura pura) vs sync (escrituras) sin deadlocks (MVCC, READ COMMITTED, locks por fila sin orden multi-fila); PANORAMA con queries acotadas ([:5]/count); get_trade_activities acotado a 30 días; ensenada terminal canibalizada-tesis-viva = decreto diferido (renace con outcome nuevo); ceiling documentado: _sacrifice materializa el pool RESTING (RAM irrelevante <10K trampas).
- **Nota Arquitectónica Post-4-meses**: Portfolio Volatility Targeting (matriz de covarianza dictando pesos por correlación — ver entrada Fase B.3).
- Suite: **1442 passed**. Gates ×3 limpios.

### L5-prod — La lección de la purga en producción (2026-09-05)
- **Incidente autocurado**: la purga L5-1, armada con el agujero latente `known_ids` (solo ids de ENTRADA — los 7 padres OCO eran "desconocidos" desde A.2, oculto por el dedup del delata), aniquiló los 7 escudos. La maquinaria de los niveles anteriores (L4-2 re-escudo + alarmas) contuvo y curó el incidente.
- **Tres curas de raíz**: (1) `known_ids` incluye los OCOs de TODOS los blueprints — el escudo jamás es huérfano (test); (2) **limbo `pending_cancel`**: Alpaca papel congela la cancelación de OCOs con piernas held — la verdad de las piernas (todas no llenables) mata el limbo y el Vigía re-escuda; pierna NEW (llenable) se respeta (test con ambos caminos); (3) **bomba latente en serie**: `get_orders_all` con `nested=False` devuelve el OCO padre con `legs=None` — `_resolve_oco` crashearía en su PRIMERA salida real y el limbo jamás se curaría. `nested=True` (test: el batch lleva piernas).
- **Estado post-incidente**: 7 re-escudos reintentando cada 15 min (403 held_for_orders hasta que Alpaca libere las reservas del cancel — mercado cerrado, riesgo cero); alarmas completas en el ledger.
- Suite: **1445 passed**. Gates ×3 limpios.

### BLOQUE C — Expansión del intelecto y reingreso (2026-09-05)
- **Separación ontológica de presupuestos (decreto)**: `Extraction.origin` (watchlist|discovery, default watchlist — los 20 históricos quedan correctos); `feed_graph` cuenta SOLO origin=discovery y pasa `origin="discovery"` a sus análisis. El watchlist jamás estrangula al descubrimiento (y viceversa).
- `DISCOVERY_FEED_CAP` 20→**25**, `DISCOVERY_CYCLE_DEADLINE_S` 1320→**1650** (25×66s≈27.5min < timeout n8n 30min; deadline_hit reanuda si algo se corta).
- **Prueba de fuego real**: FEED devoró 25/25 filings en 1697s, 0 fallos — grafo +39 aristas supplier, +19 customer (95/63). La pared actual del embudo: resolución ambigua (oracle ×2, ncr ×3, cantor ×6, sk hynix ×2, genmab ×2, samsung sin ticker SEC) — epistemia: nadie adivina. DRAIN 0 veredictos ($0 MAGI).
- **Reingreso Risk-First**: 11 pólizas emitidas (10 trampas RESTING GTC: XOM/UNH/JNJ/JPM/PLD/GOOGL/NFLX/RDDT/GS/IESC + 1 GENERATED DT DAY) — escudo OCO nace con el LLENADO (doctrina: el Vigía lo adjunta), jamás con la intención. BP 169,004→136,186 (reserva ~32.8K).
- Contradicción de ground truth del operador (posiciones "cerradas") desmentida por el bróker: 6 posiciones vivas + 7 escudos en limbo pending_cancel del fin de semana — el despliegue fue heat-aware sobre el riesgo activo, con confirmación consciente del operador.

### RESOLVER — La cura por CIK (2026-09-05)
- **Verdad ontológica restablecida**: la "ambigüedad" de oracle/sk hynix/genmab era FALSA — duplicados del mismo CIK (ORCL/ORCL-PD 0001341439, SKHY/HXSCL 0002120882, GMAB/GNMSF 0001434265). `_dedupe_identity` colapsa filas del mismo emisor a su cotización principal (exchange real > OTC, sin guion, más corto). CIKs distintos o vacíos jamás se fusionan (ncr ×3 y cantor ×6 siguen ambiguos REALES por decreto).
- **La revelación post-cura**: tras el colapso, oracle/sk hynix/genmab revelan su verdad — 1 solo cliente cada uno → ruido por la ley del in-degree (un solo cliente no es cuello de botella). La falsa ambigüedad los estaba enmascarando como cuellos; la cura los des-enmascara como ruido. El funnel los despide en silencio y honesto.
- Embudo final: 2 grupos centrales (CAH sin statements, TSM ya conocido), 2 ambiguos reales (ncr/cantor), 2 no evaluables (samsung sin ticker SEC + 1). Cola vacía, DRAIN 0, $0 MAGI. Suite **1451 passed**.

### LIMPIEZA FINAL — Telemetría y purga con evidencia (2026-09-05, pre-autonomía)
- **GlitchTip purgado con evidencia**: 183 issues cerrados (4 categorías del decreto = 0, 0, 0, 0 — la deuda murió antes de tocar Sentry; clusters de ingesta transitoria curados con ensure_data primero: VLY/WMT/WABC/VECO/GWRE/HLI/GS/VCTR → 9/9; eras Sep 2-3 de "shares implausibles" extintas por el scaler arreglado — evidencia AAP/ABCB/ACHC/COHR 8/8).
- **31 issues ABIERTOS como verdad material**: ZEUS (10), CWEN-A (17), WBS (4) — tickers heridos VIVOS (conector SEC + clase de ticker con guion ante la sonda Yahoo), intento de curación hecho (WBS 4/8→5/9), falla persiste en vivo. El sweep los reintentará; cerrarlos sería la mentira que el decreto condena.
- **Fase B**: contenedores todos Up, **cero reinicios/OOM en 24h** (docker events), memoria máx 184MiB (<1%); reglas Grafana web-errors/n8n-errors/mcp-errors ACTIVAS (evalúan cada minuto, state=normal); {service="web"} = 11,841 entradas/24h con tracebacks SOLO en la ventana 10:45-11:15 (flap de ingesta, ya curado); DB: únicos "errores" = las violaciones de dedup_key del ledger (mecanismo anti-duplicación POR DISEÑO, ~179 líneas/24h).
- **Silencio del ciclo 17:31 + emit_orders**: probado por Sentry-negativo en esa ventana + SystemEvent inmutable de telemetría. Los runs docker exec no escriben en Loki (stdout al cliente) — su verdad vive en el ledger.

### ORQUESTADOR — Reorganización n8n a la ventana real (2026-09-05)
- **Diagnóstico raíz**: drafts con crons nuevos vs versiones publicadas corriendo horarios viejos en formato `days` (divergencia sin publish) + 4 workflows programados FUERA de la ventana garantizada (heartbeat 23:00, escudo sábado 06:00, descubrimiento domingo, prudencia draft 22:00) + numeración duplicada (dos 10, dos 11) + nodo "Domingo 19:30" corriendo a las 10:00.
- **Ventana garantizada L-V 08:30-17:30** (decreto del operador; bordes best-effort): Timetable sellado — 01 ingesta 08:45 → 02 radar 10:00 → 09 descubrimiento 10:15 (**diario**, decreto) → 03 scoring 11:00 → 08 valor 12:00 lunes → 07 prudencia 12:00 miércoles (gate ISO impar intacto; el cron del draft 22:00 era otro fuera-de-ventana) → 04 alertas 14:00 → 05 recheck 14:30 → 06 reporte lunes 16:00 → 13 escudo **viernes** 16:30 → 12 heartbeat **17:15** → Vigía `*/15 8-17 * * 1-5` → sweep día hábil 1 09:30 (gate code-node días 1-3; el cron no sabe "primera hábil") → relays webhook renumerados 90/91.
- **Ley de nombrado**: `NN · horario · función` en workflows y `Cron <hora> <días>` en triggers — 100% expresiones cron (formato JSON Pointer `/rule/interval/0/expression`).
- **Emisión automatizada (decreto)**: endpoint `POST /api/v1/broker/emit` (single-flight, stats vía atributo — el retorno de handle lo escribiría Django execute en stdout y rompería el CLI) + nodo `3 · Emisión al bróker` encadenado al 08. Cadena completa del lunes: anclas → blueprints → órdenes en Alpaca, sin intervención humana.
- **Lección de tests**: `_notify` con from-import a nivel módulo captura la función REAL antes del stub → el stub de la casa es a nivel `api_orchestration` (fixture de test_orchestration_api); los tests del endpoint emit stubbean ese binding. `RealNetworkAccess(BaseException)` bypasea `except Exception` por diseño.
- **15 workflows actualizados y publicados** (draft==published verificado). Suite 1453.

### REAPERTURA TÁCTICA — Sello de higiene (auditoría 2026-09-07)
- **L3 (estado latente, documentado sin cura)**: una póliza RESTING con `order_status=CANCELLED` cuyo fair value NO cambia después → el engine la `skipped` para siempre (fila muerta sin re-emitir: ni equity_changed ni fair_changed disparan). Irrelevante hoy (la recalibración cambió todos los FV → las 107 purgadas se re-emitieron), latente si la purga se re-usara con FVs estables. Cura futura: tratar `order_status=CANCELLED + status=RESTING` como re-emitible incondicional.
- **Fingerprint de aborts (preexistente, sin amplificación)**: `parts` lleva `entry_market`/`fv` con precisión completa — un céntimo de precio = nuevo dedup_key = 1 evento/día por candidato caro. El coarsen ±0.1 solo cubre el ATR. Política del ledger: un precio nuevo es un mundo nuevo.
- **DEI 404s sin caché de fallo (preexistente)**: CIKs sin concepto DEI reintentan 3× con backoff en cada corrida de anclas (~25 min en masa). No nuevo; relevante si el sweep estira el universo.

### FASE 74 — Memoria del comité en los prompts (2026-09-14)
- **Qué:** patrón TradingAgents de memoria → prompt, versión determinista sin Reflector LLM. `apps/supply_chain/services/lessons.py`: `past_lessons(ticker)` — últimas 3 tesis mismo-ticker (veredicto | thesis_state | alpha ±X% | rationale truncado) + 2 lecciones terminales cross-ticker (prioridad INVALIDADA > CUMPLIDA > VENCIDA, con `reason` de ThesisTransition, dedupe por ticker, auto-exclusión del ticker evaluado) + REGLA dura cuando hay INVALIDADA. Inyección en Devil y CIO; el bloque viaja con los informes a la compuerta del Juez (mismos inputs). `run_tribunal(use_memory=True)` default; `calibrate_tribunal` pasa `use_memory=False` (reproducibilidad del golden set, test de exención). Excluidos de la memoria: source=calibrate y UNPARSEABLE (no son juicios).
- **Por qué:** el Tribunal deliberaba con amnesia — el outcome tracking (F40) y la epistemología (F57) registraban el aprendizaje pero nunca volvía al prompt. El caso caro: re-emitir BUY sobre una tesis ya INVALIDADA.
- **Coste:** ~0 LLM (builder puro); tickers vírgenes → "" (cero tokens). ~300-600 tokens por corrida con historial.
- **Evidence:** tests/test_lessons.py (12): builder (cap 3/2, estados, alpha s/dato, exclusiones, prioridad, dedupe, REGLA condicional) + inyección E2E a Devil y CIO (captura de prompts vía complete_json stub) + opt-out + exención calibrate + delegación de memoria en frontier/_escalate. Compuerta B (test_llm_gates): el Juez dictamina con memoria (mismos inputs que compuerta A). Suite 1508 passed · ty/ruff/format limpios.
- **Auditoría 74-bis (remediación):** (1) CRÍTICO — fixture `company` E2E ausente: 3 tests de inyección en ERROR ocultos por el resumen de rtk y por mi claim "1504 passed" (lección de proceso: los gates grep-ean "errors" en la salida cruda, jamás confían en un resumen). (2) REGLA por campo estructurado (`thesis_state`) y SOLO mismo-ticker — el substring escaneaba rationales del LLM y una lección cross-ticker disparaba una regla que scopea "este ticker". (3) `rationale`/`reason` con saltos de línea colapsados antes de re-inyectar (superficie de inyección de prompt almacenada + estructura de bloque). (4) `.order_by("-created_at")` explícito (no depender del Meta.ordering implícito). (5) Memoria en compuerta B (`blueprint.py`) — el Juez táctico ratifica con los mismos inputs que la compuerta A. Política dedupe cross documentada con `ponytail:`.
- **Auditoría 2 (reviewer, 74-ter):** veredicto 0 CRITICAL / 0 HIGH / 1 MEDIUM / 3 LOW / 5 INFO. lessons.py **100% de líneas (62 stmts, 0 missing, verificado con --cov=term-missing)**. Correcciones: `_clean` tenía CERO tests de regresión (borrarlo dejaba la suite verde → test anti-contrabando de líneas estructurales falsas); rama VENCIDA resultó VIVA (causal.py sí crea transiciones VENCIDA — desmiente el INFO anterior) → test de orden y render; ticker en minúsculas (ruta `.upper()`) testado; alpha 0.0 → "+0.0%"; `past_lessons` izado fuera del try de compuerta B (el try guarda solo al Juez — un fallo de memoria jamás se enmascara como "Juez inaccesible"); rama preexistente "sin informes completos" (blueprint) testada: veto sin despertar al Juez. INFO aceptados: "-0.0%" cosmético, ventana de 20 documentada (memoria es pista, no registro), proyección prosa-inline residual inherente a prompts textuales.
- **Diferido:** filtro point-in-time `as_of` (patrón TradingAgents #1251) — solo relevante si algún día hay backtests. Índice `ThesisTransition(to_state, -created_at)` cuando la tabla pese (I1, full scan pequeño por corrida hoy).

### FASE 76 — Grounding check del RATIONALE (2026-09-14)
- **Qué:** verificación post-hoc determinista de las cifras citadas en el RATIONALE contra el haystack que vio el CIO (informes + memoria del comité). `apps/supply_chain/services/grounding.py`: regex con lookarounds (excluye `FY2025`, dígitos sueltos sin unidad; el signo se reporta), lectura dual ES/EN de separadores ("1.234" ↔ "1,234"), unidades K/M/MM/B comparadas ciegas de unidad ("$1.2B" ↔ "1,200M"), tolerancia exacto/±0.05/1dp. Hook en `run_tribunal` tras resolver el veredicto (cubre ruta escalada del Juez), best-effort (`except Exception → logger.warning`, jamás rompe).
- **Salida:** `SystemEvent(kind=llm, payload={"gate": "grounding", "unverified": [≤5], "unverified_count": N, "cited": M})` SOLO si hay cifras sospechosas — silencio = aprobación. RATIONALE almacenado verbatim (doctrina); calibrate también emite (telemetría honesta).
- **Techos (`ponytail`):** no verifica aritmética derivada ("cae 3pp" de 34→31 no es emparejable); lectura dual permissiva (falso negativo ocasional); refinamiento solo si el ledger muestra ruido real.
- **Evidence:** tests/test_grounding.py (16): 9 puros (Happy/Unhappy de cada rama: presente, coma ES, cross-format, tolerancia, alucinada, múltiples, dígito suelto, dual, vacío, pegados) + 3 de evento (limpio, cap de payload 5/7, company adjunta) + 4 de integración (run_tribunal limpio/sospechoso, cifra de memoria solo válida con memoria inyectada — prueba la composición del haystack, crash-proof). grounding.py **100% de líneas (52 stmts)**. Lecciones del build: el resumen de rtk volvió a tragarse 4 errors de fixture (`company` no es importable entre módulos de test — fixture local obligatoria) y un `IntegrityError` de Filing duplicado (get_or_create). Suite **1529 passed / 0 errors** verificado en salida cruda · ty/ruff/format limpios.
- **Auditoría 2 (reviewer, 76-bis):** veredicto 0 CRITICAL / 0 HIGH / 2 MEDIUM / 5 LOW / 5 INFO. Sin ReDoS (regex lineal, verificado en entrada patológica); rendimiento 14.7ms con haystack de 3.000 números — despreciable. Correcciones: (1) MEDIUM — ramas de tolerancia/redondeo de `_matches` sin test decisivo (mutación-verificado: matar cualquiera de las dos dejaba la suite verde; el par propuesto por el reviewer "32,41↔32.49" era aritméticamente falso — verificado: 32.49→32.5; pares correctos "32,35↔32.42" redondeo half-even y "32,15↔32.10" tolerancia); (2) MEDIUM — atribución de modelo en el payload (`model=decider` — sin saber QUÉ modelo alucina no hay gobernanza de flota); (3) LOW — unidad solo PEGADA ("12 m" jamás es 12 millones; "32 %" pierde el % pero el valor sigue verificándose — comparación ciega de unidad); (4) LOW — años pelados de 4 dígitos sin unidad saltados (prosa temporal); (5) LOW — canónico ES "1.234,56" parsea como UNA cifra (alternativa regex); (6) LOW — crash test aserta ausencia de evento. Techos documentados: signo-ciego ("-12,3%" vs "+12,3%"), round half-even. Suite **1535 passed / 0 errors** en salida cruda · grounding.py 100% (52 stmts).
- **Diferido:** visibilidad del flag en Panorama/EVALUAR (hoy solo ledger) si el operador la pide; verificación aritmética derivada; `expand_rationale`/`synthesize_conclusion` fuera de alcance (capa de presentación con reglas duras propias).

### FASE 75 — Compuerta C: réplica-debate por conflicto factual (2026-09-14)
- **Qué:** cierre del gap de debate vs TradingAgents, adaptado a la doctrina: el Devil rechaza la tesis SIEMPRE, así que el gate `stance="CONTRADICT"` significa conflicto FACTUAL con los DATOS del Quant (decisión del operador: conflicto factual, no rechazo thesis-level que dispararía en el 100% de corridas). `run_devil → (informe, stance)` con contrato de salida en código (`_STANCE_CONTRACT` — el export n8n del comité vive en legacy/, el tribunal Python corre con fallbacks); `_run_role_stance` valida ∈ {CONTRADICT, SUPPORT, NEUTRAL} → ausente/inválido = NEUTRAL (compat total). `run_replica` (rol nuevo con fallbacks propios, hereda GROUNDING_RULE): UNA intervención del Quant, ≤120 palabras, solo datos ya verificados. El CIO sentencia con `DEBATE QUANT-DEVIL (1 ronda)` y el Juez de compuerta A lo recibe (mismos inputs). Fallo de réplica → degradación sin transcript + `replica_ok=False` (jamás aborta).
- **Ledger:** `SystemEvent(kind=llm, payload={"gate": "C", "stance", "replica_ok"})` por activación. El transcript entra al haystack del grounding (F76) — cifras de la réplica verificables, no sospechosas por origen.
- **Coste:** +1 llamada LLM (~$0.002, 10-60s) SOLO en corridas con conflicto factual. Sin n8n, sin migraciones, sin env vars.
- **Evidence:** tests/test_tribunal.py (9 nuevos): contrato en el user prompt, stance parseado + defaults (ausente/None/"HATE" → NEUTRAL), gate dispara (6 llamadas, transcript al CIO, evento ok), silencio en SUPPORT (5 llamadas, sin evento), réplica fallida degrada (compra continúa, evento False, CIO sin transcript), escalada recibe transcript (7 llamadas, Juez con debate), grounding haystack incluye transcript (cifra solo-de-la-réplica sin evento). Fakes de test_lessons actualizados con kwarg `transcript`. Suite **1544 passed / 0 errors** en salida cruda · ty/ruff/format limpios.
- **Diferido:** frecuencia real de CONTRADICT en producción (el ledger gate C la medirá — si es 0% el contrato no llega al modelo, si es ~100% hay que endurecer la semántica); réplica del Devil a la réplica (rounds ≥2) solo si el ledger muestra conflictos no resueltos.

### CIERRE — Extracción TradingAgents (2026-09-14)
Auditoría final de extracción del proyecto TauricResearch/TradingAgents (clon local v0.4.2, be952b8 — barrido con su índice codegraph + CHANGELOG 0.2.x→0.4.x + superficie completa de dataflows). Veredicto: **todo lo aprovechable está implementado, equivalente o rechazado con razón documentada — etapa cerrada**.

- **Implementado (3 fases, cada una con doble auditoría propia+reviewer y cobertura completa):**
  - **F74** memoria del comité → prompts (`df3538f`+`cbb15c4`): patrón TradingMemoryLog pending→resolved→get_past_context, versión determinista sin Reflector LLM; calibrate exento (`use_memory=False`).
  - **F76** grounding check del RATIONALE (`ce2d9cf`+`038d41d`): anti-alucinación numérica post-hoc, report-only, atribución de modelo; filosofía del snapshot verificado citable de TradingAgents, verificada activamente en vez de exhortada en prompt.
  - **F75** compuerta C (`4e8fd2e`): réplica-debate bull↔bear adaptado — gate por conflicto FACTUAL (no thesis-level: el Devil rechaza la tesis en cada corrida por doctrina), UNA réplica del Quant, transcript al CIO y al Juez de compuerta A (mismos inputs).
- **Equivalente-preexistente (no copiar):** UNPARSEABLE ↔ REVIEW sentinel (#1170) · JSON forzado + parse determinista ↔ structured outputs Pydantic con fallback · mapa SEC determinista ↔ identity resolution una vez por corrida · run_daily_scoring programado ↔ maduración lazy al re-correr (el nuestro no depende de re-evaluar) · Postgres transaccional ↔ escritura atómica tmp+rename · dedup_key causal ↔ idempotencia de store_decision · stack SEC/XBRL/FMP/OpenBB/nlp ↔ dataflows FinnHub/Reddit/StockTwits/SimFin/akshare/indicadores técnicos · sentiment_flags ↔ Grounded Sentiment Analyst.
- **Rechazado (con razón):** tool-calling agéntico (rompe auditoría y presupuesto fijo) · LangGraph + checkpoint-resume por nodo (dependencia nueva; corridas de 1-5min + retries bastan) · memoria en markdown (Postgres superior) · horizonte 5d / alpha vs SPY (filosofía value incompatible; el nuestro: equal-weight del universo, tesis a maduración) · debate de riesgo 3-personas×rounds (sizing determinista ATR/SL/TP/OCO superior) · multi-proveedor/catálogo de modelos/effort levels (doctrina flota: operativo + compuerta frontier Kimi K3) · CLI Rich (backend-only) · multi-mercado/crypto (fuera de scope SEC).
- **Diferido con trigger de reapertura:** (1) Reflector narrativo — 1 llamada LLM al madurar outcome, 2-4 frases re-inyectables — si el ledger muestra que las lecciones deterministas de F74 no bastan para corregir patrones; (2) rounds configurables en compuerta C — si el ledger gate C muestra conflictos no resueltos con 1 réplica; (3) `as_of` point-in-time en past_lessons (#1251) — si algún día hay backtests; (4) `max_tokens` cap en complete_json — solo si el coste lo exige.

### AUDITORÍA BROKER + VIGÍA-BIS — Salidas OCO invisibles (2026-09-14)
- **Hallazgo (auditoría Alpaca ↔ DB vía MCP):** 11 salidas de la semana (10 SL + 1 TP, ~-900$ neto) jamás capturadas: `exit_kind/exit_price/oco_resolved_at` NULL, pólizas RESTING eternas, 36 lotes Position ACTIVE vs 22 reales. Tres bugs, una raíz: (1) CRÍTICO — salidas SL invisibles: el `broker_oco_order_id` guarda la pata limit (TP); al llenar el stop el parent queda `canceled` y `_watch_oco` lo clasificaba como "OCO muerto sin resolver" → re-escudo sobre cadáver → (2) CRÍTICO — el re-escudo pateaba un cadáver (`42210000 "oco orders must be exit orders"`, 9 eventos); (3) RAÍZ — `nested=True` NO anida las piernas del OCO-advanced de Alpaca: `OCO llenó pero ninguna pierna reporta fill` mataba también las salidas TP (DV +67$). Agregado: cartera con 10 lotes fantasma ACTIVE.
- **Cura (apps/broker/services/sync.py):** la verdad material de una salida es el ÚLTIMO FILL VENDEDOR del símbolo + la POSICIÓN REAL del broker, no las piernas que no llegan. `_reconcile` levanta dos redes: `sell_fills` (último fill vendedor por símbolo) y `positions_by_symbol` (None si el fetch cae — sin verdad de posición jamás se fingen salidas). `_watch_oco`: OCO terminal + posición GONE + fill conocido → salida resuelta (exit_kind por precio vs tp congelado, `exit_source=activity_fallback` en payload); posición VIVA → re-escudo legítimo (L4-2 intacto); sin fill o sin posiciones → camino antiguo (delatar + re-escudo). `_resolve_oco` cae al fill cuando las piernas vienen vacías (Bug 3).
- **Cura en producción:** primera corrida del Vigía tras el fix: **11 salidas OCO capturadas** (10 SL + 1 TP DV), 11 lotes CLOSED, precios exactos al céntimo vs fills de Alpaca (EVR 275.928, DV 13.63). Idempotente (re-corrida 0 nuevos).
- **Evidence:** 5 tests nuevos (test_broker): TP sin piernas via fill + idempotencia, SL con parent canceled (pos gone), cancelado con posición VIVA re-escuda (jamás salida fabricada con fill ajeno), sin fill = error path, fetch de posiciones caído = degradación (cazó un bug de diseño del propio fix: dict vacío ≠ posiciones NONE — la salida se fabricaba igual; sentinel None impuesto). Suite **1549 passed / 0 errors** en salida cruda · ty/ruff/format limpios.
- **Lección:** las dos salidas de alucinación de Alpaca MCP (patas stop "held" no listadas en status=open — el filtro open NO es el inventario de riesgo) y la distinción dict-vacío/None como dos verdades distintas.
