"""Fast-track de outcomes (Fase diagnóstico, 2026-10-19): horizontes cortos
(15/30/60/90d) sobre los mismos veredictos, medibles con el precio YA en DB.
El horizonte canónico de 6 meses no se toca."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.filings.models import Company
from apps.market.models import DailyPrice
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome
from apps.supply_chain.services import outcomes as mod


def _company(ticker: str = "FSTK") -> Company:
    return Company.objects.create(ticker=ticker, name=f"{ticker} Corp", sic="3674")


def _verdict(company: Company, verdict: str = "BUY", days_ago: int = 40) -> TribunalVerdict:
    v = TribunalVerdict.objects.create(
        company=company,
        source="evaluate",
        verdict=verdict,
        rationale="r",
        quant_report="q",
        supply_report="s",
        geopolitical_report="g",
        devil_report="d",
        model="m",
    )
    TribunalVerdict.objects.filter(id=v.id).update(
        created_at=timezone.now() - timedelta(days=days_ago)
    )
    v.refresh_from_db()
    return v


def _price_series(company: Company, days_back: int = 45, base: float = 100.0) -> None:
    """Serie OHLC relativa: hoy-N ... hoy, +1%/sesión (fechas RELATIVAS)."""
    today = timezone.now().date()
    rows = []
    for i in range(days_back, -1, -1):
        d = today - timedelta(days=i)
        close = round(base * (1 + 0.01 * (days_back - i)), 4)
        rows.append(
            DailyPrice(
                company=company,
                trade_date=d,
                open=close,
                high=close,
                low=close,
                close=close,
                volume=1000,
            )
        )
    DailyPrice.objects.bulk_create(rows)


def _seed_market(n: int = 3, days_back: int = 45) -> list[Company]:
    """n empresas con precios: benchmark_return exige MIN_BENCHMARK_TICKERS=2."""
    companies = [_company(f"MKT{i}") for i in range(n)]
    for i, c in enumerate(companies):
        _price_series(c, days_back=days_back, base=100.0 + i * 10)
    return companies


@pytest.mark.django_db
def test_outcome_fast_fields_default() -> None:
    outcome = VerdictOutcome.objects.create(verdict=_verdict(_company()))
    assert outcome.fast_status == VerdictOutcome.FastStatus.PENDING
    assert outcome.fast_results == {}
    assert set(VerdictOutcome.FastStatus.values) == {"PENDING", "MATURED", "UNMEASURABLE"}


@pytest.mark.django_db
def test_fast_measure_matures_15d_with_prices() -> None:
    _seed_market()
    company = _company("M15D")
    _price_series(company)
    outcome = VerdictOutcome.objects.create(verdict=_verdict(company, days_ago=20))
    today = timezone.now().date()

    status = mod.measure_fast_track(outcome, today)

    assert status == VerdictOutcome.FastStatus.MATURED
    r15 = outcome.fast_results["15"]
    assert r15["alpha_pct"] is not None
    assert r15["final_price"] > r15["base_price"]
    # el horizonte 30 aún no está vencido (veredicto hace 20 días)
    assert "30" not in outcome.fast_results


@pytest.mark.django_db
def test_fast_measure_matured_without_benchmark() -> None:
    """Universo de 1 empresa: benchmark None (min 2 tickers) — el retorno del
    ticker se mide igual y el outcome MADURA con alpha None."""
    company = _company("SOLO")
    _price_series(company)
    outcome = VerdictOutcome.objects.create(verdict=_verdict(company, days_ago=20))
    status = mod.measure_fast_track(outcome, timezone.now().date())
    assert status == VerdictOutcome.FastStatus.MATURED
    assert outcome.fast_results["15"]["alpha_pct"] is None
    assert outcome.fast_results["15"]["ticker_return_pct"] is not None


@pytest.mark.django_db
def test_fast_measure_pending_without_prices() -> None:
    outcome = VerdictOutcome.objects.create(verdict=_verdict(_company("NOPR"), days_ago=20))
    status = mod.measure_fast_track(outcome, timezone.now().date())
    assert status == VerdictOutcome.FastStatus.PENDING
    assert outcome.fast_results == {}


@pytest.mark.django_db
def test_fast_measure_unmeasurable_when_window_passed() -> None:
    outcome = VerdictOutcome.objects.create(verdict=_verdict(_company("OLD1"), days_ago=120))
    status = mod.measure_fast_track(outcome, timezone.now().date())
    assert status == VerdictOutcome.FastStatus.UNMEASURABLE
    assert all(v.get("unmeasurable") for v in outcome.fast_results.values())


@pytest.mark.django_db
def test_fast_measure_idempotent() -> None:
    _seed_market()
    company = _company("IDEM")
    _price_series(company)
    outcome = VerdictOutcome.objects.create(verdict=_verdict(company, days_ago=40))
    today = timezone.now().date()

    first = mod.measure_fast_track(outcome, today)
    snapshot = {k: dict(v) for k, v in outcome.fast_results.items()}
    second = mod.measure_fast_track(outcome, today)

    assert first == second == VerdictOutcome.FastStatus.MATURED
    assert outcome.fast_results == snapshot  # nada reescrito


@pytest.mark.django_db
def test_fast_measure_benchmark_cache_shared() -> None:
    """El cache de benchmark entre outcomes de una corrida devuelve lo mismo
    para la misma pareja de fechas (menos queries, mismo valor)."""
    _seed_market()
    cache: dict[tuple, float | None] = {}
    company = _company("BMKC")
    _price_series(company)
    outcome = VerdictOutcome.objects.create(verdict=_verdict(company, days_ago=40))
    mod.measure_fast_track(outcome, timezone.now().date(), benchmark_cache=cache)
    assert cache  # el cache se pobló


@pytest.mark.django_db
def test_scorecard_fast_bucket() -> None:
    """build_scorecard añade el bucket `fast` (hit-rate de horizontes cortos)
    sin tocar el canónico de 6m."""
    _seed_market()
    company = _company("SCKT")
    _price_series(company)
    VerdictOutcome.objects.create(verdict=_verdict(company, verdict="BUY", days_ago=40))
    VerdictOutcome.objects.create(verdict=_verdict(_company("SCK2"), verdict="SELL", days_ago=40))
    today = timezone.now().date()
    cache: dict[tuple, float | None] = {}
    for oc in VerdictOutcome.objects.all():
        mod.measure_fast_track(oc, today, benchmark_cache=cache)

    card = mod.build_scorecard()

    assert card["fast"]["n"] >= 1  # al menos SCKT (SCK2 sin precios → inmedible)
    assert 0 <= card["fast"]["hits"] <= card["fast"]["n"]
    assert card["fast"]["hit_rate_pct"] is not None
    assert card["n"] == 0  # el canónico de 6m sigue sin madurar


@pytest.mark.django_db
def test_diagnostico_view_renders(admin_user) -> None:
    """GET /admin/diagnostico/ → 200 con scorecard fast aunque esté vacío."""
    from django.test import Client

    client = Client()
    client.force_login(admin_user)
    response = client.get("/admin/diagnostico/")
    assert response.status_code == 200
    assert b"DIAGN" in response.content  # DIAGNÓSTICO en el título


@pytest.mark.django_db
def test_retro_score_command_idempotent(capsys) -> None:
    """El comando corre dos veces → la MEDICIÓN no se reescribe (idempotente);
    la telemetría es append-only (una fila SystemEvent por corrida)."""
    from django.core.management import call_command

    from apps.core.models import SystemEvent

    _seed_market()
    company = _company("RCMD")
    _price_series(company)
    oc = VerdictOutcome.objects.create(verdict=_verdict(company, days_ago=40))
    VerdictOutcome.objects.create(verdict=_verdict(_company("RCNP"), days_ago=5))

    call_command("retro_score_outcomes", verbosity=0)
    oc.refresh_from_db()
    snapshot = {k: dict(v) for k, v in oc.fast_results.items()}
    call_command("retro_score_outcomes", verbosity=0)

    assert SystemEvent.objects.filter(message__startswith="retro-score").count() == 2
    oc.refresh_from_db()
    assert oc.fast_results == snapshot  # la medición no se reescribe
    out = capsys.readouterr().out
    assert "1 maduras" in out  # RCMD (15/30d); RCNP sigue pendiente
