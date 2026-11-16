from datetime import date

import pytest

from apps.filings.models import Company
from apps.market.models import EarningsEvent
from apps.market.services.earnings import earnings_blackout


@pytest.mark.django_db
def test_blackout_uses_earnings_event():
    company = Company.objects.create(ticker="EARN")
    EarningsEvent.objects.create(company=company, report_date=date(2026, 11, 5), source="test")
    assert earnings_blackout(company, date(2026, 11, 7)) is True
    assert earnings_blackout(company, date(2026, 11, 20)) is False
