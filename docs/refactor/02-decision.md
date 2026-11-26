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
