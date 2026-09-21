"""Perfiles de ballenas (F56): superinversores, políticos e insiders.

Tres fuentes de dinero con credenciales, todas sobre disclosures PÚBLICOS:
- Superinversores: 13F-HR trimestral (EDGAR, retraso 45d, solo largos).
- Políticos: STOCK Act vía Capitol Trades (F56.c).
- Insiders: Form 4 ya ingestado (F34/F56.a) + cluster service (56.d).

Caveat honesto documentado: 13F es señal de CORROBORACIÓN (lenta), no trigger.
"""

from __future__ import annotations

from django.core.validators import RegexValidator
from django.db import models


class WatchedFiler(models.Model):
    """Una entidad vigilada: institución 13F o político del STOCK Act."""

    KIND_SUPERINVESTOR = "superinvestor"
    KIND_POLITICIAN = "politician"

    cik = models.CharField(
        max_length=10,
        validators=[RegexValidator(r"^\d{1,10}$", "CIK numérico")],
        # F56.c: los políticos NO tienen CIK — cik=NULL para ellos.
        help_text="CIK EDGAR sin relleno, normalizado a 10 en save(). NULL si no aplica.",
        null=True,
        blank=True,
    )
    external_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        help_text="ID externo del proveedor (ej. politicianId de Capitol Trades)",
    )
    party = models.CharField(max_length=8, blank=True, default="")
    chamber = models.CharField(max_length=12, blank=True, default="")
    state = models.CharField(max_length=2, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    name = models.CharField(max_length=160)
    kind = models.CharField(
        max_length=16,
        choices=[(KIND_SUPERINVESTOR, "superinvestor"), (KIND_POLITICIAN, "politician")],
        default=KIND_SUPERINVESTOR,
    )
    active = models.BooleanField(default=True)
    # Radar de políticos enfocados (Fase 1): los filers cuyo flujo el
    # operador quiere en Telegram al instante — sin tocar el roster general.
    focus = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["kind", "cik"], name="uniq_filer_kind_cik"),
        ]

    def save(self, *args, **kwargs):
        if self.cik:
            self.cik = str(self.cik).strip().zfill(10)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.name} ({self.kind})"


class Filer13FHolding(models.Model):
    """Una posición de un 13F-HR: snapshot de shares/value por trimestre.

    value_usd ya está en USD (EDGAR declara miles; el parser multiplica x1000).
    issuer_ticker es null en v1: el XML del 13F no trae ticker (solo nombre y
    CUSIP); la resolución ticker↔CUSIP es trabajo de 56.d.
    """

    filer = models.ForeignKey(WatchedFiler, on_delete=models.CASCADE, related_name="holdings_13f")
    quarter = models.CharField(max_length=6)  # "2026Q2"
    issuer_name = models.CharField(max_length=200)
    cusip = models.CharField(max_length=12)
    issuer_ticker = models.CharField(max_length=8, blank=True, default="")
    shares = models.BigIntegerField()
    value_usd = models.BigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["filer", "quarter", "issuer_name", "cusip"],
                name="uniq_13f_holding",
            ),
        ]
        ordering = ["-quarter", "-value_usd"]

    def __str__(self) -> str:
        return f"{self.filer.name} {self.quarter} {self.issuer_name}"


class FilerTransaction(models.Model):
    """Transacción reportada por un político (STOCK Act, F56.c).

    amount_range es el tramo legal textual ("$1,001 - $15,000") — el STOCK Act
    declara rangos, no cifras exactas. transaction_id: el txId de Capitol
    Trades, o un SHA-1 determinista de la transacción si el proveedor no trae
    id estable (fallback 56.c). raw_ref conserva el payload crudo para
    depurar drifts del schema del proveedor.
    """

    filer = models.ForeignKey(WatchedFiler, on_delete=models.CASCADE, related_name="transactions")
    ticker = models.CharField(max_length=12, db_index=True)
    company_name = models.CharField(max_length=200)
    side = models.CharField(max_length=8, choices=[("BUY", "BUY"), ("SELL", "SELL")])
    tx_date = models.DateField()
    filing_date = models.DateField()
    amount_range = models.CharField(max_length=64)
    transaction_id = models.CharField(max_length=64, unique=True)
    raw_ref = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-tx_date"]

    def __str__(self) -> str:
        return f"{self.filer.name} {self.side} {self.ticker} {self.tx_date}"
