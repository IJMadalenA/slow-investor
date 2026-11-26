# Etapa 00 — Línea base de ejecución

Objetivo: saber **por qué** el rendimiento es bajo antes de mover una sola palanca.

## Hipótesis a discriminar

| ID | Hipótesis | Qué la confirmaría |
|----|-----------|--------------------|
| H1 | El techo de heat (6%) impide desplegar capital | Heat pico ≥ 5.4% en ≥ 20% de los días del periodo |
| H2 | El LIMIT a −0.5×ATR no llena y la intención muere | Fill real de RESTING < 50% y fill simulado a 5 sesiones ≥ 70% |
| H3 | La compuerta B (15% del buying power) aborta posiciones viables | Abortos de compuerta ≥ 10% de los veredictos BUY elegibles |
| H4 | Ninguna de las anteriores: el capital está desplegado y el problema es la señal o la salida | Utilización de capital > 80% y heat < 3% |

## Enfoques considerados

| Enfoque | Ventaja | Coste | Decisión |
|---------|---------|-------|----------|
| **A. Analizador de solo lectura** sobre `TradeBlueprint`, `Position`, `DailyPrice`, `SystemEvent`, `TradeAutopsy` | Cero migraciones, cero escrituras, reproducible offline | Los abortos vienen deduplicados: cuentan mundos distintos, no intentos por día | **Elegido** |
| B. Tabla de telemetría por corrida escrita desde el motor | Tasas exactas en el tiempo | Migración + escritura en el camino caliente + no hay histórico que backfillear | Solo si A demuestra que hacen falta tasas |
| C. Verdad del broker (activities, fees) como fuente primaria | Costes y fills reales | Requiere red y credenciales; no explica abortos | Etapa posterior de conciliación |

A responde H1 y H2 con datos completos (blueprints + precios) y H3 como cota inferior (los abortos existen o no). B se activa únicamente si H1/H2 quedan indeterminadas por falta de serie temporal.

## Métricas

Periodo configurable, por defecto 90 días. Todas las fechas en UTC, todos los importes en `Decimal`.

### 1. Tesoro real vs nominal

`equity_base()` usa `TACTICAL_NOMINAL_EQUITY`, no la cuenta real. La línea base compara ambos:

- `equity_broker`, `cash`, `buying_power` desde `AlpacaService.get_account()`.
- `equity_nominal` desde settings.
- `delta_pct = (nominal − broker) / broker × 100`.

Si `|delta_pct| > 10%`, se marca **ALERTA**: todos los caps (riesgo, peso, heat, compuerta) están calculados sobre un capital que no existe.

Fallback sin broker: se reporta `equity_base()` y se marca la sección como `SIN_BROKER`.

### 2. Ocupación y heat

- `deployed_cost = Σ position_value` de blueprints FILLED con `oco_resolved_at` nulo.
- `idle_pct = cash / equity_broker × 100`.
- `heat_now = heat_used()`; `heat_pct = heat_now / equity_broker × 100`.
- Serie diaria reconstruida sin escrituras: para cada día D, suma de `capital_at_risk` de blueprints con `created_at ≤ D` y (`oco_resolved_at` nulo o `> D`), sobre `equity_value` del blueprint. Reporta `heat_peak_pct`, mediana y días con heat ≥ 90% del cap.
- Misma reconstrucción para `deployed_cost` sobre `equity_value`, para la curva de capital desplegado.

### 3. Embudo

- Veredictos BUY vigentes en el periodo (`VerdictOutcome` + `TribunalVerdict`).
- Blueprints creados, por `status` y por `order_status`.
- Abortos: `SystemEvent` con `dedup_key` que contiene `:ABORT:`, agrupados por causa. Clasificador por prefijo del mensaje:

| Causa | Prefijos |
|-------|----------|
| datos | `sin ATR`, `volatilidad degenerada`, `sin precio de entrada` |
| valoración | `sin ancla fundamental`, `sin margen de seguridad`, `falta de margen de seguridad`, `penny stock` |
| heat | `límite de calor` |
| sizing/cap | `sin acciones dimensionables`, `ABORTED_BY_RISK`, `cap agregado` |
| compuerta B | `veto del Juez`, `Juez inaccesible`, `sin buying power` |
| equity | `sin equity base` |
| otro | cualquier otro |

Se reporta el conteo y se etiqueta **cota inferior** (el dedup evita re-alertar el mismo mundo).

### 4. Fills del LIMIT

Para cada blueprint RESTING creado en el periodo:

- `fill_real`: llegó a `order_status=FILLED`.
- `fill_simulado_5d`: algún `DailyPrice.low` de las 5 sesiones siguientes es ≤ `limit_price`.
- `fill_simulado_10d`: ídem a 10 sesiones.
- `dias_hasta_fill`: primera sesión que cruza el límite.
- `distancia_atr = (entry_market − limit_price) / atr_value` (debe ser ≈ 0.5 por diseño).
- `fill_gap = fill_simulado_5d − fill_real`: si es grande, el problema es operativo (orden no colocada o cancelada), no el precio.

### 5. Resultados por causa

Sobre blueprints con `oco_resolved_at` no nulo:

- `n`, `tp`, `sl`, `win_rate = tp / n`.
- `pnl_pct = (exit_price − broker_filled_avg_price) / broker_filled_avg_price × 100`.
- `pnl_usd = (exit_price − broker_filled_avg_price) × broker_filled_qty`.
- `r_multiple = (exit_price − broker_filled_avg_price) / stop_distance` (la distancia inicial está congelada en el blueprint; el trailing no la altera).
- `expectancy_pct = win_rate × avg_win + (1 − win_rate) × avg_loss`.
- `dias_en_mercado`: desde `created_at` hasta `oco_resolved_at` (el fill exacto no se persiste; se etiqueta como aproximación).
- Distribución de `TradeAutopsy.classification` entre salidas por SL: `stop_estrecho`, `tesis_rota`, `correcto`.

### 6. Tiempo en mercado

- Días del periodo con al menos una `Position` ACTIVE / días del periodo.
- `capital_days = Σ position_value × días_vivo`; `capital_days_pct = capital_days / (equity_broker × días)`.
- Mediana de días en mercado de las posiciones cerradas.

## Entregables

1. `apps/tactics/services/execution_metrics.py`: funciones puras de cálculo sobre ORM. Sin escrituras, sin red (el broker entra por parámetro opcional).
2. `apps/tactics/management/commands/tactical_report.py`: imprime el informe en texto; `--days`, `--no-broker` (degrada a `SIN_BROKER`), `--save`.
3. Sección "Ejecución" en `config/admin_views.py::diagnostico_overview` y su template: los seis bloques en formato compacto.
4. Test `tests/test_execution_metrics.py`: un blueprint RESTING que llena, uno que no, una salida TP y una SL; verifica fill rate, expectancy y R múltiplo con valores calculados a mano.

## Criterio de aceptación

- El comando corre contra la base real en < 5 s.
- Los seis bloques salen completos o marcados `SIN_DATOS` con el motivo; nunca ceros silenciosos.
- El test pasa y cubre las cuatro clasificaciones del embudo.
- La salida permite responder H1–H4 sin consultar código.

## Limitaciones declaradas

- `shortcut:` abortos deduplicados, contar intentos por día requiere tabla de corridas (enfoque B); actualizar si H3 queda indeterminada.
- `shortcut:` PnL bruto, sin fees ni slippage; se añaden en la etapa de conciliación con `get_trade_activities`.
- `shortcut:` `dias_en_mercado` se mide desde la creación del blueprint, no desde el fill; el broker no expone el fill por blueprint sin otra llamada.
