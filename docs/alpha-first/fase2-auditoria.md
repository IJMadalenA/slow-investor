# Auditoría Fase 2 — estrategia v2

Fecha: 2026-11-16. Alcance: commit `748c278` (implementación v2) y
`c0292f2` (correcciones tras la primera auditoría). Repo:
`/home/ijmadalena/MyProjects/slow_investor`.

## Veredicto

**SHIP CON NOTAS como medición. NO SHIP para capital.**

El código es operable, está congelado y no hay ruta a órdenes de compra. La v2
no supera a SPY en ningún periodo y falla en test. No se descongela.

## Evidencia

- `uv run pytest -q`: **1.665 passed**.
- `uv run ruff check .`: limpio.
- `uv run ty check`: limpio.
- Alpaca paper: solo TTC 32 sh y su OCO (TP 115,49 / SL 102,16). Cero órdenes
  de compra abiertas. `TACTICAL_BUY_PAUSED=true` en `.env`; el default de
  `config/settings/base.py` también es `True`.
- Base de datos: 0 blueprints en `order_status=PLACED`.

## Qué se implementó

- `ShadowTrade`: señal real, versión, modo, entrada, stop, TP, salida, P&L,
  benchmark SPY, alpha, MFE/MAE y snapshot de features.
- `strategy_v2`: score cross-sectional de seis factores, gate de precio, ADV20,
  market cap, régimen SPY, valor y earnings (proxy), sizing 0,5% de riesgo,
  stop 2,75 ATR, TP 2R, trailing tras +1R y time stop 20 sesiones.
- Backtest walk-forward mensual: train 2023-10 a 2024-12, validación 2025 y
  test 2026; panel de 300 empresas por ADV20; métricas de retorno, alpha SPY,
  drawdown, profit factor y trades.
- Ledger shadow retro sobre las 482 señales BUY reales del Tribunal.
- Hook de gate v2 en `generate_blueprint` detrás de
  `TACTICAL_STRATEGY_VERSION`, sin activarlo en producción.

## Hallazgos de la auditoría y resolución

| Hallazgo | Estado |
|---|---|
| Backtest/shadow usaban OHLC sin ajuste | Mitigado: `adjusted_bar` usa `adj_close/close` si existe. En la DB `adj_close` está vacío (0%), así que la medición real es **price-return**; los informes se corrigieron. |
| `evaluate_entry_v2` mutaba el universo cacheado | Corregido: copia de cada fila y motivos sin duplicar. Test añadido. |
| `TACTICAL_BUY_PAUSED` nacía en `False` | Corregido: default `True`; tests fuerzan `False`. |
| El backtest no aplicaba earnings blackout | Corregido: `universe_as_of` aplica el mismo gate que el hook. |
| Umbral vivo 60 vs calibrado 80 | Corregido: `V2_SCORE_MIN=80`, alineado con el umbral elegido. |
| Sizing usaba el cierre del mismo día | Corregido: usa el cierre de la sesión anterior (`last_close`). |
| `signal_date` ignoraba la hora del veredicto | Corregido: última sesión cerrada + entrada posterior al timestamp. |
| Entrada simulada al open vs LIMIT viva | Documentado como divergencia de implementación. |
| Tests de `run_period` y freeze débiles | Añadidos: entrada al open siguiente, precio ajustado, cache inmutable y `emit_orders` sin tocar Alpaca. |

## Resultado del backtest

| Periodo | Retorno | Alpha SPY | Max DD | PF | Win rate | Trades | Alpha mediano/trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10 a 2024-12 | +16,38% | -20,78 pp | -4,12% | 4,27 | 76,9% | 52 | +1,96 pp |
| Validación 2025 | +6,91% | -9,73 pp | -3,01% | 2,25 | 64,0% | 50 | +1,74 pp |
| Test 2026 | -1,54% | -12,16 pp | -3,90% | 0,74 | 47,6% | 21 | -1,02 pp |

La cartera queda por debajo de SPY en los tres periodos. Parte del gap es
estructural (50% de exposición bruta frente a SPY 100% invertido), pero el
alpha por trade también se vuelve negativo en test.

## Resultado del shadow

- Señales evaluadas: 482; aprobadas: **1** (0,2%); rechazadas: 481.
- Motivos: score 469, precio ≥ fair value 283, earnings 80, market cap 42,
  sin datos 4, precio < $5 2, ADV20 1.
- Único trade: MSFT, +4,35% y +5,31 pp vs SPY.
- n=1 no permite concluir nada. El gate es demasiado restrictivo.

## Limitaciones residuales

1. `adj_close` vacío en 3.618.800 filas: price-return, no total return. El
   `close` ya viene ajustado por splits (verificado con NVDA jun-2024), pero
   faltan dividendos. Un backfill total-return puede mover algunos pp.
2. Cap sectorial del 25% **no implementado**; `Company.sector` está vacío en
   9.389 de 10.409 empresas.
3. Earnings blackout es un proxy con `Filing` (última presentación y +91 días),
   no un calendario real.
4. Sesgo de supervivencia: el universo son empresas con precios en la DB.
5. Cierre forzado al final de cada periodo (`exit_kind=TIME`), con slippage de
   salida desde la corrección.
6. El backtest usa factores cuantitativos, no señales del LLM: mide el score,
   sizing y salidas, no la calidad del Tribunal.
7. Paridad medición/vivo incompleta: el sizing vivo sigue en 2,0 ATR y TP con
   tope de fair value; el simulador usa 2,75 ATR y TP 2R. Si se descongela hay
   que alinear las salidas o medir exactamente lo que se opera.
8. `TACTICAL_STRATEGY_VERSION` sigue en `v1`. Para operar v2 hay que cambiarlo
   explícitamente.
9. `split_factor` existe pero no se escribe ni se lee; campo muerto por ahora.

## Decisión

1. Mantener compras congeladas.
2. No citar la Fase 2 como “total return”: es price-return.
3. Antes de capital, ejecutar una Fase 2b: backfill de `adj_close`, cap
   sectorial real, calendario de earnings y paridad de salidas vivo/simulador.
4. El shadow actual no tiene potencia (n=1). Si se relaja el gate, repetir con
   al menos 30 trades y 63 sesiones.
5. El KPI v1 de 63 sesiones madura el 2026-11-19; es una revisión, no una
   autorización.

## Referencias

- `docs/alpha-first/backtest_v2.md` y `.json`
- `docs/alpha-first/shadow_v2.md` y `.json`
- `docs/superpowers/plans/2026-11-16-alpha-first-fase2.md`
- Revisión independiente: subagente `reviewer`, dos pasadas (hallazgos y
  verificación de fixes).
