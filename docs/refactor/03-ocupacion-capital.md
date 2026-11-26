# Etapa 03 — Ocupación de capital (rama H1)

Se implementa solo si la etapa 02 elige H1. Una palanca: **el techo de heat**.

## Hipótesis

El heat máximo de 6% deja capital ocioso porque el sistema llega al techo antes de desplegar la cartera. Subir el techo aumenta la exposición sin cambiar la calidad de las entradas.

## Cambio

1. Mover `PORTFOLIO_HEAT_MAX_PCT` de constante en `sizing.py` a settings con env (`PORTFOLIO_HEAT_MAX_PCT`, default `6.00`). Es el cambio que el propio código dejó anotado para cuando el perfil de riesgo lo exija.
2. Subir el valor a `9.00` en el entorno de paper. Nada más.
3. `RISK_BASE_BY_LEVEL`, `RISK_FLOOR/CEIL`, `ATR_MULTIPLE`, `RR_MIN` y la compuerta B no se tocan.

## Invariantes

- Sigue vigente: SL = entrada − 2×ATR, TP ≤ fair value, cap por nivel, cap agregado por empresa, compuerta B, OCO GTC, breaker de la etapa 01.
- El heat se recalcula bajo advisory lock en `generate_blueprint`; la nueva constante entra por el mismo camino, sin lógica paralela.
- El evento `ABORT` por calor conserva su texto y su dedup.

## Métrica de aceptación (30 días paper)

| Métrica | Objetivo |
|---------|----------|
| `deployed_pct` medio | +10 puntos o más sobre la línea base |
| `heat_peak_pct` | ≤ 9.0%, y ≥ 7% en al menos 10 días (el techo se usa) |
| `expectancy_pct` | ≥ línea base − 0.5 pp |
| `max_dd_pct` del periodo | ≤ línea base + 2 pp |
| Incidentes de seguridad | 0 (posición desnuda, re-escudo fallido, OCO huérfano) |

Si `expectancy` cae más de 0.5 pp o el DD empeora más de 2 pp, se revierte aunque la ocupación suba: más exposición con peor expectancy no es rendimiento.

## Rollback

`PORTFOLIO_HEAT_MAX_PCT=6.00` en el entorno. Sin migración, sin cambio de datos. Los blueprints existentes conservan su `capital_at_risk`.

## Riesgo conocido

El heat mide riesgo al stop, no correlación. Con 9% en 7 posiciones del mismo sector, una caída sectorial puede tocar todos los stops el mismo día. Por eso la etapa 01B (drawdown) es prerrequisito y la 06 vigila el DD.
