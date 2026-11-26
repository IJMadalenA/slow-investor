# Etapa 05 — Compuerta B (rama H3)

Se implementa solo si la etapa 02 elige H3. Una palanca: **el umbral de la compuerta del Juez**.

## Hipótesis

`_BP_GATE_PCT = 0.15`: cualquier posición que supere el 15% del buying power libre exige un segundo dictamen LLM. Si esa compuerta aborta posiciones que el sizing ya había acotado por riesgo, está frenando operaciones viables.

## Diagnóstico previo

Antes de tocar el umbral, separar los abortos:

- `veto del Juez`: el segundo dictamen dijo NO. No es un problema de umbral; es señal. **No se toca el umbral** si dominan estos.
- `Juez inaccesible`: fallo del LLM. Es un problema de disponibilidad, no de riesgo. Se arregla con reintento/fallback, no subiendo el umbral.
- `sin buying power`: lectura fallida de la cuenta. Es un fallo de datos; se arregla en la fuente.

Solo si dominan los casos donde el Juez **ratifica** y aun así la operación no procede por otro motivo, o si el volumen de llamadas al Juez es el coste real, se justifica cambiar el umbral.

## Cambio propuesto

`_BP_GATE_PCT: 0.15 → 0.25`.

Justificación: el sizing ya limita el riesgo al stop (0.5–2% del equity) y el peso por nivel. La compuerta existe para detectar posiciones desproporcionadas, no para bloquear cualquier posición grande. Con stops de 2×ATR, una posición del 20% del buying power puede arriesgar solo 1% del equity.

Alternativa considerada y no elegida: sustituir el umbral por una comprobación de riesgo (`position_value × stop_distance_pct ≤ equity × 2%`). Es más correcta, pero cambia la semántica de la compuerta y exige reentrenar la expectativa del operador; se evalúa en una etapa posterior si 0.25 no basta.

## Invariantes

- La compuerta sigue siendo **fail-closed**: sin buying power legible, sin informes o con Juez inaccesible, no se opera.
- El Juez sigue recibiendo los mismos informes y la misma memoria (`past_lessons`).
- El cap por nivel y el cap agregado por empresa siguen vigentes; la compuerta no los reemplaza.

## Métrica de aceptación (30 días paper)

| Métrica | Objetivo |
|---------|----------|
| Abortos de compuerta / BUY elegibles | ≤ 5% |
| Llamadas al Juez por día | ≤ 3 (medido en `SystemEvent` tipo LLM) |
| `max_dd_pct` | ≤ línea base + 2 pp |
| `expectancy_pct` | ≥ línea base |
| Posiciones que superan el cap de nivel | 0 (invariante, no métrica) |

## Rollback

`_BP_GATE_PCT = 0.15`. Sin migración. Los eventos de veto/ratificación quedan como historia.

## Riesgo conocido

Subir el umbral confía más en el sizing determinista y menos en la segunda instancia LLM. Si la etapa 06 muestra un DD peor, el umbral vuelve a 0.15 sin discusión.
