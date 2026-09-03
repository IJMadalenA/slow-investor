"""Fase N — normalización de escalado de shares en filings históricos.

Causa raíz: openbb-sec devuelve `weighted_ave_diluted/basic_shares_os` en
MILES para filings antiguos (era pre-2012) y en unidades para los recientes.
El guard B abortaba la ingesta COMPLETA por UN periodo de 2010 irrelevante
para el fair value (que usa el FY más reciente).

Guard v2: deducir la verdad por contexto (mediana reciente del propio
ticker), amputar solo el miembro muerto (skip del periodo), raise solo si
no hay referencia válida en absoluto (proveedor sistemáticamente corrupto).
"""

from datetime import date

import pytest

from apps.filings.models import Company
from apps.fundamentals.models import Statement
from apps.fundamentals.services.statements import (
    MIN_PLAUSIBLE_SHARES,
    CorruptStatementError,
    ingest_statements,
)


def _item(period_end: str, **shares) -> dict:
    item = {
        "period_ending": period_end,
        "fiscal_period": "FY",
        "fiscal_year": int(period_end[:4]),
        "reported_currency": "USD",
        "net_income": 38_735_000.0,
        "total_revenue": 7_118_181_000.0,
    }
    item.update(shares)
    return item


def _ingested_data(ticker: str, period_end: str) -> dict:
    row = Statement.objects.get(
        company__ticker=ticker, statement_type="income", period_end=date.fromisoformat(period_end)
    )
    return row.data


# --- N2.1: ofensor x1000 deducible → normaliza y persiste


@pytest.mark.django_db
def test_old_filing_shares_in_thousands_normalized() -> None:
    """COHR real: 2010 en miles (61504), recientes en unidades → x1000."""
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=61504),
        _item("2024-06-30", weighted_ave_diluted_shares_os=151_642_000),
        _item("2025-06-30", weighted_ave_diluted_shares_os=154_755_000),
    ]
    created, _ = ingest_statements("COHRN", "income", fetcher=lambda: items)
    assert created == 3
    data = _ingested_data("COHRN", "2010-06-30")
    assert data["weighted_ave_diluted_shares_os"] == pytest.approx(61_504_000.0)


# --- N2.2: ofensor x1e6 → normaliza por el factor correcto


@pytest.mark.django_db
def test_old_filing_shares_in_millions_normalized() -> None:
    """x1000 queda <100k (no plausible) → escala por x1e6."""
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=91.5),
        _item("2024-06-30", weighted_ave_diluted_shares_os=153_000_000),
    ]
    created, _ = ingest_statements("MILLN", "income", fetcher=lambda: items)
    assert created == 2
    data = _ingested_data("MILLN", "2010-06-30")
    assert data["weighted_ave_diluted_shares_os"] == pytest.approx(91_500_000.0)


# --- N2.3: todos ofensores sin referencia → doctrina B intacta (raise)


@pytest.mark.django_db
def test_all_offenders_without_reference_raises() -> None:
    """Proveedor sistemáticamente corrupto: sin NINGÚN valor plausible no hay
    desambiguación posible → el guard B original se mantiene (raise)."""
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=61504),
        _item("2011-06-30", weighted_ave_diluted_shares_os=60112),
    ]
    with pytest.raises(CorruptStatementError):
        ingest_statements("CORRN", "income", fetcher=lambda: items)
    assert not Statement.objects.filter(company__ticker="CORRN").exists()


# --- N2.4: factor deducido fuera de tolerancia → skip del periodo, el resto persiste


@pytest.mark.django_db
def test_non_deducible_offender_is_skipped_not_fatal() -> None:
    """Referencia 91M; ofensor 17.6k: x1000=17.6M (ratio 5.2, dentro de
    [0.1, 10]) → normaliza. Para probar SKIP usamos un ofensor cuyo único
    factor posible cae fuera de tolerancia: ref=153M, ofensor 0.1 →
    x1000=100 (implausible), x1e6=100M (ratio 1.53 — deducible en realidad)…
    el caso skip genuino: referencia con buyback extremo (ratio >10)."""
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=61504),
        _item("2024-06-30", weighted_ave_diluted_shares_os=1_530_000_000),  # 10x la ref
        _item("2025-06-30", weighted_ave_diluted_shares_os=1_500_000_000),
    ]
    # ref ≈ 1.515e9 → ofensor x1000 = 61.5M → ratio 24.6 (fuera) → x1e6 = 61.5e9
    # ratio 0.0004 (fuera) → SKIP del 2010, los otros dos persisten
    created, _ = ingest_statements("SKIPN", "income", fetcher=lambda: items)
    assert created == 2
    assert not Statement.objects.filter(
        company__ticker="SKIPN", period_end=date(2010, 6, 30)
    ).exists()
    assert Statement.objects.filter(company__ticker="SKIPN", period_end=date(2025, 6, 30)).exists()


# --- N2.5: ambos campos (diluted + basic) normalizados


@pytest.mark.django_db
def test_both_share_fields_normalized() -> None:
    items = [
        _item(
            "2010-06-30",
            weighted_ave_diluted_shares_os=61504,
            weighted_ave_basic_shares_os=60112,
        ),
        _item("2024-06-30", weighted_ave_diluted_shares_os=151_642_000),
    ]
    ingest_statements("BOTHN", "income", fetcher=lambda: items)
    data = _ingested_data("BOTHN", "2010-06-30")
    assert data["weighted_ave_diluted_shares_os"] == pytest.approx(61_504_000.0)
    assert data["weighted_ave_basic_shares_os"] == pytest.approx(60_112_000.0)


# --- N2.6: re-run idempotente (no re-normaliza, no duplica)


@pytest.mark.django_db
def test_rerun_is_idempotent() -> None:
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=61504),
        _item("2024-06-30", weighted_ave_diluted_shares_os=151_642_000),
    ]
    ingest_statements("IDEMN", "income", fetcher=lambda: items)
    created, existing = ingest_statements("IDEMN", "income", fetcher=lambda: items)
    assert created == 0
    assert existing == 2
    data = _ingested_data("IDEMN", "2010-06-30")
    assert data["weighted_ave_diluted_shares_os"] == pytest.approx(61_504_000.0)


# --- N2.7: ofensor sin referencia pero con item persistible → skip, no raise


@pytest.mark.django_db
def test_offender_without_reference_skips_when_others_persistable() -> None:
    """Item ofensor + item sin shares: no hay referencia numérica → el
    ofensor se amputa (skip), el resto persiste. El raise es solo para
    NADA persistible."""
    items = [
        _item("2010-06-30", weighted_ave_diluted_shares_os=61504),
        _item("2024-06-30"),  # sin campos de shares
    ]
    created, _ = ingest_statements("NOREF", "income", fetcher=lambda: items)
    assert created == 1  # el de 2024 persiste
    assert not Statement.objects.filter(
        company__ticker="NOREF", period_end=date(2010, 6, 30)
    ).exists()


# --- N2.8: sanity del guard original (plausibles sin cambios)


@pytest.mark.django_db
def test_plausible_items_untouched() -> None:
    items = [
        _item("2024-06-30", weighted_ave_diluted_shares_os=151_642_000),
        _item("2025-06-30", weighted_ave_diluted_shares_os=154_755_000),
    ]
    ingest_statements("OKAYN", "income", fetcher=lambda: items)
    assert Statement.objects.filter(company__ticker="OKAYN").count() == 2
    assert MIN_PLAUSIBLE_SHARES == 100_000  # doctrina B sin cambios
    assert Company.objects.filter(ticker="OKAYN").exists()


# --- N2.9: reparación de filas heredadas corruptas (excepción a B-2)


@pytest.mark.django_db
def test_corrupt_inherited_row_repaired_by_reingestion() -> None:
    """Fila pre-guard con shares en miles + re-ingesta normalizable → la fila
    se repara. La congelación B-2 protege historia legítima, no basura."""
    from apps.fundamentals.services.statements import Statement as St

    company = Company.objects.create(ticker="HERIT", exchange="NASDAQ")
    # fila heredada corrupta (creada por ingesta pre-guard)
    St.objects.create(
        company=company,
        period_end=date(2011, 12, 31),
        statement_type="income",
        fiscal_period="FY",
        data={"period_ending": "2011-12-31", "weighted_ave_diluted_shares_os": 46425},
    )
    items = [
        _item("2011-12-31", weighted_ave_diluted_shares_os=46425),
        _item("2024-12-31", weighted_ave_diluted_shares_os=59_900_000),
    ]
    created, _ = ingest_statements("HERIT", "income", fetcher=lambda: items)
    data = _ingested_data("HERIT", "2011-12-31")
    assert data["weighted_ave_diluted_shares_os"] == pytest.approx(46_425_000.0)
    assert _ingested_data("HERIT", "2024-12-31")["weighted_ave_diluted_shares_os"] == pytest.approx(
        59_900_000.0
    )
    # la reparación cuenta como alta informativa
    assert created >= 1


@pytest.mark.django_db
def test_healthy_existing_row_freeze_preserved() -> None:
    """Congelación B-2 intacta: fila legítima no se toca aunque el fetch
    traiga un restatement distinto."""
    company = Company.objects.create(ticker="FROZN", exchange="NASDAQ")
    legit = {
        "period_ending": "2024-12-31",
        "weighted_ave_diluted_shares_os": 59_900_000,
        "net_income": 100.0,
    }
    Statement.objects.create(
        company=company,
        period_end=date(2024, 12, 31),
        statement_type="income",
        fiscal_period="FY",
        data=legit,
    )
    items = [
        _item(
            "2024-12-31",
            weighted_ave_diluted_shares_os=59_900_000,
            net_income=999.0,  # restatement hipotético
        )
    ]
    ingest_statements("FROZN", "income", fetcher=lambda: items)
    assert _ingested_data("FROZN", "2024-12-31")["net_income"] == 100.0  # congelada
