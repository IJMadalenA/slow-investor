"""Baseline de alpha contra SPY a 63 sesiones."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.market.services.sessions import signal_session
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.alpha import (
    price_on_date,
    sessions_after,
    spy_return_exact,
    summarize,
)
from apps.supply_chain.services.tribunal import BUY_LEVELS


class Command(BaseCommand):
    help = "Calcula alpha vs SPY a 63 sesiones para el baseline."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--output", default="docs/alpha-first/baseline.json")
        parser.add_argument("--horizon", type=int, default=63)

    def handle(self, *args, **options) -> None:
        horizon = options["horizon"]
        rows: list[float] = []
        by_level: dict[str, list[float]] = defaultdict(list)
        by_month: dict[str, list[float]] = defaultdict(list)

        verdicts = (
            TribunalVerdict.objects.filter(verdict__in=BUY_LEVELS)
            .exclude(source__startswith="experiment:")
            .select_related("company")
            .order_by("created_at")
        )
        for verdict in verdicts.iterator():
            vdate = signal_session(verdict.created_at)
            end = sessions_after(vdate, horizon)
            if end is None:
                continue
            base = price_on_date(verdict.company.ticker, vdate, allow_future=False)
            final = price_on_date(verdict.company.ticker, end)
            if base is None or final is None or base[1] <= 0:
                continue
            base_date, base_price = base
            final_date, final_price = final
            spy = spy_return_exact(base_date, final_date)
            if spy is None:
                continue
            ticker_ret = (final_price / base_price - 1) * 100
            alpha = ticker_ret - spy * 100
            rows.append(alpha)
            by_level[verdict.verdict].append(alpha)
            by_month[vdate.strftime("%Y-%m")].append(alpha)

        payload = {
            "generated_at": timezone.now().isoformat(),
            "benchmark": "SPY",
            "horizon_sessions": horizon,
            "buy": summarize(rows),
            "by_level": {k: summarize(v) for k, v in sorted(by_level.items())},
            "by_month": {k: summarize(v) for k, v in sorted(by_month.items())},
        }
        output = Path(options["output"])
        if not output.is_absolute():
            output = Path(settings.BASE_DIR) / output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        self.stdout.write(json.dumps(payload, ensure_ascii=False))
