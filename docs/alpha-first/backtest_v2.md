# Backtest v2 — walk-forward (Fase 2b)

Ventana: 2023-10-01 a 2026-10-31. Panel mensual: 37 fechas; universo de 300
empresas por ADV20. Estrategia long-only, máximo 10 posiciones, riesgo 0,5%
por trade, stop 2,75 ATR, TP 2R con tope en fair value, trailing tras +1R,
time stop 20 sesiones y cap sectorial del 25% cuando el sector es conocido.
Entrada al open de la sesión siguiente a la señal; 5 pb de slippage por lado.

Datos: `adj_close` calculado desde dividendos (cobertura 100%; total-return
aproximado), `filed_date` para fundamentales point-in-time, sector FMP/SIC
(79% del top-300) y 7.030 eventos de earnings de 294 empresas; el resto usa el
fallback de `Filing`. Umbral de score: **40**, elegido como el menor umbral
dentro de 1 pp del mejor alpha de train.

## Resultado

| Periodo | Retorno | Alpha vs SPY | Max DD | Profit factor | Win rate | Trades | Alpha mediano/trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10 a 2024-12 | +16,45% | -20,71 pp | -4,67% | 2,71 | 65,9% | 91 | -0,05 pp |
| Validación 2025 | +8,92% | -7,72 pp | -3,31% | 1,91 | 61,8% | 76 | +1,30 pp |
| Test 2026 | -1,74% | -12,36 pp | -5,45% | 0,89 | 48,8% | 80 | -0,91 pp |

Grid de train: 40/50/60 son idénticos (+16,45%, -20,71 pp, 91 trades,
mediana -0,05); 70 da +16,97%, -20,18 pp, 83 trades y mediana +0,31; 80 da
+12,20%, -24,96 pp, 41 trades y mediana +2,77. El 40 se elige por muestra y
alpha, no por mediana de trade.

## Lectura

- La cartera queda por debajo de SPY en los tres periodos. El gap de train y
  validación es en gran parte estructural: 50% de exposición bruta y 10
  posiciones frente a SPY 100% invertido.
- El alpha por trade es positivo en validación (+1,30 pp) y negativo en test
  (-0,91 pp); no hay evidencia de una ventaja robusta que justifique capital.
- Profit factor monetario cae de 2,71 a 0,89. Con 80 trades en test el
  intervalo sigue siendo ancho, pero la dirección no es favorable.
- El cap sectorial del 25% solo actúa sobre sectores conocidos; el 21% del
  top-300 sin sector no se capa. El efecto es parcial.

## Limitaciones

- `adj_close` es una aproximación total-return calculada con los dividendos
  disponibles; no sustituye el ajuste oficial del proveedor. Los dividendos
  faltantes mueven pocos pp, no el signo.
- 2023 solo tiene precios amplios desde octubre; el train real empieza ahí.
- Sector conocido en 79% del top-300; el resto queda sin cap y se documenta.
- Earnings: calendario yfinance para 294 empresas; el resto usa el proxy
  `Filing` ±7 días, que no es un calendario real.
- El backtest usa factores cuantitativos, no señales del Tribunal. No prueba
  la calidad del LLM; prueba score, sizing y salidas.
- Sesgo de supervivencia: el universo es lo que existe en `market_dailyprice`.
- Cierre forzado al final de cada periodo (`exit_kind=TIME`); añade un trade
  artificial por periodo.
- Entrada simulada al open; el generador vivo usa LIMIT 0,5×ATR. La paridad de
  salidas sí está alineada (2,75 ATR, TP con tope en fair value), pero la
  entrada no.
- Sin costes de borrow, sin impacto de mercado y con slippage fijo de 5 pb.

## Decisión

No descongelar. La v2 no supera a SPY en ningún periodo y el test queda en
-12,36 pp. El shadow tampoco muestra ventaja. El siguiente paso es medir el
KPI v1 de 63 sesiones (2026-11-19) y decidir si la línea cuantitativa merece
otra iteración o se abandona.

Datos completos: `docs/alpha-first/backtest_v2.json`.
