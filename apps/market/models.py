from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedUUIDModel
from apps.filings.models import Company


class DailyPrice(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="daily_prices")
    trade_date = models.DateField()
    open = models.FloatField(null=True, blank=True)
    high = models.FloatField(null=True, blank=True)
    low = models.FloatField(null=True, blank=True)
    close = models.FloatField(null=True, blank=True)
    volume = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-trade_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "trade_date"], name="uniq_price_company_date"
            )
        ]
        indexes = [
            models.Index(fields=["company", "trade_date"]),
            # benchmark_return equal-weight filtra por fecha SIN company: sin
            # este índice cada pareja (base, final) es un seq scan de ~1M filas
            # (auditoría 2026-10-19: el backfill tardaba 10-60 min).
            models.Index(fields=["trade_date"]),
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.trade_date}"


class DividendPayment(TimeStampedUUIDModel):
    """Pago de dividendo por fecha ex-dividendo (Fase 45: columna vertebral).

    Amount per-share split-adjusted (convención del proveedor). Idempotente
    por (company, ex_date), igual que DailyPrice.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="dividends")
    ex_date = models.DateField()
    amount = models.FloatField()

    class Meta:
        ordering = ["-ex_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "ex_date"], name="uniq_dividend_company_exdate"
            )
        ]
        indexes = [models.Index(fields=["company", "-ex_date"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.ex_date} {self.amount}"


class SweepSurvivor(TimeStampedUUIDModel):
    """Superviviente del firewall en una barrida (F42/F47): joya consultable.

    Persiste lo que antes vivía solo en JSONL efímero. Unique
    (company, swept_at): re-barridas del mismo día actualizan, no duplican.
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="sweep_survivors")
    swept_at = models.DateField()
    fcf_yield = models.FloatField(null=True, blank=True)
    debt_to_equity = models.FloatField(null=True, blank=True)
    revenue_growth = models.FloatField(null=True, blank=True)
    gross_margin = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-swept_at", "-fcf_yield"]
        constraints = [
            models.UniqueConstraint(fields=["company", "swept_at"], name="uniq_sweep_company_day")
        ]
        indexes = [models.Index(fields=["-swept_at"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.swept_at} FCF={self.fcf_yield}"


class KronosForecast(TimeStampedUUIDModel):
    """Forecast de Kronos en shadow mode (auditoría 2026-10-19).

    Telemetría pura: el modelo predice velas OHLCV futuras; el web persiste
    la predicción y la auto-evalúa contra el precio real cuando madura.
    JAMÁS emite órdenes — el pase a timing requiere precisión direccional
    validada (>55% a 10d, >50% a 20d) sobre backtest + shadow.

    paths: lista de trayectorias de close (una por muestra). p_up_h = fracción
    de paths con close(h) > último close real. realized_h = retorno real
    medido cuando el horizonte madura (evaluated_at marca la corrida).
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="kronos_forecasts")
    schema_version = models.PositiveSmallIntegerField(default=2)
    model = models.CharField(max_length=64)
    # Columna vertebral de la evaluación (auditoría 2026-10-19): la fecha y el
    # close REALES con los que se calculó p_up. Evaluar contra created_at.date()
    # - 1 fallaba en lunes/festivos y mezclaba bases distintas a las usadas.
    forecast_date = models.DateField(db_index=True, default=timezone.localdate)
    base_date = models.DateField(null=True, blank=True)
    base_close = models.FloatField(null=True, blank=True)
    pred_len = models.PositiveSmallIntegerField(default=20)
    lookback = models.PositiveSmallIntegerField(default=400)
    generated_for = models.CharField(max_length=16)  # watchlist|position|resting
    paths = models.JSONField(default=list)
    p_up_5d = models.FloatField(null=True, blank=True)
    p_up_10d = models.FloatField(null=True, blank=True)
    p_up_20d = models.FloatField(null=True, blank=True)
    expected_close_20d = models.FloatField(null=True, blank=True)
    realized_5d = models.FloatField(null=True, blank=True)
    realized_10d = models.FloatField(null=True, blank=True)
    realized_20d = models.FloatField(null=True, blank=True)
    evaluated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "-created_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "forecast_date", "model"],
                name="uniq_kronos_company_day_model",
            )
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} p_up10={self.p_up_10d} ({self.model})"


class MarketSeries(TimeStampedUUIDModel):
    """Serie macro de mercado (H5): índices y ETFs que no se operan.

    Aislada de `DailyPrice` a propósito: esa tabla pertenece a las empresas
    operables y alimenta el benchmark y el calendario de ingesta. Mezclar
    ^VIX o SPY ahí contaminaría el universo y el scoring del Tribunal.
    """

    symbol = models.CharField(max_length=16)
    source = models.CharField(max_length=32, default="yfinance")
    trade_date = models.DateField()
    close = models.FloatField()

    class Meta:
        ordering = ["-trade_date"]
        indexes = [models.Index(fields=["symbol", "-trade_date"])]
        constraints = [
            models.UniqueConstraint(
                fields=["symbol", "trade_date"], name="uniq_market_series_symbol_date"
            )
        ]

    def __str__(self) -> str:
        return f"{self.symbol} {self.trade_date} {self.close}"
