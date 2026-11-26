# Etapa 04 — Fills del LIMIT (rama H2)

Se implementa solo si la etapa 02 elige H2. Una palanca: **la geometría de la orden de entrada**.

## Diagnóstico previo obligatorio

La etapa 02 distingue dos causas con el mismo síntoma:

| Causa | Señal en la línea base | Arreglo |
|-------|------------------------|---------|
| Precio | `fill_simulado_5d < 50%` | Acercar el LIMIT al mercado |
| Operativa | `fill_simulado_5d ≥ 70%` y `fill_real < 50%` | Garantizar que la orden esté viva desde la generación hasta su resolución |

Solo se aplica la rama que corresponda. No ambas.

## 04A — Precio: acercar la entrada

Hoy: `entry_limit = close − 0.5×ATR` (`ENTRY_DIP_ATR = 0.50`).

Cambio propuesto: `ENTRY_DIP_ATR = 0.25`. Un solo número.

Alternativas descartadas por ahora:

- LIMIT al cierre (`0.0`): llena casi siempre, pero paga el precio de mercado y reduce el margen de seguridad.
- Orden escalonada (mitad al cierre, mitad al dip): duplica el ciclo de vida de órdenes y el estado local; se evalúa solo si 0.25 no alcanza.

## 04B — Operativa: la orden no estaba viva

Revisar en este orden:

1. `run_blueprint_engine` genera RESTING pero ¿quién envía la orden a Alpaca? Confirmar que el envío es inmediato a la generación y no depende de un pase posterior.
2. `entry_tif = GTC` en RESTING: la orden no debe expirar al cierre.
3. Cancelación por tesis: `run_blueprint_engine` cancela RESTING cuando la tesis muere. Medir cuántos fills simulados ocurrieron **después** de esa cancelación; si es alto, el problema es la ventana tesis/orden, no el precio.
4. Latencia generación→envío: si el LIMIT se envía con el precio ya cruzado, el fill es inmediato; si se envía tarde, se pierde el dip.

El arreglo de 04B no cambia constantes de riesgo: cambia el momento del envío. Debe mantener la idempotencia por `client_order_id` (uuid5) y el cancel-then-mark.

## Invariantes

- `TP ≤ fair value` sigue siendo aborto duro. Acercar la entrada no relaja la Ley 3.
- SL = entrada − 2×ATR se recalcula sobre la entrada nueva; la distancia al stop no se toca.
- El sizing sigue siendo consecuencia de la distancia al stop.
- La compuerta B audita la posición resultante, que puede crecer al subir la entrada; el cap por nivel y el cap agregado siguen mandando.

## Métrica de aceptación (30 días paper)

| Métrica | Objetivo |
|---------|----------|
| `fill_real` de RESTING | ≥ 70% (desde < 50%) |
| `dias_hasta_fill` mediana | ≤ 5 sesiones |
| Abortos por `TP > fair value` | no aumentar más de 5 pp |
| `entry_slippage` (fill vs cierre del día) | no empeorar más de 0.25×ATR |
| `expectancy_pct` | ≥ línea base |

Si el fill sube pero el slippage o la expectancy empeoran fuera de tolerancia, se revierte: llenar más caro no es rendimiento.

## Rollback

`ENTRY_DIP_ATR = 0.50`. Para 04B, revertir el cambio de envío y dejar el comportamiento anterior; no hay migración.

## Riesgo conocido

Un LIMIT más cercano llena en caídas pequeñas que antes se ignoraban. Puede aumentar el número de posiciones que tocan stop por ruido. La etapa 06 compara `stop_estrecho` de la autopsia contra la línea base.
