"""Modelos de filings SEC.

Idempotencia garantizada por unique constraints a nivel DB:
re-ingestar nunca duplica filas.
"""

from django.db import models

from apps.core.models import TimeStampedUUIDModel


class Company(TimeStampedUUIDModel):
    ticker = models.CharField(max_length=16, unique=True)
    cik = models.CharField(max_length=10, blank=True, default="")
    name = models.CharField(max_length=255, blank=True, default="")
    sic = models.CharField(max_length=10, blank=True, default="")
    sector = models.CharField(max_length=64, blank=True, default="")
    exchange = models.CharField(max_length=16, blank=True, default="")

    def __str__(self) -> str:
        return self.ticker


class Filing(TimeStampedUUIDModel):
    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="filings")
    accession_number = models.CharField(max_length=32)
    form_type = models.CharField(max_length=16)
    filing_date = models.DateField(null=True, blank=True)
    period_of_report = models.DateField(null=True, blank=True)
    primary_document = models.CharField(max_length=255, blank=True, default="")
    source_url = models.URLField(max_length=500, blank=True, default="")
    raw_payload = models.JSONField(default=dict)

    class Meta:
        ordering = ["-filing_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "accession_number", "form_type"],
                name="uniq_filing_company_acc_form",
            )
        ]
        indexes = [models.Index(fields=["company", "filing_date"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.form_type} {self.accession_number}"


class FilingDocument(TimeStampedUUIDModel):
    """Texto completo del documento primario de un filing (sanitizado).

    La DB es el caché: se fetcha una vez por filing.
    """

    filing = models.OneToOneField(Filing, on_delete=models.CASCADE, related_name="document")
    document_type = models.CharField(max_length=16)
    full_text = models.TextField(blank=True, default="")

    def __str__(self) -> str:
        return f"{self.filing.company.ticker} {self.document_type} document"


class Filing10K(TimeStampedUUIDModel):
    """Items 1/1A/3/7 del último 10-K, extraídos del documento sanitizado (F31).

    F31 Deep NLP: dependencias de clientes (Item 1), riesgos (Item 1A),
    cisnes negros legales (Item 3) y visión directiva (Item 7 MD&A).
    Upsert idempotente por (company, accession_number).
    """

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="tenk_extracts")
    accession_number = models.CharField(max_length=32)
    filing_date = models.DateField(null=True, blank=True)
    item_1_text = models.TextField(blank=True, default="")
    item_1a_text = models.TextField(blank=True, default="")
    item_3_legal = models.TextField(blank=True, default="")
    item_7_mda = models.TextField(blank=True, default="")
    # Caché de la extracción estructural (F31.4): RiskExtraction serializada.
    # Poblada por analyze_10k/fetch_10k; evita quemar ciclos de GPU/LLM
    # re-analizando el mismo 10-K en evaluate/tribunal.
    dependencies_json = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-filing_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "accession_number"],
                name="uniq_tenk_company_accession",
            )
        ]

    def __str__(self) -> str:
        return f"{self.company.ticker} 10-K {self.accession_number}"


class IngestionBlock(TimeStampedUUIDModel):
    """Defecto estructural de ingesta (Fase 37.2): entidad no evaluable.

    SEC_VACIO / VALIDATION_FAILED / NOT_FOUND son permanentes (fondos, SPACs,
    IFRS, ETFs): reintentar es quemar red contra lo que nunca tendrá datos.
    Un ticker bloqueado hace short-circuit en ensure_data sin tocar red.
    Fallos transitorios (rate-limit, timeouts) NUNCA se bloquean.
    """

    ticker = models.CharField(max_length=16, unique=True)
    reason = models.CharField(max_length=32)
    detail = models.TextField(blank=True)

    def __str__(self) -> str:
        return f"{self.ticker}: {self.reason}"


class InsiderTransaction(TimeStampedUUIDModel):
    """Compra open-market de un insider (Fase 44: convicción interna).

    Solo Transaction Code 'P' con precio > 0: la única compra con dinero
    propio a precio de mercado. Grants ('A'), ejercicios ('M'), ventas (S)
    y retenciones fiscales (F) quedan fuera por diseño.
    Idempotente por (accession_number, row_index).
    """

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="insider_transactions"
    )
    accession_number = models.CharField(max_length=32)
    row_index = models.PositiveSmallIntegerField()
    transaction_date = models.DateField(null=True, blank=True)
    filing_date = models.DateField(null=True, blank=True)
    reporter_name = models.CharField(max_length=255)
    reporter_role = models.CharField(max_length=255, blank=True, default="")
    is_director = models.BooleanField(default=False)
    is_officer = models.BooleanField(default=False)
    is_ten_pct = models.BooleanField(default=False)
    security_title = models.CharField(max_length=128, blank=True, default="")
    shares = models.FloatField(null=True, blank=True)
    price_per_share = models.FloatField(null=True, blank=True)
    total_value = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ["-transaction_date", "-filing_date"]
        constraints = [
            models.UniqueConstraint(
                fields=["accession_number", "row_index"],
                name="uniq_insider_accession_row",
            )
        ]
        indexes = [models.Index(fields=["company", "-transaction_date"])]

    def __str__(self) -> str:
        return f"{self.company.ticker} {self.reporter_name} P {self.shares}@{self.price_per_share}"
