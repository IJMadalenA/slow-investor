# Shadow ledger v2 — señales reales del Tribunal

Ventana: 2026-08-23 a 2026-11-13. Señales: veredictos BUY del Tribunal
(`STRONG_BUY`, `BUY`, `SPECULATIVE_BUY`). Cada señal se evalúa con el gate v2 y,
si pasa, se simula entrada al open siguiente con 5 pb de slippage, stop 2,75
ATR, TP 2R, trailing tras +1R y time stop 20 sesiones. Sin órdenes reales.

## Gate

- Señales evaluadas: **482**.
- Aprobadas: **14** (2,9%).
- Rechazadas: **468**.
- Motivos (una señal puede acumular varios): score 427, precio ≥ fair value 287,
  earnings blackout 74, market cap < $2B 42, sin datos 4, precio < $5 2,
  ADV20 < $2M 1.

El gate es extremadamente restrictivo. El score de 60 elimina la mayor parte
del flujo; el filtro de valor (precio < fair value) elimina otra capa grande.
De las 14 aprobadas, solo 8 tenían entrada y ATR válidos para simular.

## Resultado de los 8 trades

| Ticker | Señal | Entrada | Salida | Tipo | P&L | Alpha SPY |
|---|---|---|---:|---|---:|---:|
| DUOL | 2026-09-01 | 161,62 | 141,57 | SL | -12,41% | -11,02 pp |
| UTHR | 2026-09-02 | 484,57 | 560,22 | TP | +15,61% | +16,41 pp |
| TWLO | 2026-09-02 | 239,64 | 293,67 | TP | +22,55% | +22,86 pp |
| EXEL | 2026-09-02 | 58,53 | 58,36 | TIME | -0,29% | -0,22 pp |
| MSFT | 2026-09-23 | 499,29 | 522,85 | SL (trailing) | +4,72% | +5,68 pp |
| UTHR | 2026-10-12 | 543,45 | 588,32 | TIME | +8,26% | +10,82 pp |
| TWLO | 2026-10-12 | 280,24 | 235,01 | SL | -16,14% | -16,11 pp |
| EXEL | 2026-10-12 | 59,95 | 68,97 | TP | +15,05% | +16,85 pp |

Agregado: n=8, media +5,66 pp, mediana **+8,25 pp**, IC 95% bootstrap
[-11,02; +16,85], hit rate 62,5%, profit factor 2,30. Solo 5 tickers únicos
(UTHR, TWLO y EXEL repetidos). La muestra es demasiado pequeña para concluir.

## Comparación con v1

Baseline v1 a 30 sesiones: 332 señales BUY, mediana -2,08 pp, hit 43,1%. El
shadow v2 muestra mediana +8,25 pp, pero con n=8 y un intervalo que cruza cero.
No es evidencia de mejora: es una selección extrema de 8 casos, con
concentración en tres tickers y sesgo de supervivencia del gate.

## Decisión

Mantener compras congeladas. El gate actual no produce muestra suficiente para
un gate de 63 sesiones. Antes de capital:

1. Relajar el score (o separar score de gate) y medir el trade-off cobertura vs
   alpha.
2. Reducir el peso del filtro de valor o usarlo como ranking, no como veto.
3. Corregir el proxy de earnings con un calendario real o excluirlo del gate.
4. Repetir el shadow con al menos 30 trades y 63 sesiones antes de cualquier
   decisión de tamaño.

Datos completos: `docs/alpha-first/shadow_v2.json`.
