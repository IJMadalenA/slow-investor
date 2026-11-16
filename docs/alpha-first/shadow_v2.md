# Shadow ledger v2 — señales reales del Tribunal

Ventana: 2026-08-23 a 2026-11-13. Señales: veredictos BUY del Tribunal
(`STRONG_BUY`, `BUY`, `SPECULATIVE_BUY`). Cada señal se evalúa con el gate v2 y,
si pasa, se simula entrada al open siguiente con 5 pb de slippage, stop 2,75
ATR, TP 2R, trailing tras +1R y time stop 20 sesiones. Sin órdenes reales.

La simulación usa OHLC del proveedor (`close` ajustado por splits, sin
dividendos; `adj_close` vacío en la DB) y la señal se fecha en la última sesión
cerrada antes del timestamp del veredicto, no en el cierre del mismo día. La
entrada exige una sesión posterior al veredicto.

## Gate

- Señales evaluadas: **482**.
- Aprobadas: **1** (0,2%).
- Rechazadas: **481**.
- Motivos (una señal puede acumular varios): score 469, precio ≥ fair value 283,
  earnings blackout 80, market cap < $2B 42, sin datos 4, precio < $5 2,
  ADV20 < $2M 1.

El gate es extremadamente restrictivo. El umbral 80 elimina casi todo el flujo;
el filtro de valor (precio < fair value) elimina otra capa grande; el proxy de
earnings añade 80 rechazos. Con una sola aprobación no hay muestra para medir
el gate.

## Resultado

| Ticker | Señal | Entrada | Salida | Tipo | P&L | Alpha SPY |
|---|---|---|---:|---|---:|---:|
| MSFT | 2026-09-23 | 499,29 | 520,99 | SL (trailing) | +4,35% | +5,31 pp |

Agregado: n=1. No hay intervalo de confianza ni profit factor útiles. El único
trade es un trailing stop con ganancia; no demuestra nada sobre la estrategia.
La cifra es price-return (sin dividendos) porque `adj_close` no está poblado.

## Comparación con v1

Baseline v1 a 30 sesiones: 332 señales BUY, mediana -2,08 pp, hit 43,1%. El
shadow v2 no es comparable: n=1 y selección extrema. No es evidencia de mejora.

## Decisión

Mantener compras congeladas. El gate actual no produce muestra suficiente para
un gate de 63 sesiones. Antes de capital:

1. Separar score de gate: usar el score como ranking y no como veto binario, o
   bajar el umbral y medir cobertura vs alpha.
2. Reducir el peso del filtro de valor o usarlo como ranking, no como veto.
3. Corregir el proxy de earnings con un calendario real o excluirlo del gate.
4. Repetir el shadow con al menos 30 trades y 63 sesiones antes de cualquier
   decisión de tamaño.

Datos completos: `docs/alpha-first/shadow_v2.json`.
