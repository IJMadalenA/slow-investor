# Alpha First — Fase 2b: datos, sector, earnings y paridad

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Cerrar las brechas que impiden citar la Fase 2 como medición defendible: retorno total, sector real, calendario de earnings y paridad entre estrategia viva y simulada.

**Architecture:** Se añaden datos (adj_close calculado desde dividendos, sector desde FMP, earnings desde yfinance) y se alinea el motor v2 con la ejecución viva. No se descongela. El shadow sigue siendo la única fuente de señales v2.

**Tech Stack:** Django 5.2, PostgreSQL 16, yfinance, OpenBB/FMP, pytest-django, uv.

---

## Estado de partida

- `market_dailyprice.adj_close` NULL en 3.618.800 filas.
- `Company.sector` vacío en 9.389 de 10.409; `sic` solo en 50.
- Sin calendario de earnings; proxy `Filing` ±7 días.
- Gate v2 con `V2_SCORE_MIN=80`: 1 sombra de 482 señales.
- Sizing vivo 2,0 ATR/TP fair value; simulador 2,75 ATR/2R.
- Compras congeladas; TTC es la única posición.

## Estructura de archivos

- `apps/market/models.py` — `EarningsEvent`.
- `apps/market/services/earnings.py` — fetch/ingest/blackout.
- `apps/market/services/adjust.py` — ajuste total-return puro.
- `apps/market/management/commands/backfill_adj_close.py`
- `apps/market/management/commands/backfill_earnings.py`
- `apps/filings/management/commands/backfill_sectors.py`
- `apps/tactics/services/strategy_v2.py` — score 50, fair value, sector key.
- `apps/tactics/services/backtest_v2.py` — TP min(2R, fair), cap sectorial.
- `apps/tactics/services/shadow.py` — TP min(2R, fair), threshold.
- `apps/tactics/services/blueprint.py` — sizing v2 y gross cap.
- `tests/test_adjust.py`, `tests/test_earnings.py`, `tests/test_sector_cap.py`, `tests/test_v2_parity.py`.

---

### Task 1: Ajuste total-return desde dividendos

**Files:**
- Create: `apps/market/services/adjust.py`
- Create: `apps/market/management/commands/backfill_adj_close.py`
- Test: `tests/test_adjust.py`

- [x] **Step 1: Escribir el test**

```python
from datetime import date
from apps.market.services.adjust import adjusted_closes

def test_adjusted_closes_applies_dividend_to_prior_days():
    prices = [(date(2026, 1, 1), 100.0), (date(2026, 1, 2), 101.0)]
    out = adjusted_closes(prices, [(date(2026, 1, 2), 1.0)])
    assert out[0][1] == 100.0
    assert round(out[1][1], 4) == round(101.0 * (1 - 1.0 / 101.0), 4)
```

- [x] **Step 2: Verlo fallar**

Run: `uv run pytest tests/test_adjust.py -q --no-cov`
Expected: FAIL `ModuleNotFoundError`.

- [x] **Step 3: Implementar**

```python
def adjusted_closes(prices, dividends):
    """Factor total-return: cada dividendo ajusta los cierres anteriores."""
    by_date = {}
    dates = [d for d, _ in prices]
    for ex_date, amount in dividends:
        idx = bisect_right(dates, ex_date) - 1
        if idx >= 0 and amount > 0:
            by_date[dates[idx]] = by_date.get(dates[idx], 0.0) + amount
    factor = 1.0
    out = []
    for d, close in reversed(prices):
        out.append((d, close * factor))
        div = by_date.get(d, 0.0)
        if div and close > 0 and div < close:
            factor *= 1 - div / close
    out.reverse()
    return out
```

El comando carga precios ascendentes y dividendos, calcula `adjusted_closes` y hace `bulk_update` de `adj_close` en lotes de 1000. Acepta `--limit` y `--ticker`. Imprime cobertura antes/después.

- [x] **Step 4: Ejecutar test y backfill**

Run: `uv run pytest tests/test_adjust.py -q --no-cov`
Run: `uv run python manage.py backfill_adj_close`
Expected: cobertura `adj_close` 100% de filas con `close`; 3.618.800 actualizadas.

- [x] **Step 5: Commit**

```bash
git add apps/market/services/adjust.py apps/market/management/commands/backfill_adj_close.py tests/test_adjust.py
git commit -m "feat(market): backfill de adj_close total-return desde dividendos"
```

---

### Task 2: Calendario de earnings

**Files:**
- Modify: `apps/market/models.py` (nuevo `EarningsEvent`)
- Create: `apps/market/services/earnings.py`
- Create: `apps/market/management/commands/backfill_earnings.py`
- Test: `tests/test_earnings.py`

- [x] **Step 1: Escribir el test**

```python
@pytest.mark.django_db
def test_blackout_uses_earnings_event():
    c = Company.objects.create(ticker="EARN")
    EarningsEvent.objects.create(company=c, report_date=date(2026, 11, 5), source="test")
    assert earnings_blackout(c, date(2026, 11, 7)) is True
    assert earnings_blackout(c, date(2026, 11, 20)) is False
```

- [x] **Step 2: Verlo fallar**

Run: `uv run pytest tests/test_earnings.py -q --no-cov`
Expected: FAIL.

- [x] **Step 3: Implementar**

Modelo:

```python
class EarningsEvent(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="earnings")
    report_date = models.DateField()
    timing = models.CharField(max_length=8, blank=True, default="")
    source = models.CharField(max_length=16, default="yfinance")
    class Meta:
        constraints = [models.UniqueConstraint(fields=["company", "report_date"], name="uniq_earnings_company_date")]
        ordering = ["-report_date"]
```

Servicio: `fetch_earnings(ticker)` usa `yfinance.Ticker(ticker).earnings_dates` (limit 40) y devuelve `[{report_date, timing}]`; `ingest_earnings` upsert; `earnings_blackout(company, as_of)` comprueba `EarningsEvent` en ±5 sesiones SPY y, si no hay eventos, cae al proxy `Filing` actual.

Comando: selecciona empresas con precios y sector, ordenadas por ADV, `--limit 800`; llama `ingest_earnings` con pausa de 0,2 s; imprime eventos y cobertura.

- [x] **Step 4: Ejecutar test y backfill**

Run: `uv run pytest tests/test_earnings.py -q --no-cov`
Run: `uv run python manage.py backfill_earnings --limit 800`
Expected: eventos para la mayoría del universo; cobertura reportada.

- [x] **Step 5: Commit**

```bash
git add apps/market/models.py apps/market/migrations/0008_earningsevent.py apps/market/services/earnings.py apps/market/management/commands/backfill_earnings.py tests/test_earnings.py
git commit -m "feat(market): calendario de earnings y blackout real"
```

---

### Task 3: Sector real y cap 25%

**Files:**
- Create: `apps/filings/management/commands/backfill_sectors.py`
- Modify: `apps/tactics/services/strategy_v2.py` (sector key y fair_value)
- Modify: `apps/tactics/services/backtest_v2.py` (cap sectorial)
- Test: `tests/test_sector_cap.py`

- [x] **Step 1: Escribir el test**

```python
def test_sector_cap_blocks_third_position():
    # 3 candidatos del mismo sector; con equity 100k y cap 25% solo caben 2 de 10k.
    ...
```

- [x] **Step 2: Verlo fallar**

Run: `uv run pytest tests/test_sector_cap.py -q --no-cov`
Expected: FAIL.

- [x] **Step 3: Implementar**

- Comando `backfill_sectors --limit 800`: empresas con precios y `sector=""`, ordenadas por ADV; llama `enrich_company` (FMP) y guarda sector/SIC.
- `factor_row`: `sector = company.sector or sector_key(company) or "Unknown"`; `fair_value = price * (1 + valuation_margin)` si hay margen.
- `run_period`: al abrir posición, calcula valor actual por sector; si el sector es conocido y `sector_value + shares*entry > equity*0.25`, no entra. Guarda `sector` en la posición y en el trade.
- Reportar `sector_coverage_pct` y `sector_cap_pct` en JSON.

- [x] **Step 4: Ejecutar test y backfill**

Run: `uv run pytest tests/test_sector_cap.py -q --no-cov`
Run: `uv run python manage.py backfill_sectors --limit 800`
Expected: cobertura sectorial del universo top >80%; cap activo.

- [x] **Step 5: Commit**

```bash
git add apps/filings/management/commands/backfill_sectors.py apps/tactics/services/strategy_v2.py apps/tactics/services/backtest_v2.py tests/test_sector_cap.py
git commit -m "feat(tactics): sector real y cap del 25%"
```

---

### Task 4: Paridad viva/simulada

**Files:**
- Modify: `apps/tactics/services/strategy_v2.py`
- Modify: `apps/tactics/services/backtest_v2.py`
- Modify: `apps/tactics/services/shadow.py`
- Modify: `apps/tactics/services/blueprint.py`
- Test: `tests/test_v2_parity.py`

- [x] **Step 1: Escribir el test**

```python
def test_v2_tp_is_capped_by_fair_value():
    result = simulate_trade(..., fair_value=entry + 1 * stop_distance)
    assert result["tp_price"] == pytest.approx(entry + stop_distance)

def test_live_sizing_uses_v2_constants():
    # generate_blueprint v2 con override_settings y mocks; assert atr_multiple=2.75, risk=0.50
```

- [x] **Step 2: Verlo fallar**

Run: `uv run pytest tests/test_v2_parity.py -q --no-cov`
Expected: FAIL.

- [x] **Step 3: Implementar**

- `V2_SCORE_MIN = 50.0` (calibrado sobre cohorte de veredictos: 30 candidatos).
- `simulate_trade(..., fair_value=None)`: `tp = min(entry + 2R, fair_value)` si `fair_value > entry`; si no, 2R.
- `shadow`: pasa `decision["snapshot"].get("fair_value")` y guarda `tp_price`.
- `backtest`: `tp = min(entry + 2R, row.get("fair_value"))`; si fair <= entry, no entra.
- `blueprint`: si `TACTICAL_STRATEGY_VERSION=="v2"` usa `risk_dose=0.50`, `atr_multiple=2.75`, `rr_min=2.0`, `cap_pct=min(cap_pct,10)`; añade check de gross exposure 50% con `TradeBlueprint` vivos; guarda `strategy_version`.
- `backtest_v2` selecciona umbral por `alpha_vs_spy_pct` (no mediana) y exige `n>=30`; default `--thresholds 40,50,60,70,80`.

- [x] **Step 4: Ejecutar tests**

Run: `uv run pytest tests/test_v2_parity.py tests/test_strategy_v2.py tests/test_backtest_v2.py -q --no-cov`
Expected: PASS.

- [x] **Step 5: Commit**

```bash
git add apps/tactics/services/strategy_v2.py apps/tactics/services/backtest_v2.py apps/tactics/services/shadow.py apps/tactics/services/blueprint.py tests/test_v2_parity.py
git commit -m "fix(tactics): paridad v2 entre vivo, backtest y shadow"
```

---

### Task 5: Re-ejecutar medición y actualizar informes

**Files:**
- Modify: `docs/alpha-first/backtest_v2.json`, `docs/alpha-first/backtest_v2.md`
- Modify: `docs/alpha-first/shadow_v2.json`, `docs/alpha-first/shadow_v2.md`
- Modify: `docs/alpha-first/fase2-auditoria.md`

- [x] **Step 1: Backfill y cobertura**

Run:

```bash
uv run python manage.py backfill_adj_close
uv run python manage.py backfill_earnings --limit 800
uv run python manage.py backfill_sectors --limit 800
```

Verificar con SQL: `adj_close` no nulo >99%; sector no vacío en el top 800; `EarningsEvent` >2.000.

- [x] **Step 2: Backtest con retorno total y umbral 50**

Run:

```bash
uv run python manage.py backtest_v2 --start 2023-10-01 --end 2026-10-31 --thresholds 40,50,60,70,80 --output docs/alpha-first/backtest_v2.json
```

Expected: `adj_close_coverage_pct` ~100; umbral elegido 50; train/validation/test con alpha vs SPY.

- [x] **Step 3: Shadow retro con umbral 50**

Run:

```bash
uv run python manage.py shadow_ledger --create-retro --start 2026-08-23 --end 2026-11-13 --audit --report --output docs/alpha-first/shadow_v2.json
```

Borrar antes las sombras retro v2:

```bash
uv run python manage.py shell -c "from apps.tactics.models import ShadowTrade; print(ShadowTrade.objects.filter(strategy_version='v2', mode='RETRO').delete())"
```

Expected: aprobadas >=30 candidatas; trades cerrados >10 (si hay datos de entrada/ATR).

- [x] **Step 4: Actualizar markdown y auditoría**

Reescribir tablas de `backtest_v2.md` y `shadow_v2.md` con los nuevos números; en `fase2-auditoria.md` cambiar limitaciones: adj_close cubierto, sector cap activo, earnings real, paridad v2; mantener las que sigan.

- [x] **Step 5: Commit**

```bash
git add docs/alpha-first/backtest_v2.json docs/alpha-first/backtest_v2.md docs/alpha-first/shadow_v2.json docs/alpha-first/shadow_v2.md docs/alpha-first/fase2-auditoria.md
git commit -m "docs(alpha-first): fase 2b con retorno total y paridad"
```

---

### Task 6: Verificación final

- [x] **Step 1: Gates completos**

```bash
uv run pytest -q
uv run ruff check .
uv run ty check
```

Expected: suite verde, ruff y ty limpios.

- [x] **Step 2: Broker y congelación**

Verificar: `TACTICAL_BUY_PAUSED=true`, 0 blueprints `PLACED`, solo TTC + OCO, ninguna orden de compra viva.

- [x] **Step 3: Cierre**

Actualizar `docs/alpha-first/fase2-auditoria.md` con veredicto final: SHIP como medición / NO SHIP para capital, y lista de limitaciones restantes. Commit final si hay cambios.
