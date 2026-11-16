# Spec: Alpha First — remediación para batir al S&P 500

Fecha: 2026-11-16. Estado: APROBADA por el operador (conversación del mismo día).

## 1 · Intención y por qué

El sistema lleva diez semanas operando en paper. El diagnóstico del 2026-11-16,
medido contra SPY, es contundente:

- Cuenta: $100.000 → $99.560,43 (−0,44%) frente a SPY −1,16%. La diferencia
  positiva (+0,72 pp) se explica por estar 96,6% en cash, no por selección.
- Trades cerrados: 43, con 27,9% de acierto, retorno medio −1,88%, mediana
  −4,68% y −$901,30 realizados. El win-rate de equilibrio con el payoff actual
  (1,48:1) es 40,3%.
- Señales de compra a 15 días: 348, con 39,4% de acierto y alpha mediano
  −1,42% vs SPY. Las señales de venta aciertan 64,7%: el sistema detecta
  perdedores mejor de lo que elige ganadores.
- Scorecard interno: 49,1% de acierto y alpha mediano +0,29%, pero medido
  contra la mediana equal-weight del universo local, no contra el S&P. Contra
  SPY, el mismo conjunto pierde 1,89% de mediana.
- Outcomes canónicos a 6 meses: 0 madurados. La eficacia de largo plazo aún no
  es medible.

El objetivo aprobado es **alpha real y estadísticamente creíble contra el
S&P 500**, no rentabilidad absoluta ni reducción de drawdown por sí solas.

## 2 · Metas, no-metas y anti-metas

**Meta principal.** Que las señales de compra y la operativa paper generen
alpha positivo contra SPY a 3 meses (63 sesiones), con evidencia suficiente
para descongelar compras.

**Metas secundarias.**

- Medición point-in-time reproducible y con benchmark oficial SPY.
- Reducir el ruido del Tribunal: medir qué roles y modelos aportan alpha.
- Corregir la expectativa negativa de la capa táctica.
- Mantener el sistema operativo y observable durante toda la remediación.

**No-metas.**

- No añadir proveedores de datos de pago. Se usan SEC/XBRL, OpenBB, FMP,
  Tiingo, yfinance y Alpaca.
- No reescribir el Tribunal desde cero.
- No subir exposición ni tamaño mientras dure la congelación.
- No optimizar para rentabilidad absoluta en un solo régimen.
- No usar métricas que necesiten esperar 6 meses para existir.

**Anti-metas** (fallo aunque el P&L "funcione").

- Descongelar compras sin haber medido alpha contra SPY.
- Mezclar en la misma muestra estrategias, prompts o modelos distintos.
- Elegir filtros mirando el mismo periodo que se usa para validar.
- Añadir complejidad LLM sin medir su contribución marginal.
- Declarar victoria con menos de 30 trades shadow.

## 3 · Hechos verificados que condicionan el diseño

- `market_dailyprice` tiene 3.618.024 filas y 5.723 empresas; último precio
  2026-11-12. No guarda precio ajustado ni factor de split.
- SPY existe como `Company` y tiene precios en DB, pero solo hasta 2026-10-16:
  el benchmark oficial no se está actualizando.
- `Statement` no guarda fecha de presentación (`filed_date`); solo
  `period_end`. Sin esa fecha no hay point-in-time fiable.
- `VerdictOutcome` guarda alpha contra la mediana equal-weight del universo y
  horizontes 15/30/60/90/6m. No guarda benchmark, versión de estrategia,
  snapshot de features ni versión de prompt.
- `TribunalVerdict` guarda modelo y coste, pero no confianza ni versión de
  prompt.
- `TradeBlueprint` enlaza al outcome; los estados `RESTING`/`GENERATED` están
  desincronizados de la realidad (39 RESTING frente a 1 orden viva).
- n8n tiene 17 workflows activos; el ciclo de valor y táctica (WF 08) es el
  que genera blueprints de compra. Vigía (WF 11), trailing (WF 13) y sync
  siguen siendo necesarios para gestionar posiciones abiertas.
- La web y el MCP propio llevan caídos desde 2026-11-13; los contenedores se
  crearon desde el worktree de Orca y el bind mount de `manage.py` falla.
- Kronos devuelve 503 (`model_loaded=false`) y el shadow workflow falla cada
  noche.

## 4 · Decisiones cerradas

1. **Benchmark oficial: SPY.** El equal-weight del universo se conserva como
   diagnóstico secundario, nunca como criterio de éxito.
2. **KPI principal: alpha a 63 sesiones.** 15 días es alerta temprana; 6 meses
   sigue midiéndose pero no bloquea decisiones.
3. **Compras nuevas congeladas.** Se mantienen salidas, trailing, sync y
   gestión de la posición TTC. Se cancela cualquier orden de compra viva.
4. **Sin proveedores nuevos.** Se exprimen las fuentes actuales.
5. **Shadow antes de capital.** La estrategia v2 y el LLM v3 corren en paralelo
   con fills hipotéticos; no envían órdenes.
6. **Una versión por muestra.** `strategy_version` y `prompt_version` etiquetan
   cada señal, trade y outcome. Las muestras de versiones distintas no se
   agregan.
7. **Point-in-time o exclusión.** Un dato sin fecha de disponibilidad se
   excluye del backtest; no se imputa.

## 5 · Fases

### Fase 0 · Restaurar y medir (semanas 1-2)

Objetivo: que el sistema produzca datos fiables y que la medición sea honesta.

Tareas:

1. **Infraestructura.** Recrear `web`, `mcp` y `searxng` desde el checkout
   principal. Verificar healthchecks. Mantener `n8n`, `db`, `nlp_engine` y
   `kronos` como están.
2. **Datos de precio.** Backfill de `market_dailyprice` hasta la última sesión.
   Ingesta diaria de SPY ajustado. Añadir `adj_close` y `split_factor` a
   `DailyPrice`; backfill desde Tiingo/FMP. `close` sigue siendo el precio
   bruto para ejecución.
3. **Point-in-time.** Añadir `filed_date` a `Statement`. Poblarlo desde el
   atributo `filed` de SEC companyfacts. Fallback determinista: el `Filing`
   10-K/10-Q de la misma empresa cuyo `period_of_report` coincide con
   `period_end`, eligiendo el `filing_date` más temprano posterior al cierre.
   Si no se puede resolver, la fila se excluye del backtest.
4. **Reconciliación.** Comparar los 43 blueprints resueltos y los 39 RESTING
   contra Alpaca. Cancelar órdenes de compra vivas. Marcar `STALE` lo que no
   exista en el broker. No borrar historia.
5. **Congelación.** Introducir `TACTICAL_BUY_PAUSED=true` en configuración.
   El flag se comprueba en la generación de blueprints y en `emit_orders`.
   En el WF 08 se pausa solo el nodo de generación de blueprints; el cálculo de
   anclas y el resto del ciclo siguen. Mantener WF 03, 11, 12 y 13.
6. **Medición.** Extender `VerdictOutcome` con `benchmark_symbol`,
   `horizon_days`, `strategy_version`, `feature_snapshot` y `prompt_version`.
   Añadir el horizonte de 63 sesiones. Guardar alpha contra SPY en cada
   horizonte.
7. **Baseline reproducible.** Comando `evaluate_alpha` que recalcula las 1.223
   señales y los 43 trades contra SPY y exporta un snapshot con hash. Guardar
   el informe en `docs/alpha-first/baseline.md`.
8. **Tests.** Point-in-time, benchmark SPY, horizonte 63, aislamiento de
   versiones y flag de congelación.

Entregable: sistema restaurado, baseline vs SPY reproducible y dataset
congelado.

### Fase 1 · Diagnóstico (semanas 3-4)

Objetivo: identificar qué variables tienen señal y cuáles son ruido.

Tareas:

1. **Attribution.** Alpha por veredicto, sector, capitalización, régimen,
   modelo, holding y tipo de salida. Separar compras de ventas.
2. **Factor IC.** Piotroski, Altman, valoración, calidad, momentum, tamaño y
   supply chain. Calcular IC y spread por deciles a 63 sesiones.
3. **Auditoría de salidas.** MAE/MFE, anchura del stop, tiempo hasta stop y
   coste de whipsaw. Comparar stops actuales con ATR 2,5-3,0, trailing y time
   stop.
4. **Calibración LLM.** Confianza declarada vs alpha; Brier score; coste por
   señal; contribución marginal de quant, supply, geopolítica y devil.
5. **Sensibilidad de benchmark.** SPY vs equal-weight vs sector-neutral.
   Documentar cuánto del alpha interno era artefacto.
6. **Informe de causas raíz.** Ranking con impacto estimado en pp de alpha y
   esfuerzo de corrección.

Entregable: `docs/alpha-first/diagnostico.md` con las palancas ordenadas.

### Fase 2 · Remediación cuantitativa (semanas 5-7)

Objetivo: corregir las palancas de mayor impacto sin reescribir el sistema.

Tareas:

1. **Entry gate v2.** Score compuesto mínimo, régimen SPY (precio sobre 200d o
   VIX bajo umbral), blackout de earnings (5 sesiones), liquidez mínima
   (ADV 20d > $2M), cap por sector (25%) y máximo de 10 posiciones.
2. **Sizing v2.** Riesgo fijo 0,5% de equity por trade, tamaño máximo 10% de
   equity, exposición bruta máxima 50% y sin apalancamiento.
3. **Exits v2.** Stop ATR 2,5-3,0, trailing tras +1R, time stop 20 sesiones.
   Mantener OCO en Alpaca.
4. **Backtest walk-forward.** Entrenar 2023-2024, validar 2025, testear 2026.
   Sin lookahead; usar `adj_close` y `filed_date`. Reportar alpha vs SPY,
   drawdown, profit factor y número de trades.
5. **Shadow ledger.** Nuevo modelo `ShadowTrade` en `apps/tactics`: señal,
   versión, entrada hipotética al open siguiente con 5 pb de slippage, salida,
   P&L, benchmark y estado. Si SL y TP se tocan el mismo día, se asume SL
   primero.
6. **Etiquetado.** Toda señal y trade nuevos llevan `strategy_version = "v2"`.

Entregable: estrategia v2 con backtest, shadow ledger y comparativa contra la
v1.

### Fase 3 · Remediación cualitativa y LLM (semanas 8-9)

Objetivo: que el LLM aporte señal, no narrativa.

Tareas:

1. **Routing de modelos.** Flash para extracción de hechos; pro para decisión;
   frontier solo en casos de desacuerdo o baja confianza.
2. **Prompt v3.** Rúbrica estructurada, reglas de veto explícitas, citas
   obligatorias a `FilingDocument`/`Filing10K`, devil's advocate obligatorio y
   salida con `confidence` 0-1.
3. **Grounding.** Cada afirmación material debe mapear a un chunk del filing.
   Las afirmaciones no soportadas se marcan y penalizan la confianza.
4. **Ablation de roles.** Medir contribución marginal de cada rol con el golden
   set histórico; eliminar roles sin alpha.
5. **Calibración.** Buckets de confianza vs alpha realizado. Reducir tamaño en
   confianza baja. Registrar `prompt_version` en cada veredicto.
6. **A/B.** Prompt v2 vs v3 sobre la misma cartera shadow; comparar alpha,
   coste y tasa de grounding.
7. **Coste.** Cap de $0,02 por señal; alerta si se supera.

Entregable: LLM v3 calibrado, con informe de contribución y coste.

### Fase 4 · Validación y descongelación (semanas 10-18)

Objetivo: decidir con datos si se descongela y a qué tamaño. La construcción
termina en la semana 12; la cohorte shadow necesita 63 sesiones para el gate
final, que madura hacia la semana 18. La decisión de descongelar se toma en dos
pasos para no confundir un proxy de 30 sesiones con el KPI de 3 meses.

**Gate interino (semana 12, cohorte de 30 sesiones).** Permite pasar a 25% del
tamaño, no al 100%.

| Gate | Umbral |
|---|---|
| Trades shadow cerrados | ≥ 30 |
| Señales BUY medidas a 30 sesiones | ≥ 100 |
| Alpha mediano 30 sesiones vs SPY | > 0 con IC 95% inferior > 0 |
| Hit rate compras | > 50% |
| Max drawdown shadow | < 8% |
| Profit factor shadow | > 1,2 |
| Incidencias operativas | 0 en 2 semanas |
| Coste LLM por señal | < $0,02 |

Si no se alcanzan 30 trades shadow, se extiende la fase shadow y no se
descongela. No se baja el listón para cumplir el calendario.

**Gate final (semana ~18, cohorte de 63 sesiones).** Permite pasar a 50% y
después a 100%.

| Gate | Umbral |
|---|---|
| Trades shadow cerrados | ≥ 30 |
| Señales BUY medidas a 63 sesiones | ≥ 100 |
| Alpha mediano 63 sesiones vs SPY | > 0 con IC 95% inferior > 0 |
| Alpha mediano 63 sesiones vs SPY (objetivo) | > +2 pp |
| Max drawdown shadow | < 8% |
| Profit factor shadow | > 1,2 |

Descongelación escalonada:

1. Gate interino superado: 25% del tamaño durante 4 semanas.
2. Gate final superado: 50% durante 4 semanas.
3. 100% solo con alpha positivo sostenido y drawdown < 5%.

Parada automática si el drawdown supera 5% o el alpha de 20 trades es negativo.
El flag `TACTICAL_BUY_PAUSED` vuelve a `true` sin desplegar código.

Entregable: informe interino en la semana 12, informe final en la semana 18 y
decisión documentada de tamaño.

## 6 · Obtención de datos con fuentes actuales

| Dato | Fuente | Campos / uso |
|---|---|---|
| SPY diario ajustado | Tiingo / FMP; contraste Alpaca | `adj_close`, benchmark oficial |
| Earnings dates | FMP earnings calendar | fecha, hora, EPS/revenue estimate; blackout |
| VIX diario | CBOE vía OpenBB | régimen; fallback SPY vs 200d |
| ADV y liquidez | `DailyPrice` volumen × close | filtro de liquidez |
| Splits y dividendos | Tiingo / FMP | `adj_close`, `split_factor` |
| Fecha de presentación | SEC companyfacts `filed`; fallback `Filing.filing_date` | point-in-time |
| 10-K / 10-Q texto | SEC EDGAR | grounding y NLP; solo universo, con rate limit |
| Sector y market cap | FMP profile / SEC | attribution y caps |
| Insider y 13F | Ya existente | contexto cualitativo |
| Precios intradía | Alpaca | ejecución y slippage |

No se añaden proveedores. Si una fuente actual no cubre un campo, se documenta
la limitación y se excluye del backtest; no se imputa.

## 7 · Cambios técnicos

### Modelos

- `apps/fundamentals/models.py::Statement`: añadir `filed_date` (nullable,
  indexado).
- `apps/market/models.py::DailyPrice`: añadir `adj_close` y `split_factor`
  (nullable).
- `apps/supply_chain/models.py::TribunalVerdict`: añadir `prompt_version`,
  `strategy_version` y `confidence`.
- `apps/supply_chain/models.py::VerdictOutcome`: añadir `benchmark_symbol`,
  `horizon_days`, `strategy_version`, `feature_snapshot` y `prompt_version`.
- `apps/tactics/models.py`: nuevo `ShadowTrade` con señal, versión, fechas,
  precios, P&L, benchmark y estado.

### Servicios

- `apps/supply_chain/services/outcomes.py`: `benchmark_return` usa SPY
  (`adj_close`, fallback `close`); horizontes `(15, 30, 63, 90)` más 6m;
  alpha guardado con `benchmark_symbol`.
- Nuevo `apps/supply_chain/services/alpha.py`: cálculo de alpha, IC, bootstrap
  CI y scorecard por dirección y versión.
- `apps/tactics/services/generation.py` y `apps/broker/management/commands/emit_orders.py`:
  respetar `TACTICAL_BUY_PAUSED`.
- Nuevo `apps/tactics/services/shadow.py`: fills hipotéticos, exits y
  evaluación.

### Admin y API

- Nueva pantalla `/admin/experimentos/`: shadow trades, alpha vs SPY por
  versión, calibración LLM y gates.
- `/api/v1/tribunal/scorecard` acepta `benchmark=spy|equal_weight` y
  `strategy_version`.
- `/api/v1/tactics/shadow` de solo lectura para el ledger shadow.

### n8n y scripts

- Pausar WF 08 (ciclo de valor y táctica). Mantener 03, 11, 12 y 13.
- Nuevo WF diario de evaluación shadow y reporte semanal de alpha.
- Scripts: `backfill_benchmark`, `backfill_filed_dates`, `evaluate_alpha`,
  `shadow_report`, `gate_check`.
- El reporte semanal incluye alpha vs SPY, no solo P&L.

### Tests

- `tests/test_alpha.py`: benchmark SPY, horizonte 63, bootstrap y scorecard.
- `tests/test_point_in_time.py`: `filed_date`, exclusión de filas sin fecha y
  ausencia de lookahead.
- `tests/test_shadow.py`: fills, slippage, orden SL/TP y time stop.
- `tests/test_buy_freeze.py`: el flag bloquea generación y emisión, pero no
  salidas ni trailing.
- Extender `tests/test_outcomes.py` y `tests/test_fast_outcomes.py`.

## 8 · Calendario y entregables

| Semanas | Foco | Entregable |
|---|---|---|
| 1-2 | Restaurar y medir | Baseline vs SPY reproducible + dataset congelado |
| 3-4 | Diagnóstico | Ranking de causas raíz con impacto en pp |
| 5-7 | Cuantitativo | Estrategia v2 + backtest + shadow ledger |
| 8-9 | LLM | Prompt v3 + calibración + A/B |
| 10-12 | Validación interina | Gate de 30 sesiones y decisión de 25% |
| 13-18 | Maduración 63 sesiones | Gate final y decisión de 50-100% |

## 9 · Riesgos y limitaciones

- **Sesgo de supervivencia.** El universo actual no incluye empresas
  deslistadas. El backtest será optimista; se documenta y no se corrige con
  datos inventados.
- **Muestra pequeña.** 43 trades y diez semanas no prueban nada. Los gates
  exigen 30 trades shadow y 100 señales.
- **Sobreajuste.** Walk-forward, congelación de muestra y una sola versión por
  muestra lo mitigan, no lo eliminan.
- **Régimen.** Septiembre fue excepcional. El análisis separa régimen y no
  extrapola un solo mes.
- **Datos.** FMP/Tiingo tienen límites de rate y coberturas distintas. Se
  cachea en DB y se contrasta con Alpaca.
- **Operación.** El sistema lleva días caído. La Fase 0 es prerrequisito, no un
  extra.
- **LLM.** Más prompt no es más señal. Se mide contribución marginal y coste;
  se elimina lo que no aporte.
- **Benchmark.** SPY es un índice de grandes empresas; el universo es
  small/mid. El alpha contra SPY puede ser estructuralmente negativo por
  composición. Si el diagnóstico lo confirma, se añadirá un benchmark
  sector-neutral como diagnóstico, sin cambiar el KPI.

## 10 · Definición de terminado

- Baseline reproducible con hash y comando único.
- SPY actualizado a diario y usado como benchmark oficial.
- Outcomes a 63 sesiones funcionando para todas las señales nuevas.
- Compras congeladas por flag y workflows de compra pausados.
- Estrategia v2 y LLM v3 medidos en shadow con ≥ 30 trades.
- Gate interino de 30 sesiones documentado en la semana 12.
- Gate final de 63 sesiones documentado en la semana 18.
- Decisión explícita de tamaño: 25%, 50%, 100% o rechazo.
- Tests de alpha, point-in-time, shadow y freeze en verde.
- Documentación de operador actualizada con el nuevo calendario y KPIs.

