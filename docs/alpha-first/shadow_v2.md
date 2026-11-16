# Shadow ledger v2 — señales reales del Tribunal (Fase 2b)

Ventana: 2026-08-23 a 2026-11-13. Señales: veredictos BUY del Tribunal
(`STRONG_BUY`, `BUY`, `SPECULATIVE_BUY`). Cada señal se evalúa con el gate v2
(score 40, régimen SPY, precio, ADV20, market cap, valor y earnings) y, si
pasa, se simula entrada al open siguiente con 5 pb de slippage, stop 2,75
ATR, TP 2R con tope en fair value, trailing tras +1R y time stop 20 sesiones.
Sin órdenes reales.

La simulación usa `adj_close` total-return (cobertura 100%, calculado desde
dividendos) y la señal se fecha en la última sesión cerrada antes del
timestamp del veredicto, no en el cierre del mismo día. La entrada exige una
sesión posterior al veredicto.

## Gate

- Señales evaluadas: **482**.
- Aprobadas: **66** (13,7%).
- Rechazadas: **416**.
- Motivos (una señal puede acumular varios): score 279, precio ≥ fair value
  283, earnings blackout 81, market cap < $2B 42, sin datos 4, precio < $5 2,
  ADV20 < $2M 1.

El umbral 40 produce muestra suficiente para medir; el filtro de valor sigue
siendo el mayor recorte individual.

## Resultado

- Shadows creados: **53**; cerrados: **49**; abiertos: **4**.
- Alpha vs SPY: media **+1,82 pp**, mediana **-2,31 pp**, IC 95%
  **[-4,52; +3,33]**.
- Hit rate: **46,9%**. Profit factor: **1,16**.

Mejores: TWLO +23,57 pp, GKOS +23,44 pp, DOCU +22,78 pp, EVR +19,91 pp,
EXEL +17,50 pp.
Peores: TWLO -16,25 pp, DUOL -11,02 pp, AAMI -9,59 pp, PINS -9,57 pp,
RELY -9,53 pp.

La media positiva está dominada por unos pocos ganadores; la mediana negativa
y el IC cruzando cero indican que el gate no tiene ventaja demostrada.

## Comparación con v1

Baseline v1 a 30 sesiones: 332 señales BUY, mediana -2,08 pp, hit 43,1%. El
shadow v2 con 49 trades cerrados tiene mediana -2,31 pp y hit 46,9%: no mejora
la mediana, aunque la muestra es distinta y el gate selecciona otro
subconjunto.

## Decisión

Mantener compras congeladas. El shadow ya tiene muestra mínima (49 trades),
pero la mediana sigue negativa. Antes de capital:

1. Medir el KPI v1 de 63 sesiones (2026-11-19) y el mismo shadow a 63 sesiones.
2. Revisar el filtro de valor: es el mayor recorte y no aporta alpha en la
   muestra.
3. No subir tamaño hasta que la mediana de alpha sea positiva con IC 95% por
   encima de cero.

Datos completos: `docs/alpha-first/shadow_v2.json`.
