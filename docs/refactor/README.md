# Refactor experimental — índice y reglas

Estado: **propuesta, pendiente de aprobación del operador**. Ninguna etapa se implementa hasta aprobar este índice.

## Problema

El sistema actual es estable y resiliente: stops derivados, OCO, re-escudo, trailing con trinquete, reconciliación contra el broker. El rendimiento es bajo. No sabemos aún si la causa es capital ocioso, un LIMIT que no llena, o una compuerta que aborta. Este refactor ataca una sola palanca por vez, elegida con datos.

## Reglas del refactor

1. **Medir antes de tocar.** Ninguna palanca se mueve sin línea base de la etapa 00.
2. **Una palanca por etapa.** Un cambio, una métrica de aceptación, un rollback.
3. **Los invariantes de seguridad no se negocian.** SL derivado del ATR, TP ≤ fair value, OCO GTC, heat, cap por empresa y compuerta B siguen vigentes en toda etapa. Una etapa que los relaje se rechaza.
4. **Paper only.** `ALPACA_PAPER=True` se mantiene. Live no está en alcance.
5. **Sin datos, no hay etapa.** Si la línea base no señala la hipótesis, la rama no se implementa: se documenta como descartada.

## Orden y dependencias

| Etapa | Documento | Depende de | Estado |
|-------|-----------|------------|--------|
| 00 | [00-linea-base.md](00-linea-base.md) — medir ocupación, embudo, fills, PnL | — | ✅ 2026-11-26 |
| 01 | [01-breaker-diario.md](01-breaker-diario.md) — halt por pérdida diaria y drawdown | — (paralela) | ⬜ |
| 02 | [02-decision.md](02-decision.md) — elegir palanca con los datos de 00 | 00 | ✅ H4, 2026-11-26 |
| 03 | [03-ocupacion-capital.md](03-ocupacion-capital.md) — subir exposición | 00, 01, 02 | ❌ descartada (H1) |
| 04 | [04-fills-limit.md](04-fills-limit.md) — agresividad del LIMIT | 00, 01, 02 | ❌ descartada (H2) |
| 05 | [05-compuerta-juez.md](05-compuerta-juez.md) — umbral de la compuerta B | 00, 01, 02 | ❌ descartada (H3) |
| 06 | [06-validacion.md](06-validacion.md) — 30 días paper contra la línea base | etapa elegida | ⬜ |
| 07 | [07-h4-senal-geometria.md](07-h4-senal-geometria.md) — muro de valoración y geometría TP/SL | 00, 02 | ✅ 2026-11-26 |
| 08 | [08-h5-regimen-timing.md](08-h5-regimen-timing.md) — régimen y timing de entrada (H5) | 02, 07 | ⛔ archivada — sin potencia (21/60 fechas) |
| 09 | [09-kronos-signal-bridge.md](09-kronos-signal-bridge.md) — Kronos como motor primario (brief) | 08 (cierre), Kronos | 🟡 brief |

Solo se implementa **una** de las ramas 03/04/05. Las otras dos quedan documentadas como candidatas.

**Cierre 2026-11-26:** 03/04/05 descartadas por datos; la línea H4 (07) cerró sin geometría viable y sin evidencia de que el filtro de valoración robe alpha. La línea H5 (08) quedó **archivada sin potencia estadística**: su Fase 0 cruzó 485 trades contra solo 21 fechas, por debajo de las 60 exigidas. El Tribunal se declara deprecado como generador de señal; la sustitución se estudia en el puente Kronos (09) antes de tocar producción.

## Cómo se ejecuta la etapa 00 (cuando exista)

```bash
uv run python manage.py tactical_report --days 90
```

Salida por consola y, con `--save`, un archivo `docs/refactor/baselines/YYYY-MM-DD.md` para comparar etapas.

## Límites aceptados que no son etapas

Documentados para que nadie los confunda con bugs:

- El SL es una orden stop: un hueco nocturno lo cruza y ejecuta a mercado. No hay stop-limit (no llenaría en hueco) ni operación intradía.
- Una posición FILLED vive hasta su OCO aunque la tesis muera (decisión L3-1: no se mutilan acciones reales).
- El trailing es semanal y usa cierre diario: cede hasta 2×ATR antes de moverse.
- No hay cap sectorial ni de correlación; los caps son por posición y por empresa.
- Sin modo live por diseño.

Si alguna de estas pasa a ser la causa del rendimiento, se abre su propia etapa con línea base propia.
