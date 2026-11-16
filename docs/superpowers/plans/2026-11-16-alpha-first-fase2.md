# Alpha First — Fase 2: remediación cuantitativa v2

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Construir una estrategia v2 cuantitativa (entrada, sizing, salidas) con backtest walk-forward y shadow ledger, sin emitir órdenes reales, y compararla contra la v1.

**Architecture:** La lógica v2 vive en servicios puros sobre `DailyPrice`, `Statement.filed_date` y el snapshot point-in-time ya existente. El backtest usa un panel mensual de factores y un motor de cartera; el shadow ledger reutiliza el mismo motor de salidas sobre señales reales del Tribunal. La generación táctica viva queda detrás de `TACTICAL_STRATEGY_VERSION` y sigue congelada.

**Tech Stack:** Python 3.12, Django 5.2, PostgreSQL 16, pytest-django, uv.

---

## Restricciones de datos verificadas

- Precios amplios empiezan en **2023-10** (ene-sep 2023 solo SPY). Train: 2023-10 a 2024-12. Validación: 2025. Test: 2026.
- `Statement.filed_date` cubre 74,9% (68.057/90.920). Las filas sin fecha se excluyen del panel.
- `Company.sector` está vacío en 9.389 de 10.409 empresas. El cap sectorial solo se aplica cuando hay sector; el resto va a `Unknown` y no se capa. Se documenta como limitación.
- No hay calendario de earnings. El blackout usa un proxy determinista con `Filing` 10-Q/10-K: última presentación + 91 días, ventana ±5 sesiones. Se documenta.
- Compras vivas siguen congeladas (`TACTICAL_BUY_PAUSED=true`). El backtest y el shadow son paper.

## Estructura de archivos

- `apps/tactics/models.py` — `ShadowTrade`; `TradeBlueprint.strategy_version`.
- `apps/tactics/migrations/0009_shadowtrade_blueprint_strategy_version.py` — migración.
- `apps/tactics/services/strategy_v2.py` — factores, score, gate, sizing, salidas, simulación.
- `apps/tactics/services/backtest_v2.py` — panel mensual y motor de cartera.
- `apps/tactics/services/shadow.py` — creación/actualización/reporte del shadow ledger.
- `apps/tactics/management/commands/backtest_v2.py` — comando walk-forward.
- `apps/tactics/management/commands/shadow_ledger.py` — comando del ledger.
- `apps/tactics/services/blueprint.py` — hook v2 tras el flag.
- `config/settings/base.py` — `TACTICAL_STRATEGY_VERSION`.
- `tests/test_strategy_v2.py`, `tests/test_backtest_v2.py`, `tests/test_shadow_ledger.py`.
- `docs/alpha-first/backtest_v2.md`, `docs/alpha-first/shadow_v2.md`, `docs/alpha-first/fase2-auditoria.md`.

---

### Task 1: Modelo ShadowTrade y etiqueta de versión

**Files:**
- Modify: `apps/tactics/models.py`
- Create: `apps/tactics/migrations/0009_shadowtrade_blueprint_strategy_version.py`
- Test: `tests/test_shadow_ledger.py`

- [x] **Step 1: Escribir el test que falla**

```python
"""ShadowTrade persiste una señal v2 sin tocar el broker."""

from __future__ import annotations

from datetime import date

import pytest

from apps.filings.models import Company
from apps.supply_chain.models import TribunalVerdict
from apps.tactics.models import ShadowTrade


@pytest.mark.django_db
def test_shadow_trade_is_unique_per_verdict_and_version() -> None:
    company = Company.objects.create(ticker="SHDW")
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    kwargs = dict(
        verdict=verdict,
        company=company,
        strategy_version="v2",
        signal_version="v1",
        mode=ShadowTrade.Mode.RETRO,
        signal_date=date(2026, 9, 1),
        entry_date=date(2026, 9, 2),
        entry_price=10,
        shares=100,
        notional=1000,
        stop_price=9,
        tp_price=12,
        trail_after=11,
    )
    ShadowTrade.objects.create(**kwargs)
    with pytest.raises(Exception):
        ShadowTrade.objects.create(**kwargs)
```

- [x] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_shadow_ledger.py -q --no-cov`
Expected: FAIL con `ImportError: cannot import name 'ShadowTrade'`.

- [x] **Step 3: Implementar el modelo**

En `apps/tactics/models.py`, añadir `strategy_version = models.CharField(max_length=16, default="v1")` a `TradeBlueprint` y:

```python
class ShadowTrade(TimeStampedUUIDModel):
    """Trade hipotético v2: señal, entrada al open siguiente, salida simulada."""

    class Status(models.TextChoices):
        OPEN = "OPEN"
        CLOSED = "CLOSED"

    class ExitKind(models.TextChoices):
        SL = "SL"
        TP = "TP"
        TIME = "TIME"
        MANUAL = "MANUAL"

    class Mode(models.TextChoices):
        RETRO = "RETRO"
        LIVE = "LIVE"

    verdict = models.ForeignKey(
        "supply_chain.TribunalVerdict", on_delete=models.PROTECT, related_name="shadow_trades"
    )
    company = models.ForeignKey(
        "filings.Company", on_delete=models.PROTECT, related_name="shadow_trades"
    )
    strategy_version = models.CharField(max_length=16, default="v2")
    signal_version = models.CharField(max_length=16, default="v1")
    mode = models.CharField(max_length=8, choices=Mode.choices, default=Mode.LIVE)
    signal_date = models.DateField()
    score = models.FloatField(null=True, blank=True)
    gate_reasons = models.JSONField(default=list)
    feature_snapshot = models.JSONField(default=dict)
    entry_date = models.DateField()
    entry_price = models.DecimalField(max_digits=12, decimal_places=4)
    shares = models.DecimalField(max_digits=12, decimal_places=4)
    notional = models.DecimalField(max_digits=14, decimal_places=2)
    stop_price = models.DecimalField(max_digits=12, decimal_places=4)
    tp_price = models.DecimalField(max_digits=12, decimal_places=4)
    trail_after = models.DecimalField(max_digits=12, decimal_places=4)
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.OPEN)
    exit_date = models.DateField(null=True, blank=True)
    exit_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    exit_kind = models.CharField(max_length=8, choices=ExitKind.choices, null=True, blank=True)
    pnl_pct = models.FloatField(null=True, blank=True)
    benchmark_symbol = models.CharField(max_length=16, default="SPY")
    benchmark_return_pct = models.FloatField(null=True, blank=True)
    alpha_pct = models.FloatField(null=True, blank=True)
    mfe_pct = models.FloatField(null=True, blank=True)
    mae_pct = models.FloatField(null=True, blank=True)
    days_held = models.PositiveSmallIntegerField(null=True, blank=True)
    meta = models.JSONField(default=dict)

    class Meta:
        ordering = ["-signal_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["verdict", "strategy_version", "mode"],
                name="uniq_shadow_verdict_version_mode",
            )
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} shadow {self.strategy_version} ({self.status})"
```

Crear migración:

```bash
uv run python manage.py makemigrations tactics --name shadowtrade_blueprint_strategy_version
uv run python manage.py migrate tactics
```

- [x] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_shadow_ledger.py -q --no-cov`
Expected: 1 passed.

- [x] **Step 5: Commit**

```bash
git add apps/tactics/models.py apps/tactics/migrations/0009_shadowtrade_blueprint_strategy_version.py tests/test_shadow_ledger.py
git commit -m "feat(tactics): shadow ledger v2 y version en blueprints"
```

---

### Task 2: Servicio strategy_v2 (score, gate, sizing, salidas)

**Files:**
- Create: `apps/tactics/services/strategy_v2.py`
- Test: `tests/test_strategy_v2.py`

- [x] **Step 1: Escribir el test que falla**

```python
"""Score v2, gate y simulación de salidas sin lookahead."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from apps.tactics.services.strategy_v2 import (
    V2_ATR_MULTIPLE,
    V2_SCORE_MIN,
    score_rows,
    simulate_trade,
)


def test_score_rewards_positive_factors() -> None:
    rows = [
        {"company_id": 1, "altman": 5, "momentum_6m": 0.2, "gross_margin": 0.5,
         "fcf_margin": 0.1, "size_log": 10, "adv20": 50_000_000},
        {"company_id": 2, "altman": 1, "momentum_6m": -0.2, "gross_margin": 0.1,
         "fcf_margin": -0.1, "size_log": 9, "adv20": 5_000_000},
    ]
    scored = score_rows(rows)
    assert scored[0]["score"] > scored[1]["score"]
    assert scored[0]["score"] == 100.0
    assert V2_SCORE_MIN > 0
    assert V2_ATR_MULTIPLE == 2.75


def test_simulate_trade_prefers_stop_when_both_touched() -> None:
    bars = [
        {"date": date(2026, 9, 2), "open": 10, "high": 10.5, "low": 9.8, "close": 10},
        {"date": date(2026, 9, 3), "open": 10, "high": 13, "low": 8, "close": 9},
    ]
    out = simulate_trade(
        bars=bars,
        signal_date=date(2026, 9, 1),
        atr=1.0,
        equity=100_000,
        risk_pct=0.5,
        max_position_pct=10,
        slippage=0.0005,
    )
    assert out["exit_kind"] == "SL"
    assert out["entry_date"] == date(2026, 9, 2)
```

- [x] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_strategy_v2.py -q --no-cov`
Expected: FAIL con `ModuleNotFoundError`.

- [x] **Step 3: Implementar `strategy_v2.py`**

Constantes:

```python
V2_RISK_PCT = 0.5
V2_ATR_MULTIPLE = 2.75
V2_RR = 2.0
V2_MAX_POSITION_PCT = 10.0
V2_MAX_GROSS_PCT = 50.0
V2_MAX_POSITIONS = 10
V2_MIN_PRICE = 5.0
V2_MIN_ADV = 2_000_000.0
V2_MIN_MCAP = 2_000_000_000.0
V2_SCORE_MIN = 60.0
V2_SLIPPAGE = 0.0005
V2_TIME_STOP = 20
SCORE_FACTORS = ("altman", "momentum_6m", "gross_margin", "fcf_margin", "size_log", "adv20")
```

Funciones:

```python
def adv20(company_id: int, as_of: date) -> float | None:
    rows = DailyPrice.objects.filter(
        company_id=company_id, trade_date__lte=as_of, trade_date__gte=as_of - timedelta(days=45),
        close__gt=0, volume__gt=0,
    ).values("close", "volume")
    values = [float(r["close"]) * float(r["volume"]) for r in rows]
    return sum(values) / len(values) if len(values) >= 15 else None


def factor_row(company, as_of: date) -> dict | None:
    snapshot = factor_snapshot_as_of(company, as_of)
    if not snapshot:
        return None
    return {
        "company_id": company.id,
        "ticker": company.ticker,
        "sector": company.sector or "Unknown",
        **snapshot,
        "adv20": adv20(company.id, as_of),
    }


def _percentile(values: list[float], value: float) -> float:
    if len(values) < 2:
        return 0.5
    return sum(1 for v in values if v <= value) / len(values)


def score_rows(rows: list[dict]) -> list[dict]:
    for factor in SCORE_FACTORS:
        present = [float(r[factor]) for r in rows if r.get(factor) is not None]
        for row in rows:
            value = row.get(factor)
            row[f"pct_{factor}"] = _percentile(present, float(value)) if value is not None else 0.5
    for row in rows:
        pcts = [row[f"pct_{f}"] for f in SCORE_FACTORS]
        row["score"] = round(sum(pcts) / len(pcts) * 100, 2)
    return rows
```

`universe_as_of(as_of, limit=300)`: consulta ADV por día con `Avg(F("close") * F("volume"))`, `Count`, filtra `adv>=V2_MIN_ADV`, ordena y limita; carga empresas; factor rows; calcula régimen SPY una vez; `score_rows`; evalúa `gate_row`. `gate_row` comprueba precio, ADV, mcap, régimen risk_on, `valuation_margin` (si existe y es negativo, falla), score y earnings proxy. Devuelve `passed` + `reasons`.

`earnings_blackout(company, as_of)`: último `Filing` 10-Q/10-K; si `abs((as_of - filing_date).days) <= 7` o `abs((as_of - (filing_date + 91 days)).days) <= 7`, True. Documentar proxy.

`simulate_trade`: entrada en el open de la primera vela con `date > signal_date`, slippage adverso; stop = entry - `V2_ATR_MULTIPLE*atr`; TP = entry + `V2_RR*(entry-stop)`; `trail_after = entry + (entry-stop)`. Recorre velas: si `open <= stop` salida open; si `low <= stop` salida stop; si `high >= tp` salida tp; si ambos, SL primero. Tras `high >= trail_after`, `stop = max(stop, entry, high - V2_ATR_MULTIPLE*atr)`. Time stop al cierre de la vela 20. Calcula shares = floor(min(risk_budget/stop_distance, max_position/entry, ...)); para el shadow, notional fijo $10.000 si `equity` es None. Devuelve `entry_date`, `entry_price`, `exit_date`, `exit_price`, `exit_kind`, `pnl_pct`, `mfe_pct`, `mae_pct`, `days_held`.

- [x] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_strategy_v2.py -q --no-cov`
Expected: 2 passed.

- [x] **Step 5: Commit**

```bash
git add apps/tactics/services/strategy_v2.py tests/test_strategy_v2.py
git commit -m "feat(tactics): score y gate v2 con salidas ATR"
```

---

### Task 3: Motor de backtest walk-forward

**Files:**
- Create: `apps/tactics/services/backtest_v2.py`
- Create: `apps/tactics/management/commands/backtest_v2.py`
- Test: `tests/test_backtest_v2.py`

- [x] **Step 1: Escribir el test que falla**

```python
"""El backtest produce métricas y no usa datos futuros."""

from __future__ import annotations

from datetime import date

import pytest

from apps.tactics.services.backtest_v2 import metrics, monthly_dates


@pytest.mark.django_db
def test_monthly_dates_uses_spy_calendar() -> None:
    from apps.filings.models import Company
    from apps.market.models import DailyPrice

    spy = Company.objects.create(ticker="SPY")
    for d in (date(2026, 1, 2), date(2026, 1, 5), date(2026, 2, 2)):
        DailyPrice.objects.create(company=spy, trade_date=d, close=100)
    assert monthly_dates(date(2026, 1, 1), date(2026, 2, 28)) == [
        date(2026, 1, 2), date(2026, 2, 2)
    ]


def test_metrics_empty_is_zero() -> None:
    out = metrics([], [], 100_000, 100_000)
    assert out["n_trades"] == 0
    assert out["total_return_pct"] == 0.0
```

- [x] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_backtest_v2.py -q --no-cov`
Expected: FAIL con `ModuleNotFoundError`.

- [x] **Step 3: Implementar**

`monthly_dates(start, end)`: fechas SPY ordenadas; primera sesión de cada mes dentro del rango.

`build_panel(dates, limit=300)`: para cada fecha, `universe_as_of`; guarda `{date: rows}`. Solo filas con `passed` para el score de entrada.

`run_period(panel, start, end, score_min, universe_limit=300)`:
- Carga barras diarias de todas las empresas del panel y SPY en el rango (una query por conjunto).
- `cash=100_000`, `positions={}`, `pending=[]`, `trades=[]`, `equity_curve=[]`.
- Itera sesiones SPY. Al inicio de cada sesión ejecuta `pending` al open con slippage; sizing por riesgo 0.5%, cap 10% y gross 50%.
- Para posiciones abiertas, aplica el mismo motor de salidas que `simulate_trade` (SL antes que TP, trailing tras +1R, time stop 20).
- En fechas de rebalance, selecciona top 10 por score >= `score_min`, excluye ya mantenidas y encola para la siguiente sesión.
- Cierra posiciones al final; calcula `metrics(trades, equity_curve, initial, final)`.
- `metrics` devuelve `total_return_pct`, `cagr_pct`, `max_drawdown_pct`, `alpha_vs_spy_pct`, `win_rate_pct`, `profit_factor`, `n_trades`, `avg_trade_alpha_pct`, `median_trade_alpha_pct`, `avg_exposure_pct`.

Comando `backtest_v2`:
- `--start`, `--end`, `--output`, `--limit`, `--thresholds 50,60,70,80`.
- Construye panel una vez para train (2023-10-01 a 2024-12-31).
- Para cada umbral, ejecuta train; elige el de mayor `median_trade_alpha_pct` con `n_trades >= 10` (desempate: total return).
- Ejecuta validación 2025 y test 2026 con el umbral elegido, reutilizando el panel completo.
- Escribe JSON con `threshold`, `train`, `validation`, `test`, `trades` (solo resumen) y `data_window`.
- Imprime tabla resumida.

- [x] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_backtest_v2.py -q --no-cov`
Expected: 2 passed.

- [x] **Step 5: Commit**

```bash
git add apps/tactics/services/backtest_v2.py apps/tactics/management/commands/backtest_v2.py tests/test_backtest_v2.py
git commit -m "feat(tactics): backtest walk-forward v2"
```

---

### Task 4: Shadow ledger sobre señales reales

**Files:**
- Create: `apps/tactics/services/shadow.py`
- Create: `apps/tactics/management/commands/shadow_ledger.py`
- Modify: `tests/test_shadow_ledger.py`

- [x] **Step 1: Escribir el test que falla**

```python
@pytest.mark.django_db
def test_create_retro_shadow_uses_next_open() -> None:
    from apps.tactics.services.shadow import create_retro_shadows

    company = Company.objects.create(ticker="SHAD")
    spy = Company.objects.create(ticker="SPY")
    for i in range(30):
        d = date(2026, 9, 1) + timedelta(days=i)
        DailyPrice.objects.create(company=company, trade_date=d, open=10, high=11, low=9, close=10)
        DailyPrice.objects.create(company=spy, trade_date=d, open=100, high=101, low=99, close=100)
    verdict = TribunalVerdict.objects.create(
        company=company, source="evaluate", verdict="BUY", rationale="r", model="m"
    )
    TribunalVerdict.objects.filter(pk=verdict.pk).update(created_at="2026-09-01T12:00:00Z")
    created = create_retro_shadows(start=date(2026, 9, 1), end=date(2026, 9, 30), gate=False)
    assert created == 1
    shadow = ShadowTrade.objects.get()
    assert shadow.entry_date > shadow.signal_date
    assert shadow.entry_price >= 10
```

- [x] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_shadow_ledger.py -q --no-cov`
Expected: FAIL con `ModuleNotFoundError`.

- [x] **Step 3: Implementar**

`create_retro_shadows(start, end, gate=True, limit=None)`:
- Itera `TribunalVerdict` BUY_LEVELS con `created_at.date()` en rango y sin shadow `(verdict, "v2", RETRO)`.
- Si `gate=True`, obtiene `universe_as_of(signal_date)` y evalúa la empresa; si no pasa, guarda razones y continúa.
- Entrada: primera vela con `trade_date > signal_date`; usa `simulate_trade` (equity=None => notional fijo 10.000).
- Crea `ShadowTrade` con `mode=RETRO`, `strategy_version="v2"`, `signal_version=verdict.prompt_version or "v1"`, snapshot y score.
- Devuelve número creado.

`update_shadow(shadow)`:
- Recalcula con `simulate_trade` desde `signal_date` hasta hoy; actualiza salida, P&L, alpha (SPY), MFE/MAE, días.
- `update_open_shadows()` itera OPEN.

`shadow_report()`:
- Agrega cerrados por `mode`, `strategy_version`, `signal_version`; `summarize` de alpha, hit rate, profit factor, n.
- Compara contra baseline v1 (`docs/alpha-first/baseline.md` no se parsea; el informe se escribe a mano).

Comando `shadow_ledger`:
- `--create-retro`, `--update`, `--report`, `--start`, `--end`, `--output`.
- Sin flags: `--update --report`.

- [x] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_shadow_ledger.py -q --no-cov`
Expected: 2 passed.

- [x] **Step 5: Commit**

```bash
git add apps/tactics/services/shadow.py apps/tactics/management/commands/shadow_ledger.py tests/test_shadow_ledger.py
git commit -m "feat(tactics): shadow ledger retro y actualizacion diaria"
```

---

### Task 5: Hook v2 en la generación viva

**Files:**
- Modify: `config/settings/base.py`
- Modify: `apps/tactics/services/blueprint.py:375`
- Test: `tests/test_strategy_v2.py`

- [x] **Step 1: Escribir el test que falla**

```python
@pytest.mark.django_db
@override_settings(TACTICAL_STRATEGY_VERSION="v2", TACTICAL_BUY_PAUSED=False)
def test_v2_gate_blocks_unqualified_signal(monkeypatch) -> None:
    from apps.tactics.services import blueprint as bp

    monkeypatch.setattr(bp, "evaluate_entry_v2", lambda *a, **k: {"passed": False, "reasons": ["score"]})
    assert bp.generate_blueprint(_outcome()) is None
```

- [x] **Step 2: Ejecutar el test y verlo fallar**

Run: `uv run pytest tests/test_strategy_v2.py::test_v2_gate_blocks_unqualified_signal -q --no-cov`
Expected: FAIL porque el flag no existe.

- [x] **Step 3: Implementar**

En `Env`: `tactical_strategy_version: str = "v1"`; en settings: `TACTICAL_STRATEGY_VERSION = env.tactical_strategy_version`.

En `blueprint.py`, tras el guard de congelación:

```python
    if settings.TACTICAL_STRATEGY_VERSION == "v2":
        from apps.tactics.services.strategy_v2 import evaluate_entry_v2

        decision = evaluate_entry_v2(company, as_of=timezone.localdate())
        if not decision["passed"]:
            _abort("gate v2: " + ", ".join(decision["reasons"]), company, {"ticker": ticker})
            return None
```

`evaluate_entry_v2(company, as_of)` devuelve `{"passed", "score", "reasons", "snapshot"}`; usa `universe_as_of` y la fila de la empresa.

- [x] **Step 4: Ejecutar el test y verlo pasar**

Run: `uv run pytest tests/test_strategy_v2.py -q --no-cov`
Expected: 3 passed.

- [x] **Step 5: Commit**

```bash
git add config/settings/base.py apps/tactics/services/blueprint.py tests/test_strategy_v2.py
git commit -m "feat(tactics): hook de gate v2 detras de flag"
```

---

### Task 6: Ejecutar backtest y shadow, escribir informes

**Files:**
- Create: `docs/alpha-first/backtest_v2.json`, `docs/alpha-first/backtest_v2.md`
- Create: `docs/alpha-first/shadow_v2.json`, `docs/alpha-first/shadow_v2.md`

- [x] **Step 1: Tests rápidos**

Run: `uv run pytest tests/test_strategy_v2.py tests/test_backtest_v2.py tests/test_shadow_ledger.py -q --no-cov`
Expected: all passed.

- [x] **Step 2: Backtest**

Run:

```bash
uv run python manage.py backtest_v2 \
  --start 2023-10-01 --end 2026-10-31 \
  --output docs/alpha-first/backtest_v2.json
```

Expected: JSON con `threshold`, `train`, `validation`, `test`; sin excepción. Si tarda >10 min, reducir `--limit 200` y documentarlo.

- [x] **Step 3: Shadow retro**

Run:

```bash
uv run python manage.py shadow_ledger \
  --create-retro --start 2026-08-23 --end 2026-11-13 \
  --output docs/alpha-first/shadow_v2.json
```

Expected: `created > 0`; trades cerrados con `alpha_pct` y benchmark SPY.

- [x] **Step 4: Escribir los dos informes**

`backtest_v2.md`: ventana, umbral elegido, métricas train/valid/test, drawdown, profit factor, n trades, limitaciones (2023 parcial, sector vacío, earnings proxy, sin LLM en el backtest).
`shadow_v2.md`: n señales, aprobadas/rechazadas por motivo, alpha vs SPY, hit rate, profit factor, comparación con baseline v1, límites.

- [x] **Step 5: Commit**

```bash
git add docs/alpha-first/backtest_v2.json docs/alpha-first/backtest_v2.md docs/alpha-first/shadow_v2.json docs/alpha-first/shadow_v2.md
git commit -m "docs(alpha-first): backtest y shadow v2"
```

---

### Task 7: Auditoría completa

**Files:**
- Create: `docs/alpha-first/fase2-auditoria.md`

- [x] **Step 1: Gates de calidad**

Run:

```bash
uv run pytest -q
uv run ruff check .
uv run ty check
```

Expected: suite verde; ruff y ty limpios.

- [x] **Step 2: Verificar no-lookahead y no-órdenes**

Comprobar en código y datos:

- `factor_snapshot_as_of` filtra `filed_date <= as_of`.
- `universe_as_of` solo usa `trade_date <= as_of`.
- `simulate_trade` entra en `date > signal_date`.
- `ShadowTrade` no tiene ruta a `AlpacaService`.
- `TACTICAL_BUY_PAUSED` sigue `true`; no hay órdenes de compra vivas.

- [x] **Step 3: Revisión independiente**

Invocar el subagente `reviewer` con el diff de Fase 2 y pedir:
- bugs de lógica,
- lookahead,
- errores de signo en P&L/alpha,
- riesgos de datos,
- tests ausentes.

- [x] **Step 4: Escribir `fase2-auditoria.md`**

Incluir: alcance, commits, gates, hallazgos del reviewer, limitaciones estadísticas, decisión sobre el gate (no descongelar aún), y próximos pasos.

- [x] **Step 5: Commit**

```bash
git add docs/alpha-first/fase2-auditoria.md
git commit -m "docs(alpha-first): auditoria fase 2"
```

---

## Criterio de salida

- Backtest v2 con train/valid/test y métricas reproducibles.
- Shadow ledger con señales reales, alpha vs SPY y motivos de rechazo.
- Ninguna orden real emitida; `TACTICAL_BUY_PAUSED=true`.
- Auditoría con hallazgos y decisión explícita de no descongelar.
