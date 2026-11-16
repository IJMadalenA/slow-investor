# Backtest v2 — walk-forward

Ventana: 2023-10-01 a 2026-10-31. Panel mensual: 37 fechas; universo de 300
empresas por ADV20. Estrategia long-only, máximo 10 posiciones, riesgo 0,5%
por trade, stop 2,75 ATR, TP 2R, trailing tras +1R y time stop 20 sesiones.
Entrada al open de la sesión siguiente a la señal; 5 pb de slippage por lado.
Datos: OHLC del proveedor (`close` ya ajustado por splits, sin dividendos) y
`filed_date` para fundamentales point-in-time. `adj_close` está vacío en la DB
(0% de cobertura): la medición es **price-return**, no total return.

## Resultado

| Periodo | Retorno | SPY alpha | Max DD | Profit factor | Win rate | Trades | Alpha mediano/trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10 a 2024-12 | +16,38% | -20,78 pp | -4,12% | 4,27 | 76,9% | 52 | +1,96 pp |
| Validación 2025 | +6,91% | -9,73 pp | -3,01% | 2,25 | 64,0% | 50 | +1,74 pp |
| Test 2026 | -1,54% | -12,16 pp | -3,90% | 0,74 | 47,6% | 21 | -1,02 pp |

Umbral elegido: **80** por mediana de alpha por trade en train (+1,96 pp). El
grid 50/60 dio +23,49% train, -13,67 pp vs SPY, PF 3,71, 102 trades y mediana
+0,80 pp; 70 dio +22,13%, -15,02 pp, PF 3,57, 97 trades y mediana +0,44 pp.
80 gana en mediana por trade pero pierde retorno total y muestra.

## Lectura

- La selección de acciones tiene una mediana de alpha por trade positiva en
  train y validación, pero **negativa en test** (-1,02 pp). El patrón es el
  mismo que en v1: la ventaja desaparece en 2026.
- El retorno de cartera queda por debajo de SPY en los tres periodos. La causa
  principal es estructural: máximo 50% de exposición bruta y 10 posiciones,
  frente a un SPY 100% invertido en un mercado alcista. El alpha de cartera no
  es comparable al alpha por trade sin ajustar por beta/exposición.
- Profit factor cae de 4,27 (train) a 0,74 (test). El test tiene solo 21 trades:
  el intervalo de confianza es ancho y no permite concluir mejora.
- El umbral 80 no está justificado por robustez: la diferencia con 50-70 es
  pequeña y la muestra de test es de 21 trades.

## Limitaciones

- 2023 solo tiene precios amplios desde octubre; el train real empieza ahí.
- `adj_close` no está poblado (0% de filas). El `close` del proveedor está
  ajustado por splits, pero no por dividendos; las cifras son price-return.
  Un backfill total-return puede mover algunos pp, no el signo esperado.
- `Company.sector` está vacío en la mayoría del universo. El cap sectorial del
  25% **no está implementado** en el motor; solo se conserva el campo. No se
  puede afirmar que el cap haya filtrado nada.
- El blackout de earnings es un proxy con `Filing` (última presentación y
  +91 días), no un calendario real. Puede eliminar señales válidas y no cubre
  empresas sin 10-Q/10-K en la DB.
- El backtest usa factores cuantitativos, no señales del Tribunal. No prueba la
  calidad del LLM; prueba el score, sizing y salidas.
- Sesgo de supervivencia: el universo es lo que existe en `market_dailyprice`;
  las empresas desaparecidas o nunca ingestadas no entran.
- Cierre forzado al final de cada periodo con `exit_kind="TIME"`; añade un trade
  artificial por periodo.
- Sin costes de borrow, sin impacto de mercado y con slippage fijo de 5 pb.

## Decisión

No descongelar. La v2 no supera a SPY en ningún periodo y falla en test. Antes
de capital hay que reducir el sesgo de exposición (o comparar contra una
cartera beta-neutral), implementar el cap sectorial con datos reales y ampliar
la muestra de test. El shadow ledger queda como medición forward, no como
autorización.

Datos completos: `docs/alpha-first/backtest_v2.json`.
