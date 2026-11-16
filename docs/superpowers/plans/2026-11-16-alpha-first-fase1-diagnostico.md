# Alpha First — Fase 1: diagnóstico

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Explicar con datos por qué las señales BUY tienen alpha negativo contra SPY y ordenar las palancas por impacto en pp antes de tocar la estrategia.

**Architecture:** Primero se cierra el agujero point-in-time con `Statement.filed_date`. Después se añade `apps/fundamentals/services/point_in_time.py` para reconstruir factores con datos disponibles en la fecha de la señal. Un script de diagnóstico (`scripts/diagnose_alpha.py`) cruza señales, factores, régimen, sectores, liquidez y salidas; escribe `docs/alpha-first/diagnostico.json` y alimenta el informe. No se modifica la estrategia ni se descongelan compras.

**Tech Stack:** Python 3.12, Django ORM, PostgreSQL 16, uv, pytest-django.

---

## Estructura de archivos

- `apps/fundamentals/models.py` — `Statement.filed_date`.
- `apps/fundamentals/management/commands/backfill_statement_filed_dates.py` — NUEVO: rellena desde `Filing`.
- `apps/fundamentals/services/point_in_time.py` — NUEVO: scoring y factores as-of.
- `apps/supply_chain/services/alpha.py` — `spy_regime`.
- `apps/supply_chain/models.py` — metadatos de medición (cierre del gap de Fase 0).
- `scripts/diagnose_alpha.py` — NUEVO: dataset y tablas del diagnóstico.
- `tests/test_point_in_time.py` — NUEVO.
- `tests/test_diagnose_alpha.py` — NUEVO: IC y deciles puros.
- `docs/alpha-first/diagnostico.md` — entregable final.

---

### Task 1: `Statement.filed_date` y backfill

**Files:**
- Modify: `apps/fundamentals/models.py:12`
- Create: `apps/fundamentals/management/commands/backfill_statement_filed_dates.py`
- Create: `apps/fundamentals/migrations/0003_statement_filed_date.py`
- Test: `tests/test_point_in_time.py`

- [x] **Step 1: Escribir el test que falla**

```python
"""Point-in-time: un statement solo existe para el modelo desde su filing."""

from __future__ import annotations

from datetime import date

import pytest
from django.core.management import call_command

from apps.filings.models import Company, Filing
from apps.fundamentals.models import Statement
from apps.fundamentals.services.point_in_time import scoring_snapshot_as_of


@pytest.mark.django_db
def test_backfill_filed_date_from_earliest_filing() -> None:
    company = Company.objects.create(ticker="PIT")
    Filing.objects.create(
        company=company,
        accession_number="0001-26-000001",
        form_type="10-K",
        filing_date=date(2026, 3, 1),
        period_of_report=date(2025, 12, 31),
    )
    Filing.objects.create(
        company=company,
        accession_number="0001-26-000002",
        form_type="10-K",
        filing_date=date(2026, 2, 20),
        period_of_report=date(2025, 12, 31),
    )
    Statement.objects.create(
        company=company,
        statement_type="income",
        period_end=date(2025, 12, 31),
        fiscal_period="FY",
        data={"total_revenue": 100},
    )
    call_command("backfill_statement_filed_dates")
    statement = Statement.objects.get(company=company)
    assert statement.filed_date == date(2026, 2, 20)


@pytest.mark.django_db
def test_snapshot_as_of_excludes_future_filings() -> None:
    company = Company.objects.create(ticker="PIT2")
    for statement_type, data in (
        ("income", {"total_revenue": 100, "net_income": 10}),
        ("balance", {"total_assets": 100}),
        ("cash", {"net_cash_from_operating_activities": 12}),
    ):
        Statement.objects.create(
            company=company,
            statement_type=statement_type,
            period_end=date(2025, 12, 31),
            fiscal_period="FY",
            filed_date=date(2026, 2, 20),
            data=data,
        )
    assert scoring_snapshot_as_of(company, date(2026, 1, 15)) is None
    assert scoring_snapshot_as_of(company, date(2026, 3, 1)) is not None
```

- [x] **Step 2: Ejecutar y ver fallar**

Run: `uv run pytest tests/test_point_in_time.py --no-cov -q`
Expected: FAIL por `filed_date` inexistente.

- [x] **Step 3: Implementar modelo, comando y migración**

En `Statement`:

```python
    filed_date = models.DateField(null=True, blank=True)
```

Añadir al `Meta`:

```python
        indexes = [
            models.Index(fields=["company", "period_end"]),
            models.Index(fields=["company", "filed_date"]),
        ]
```

El comando:

```python
"""Rellena Statement.filed_date desde el primer 10-K/10-Q posterior al cierre."""

from django.core.management.base import BaseCommand
from django.db.models import OuterRef, Subquery

from apps.filings.models import Filing
from apps.fundamentals.models import Statement


class Command(BaseCommand):
    help = "Backfill point-in-time de Statement.filed_date desde Filing."

    def handle(self, *args, **options):
        first_filing = (
            Filing.objects.filter(
                company_id=OuterRef("company_id"),
                period_of_report=OuterRef("period_end"),
                form_type__in=("10-K", "10-Q"),
                filing_date__gte=OuterRef("period_end"),
            )
            .order_by("filing_date")
            .values("filing_date")[:1]
        )
        updated = Statement.objects.filter(filed_date__isnull=True).update(
            filed_date=Subquery(first_filing)
        )
        self.stdout.write(f"filed_date rellenados: {updated}")
```

Crear la migración:

```bash
uv run python manage.py makemigrations fundamentals --name statement_filed_date
```

- [x] **Step 4: Ejecutar test y backfill real**

Run:

```bash
uv run pytest tests/test_point_in_time.py --no-cov -q
uv run python manage.py backfill_statement_filed_dates
```

Expected: tests verdes; el comando reporta decenas de miles de filas actualizadas (las sin match quedan NULL).

- [x] **Step 5: Commit**

```bash
git add apps/fundamentals/models.py apps/fundamentals/management/commands/backfill_statement_filed_dates.py apps/fundamentals/migrations/0003_statement_filed_date.py tests/test_point_in_time.py
git commit -m "feat(fundamentals): filed_date point-in-time desde filings"
```

---

### Task 2: Factores as-of

**Files:**
- Create: `apps/fundamentals/services/point_in_time.py`
- Test: `tests/test_point_in_time.py`

- [x] **Step 1: Escribir el test que falla**

```python
@pytest.mark.django_db
def test_factor_snapshot_uses_only_available_data() -> None:
    company = Company.objects.create(ticker="FACT")
    for statement_type, data in (
        ("income", {
            "total_revenue": 100, "net_income": 10, "total_gross_profit": 40,
            "weighted_ave_diluted_shares_os": 10,
        }),
        ("balance", {
            "total_assets": 200, "total_current_assets": 80,
            "total_current_liabilities": 40, "long_term_debt": 20,
            "retained_earnings": 30, "total_liabilities": 100, "total_equity": 100,
        }),
        ("cash", {
            "net_cash_from_operating_activities": 20,
            "purchase_of_plant_property_and_equipment": 5,
        }),
    ):
        Statement.objects.create(
            company=company, statement_type=statement_type,
            period_end=date(2025, 12, 31), fiscal_period="FY",
            filed_date=date(2026, 2, 20), data=data,
        )
    DailyPrice.objects.create(company=company, trade_date=date(2026, 3, 2), close=10)
    snapshot = factor_snapshot_as_of(company, date(2026, 3, 5))
    assert snapshot["gross_margin"] == pytest.approx(0.4)
    assert snapshot["fcf_margin"] == pytest.approx(0.15)
    assert snapshot["market_cap"] == pytest.approx(100)
```

- [x] **Step 2: Ejecutar y ver fallar**

Run: `uv run pytest tests/test_point_in_time.py -q --no-cov`
Expected: FAIL por `factor_snapshot_as_of` inexistente.

- [x] **Step 3: Implementar `point_in_time.py`**

```python
"""Factores reconstruidos con la información disponible en la fecha de señal."""

from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Any

from apps.fundamentals.models import Statement, ValuationFact
from apps.fundamentals.services.ratios import _div
from apps.fundamentals.services.scoring import (
    calculate_altman_z_score,
    calculate_piotroski_f_score,
)
from apps.fundamentals.services.statements import common_periods
from apps.market.models import DailyPrice
from apps.market.services.valuation import market_cap
from apps.supply_chain.models import Extraction


def statements_as_of(company: Any, as_of: date):
    return Statement.objects.filter(
        company=company, filed_date__isnull=False, filed_date__lte=as_of
    )


def _close_as_of(company: Any, as_of: date) -> float | None:
    row = (
        DailyPrice.objects.filter(company=company, trade_date__lte=as_of)
        .exclude(close=0)
        .order_by("-trade_date")
        .values("adj_close", "close")
        .first()
    )
    if row is None:
        return None
    price = row["close"] if row["close"] is not None else row["adj_close"]
    return float(price) if price else None


def _merged(statements: Any, period: date) -> dict[str, Any] | None:
    rows = list(statements.filter(period_end=period).values_list("statement_type", "data"))
    if len(rows) < 3:
        return None
    merged: dict[str, Any] = {}
    for _type, data in rows:
        merged.update(data or {})
    return merged


def scoring_snapshot_as_of(company: Any, as_of: date) -> dict[str, Any] | None:
    statements = statements_as_of(company, as_of)
    common = common_periods(statements.filter(fiscal_period="FY"))
    if len(common) < 2:
        return None
    current = _merged(statements, common[-1])
    previous = _merged(statements, common[-2])
    if current is None or previous is None:
        return None
    price = _close_as_of(company, as_of)
    shares = current.get("weighted_ave_diluted_shares_os") or current.get(
        "weighted_ave_basic_shares_os"
    )
    mcap = market_cap(price, float(shares)) if shares is not None else None
    return {
        "current": current,
        "previous": previous,
        "market_cap": mcap,
        "period_end": common[-1],
    }


def _momentum_6m(company: Any, as_of: date) -> float | None:
    rows = list(
        DailyPrice.objects.filter(company=company, trade_date__lte=as_of)
        .exclude(close=0)
        .order_by("-trade_date")
        .values("adj_close", "close")[:127]
    )
    if len(rows) < 127:
        return None
    def price(row: dict[str, Any]) -> float:
        return float(row["adj_close"] if row["adj_close"] is not None else row["close"])
    base, final = price(rows[-1]), price(rows[0])
    return final / base - 1 if base > 0 else None


def _supply_verdict(company: Any, as_of: date) -> str | None:
    value = (
        Extraction.objects.filter(
            company=company, created_at__date__lte=as_of, status="ok"
        )
        .exclude(strategic_verdict="")
        .order_by("-created_at")
        .values_list("strategic_verdict", flat=True)
        .first()
    )
    return value or None


def factor_snapshot_as_of(company: Any, as_of: date) -> dict[str, Any]:
    snapshot = scoring_snapshot_as_of(company, as_of)
    if snapshot is None:
        return {}
    current = snapshot["current"]
    previous = snapshot["previous"]
    price = _close_as_of(company, as_of)
    fact = (
        ValuationFact.objects.filter(
            company=company, period_end__lte=as_of - timedelta(days=90)
        )
        .exclude(fair_value=None)
        .order_by("-period_end")
        .values("fair_value")
        .first()
    )
    revenue = current.get("total_revenue")
    ocf = current.get("net_cash_from_operating_activities")
    capex = current.get("purchase_of_plant_property_and_equipment")
    fcf = float(ocf) - abs(float(capex)) if ocf is not None and capex is not None else None
    mcap = snapshot["market_cap"]
    return {
        "piotroski": calculate_piotroski_f_score(current, previous),
        "altman": calculate_altman_z_score(current, mcap),
        "valuation_margin": (
            float(fact["fair_value"]) / price - 1
            if fact and price and price > 0
            else None
        ),
        "roe": _div(current.get("net_income"), current.get("total_equity")),
        "gross_margin": _div(current.get("total_gross_profit"), revenue),
        "fcf_margin": _div(fcf, revenue),
        "momentum_6m": _momentum_6m(company, as_of),
        "market_cap": mcap,
        "size_log": math.log10(mcap) if mcap and mcap > 0 else None,
        "price": price,
        "supply_verdict": _supply_verdict(company, as_of),
        "filed_latest": snapshot["period_end"],
    }
```

- [x] **Step 4: Ejecutar y ver pasar**

Run: `uv run pytest tests/test_point_in_time.py --no-cov -q`
Expected: 3 passed.

- [x] **Step 5: Commit**

```bash
git add apps/fundamentals/services/point_in_time.py tests/test_point_in_time.py
git commit -m "feat(fundamentals): factores as-of sin lookahead"
```

---

### Task 3: Cerrar metadatos de medición (gap Fase 0)

**Files:**
- Modify: `apps/supply_chain/models.py:89-178`
- Create: `apps/supply_chain/migrations/0014_measurement_metadata.py`

- [x] **Step 1: Añadir campos aditivos**

En `TribunalVerdict`:

```python
    confidence = models.FloatField(null=True, blank=True)
    prompt_version = models.CharField(max_length=32, blank=True, default="")
```

En `VerdictOutcome`:

```python
    benchmark_symbol = models.CharField(max_length=16, blank=True, default="SPY")
    horizon_days = models.PositiveSmallIntegerField(null=True, blank=True)
    strategy_version = models.CharField(max_length=16, blank=True, default="")
    feature_snapshot = models.JSONField(null=True, blank=True)
    prompt_version = models.CharField(max_length=32, blank=True, default="")
```

- [x] **Step 2: Migración y verificación**

```bash
uv run python manage.py makemigrations supply_chain --name measurement_metadata
uv run python manage.py migrate
uv run pytest tests/test_point_in_time.py --no-cov -q
```

Expected: migración aplicada; tests verdes.

- [x] **Step 3: Commit**

```bash
git add apps/supply_chain/models.py apps/supply_chain/migrations/0014_measurement_metadata.py
git commit -m "feat(supply-chain): metadatos de benchmark y version en outcomes"
```

---

### Task 4: Script de diagnóstico

**Files:**
- Create: `scripts/diagnose_alpha.py`
- Test: `tests/test_diagnose_alpha.py`

- [x] **Step 1: Test de las funciones puras**

```python
"""IC y spread por deciles del diagnóstico."""

from __future__ import annotations

import pytest

from scripts.diagnose_alpha import decile_spread, spearman


def test_spearman_is_one_for_monotonic() -> None:
    assert spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)


def test_decile_spread_detects_top_bottom() -> None:
    rows = [{"factor": i, "alpha": float(i)} for i in range(20)]
    assert decile_spread(rows, "factor", "alpha") == pytest.approx(18.0)
```

- [x] **Step 2: Implementar el script**

El script debe:

1. Cargar señales con `fast_results["30"]` medibles (y recalcular 63 si madura).
2. Calcular `alpha_spy = ticker_return_pct - spy_return(base_date, final_date) * 100`.
3. Para BUY, calcular `factor_snapshot_as_of(company, vdate)`.
4. Guardar filas en `docs/alpha-first/diagnostico.json`.
5. Agrupar por veredicto, sector, tamaño, régimen, modelo, mes y liquidez.
6. Calcular IC y spread por deciles para cada factor.
7. Auditar las 43 salidas resueltas con blueprint + autopsia.
8. Comparar benchmark SPY vs equal-weight vs sector-neutral aproximado.
9. Resumir coste LLM y presencia de informes.

Funciones mínimas:

```python
def spearman(xs: list[float], ys: list[float]) -> float | None:
    ...

def decile_spread(rows: list[dict], factor: str, target: str) -> float | None:
    values = [r for r in rows if r.get(factor) is not None and r.get(target) is not None]
    if len(values) < 20:
        return None
    values.sort(key=lambda r: r[factor])
    size = len(values) // 10
    if size == 0:
        return None
    low = sum(r[target] for r in values[:size]) / size
    high = sum(r[target] for r in values[-size:]) / size
    return high - low
```

El script imprime un resumen y escribe el JSON. No toca la DB.

- [x] **Step 3: Ejecutar test y script**

```bash
uv run pytest tests/test_diagnose_alpha.py --no-cov -q
uv run python scripts/diagnose_alpha.py
```

Expected: tests verdes; JSON con `signals`, `attribution`, `factors`, `exits`, `benchmarks`, `llm`.

- [x] **Step 4: Commit**

```bash
git add scripts/diagnose_alpha.py tests/test_diagnose_alpha.py
git commit -m "feat(alpha): diagnostico de señales, factores y salidas"
```

---

### Task 5: Informe de causas raíz

**Files:**
- Create: `docs/alpha-first/diagnostico.md`

- [x] **Step 1: Escribir el informe**

Estructura obligatoria:

1. Resumen ejecutivo con 3-5 hallazgos y pp estimados.
2. Atribución por veredicto, sector, tamaño, régimen, modelo, mes y liquidez.
3. Factor IC y deciles (tabla por factor, n, IC, spread).
4. Auditoría de salidas (MAE/MFE, stop, tiempo, whipsaw, autopsias).
5. Calibración LLM y coste (o declaración explícita de no medible).
6. Sensibilidad de benchmark (SPY vs equal-weight vs sector-neutral).
7. Ranking de palancas: causa, evidencia, pp estimados, esfuerzo, fase.
8. Limitaciones y siguiente plan.

- [x] **Step 2: Verificar y commitear**

```bash
uv run ruff check .
uv run ty check
uv run pytest tests/test_point_in_time.py tests/test_diagnose_alpha.py --no-cov -q
git add docs/alpha-first/diagnostico.md docs/alpha-first/diagnostico.json
git commit -m "docs(alpha-first): diagnostico de causas raiz"
```

---

## Fuera de este plan

- Estrategia v2, backtest walk-forward y `ShadowTrade`: Fase 2.
- Prompt v3, confianza calibrada y A/B: Fase 3.
- Gates y descongelación: Fase 4.
- Reparar Kronos shadow: operativo, no diagnóstico.
