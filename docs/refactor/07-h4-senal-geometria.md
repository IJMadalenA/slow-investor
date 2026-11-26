# Etapa H4 — Muro de valoración y geometría del riesgo

Estado: **borrador de diseño**, pendiente de aprobación. Solo lectura: no opera, no cambia parámetros, no escribe tablas.

Antecede: `02-decision.md` (decisión 2026-11-26). Línea base: `baselines/2026-11-26.md`.

## Pregunta

El sistema no falla por capital ni por ejecución. Falla porque la señal que sobrevive al filtro pierde. Dos sub-hipótesis, en este orden:

| ID | Pregunta | Si es cierta |
|----|----------|--------------|
| 4A | ¿El filtro de valoración protege o descarta el alpha? | Si protege: el problema es el Tribunal (entrada tardía). Si descarta: el problema es el Fair Value. |
| 4B | ¿Existe alguna geometría TP/SL positiva para esta señal? | Si existe: se propone cambio de stops con validación. Si no: la señal no es recuperable a esta cadencia. |

4A manda: si el filtro descarta alpha, optimizar la geometría de una señal mutilada es inútil.

## 4A — Cohorte de abortos por valoración

### Población

`SystemEvent` con `kind=TACTICS`, `dedup_key` contiene `:ABORT:`, y causa `valoracion` según `abort_cause()` de `execution_metrics`. Periodo configurable, default 90 días.

Limitaciones que se reportan, no se esconden:

- El dedup registra un evento por "mundo" (ticker + fingerprint), no por intento diario. La cohorte es una **muestra de primeras apariciones**, no el universo de 496 decisiones.
- Eventos sin `company` o sin precio en la fecha del evento se excluyen y se cuentan en `sin_company` / `sin_precio`.

### Anclaje

- `anchor_date = event.created_at.date()`.
- `anchor_close` = último `DailyPrice.close` con `trade_date <= anchor_date` (ventana de 10 días hacia atrás).
- Serie posterior: las 30 sesiones siguientes, ordenadas por `trade_date`.

### Métricas por aborto

| Métrica | Fórmula |
|---------|---------|
| `ret_15`, `ret_30` | `close(h) / anchor_close − 1` |
| `mfe_15`, `mfe_30` | `max(high) / anchor_close − 1` |
| `mae_15`, `mae_30` | `min(low) / anchor_close − 1` |
| `touch_plus_10` | `mfe_30 >= 0.10` |

Agregados: mediana y media de cada métrica, % con `ret_30 > 0`, % con `mfe_30 ≥ 10%`.

### Control

La misma medición sobre la cohorte operada: blueprints con `broker_filled_avg_price`, anclados en el cierre de su fecha de fill, ventana de 15/30 sesiones.

### Regla de decisión

| Condición | Lectura | Siguiente etapa |
|-----------|---------|-----------------|
| `median(ret_30)` abortados > operados **y** `mfe_30` abortados > operados | El filtro descarta alpha | Auditar el modelo de Fair Value y el margen de seguridad |
| `median(ret_30)` abortados < operados | El filtro protege | Auditar el Tribunal: compra techos y cambios de régimen |
| Ambos negativos | La señal no tiene edge | No optimizar; reconsiderar la cadencia o la fuente |

## 4B — Geometría TP/SL sobre fills reales

### Población

Blueprints con `broker_filled_avg_price` no nulo. Entrada = precio de fill. Fecha de entrada = primer `DailyPrice` con `trade_date >= submitted_at.date()` (fallback `created_at`). Sin precio posterior → excluido y contado.

### Simulación

Por cada trade y cada celda de la rejilla:

1. Recorrer barras en orden desde la entrada, máximo 60 sesiones.
2. Si en una barra `low <= SL` y `high >= TP`, asumir **SL primero**. Es la hipótesis conservadora; el intrabar no revela el orden.
3. Si toca un nivel, salir a ese precio exacto (sin slippage).
4. Si no toca ninguno en 60 sesiones, salir al último cierre (time stop) y marcarlo.

`pnl_R = (exit − entry) / sl_distance`. `sl_distance` se deriva del stop de la celda, no del `stop_distance` real.

### Rejillas

Primaria, en unidades ATR (la unidad nativa del sistema): SL ∈ {1.0, 1.5, 2.0, 2.5, 3.0} × `atr_value`; TP = RR × SL con RR ∈ {0.5, 1.0, 1.5, 2.0, 3.0}.

Secundaria, porcentual (la que pidió el operador): SL ∈ {5, 7.5, 10, 12.5, 15, 20}% y TP ∈ {5, 7.5, 10, 12.5, 15, 20}%.

### Métricas por celda

`n`, `wins`, `win_rate_pct`, `expectancy_R`, `median_R`, `total_R`, `max_drawdown_R`, `pct_time_stop`.

### Control de sanidad

La celda equivalente a la geometría viva (SL = 2×ATR, TP = 1.5×SL) debe reproducir aproximadamente el resultado real (media R ≈ −0.12). Si no lo hace, el simulador está mal y el resto del informe no vale.

### Regla de decisión

Una celda solo es candidata si:

- `n ≥ 20` (con 44 trades, muchas celdas no califican);
- `expectancy_R > 0` tras descontar 0.15R por slippage y fees;
- mantiene el signo al partir la muestra por tiempo: primeros 60 días vs últimos 30 (out-of-sample simple).

Sin las tres, no hay propuesta de cambio. La rejilla es exploratoria: elegir el máximo de 30 celdas sobre 44 trades es sobreajuste hasta que el out-of-sample lo confirme.

## Entregables

| Pieza | Archivo |
|-------|---------|
| Servicio de solo lectura | `apps/tactics/services/h4_diagnostic.py` |
| Comando | `apps/tactics/management/commands/h4_diagnostic.py` (`--days`, `--save`) |
| Tests | `tests/test_h4_diagnostic.py` |
| Informe | `docs/refactor/baselines/YYYY-MM-DD-h4.md` |

El comando imprime las dos secciones y, con `--save`, escribe el Markdown. Exit code 0 siempre; los problemas se reportan dentro.

## Tests

1. 4A: un aborto con precio que sube 12% en 20 sesiones → `mfe_30 ≥ 10%` y `touch_plus_10` verdadero.
2. 4A: evento sin company → contado en `sin_company`, no rompe.
3. 4A: cohorte operada y cohorte abortada con retornos distintos → la comparación los separa.
4. 4B: trade con TP tocado en la barra 3 → `pnl_R = RR` exacto.
5. 4B: barra que toca TP y SL → sale por SL (conservador).
6. 4B: time stop a 60 sesiones → `pct_time_stop` lo cuenta.
7. Solo lectura: contar filas antes/después.

## Criterio de aceptación

- Corre en < 10 s sobre la base real.
- 4A reporta `n`, `sin_company`, `sin_precio` y las medianas por horizonte.
- 4B reporta la rejilla completa con `n` por celda y el control de sanidad.
- Ninguna escritura.
- `ruff`, `ty`, `pytest` verdes.

## Fuera de alcance

- Cambiar `ENTRY_DIP_ATR`, `ATR_MULTIPLE`, `RR_MIN` o el Fair Value.
- Operar o enviar órdenes.
- Promover una geometría sin validación paper de 30 días (`06-validacion.md`).

## Riesgos

| Riesgo | Mitigación |
|--------|------------|
| Dedup sesga la cohorte 4A hacia primeras apariciones | Se etiqueta `lower_bound`; si la señal es ambigua, se abre la tabla de corridas |
| Intrabar ambiguo | SL primero, siempre |
| 44 trades: rejilla sobreajustada | Split temporal + mínimo n=20 + haircut 0.15R |
| El filtro aborta por Fair Value desactualizado y no por valoración real | 4A mide el efecto; si el filtro protege, se audita el Tribunal, no el FV |

## Resultados 2026-11-26 (ejecutado)

Informe: `baselines/2026-11-26-h4.md`.

**4A — 496 abortos por valoración** (453 evaluados, 43 sin precio; 247 con ventana corta):

- ret 30d mediana **−1.91%** (ventana completa n=206: −1.91%).
- MFE 30d **+6.05%**, MAE 30d **−7.63%**; 34.22% tocó +10% en algún momento.
- Hipotético con geometría base (SL 2×ATR, TP 1.5R): **−0.02R** de expectancy, **−9.22R** total, 30.68% de acierto.
- Control operado: ret 30d −1.86%, expectancy real **−0.12R**.

Lectura: el filtro **no roba alpha**. Los abortados no superan a los operados (−1.91% vs −1.86%) y, si se hubieran operado con la geometría base, el resultado agregado habría sido negativo (−9.22R). El filtro evita operaciones que tampoco tenían edge.

**4B — 44 fills, rejilla completa:**

- Control de sanidad: real −0.12R vs simulado −0.02R (delta +0.10R, OK).
- Ninguna celda pasa los cinco filtros (n≥20, acierto≥20%, racha≤10, neta>0, OOS>0).
- Mejor celda: SL 2×ATR / TP 3R → +0.22R bruto, +0.07R neto, acierto 38.64%, racha 5, **OOS no**.

Lectura: la señal actual no tiene una geometría estable. El geometry-shopping sobre 44 trades produce una celda apenas positiva en muestra completa que no sobrevive al corte temporal.

**Conclusión:** ni el Fair Value ni los stops son el cuello de botella recuperable. El problema es el generador de señal (Tribunal: compra techos y cambios de régimen). La siguiente línea debe atacar régimen/timing de entrada, no la valoración ni la geometría.
