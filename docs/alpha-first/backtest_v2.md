# Backtest v2 — walk-forward

Ventana: 2023-10-01 a 2026-10-31. Panel mensual: 37 fechas; universo de 300
empresas por ADV20. Estrategia long-only, máximo 10 posiciones, riesgo 0,5%
por trade, stop 2,75 ATR, TP 2R, trailing tras +1R y time stop 20 sesiones.
Entrada al open de la sesión siguiente a la señal; 5 pb de slippage por lado.
Datos: `adj_close` para benchmark, `filed_date` para fundamentales point-in-time.

## Resultado

| Periodo | Retorno | SPY alpha | Max DD | Profit factor | Win rate | Trades | Alpha mediano/trade |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train 2023-10 a 2024-12 | +23,32% | -13,83 pp | -5,14% | 5,41 | 80,9% | 68 | +1,21 pp |
| Validación 2025 | +8,28% | -8,36 pp | -3,80% | 1,76 | 57,4% | 68 | +1,48 pp |
| Test 2026 | -3,57% | -14,19 pp | -6,13% | 0,51 | 40,7% | 27 | -1,92 pp |

Umbral elegido: **80** por mediana de alpha por trade en train (+1,21 pp). El
grid 50/60/70 dio el mismo resultado (+31,18% train, -5,98 pp vs SPY, PF 4,85,
102 trades, mediana +1,00 pp); 80 fue ligeramente mejor en mediana.

## Lectura

- La selección de acciones tiene una mediana de alpha por trade ligeramente
  positiva en train y validación, pero **negativa en test** (-1,92 pp).
- El retorno de cartera queda por debajo de SPY en los tres periodos. La causa
  principal es estructural: máximo 50% de exposición bruta y 10 posiciones,
  frente a un SPY 100% invertido en un mercado alcista. El alpha de cartera no
  es comparable al alpha por trade sin ajustar por beta/exposición.
- Profit factor cae de 5,41 (train) a 0,51 (test). El patrón es el mismo que en
  v1: la ventaja desaparece en 2026.
- El umbral 80 no está justificado por robustez: la diferencia con 50-70 es
  pequeña y la muestra de test es de solo 27 trades.

## Limitaciones

- 2023 solo tiene precios amplios desde octubre; el train real empieza ahí.
- `Company.sector` está vacío en la mayoría del universo: el cap sectorial del
  25% no se aplicó de forma efectiva.
- El blackout de earnings es un proxy con `Filing` (última presentación y
  +91 días), no un calendario real.
- El backtest usa factores cuantitativos, no señales del Tribunal. No prueba la
  calidad del LLM; prueba el score, sizing y salidas.
- Sin costes de borrow, sin impacto de mercado y con slippage fijo de 5 pb.

## Decisión

No descongelar. La v2 no supera a SPY en ningún periodo y falla en test. Antes
de capital, hay que reducir el sesgo de exposición (o comparar contra una
cartera beta-neutral) y ampliar la muestra de test. El shadow ledger queda como
medición forward, no como autorización.

Datos completos: `docs/alpha-first/backtest_v2.json`.
