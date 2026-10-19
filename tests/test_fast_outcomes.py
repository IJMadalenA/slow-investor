"""Fast-track de outcomes (Fase diagnóstico, 2026-10-19): horizontes cortos
(15/30/60/90d) sobre los mismos veredictos, medibles con el precio YA en DB.
El horizonte canónico de 6 meses no se toca."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone

from apps.filings.models import Company
from apps.supply_chain.models import TribunalVerdict, VerdictOutcome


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


@pytest.mark.django_db
def test_outcome_fast_fields_default() -> None:
    outcome = VerdictOutcome.objects.create(verdict=_verdict(_company()))
    assert outcome.fast_status == VerdictOutcome.FastStatus.PENDING
    assert outcome.fast_results == {}
    assert set(VerdictOutcome.FastStatus.values) == {"PENDING", "MATURED", "UNMEASURABLE"}
