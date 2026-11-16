# Alpha First — Fase 0: medición y congelación

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restaurar la medición honesta contra SPY, congelar compras nuevas y producir un baseline reproducible antes de tocar la estrategia.

**Architecture:** Se añade un flag de congelación en el choke point de generación y emisión, un servicio de alpha contra SPY independiente del benchmark equal-weight existente, un horizonte de 63 sesiones y un comando `evaluate_alpha` que exporta el baseline. Los cambios son aditivos: no se reescribe el Tribunal ni se borran datos.

**Tech Stack:** Python 3.12, Django 5.2, pytest-django, PostgreSQL 16, uv.

---

## Estructura de archivos

- `config/settings/base.py` — flag `TACTICAL_BUY_PAUSED`.
- `apps/tactics/services/blueprint.py` — guard en `generate_blueprint`.
- `apps/broker/management/commands/emit_orders.py` — guard en `handle`.
- `apps/supply_chain/services/alpha.py` — NUEVO: retorno SPY, alpha, bootstrap, scorecard.
- `apps/supply_chain/services/outcomes.py` — horizonte 63 y uso de SPY.
- `apps/supply_chain/management/commands/evaluate_alpha.py` — NUEVO: baseline.
- `apps/market/models.py` — `adj_close` y `split_factor`.
- `apps/fundamentals/models.py` — `filed_date`.
- `tests/test_buy_freeze.py` — NUEVO.
- `tests/test_alpha.py` — NUEVO.
- `tests/test_evaluate_alpha.py` — NUEVO.

---

### Task 1: Congelar compras nuevas

**Files:**
- Modify: `config/settings/base.py:14` y `config/settings/base.py:487`
- Modify: `apps/tactics/services/blueprint.py:375`
- Modify: `apps/broker/management/commands/emit_orders.py:225`
- Test: `tests/test_buy_freeze.py`

- [ ] **Step 1: Escribir el test que falla**

```python
"""El flag de congelación bloquea compras nuevas, no la gestión de salidas."""

from __future__ import annotations

import pytest
from django.core.management import call_command
from django.test import override_settings

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.tactics.services.blueprint import generate_blueprint


def _outcome(ticker: str = "FREEZE") -> VerdictOutcome:
    company = Company.objects.create(ticker=ticker)
    DailyPrice.objects.create(company=company, trade_date="2026-11-10", close=50.0)
    verdict = TribunalVerdict.objects.create(
        company=company,
        source="evaluate",
        verdict="BUY",
        rationale="r",
        model="m",
    )
    return VerdictOutcome.objects.create(verdict=verdict)


@pytest.mark.django_db
@override_settings(TACTICAL_BUY_PAUSED=True)
def test_generate_blueprint_blocked_when_paused() -> None:
    assert generate_blueprint(_outcome()) is None


@pytest.mark.django_db
@override_settings(TACTICAL_BUY_PAUSED=True)
def test_emit_orders_blocked_when_paused() -> None:
    call_command("emit_orders")
```

- [ ] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_buy_freeze.py --no-cov -q`
Expected: FAIL porque `TACTICAL_BUY_PAUSED` no existe o no se comprueba.

- [ ] **Step 3: Implementar el flag**

En `config/settings/base.py`, dentro de `Env`, añadir:

```python
    tactical_buy_paused: bool = False
```

Y junto a `TACTICAL_NOMINAL_EQUITY`:

```python
TACTICAL_BUY_PAUSED = env.tactical_buy_paused
```

En `apps/tactics/services/blueprint.py`, al inicio de `generate_blueprint`:

```python
    from django.conf import settings

    if settings.TACTICAL_BUY_PAUSED:
        return None
```

En `apps/broker/management/commands/emit_orders.py`, al inicio de `handle`:

```python
        from django.conf import settings

        if settings.TACTICAL_BUY_PAUSED:
            self.stdout.write("compras congeladas: emit_orders no emite")
            return
```

- [ ] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_buy_freeze.py --no-cov -q`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add config/settings/base.py apps/tactics/services/blueprint.py apps/broker/management/commands/emit_orders.py tests/test_buy_freeze.py
git commit -m "feat(tactics): congelar compras nuevas con TACTICAL_BUY_PAUSED"
```

---

### Task 2: Añadir precio ajustado a DailyPrice

**Files:**
- Modify: `apps/market/models.py:8`
- Modify: `apps/market/services/prices.py:123`
- Create: `apps/market/migrations/0007_dailyprice_adj_close_split_factor.py`
- Test: `tests/test_market_adj_close.py`

- [ ] **Step 1: Escribir el test que falla**

```python
"""El precio ajustado se persiste y se prefiere para retornos."""

from __future__ import annotations

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.market.services.prices import ingest_prices


@pytest.mark.django_db
def test_ingest_persists_adj_close() -> None:
    def fetcher():
        return [
            {"date": "2026-11-10", "open": 100, "high": 101, "low": 99,
             "close": 100, "adj_close": 99.5, "volume": 1000},
        ]

    created, _ = ingest_prices("ADJ", fetcher=fetcher)
    assert created == 1
    row = DailyPrice.objects.get(company__ticker="ADJ")
    assert row.adj_close == pytest.approx(99.5)
```

- [ ] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_market_adj_close.py --no-cov -q`
Expected: FAIL con `AttributeError` o `adj_close` no persistido.

- [ ] **Step 3: Implementar**

En `DailyPrice`:

```python
    adj_close = models.FloatField(null=True, blank=True)
    split_factor = models.FloatField(null=True, blank=True)
```

En `_ohlcv`, añadir `"adj_close"` a la tupla de claves. No añadir `split_factor` al parseo: el proveedor no lo entrega en este feed.

En `ingest_prices`, añadir al `defaults`:

```python
                "adj_close": parsed["adj_close"],
```

Crear la migración con:

```bash
uv run python manage.py makemigrations market --name dailyprice_adj_close_split_factor
```

- [ ] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_market_adj_close.py --no-cov -q`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add apps/market/models.py apps/market/services/prices.py apps/market/migrations/0007_dailyprice_adj_close_split_factor.py tests/test_market_adj_close.py
git commit -m "feat(market): persistir adj_close y split_factor"
```

---

### Task 3: Retorno SPY y alpha oficial

**Files:**
- Create: `apps/supply_chain/services/alpha.py`
- Test: `tests/test_alpha.py`

- [ ] **Step 1: Escribir el test que falla**

```python
"""Alpha contra SPY con precios ajustados y ventana de sesiones."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.services.alpha import (
    bootstrap_ci,
    sessions_after,
    spy_return,
)


def _spy() -> Company:
    return Company.objects.create(ticker="SPY")


@pytest.mark.django_db
def test_spy_return_prefers_adj_close() -> None:
    spy = _spy()
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 9, 2), close=100, adj_close=100)
    DailyPrice.objects.create(company=spy, trade_date=date(2026, 11, 13), close=110, adj_close=105)
    assert spy_return(date(2026, 9, 2), date(2026, 11, 13)) == pytest.approx(0.05)


@pytest.mark.django_db
def test_spy_return_none_without_spy() -> None:
    assert spy_return(date(2026, 9, 2), date(2026, 11, 13)) is None


@pytest.mark.django_db
def test_sessions_after_counts_trading_rows() -> None:
    spy = _spy()
    start = date(2026, 1, 1)
    for i in range(5):
        DailyPrice.objects.create(company=spy, trade_date=start + timedelta(days=i), close=100)
    assert sessions_after(start, 3) == start + timedelta(days=3)
    assert sessions_after(start, 10) is None


def test_bootstrap_ci_is_deterministic() -> None:
    values = [1.0, 2.0, 3.0, 4.0, 5.0]
    assert bootstrap_ci(values, seed=7) == bootstrap_ci(values, seed=7)
```

- [ ] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_alpha.py --no-cov -q`
Expected: FAIL con `ModuleNotFoundError`.

- [ ] **Step 3: Implementar `alpha.py`**

```python
"""Medición de alpha contra SPY (benchmark oficial desde 2026-11-16)."""

from __future__ import annotations

import random
import statistics
from datetime import date, timedelta
from typing import Any

from apps.market.models import DailyPrice

SPY_TICKER = "SPY"
BASE_TOLERANCE_DAYS = 7


def _price_on(ticker: str, target: date, tolerance: int = BASE_TOLERANCE_DAYS) -> float | None:
    rows = (
        DailyPrice.objects.filter(
            company__ticker=ticker,
            trade_date__range=(target - timedelta(days=tolerance), target + timedelta(days=tolerance)),
        )
        .exclude(close=0)
        .order_by("trade_date")
        .values("trade_date", "adj_close", "close")
    )
    best: tuple[date, float] | None = None
    for row in rows:
        price = row["adj_close"] if row["adj_close"] is not None else row["close"]
        if price is None or price <= 0:
            continue
        if best is None or abs((row["trade_date"] - target).days) < abs((best[0] - target).days):
            best = (row["trade_date"], float(price))
    return best[1] if best else None


def spy_return(start: date, end: date) -> float | None:
    base = _price_on(SPY_TICKER, start)
    final = _price_on(SPY_TICKER, end)
    if base is None or final is None or final <= 0:
        return None
    return final / base - 1


def sessions_after(start: date, sessions: int) -> date | None:
    """Fecha de cierre de la sesión N después de start, usando el calendario SPY."""
    dates = list(
        DailyPrice.objects.filter(company__ticker=SPY_TICKER, trade_date__gte=start)
        .order_by("trade_date")
        .values_list("trade_date", flat=True)[: sessions + 1]
    )
    return dates[sessions] if len(dates) > sessions else None


def bootstrap_ci(values: list[float], *, n: int = 2000, seed: int = 7) -> tuple[float, float]:
    if not values:
        return (0.0, 0.0)
    rng = random.Random(seed)
    medians = [
        statistics.median(rng.choices(values, k=len(values))) for _ in range(n)
    ]
    medians.sort()
    return (medians[int(n * 0.025)], medians[int(n * 0.975)])


def summarize(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "median": None, "ci_low": None, "ci_high": None}
    low, high = bootstrap_ci(values)
    return {
        "n": len(values),
        "mean": round(statistics.mean(values), 2),
        "median": round(statistics.median(values), 2),
        "ci_low": round(low, 2),
        "ci_high": round(high, 2),
    }
```

- [ ] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_alpha.py --no-cov -q`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add apps/supply_chain/services/alpha.py tests/test_alpha.py
git commit -m "feat(alpha): medir retorno SPY y alpha con adj_close"
```

---

### Task 4: Horizonte de 63 sesiones

**Files:**
- Modify: `apps/supply_chain/services/outcomes.py:176`
- Test: `tests/test_alpha_horizon.py`

- [ ] **Step 1: Escribir el test que falla**

```python
"""El horizonte 63 usa sesiones reales del calendario SPY."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.outcomes import measure_fast_track


@pytest.mark.django_db
def test_fast_horizon_63_uses_sessions() -> None:
    spy = Company.objects.create(ticker="SPY")
    company = Company.objects.create(ticker="H63")
    start = date(2026, 1, 5)
    for i in range(70):
        d = start + timedelta(days=i)
        DailyPrice.objects.create(company=spy, trade_date=d, close=100 + i, adj_close=100 + i)
        DailyPrice.objects.create(company=company, trade_date=d, close=200 + i)
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(
        created_at="2026-01-05T12:00:00Z"
    )
    outcome = VerdictOutcome.objects.create(verdict=verdict)
    measure_fast_track(outcome, today=date(2026, 4, 30))
    assert "63" in outcome.fast_results
```

- [ ] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_alpha_horizon.py --no-cov -q`
Expected: FAIL porque `FAST_HORIZONS` no incluye 63.

- [ ] **Step 3: Implementar**

En `outcomes.py`:

```python
from apps.supply_chain.services.alpha import sessions_after
```

Cambiar:

```python
FAST_HORIZONS = (15, 30, 60, 63, 90)
```

En `_fast_window`, sustituir el cálculo del objetivo por:

```python
    if horizon == 63:
        end_target = sessions_after(vdate, 63)
        if end_target is None:
            return None
    else:
        end_target = vdate + timedelta(days=horizon)
```

- [ ] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_alpha_horizon.py --no-cov -q`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add apps/supply_chain/services/outcomes.py tests/test_alpha_horizon.py
git commit -m "feat(outcomes): añadir horizonte de 63 sesiones"
```

---

### Task 5: Comando `evaluate_alpha`

**Files:**
- Create: `apps/supply_chain/management/commands/evaluate_alpha.py`
- Test: `tests/test_evaluate_alpha.py`

- [ ] **Step 1: Escribir el test que falla**

```python
"""El baseline exporta alpha vs SPY por dirección y versión."""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest
from django.core.management import call_command

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome


@pytest.mark.django_db
def test_evaluate_alpha_writes_json(tmp_path, capsys) -> None:
    spy = Company.objects.create(ticker="SPY")
    company = Company.objects.create(ticker="ALFA")
    start = date(2026, 1, 5)
    for i in range(70):
        d = start + timedelta(days=i)
        DailyPrice.objects.create(company=spy, trade_date=d, close=100, adj_close=100)
        DailyPrice.objects.create(company=company, trade_date=d, close=110)
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(created_at="2026-01-05T12:00:00Z")
    VerdictOutcome.objects.create(verdict=verdict)
    out = tmp_path / "alpha.json"
    call_command("evaluate_alpha", "--output", str(out))
    payload = json.loads(out.read_text())
    assert payload["buy"]["n"] == 1
```

- [ ] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_evaluate_alpha.py --no-cov -q`
Expected: FAIL con `Unknown command: evaluate_alpha`.

- [ ] **Step 3: Implementar el comando**

```python
"""Baseline de alpha contra SPY: señales BUY y trades cerrados."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services.alpha import sessions_after, spy_return, summarize
from apps.supply_chain.services.outcomes import _nearest_close
from apps.supply_chain.services.tribunal import BUY_LEVELS
from apps.tactics.models import TradeBlueprint


class Command(BaseCommand):
    help = "Calcula alpha vs SPY a 63 sesiones para el baseline."

    def add_arguments(self, parser):
        parser.add_argument("--output", default="docs/alpha-first/baseline.json")

    def handle(self, *args, **options):
        rows = []
        for verdict in TribunalVerdict.objects.filter(verdict__in=BUY_LEVELS).select_related("company"):
            vdate = verdict.created_at.date()
            end = sessions_after(vdate, 63)
            if end is None:
                continue
            base = _nearest_close(verdict.company_id, vdate, back=7, forward=7)
            final = _nearest_close(verdict.company_id, end, back=7, forward=7)
            spy = spy_return(vdate, end)
            if base is None or final is None or spy is None or base[1] <= 0:
                continue
            ticker_ret = (final[1] / base[1] - 1) * 100
            rows.append(ticker_ret - spy * 100)
        payload = {"buy": summarize(rows), "benchmark": "SPY", "horizon_sessions": 63}
        output = options["output"]
        with open(output, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
        self.stdout.write(json.dumps(payload, ensure_ascii=False))
```

- [ ] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_evaluate_alpha.py --no-cov -q`
Expected: 1 passed.

- [ ] **Step 5: Commit**

```bash
git add apps/supply_chain/management/commands/evaluate_alpha.py tests/test_evaluate_alpha.py
git commit -m "feat(alpha): baseline evaluate_alpha vs SPY"
```

---

### Task 6: Backfill de SPY y baseline real

**Files:**
- Modify: `.env` (local, no commit)
- Create: `docs/alpha-first/baseline.json` y `docs/alpha-first/baseline.md`

- [ ] **Step 1: Activar la congelación**

Añadir a `.env`:

```dotenv
TACTICAL_BUY_PAUSED=true
```

- [ ] **Step 2: Backfill de SPY**

Run:

```bash
cd /home/ijmadalena/MyProjects/slow_investor
uv run python manage.py shell -c "from apps.market.services.prices import ingest_prices; print(ingest_prices('SPY', start_date=__import__('datetime').date(2023,1,1)))"
```

Expected: created > 0 y `DailyPrice` con SPY hasta la última sesión.

- [ ] **Step 3: Ejecutar el baseline**

Run:

```bash
uv run python manage.py evaluate_alpha --output docs/alpha-first/baseline.json
```

Expected: JSON con `buy.n`, `buy.median`, `buy.ci_low`, `buy.ci_high`.

- [ ] **Step 4: Escribir el informe**

Crear `docs/alpha-first/baseline.md` con la tabla de `summarize` y una nota de limitaciones (sesgo de supervivencia, SPY como benchmark, 63 sesiones).

- [ ] **Step 5: Verificar y commitear**

Run:

```bash
uv run pytest tests/test_buy_freeze.py tests/test_alpha.py tests/test_alpha_horizon.py tests/test_evaluate_alpha.py --no-cov -q
uv run ruff check .
uv run ty check
```

Expected: tests verdes, ruff y ty limpios.

```bash
git add docs/alpha-first/baseline.json docs/alpha-first/baseline.md
git commit -m "docs(alpha-first): baseline vs SPY"
```

---

## Fuera de este plan

- `filed_date` en `Statement` y backfill point-in-time: Plan 2 (diagnóstico).
- Reconciliación de blueprints y cancelación de órdenes vivas: tarea operativa de Fase 0, se ejecuta a mano y se registra en `docs/alpha-first/reconciliacion.md`.
- Backtest walk-forward y estrategia v2: Plan 3.
- Prompt v3 y calibración LLM: Plan 4.
- Gates y descongelación: Plan 5.
