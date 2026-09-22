# Design: Bubble Rider (Fase 2) — copy trading de políticos focus

Fecha: 2026-09-22
Estado: aprobado por el operador (approach B, secciones 1–7 + regla 4.4).

## Objetivo

Auto-entrar y salir siguiendo a los políticos **focus** (decree de la Fase 1):
señal BUY de un político focus → posición "rider" automática en la **misma
cartera** Alpaca; señales SELL del mismo político → salida proporcional.

## Decisiones cerradas

| Tema | Decisión |
|---|---|
| Autonomía | Total. Sin Tribunal ni human-in-the-loop. |
| Entrada | Market order al ingerir señal BUY focus. |
| Sizing | 1% del equity por señal (ROUND_DOWN 2dp), acumulativo. |
| Cap | 12% equity por ticker; excedente → log + skip. |
| Trailing | 20% desde máximo, orden `trailing_stop` **nativa de Alpaca** (gtc). Solo protección colapso; no 2xATR/OCO. |
| Exit SELL | Fracción (a): `mid(último SELL) / Σ mid(BUY previos del político en ticker)`, clamp 0..1; baseline = **todas** las BUY históricas en DB (no sólo 90d); sin BUYs previos ⇒ fraction=1. Venta proporcional sólo de lotes de **ese político**. |
| Re-entrada | **Bloqueada** mientras el político tenga filas abiertas en ese ticker. |
| Heat | Solo lo pone el táctico. Rider **no** toca `heat_used` ni `_company_committed_value`/`level_cap_pct`. |
| Cartera | Misma cartera Alpaca; diferenciación por etiqueta. |
| Etiquetado | `strategy='rider'` en `RiderPosition` + `client_order_id` prefijo `rider-`. |
| Portfolio tracking | Fuera de alcance. Fase 3 (`PoliticianHolding` reconstruido). |

## Approach elegido (B): módulo paralelo

`TradeBlueprint` queda **intacto** — su shape (FV, ATR, OCO, heat, y sobre todo
`outcome = OneToOne(VerdictOutcome)` obligatorio) no modela señales de
políticos. Rider vive en su propio modelo y sus propias órdenes.

## 1. Data model

```python
# apps/whales/models.py
class RiderPosition(TimeStampedUUIDModel):
    politician  = FK(WatchedFiler, CASCADE, related_name="rider_positions")
    company     = FK(filings.Company, PROTECT, related_name="rider_positions")
    shares      = Decimal(12, 4)
    entry_price = Decimal(10, 4)
    peak_price  = Decimal(10, 4)
    notional    = Decimal(12, 2)
    strategy    = CharField(max_length=16, default="rider")
    alpaca_order_id = CharField(max_length=64, blank=True)
    filled_at   = DateTimeField(null=True, blank=True)
    closed_at   = DateTimeField(null=True, blank=True)  # abierto = vivo
```

Una fila = un lote BUY de un político. `closed_at` NULL ⇒ abierto.
Attribution: el SELL de un político sólo opera sobre sus filas abiertas.

## 2. Entry (señal BUY focus en `_notify_focus`)

1. Re-entrada: si hay filas abiertas de **ese político + ticker** → skip + log.
2. Cap ticker: `Σ RiderPosition.abiertas(company) + committed táctico del
   ticker` vs `equity × 12%` → excedente ⇒ log + skip.
   (El committed táctico se consulta con el mismo criterio de
   `_company_committed_value` pero **sin sumarlo al heat**: sólo evita que el
   rider desborde el cap agregado por empresa ya decretado.)
3. Notional = `equity × 1%`, ROUND_DOWN a 2dp.
4. Market order vía `AlpacaService`, `client_order_id = "rider-{deterministic_tx_id}"`.
5. Confirmar fill → crear `RiderPosition(filled_at=now, peak_price=last)`.
   Orden fallida/rechazada ⇒ no crear fila (retry no: la señal se pierde,
   log de error).

## 3. Exit por SELL del político

1. Filas abiertas de **ese político** en **ese ticker**.
2. fraction = mid(último `amount_range` SELL del político+ticker) ÷
   Σ mid(BUY previos del mismo político+ticker) clamp 0..1
   (`_parse_amount_mid` reutilizado).
3. `shares_vender = Σ shares_abiertas_político × fraction`.
   Si fraction ≥ 1 → total de sus abiertas.
4. **Una** orden sell market por el agregado; reparto `closed_at` FIFO sobre
   las filas del político.
5. Resto del ticker (otros políticos / cartera táctica) **intacto**.

## 4. Trailing

- Al fill del BUY: orden `trailing_stop`, `trail_percent=20`, `qty=shares`,
  `time_in_force=gtc`.
- `peak_price` actualizado en cada poll (heartbeat diario) para telemetry.
- Fill del trailing ⇒ `closed_at` en todas las filas abiertas de ese
  político+ticker. Sin re-entrada (regla de arriba).

## 5. Heat / cartera

- Rider no entra en `heat_used`, `_company_committed_value` de riesgo, ni
  `level_cap_pct`. No hay branch en `size_position`/`run_trailing`/OCO.
- Una sola cuenta Alpaca; etiquetas distinguen.

## 6. Observabilidad

- `GET /api/v1/whales/rider-positions` (abiertas + P&L flotante).
- Sección "🐘 Rider" en `whales_overview`.
- Telegram best-effort, mismas reglas que focus (≤3800 chars, relay n8n):
  - entrada `🐘 rider BUY {ticker} {shares} @ {px} ({politician})`
  - salida `🐘 rider SELL/STOP {ticker} ... ({politician})`

## 7. Testing (TDD)

`tests/test_rider.py`:

- cap 12% excedente ⇒ log + skip (sin orden);
- sizing 1% ROUND_DOWN 2dp;
- re-entrada bloqueada con filas abiertas, permitida tras cerradas;
- fraction (a): midpoints, clamp, baseline sin BUYs previos ⇒ 1;
- venta parcial sólo toca lotes del político (otros intactos);
- trailing fill ⇒ closed_at en filas;
- `_notify_focus` → entry cuando `focus=True`, nada cuando `focus=False`;
- order fallida ⇒ no crea fila.

Migración nueva en `apps/whales` + seeds focus (0010) intactos.

## Fuera de alcance (Fase 3 / futuro)

- `PoliticianHolding` reconstruido (fraction sobre holding anual conocido).
- Sleeve / cartera separada.
- Heat del rider.
- Re-entrada intradía repetida.
