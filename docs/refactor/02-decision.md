# Etapa 02 — Decisión con datos

Objetivo: elegir **una** palanca y descartar las otras con números, no con intuición. Esta etapa no escribe código de negocio; produce una decisión firmada.

## Insumos

El informe de la etapa 00 (`tactical_report --days 90`) más el estado de la etapa 01.

## Precedencia

Se evalúa en este orden. La primera condición que se cumple decide.

### 0. Corrección de capital (no es palanca)

Si `|equity_nominal − equity_broker| / equity_broker > 10%`:

- **No se elige palanca.** Primero se alinea `TACTICAL_NOMINAL_EQUITY` con la cuenta real, o se cambia `equity_base()` para leer el broker.
- Motivo: todos los caps (riesgo, peso, heat, compuerta) se calculan sobre un capital ficticio. Cualquier medición de ocupación sería inválida.
- Criterio de cierre: `delta_pct ≤ 1%` en dos corridas consecutivas.

### 1. Fills (H2) — el LIMIT no llena

Condición: `fill_real < 50%` en el periodo.

Sub-casos:

- `fill_simulado_5d ≥ 70%` → el precio sí cruzó; el problema es operativo (orden no colocada, cancelada por tesis, o latencia entre generación y envío). La rama 04 se enfoca en el envío y la vida de la orden, no en el precio.
- `fill_simulado_5d < 50%` → el precio no cruzó: el −0.5×ATR es demasiado profundo para el régimen actual. La rama 04 se enfoca en la geometría de entrada.

### 2. Heat (H1) — el techo de 6% muerde

Condición: `heat_peak_pct ≥ 5.4%` en ≥ 20% de los días del periodo.

- Rama 03. Si además `idle_pct < 40%`, el techo no es el problema: se cumple H4 y se descarta 03.

### 3. Compuerta B (H3) — el Juez frena

Condición: abortos de compuerta ≥ 10% de los veredictos BUY elegibles, o al menos un aborto con `position_value` entre 15% y 25% del buying power.

- Rama 05.

### 4. Ninguna (H4) — capital desplegado y resultado bajo

Condición: `idle_pct ≤ 20%`, heat < 3%, fills ≥ 50%, compuerta < 10%.

- Las ramas 03/04/05 se descartan. El problema está en la señal o en la salida.
- Se abre una etapa nueva (fuera de este documento) con su propia línea base: señal (régimen/momentum/Kronos) o salidas (trailing por evento, stop temporal, TP parcial).

## Registro de la decisión

Se añade al final de este archivo:

```
## Decisión YYYY-MM-DD

Periodo: 90 días (desde / hasta)
| Hipótesis | Métrica | Valor | Veredicto |
|-----------|---------|-------|-----------|
| H1 heat   | heat_peak_pct / días ≥90% cap | | |
| H2 fills  | fill_real / fill_simulado_5d | | |
| H3 juez   | abortos / BUY elegibles | | |
| H4        | idle_pct | | |

Rama elegida: 0X
Descartadas: ...
Firmado: operador
```

## Criterio de aceptación

- Cada fila de la tabla tiene un número tomado del informe, no una estimación.
- La rama elegida tiene su documento con invariantes y métrica de aceptación ya completados.
- Si la decisión es "no tocar nada", también se firma y se explica qué falta medir.

## Decisión 2026-11-26 — H4: señal, valoración y geometría

Periodo: 90 días (2026-08-29 → 2026-11-26). Informe: `baselines/2026-11-26.md`.

| Hipótesis | Métrica | Valor | Veredicto |
|-----------|---------|-------|-----------|
| H1 heat | heat pico / días ≥90% del cap | 5.02% / 0 de 90 | ❌ Rechazada |
| H2 fills | fill real / fill simulado 5d | 92.11% / 81.58% | ❌ Rechazada |
| H3 compuerta | abortos de compuerta / BUY elegibles | 0 / 446 | ❌ Rechazada |
| H4 | idle / expectancy | 100% / −1.58% | ✅ Seleccionada |

Capital: equity 99,439.71 vs nominal 100,000.00 (delta 0.56%). Sin alerta: los caps se calculan sobre capital real.

### Por qué se descartan las tres ramas

- **03 (heat)**: el pico fue 5.02% sobre un cap de 6% y ningún día llegó al 90%. El techo nunca mordió; subirlo no cambia nada.
- **04 (fills)**: 92.11% de los LIMIT llenaron, a 0.5 ATR del cierre previo. La microestructura funciona; abaratar la entrada solo mejora un sistema que ya llena.
- **05 (compuerta)**: cero abortos de compuerta en 446 veredictos BUY. El Juez no frena ninguna operación.

### Por qué H4

- **El capital no es el problema**: hoy hay 100% de liquidez y 85.56% de los días tuvieron al menos una posición. El sistema opera; pierde.
- **La valoración es el muro**: 496 de 713 abortos (70%) son `valoracion`. El filtro decide más que el Tribunal.
- **La geometría no paga**: con RR 1.5 el break-even exige 40% de acierto. El win rate observado es 29.55% y la expectancy −1.58% por operación. Aun llenando el 100% de las entradas, la señal actual drena la cuenta.
- **La autopsia acusa a la entrada, no al stop**: 15 `tesis_rota` contra 4 `stop_estrecho`. El precio no recuperó tras tocar el stop: se compra en techos o en cambios de régimen, no se sufre un barrido de volatilidad.

Conclusión: antes de tocar heat, fills o compuerta hay que responder si el filtro de valoración protege o roba el alpha, y si existe alguna geometría TP/SL positiva para esta señal. Eso es la etapa H4 (`07-h4-senal-geometria.md`).

Rama elegida: **H4**.
Descartadas: **03, 04, 05**.
Firmado: operador, 2026-11-26.

## Resultado H4 — cierre de valoración y geometría

Ejecutado el 2026-11-26. Informe: `baselines/2026-11-26-h4.md`. Commit: `6765bd8`.

### 4A — El filtro de valoración no roba alpha

| Métrica | Abortados | Operados (control) |
|---------|-----------|--------------------|
| ret 30d mediana | **−1.91%** | −1.86% |
| MFE 30d | +6.05% | — |
| MAE 30d | −7.63% | — |
| Expectancy con geometría base | **−0.02R** (total −9.22R) | **−0.12R** |
| Acierto | 30.68% | 29.55% |

Cobertura: 453 evaluados de 496; 206 con ventana completa de 30 sesiones; 247 ventanas cortas por ingesta bajo demanda. El subconjunto completo reproduce el mismo ret 30d.

Veredicto: **el filtro protege, no descarta alpha**. Los abortados no superan a los operados y, operados con la geometría base, habrían perdido −9.22R. No se relaja el Fair Value ni el margen de seguridad: no hay evidencia de que estén bloqueando ganancias.

Nota metodológica: la expectancy hipotética entra al cierre del ancla, no al LIMIT −0.5 ATR; en un mercado bajista es una cota conservadora, no optimista.

### 4B — Ninguna geometría mecánica es viable

- 44 fills simulados, control de sanidad OK (real −0.12R vs simulado −0.02R).
- 61 celdas (25 ATR + 36 porcentuales): **ninguna** cumple n≥20, acierto≥20%, racha≤10, expectancy neta>0 y OOS>0.
- Mejor celda: SL 2×ATR / TP 3R → +0.22R bruto, +0.07R neto, acierto 38.64%, racha 5, **falla out-of-sample**.
- Mejor porcentual: SL 7.5% / TP 20% → +0.03R neta, también falla OOS.

Veredicto: **no se tocan los stops**. El máximo de la rejilla sobre 44 trades es sobreajuste; el corte temporal lo desmiente.

### Consecuencia

Quedan cerradas las dos hipótesis de esta línea:

- El Fair Value no es el cuello de botella recuperable.
- La geometría TP/SL no rescata la señal.

Lo que queda es el **generador de señal**: el Tribunal compra en techos o cambios de régimen (15 `tesis_rota` contra 4 `stop_estrecho`). La siguiente línea ataca régimen y timing de entrada; no valoración, no stops, no capital.

Estado: línea H4 cerrada. Etapa siguiente **no abierta**; requiere diseño propio y aprobación.

Firmado: operador, 2026-11-26.
