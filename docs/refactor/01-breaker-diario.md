# Etapa 01 — Breaker de cartera

Objetivo: que una mala racha no pueda seguir abriendo posiciones. Hoy no existe ningún freno de cartera: el heat 6% limita entradas nuevas, pero una cuenta que pierde no reduce el ritmo.

Esta etapa es independiente de la 00 y **prerrequisito de cualquier rama que suba exposición** (03/04/05).

## Qué falta hoy (verificado)

- No hay halt por pérdida diaria, ni por drawdown, ni kill switch global más allá de `ALPACA_PAPER=True`.
- Las salidas (OCO, trailing, re-escudo) deben seguir funcionando siempre. El breaker frena **entradas**, jamás salidas.

## Diseño

### 1A — Halt por pérdida diaria (sin migración)

- Fuente: `AlpacaService.get_account()` → `equity` y `last_equity`.
- `daily_pnl_pct = (equity − last_equity) / last_equity × 100`.
- Umbral: `DAILY_LOSS_HALT_PCT = 3.00` en settings (env), con default 3.00.
- Si `daily_pnl_pct ≤ −3.00` → `generate_blueprint` aborta toda generación con motivo `"halt diario: pérdida {x}% ≤ −3.00%"`.
- Un solo `SystemEvent` agregado por día (dedup por fecha), no uno por ticker.
- Si el broker no responde: **no** se bloquea (fail-open en el halt, porque el resto de compuertas ya fallan cerrado). Se registra `SIN_BROKER` y se continúa. Se documenta el porqué: bloquear entradas por un fallo de lectura convertiría un problema de red en un parón operativo.

Punto de aplicación: `generate_blueprint`, el único embudo de creación de pólizas (también cubre el botón manual del admin). No se toca el motor de salidas.

### 1B — Drawdown desde máximo (migración mínima)

Solo se implementa **antes de la etapa 03** (subir heat).

- Modelo `PortfolioSnapshot` en `apps/core/models.py`: `equity`, `cash`, `buying_power`, `deployed_cost`, `heat`, `is_halted`, una fila por día.
- Se escribe al final de `run_blueprint_engine` (una vez al día, fuera de locks).
- `high_water_mark = max(equity)` de los snapshots.
- `dd_pct = (equity − hwm) / hwm × 100`. Umbral `MAX_DD_HALT_PCT = 12.00`.
- Si `dd_pct ≤ −12.00` → halt de entradas hasta que el operador lo rearme explícitamente. Rearme = nuevo snapshot con `is_halted=False` desde el admin; queda auditado.
- El halt se persiste en el snapshot: un reinicio del proceso no lo borra.

El snapshot también alimenta la serie histórica de ocupación y heat de la etapa 00 en periodos futuros; no reemplaza la reconstrucción desde blueprints para el histórico previo.

## Invariantes

- El breaker no cancela órdenes ni cierra posiciones. Solo impide crear pólizas nuevas.
- El rearme es explícito y auditado; no hay reset automático por fecha.
- Un fallo del broker nunca relaja una compuerta existente (compuerta B sigue fail-closed).

## Criterio de aceptación

- Test: con cuenta fake en `equity = last_equity × 0.965`, `generate_blueprint` devuelve `None` y registra un único evento de halt; con `equity = last_equity × 0.99` genera normal.
- Test: `run_sync`, `run_trailing` y `_resolve_oco` no consultan el breaker y operan igual con el halt activo.
- 1B: test de dos snapshots (−13%) → halt; rearme desde admin → siguiente generación procede.
- La línea base de la etapa 00 se puede recalcular con snapshots y coincide con la reconstrucción (tolerancia 1%).

## Rollback

- 1A: eliminar la llamada al guard en `generate_blueprint`. Sin migración que deshacer.
- 1B: desactivar el halt por settings (`MAX_DD_HALT_PCT=0` deshabilita la compuerta); la tabla puede quedarse sin uso.
