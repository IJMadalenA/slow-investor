"""Extracción de cadena de suministro vía LLM desde secciones de informes anuales SEC."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from apps.filings.models import Filing
from apps.filings.services.document import FilingNotFoundError, get_latest_annual_context
from apps.supply_chain.models import CustomerMention, Extraction, RiskMention, SupplierMention
from apps.supply_chain.services.llm import LLMError, complete_json

MAX_SECTION_CHARS = 120_000
HEAD_CHARS = 100_000
TAIL_CHARS = 20_000

SYSTEM_PROMPT = (
    "Eres un analista de cadena de suministro para inversión deep value. "
    "Extraes menciones de proveedores, clientes y riesgos de informes anuales SEC. "
    "Respondes SIEMPRE con JSON válido siguiendo exactamente el esquema pedido. "
    "Solo menciona entidades explícitamente nombradas en el texto; no inventes nada. "
    "El campo evidence debe ser una cita corta y textual del documento. "
    "confidence es un número entre 0 y 1 sobre la certeza de que la mención es real."
)

BUSINESS_USER_TEMPLATE = """Sección "Business" del informe anual de {ticker}. \
Extrae la cadena de suministro: proveedores relevantes y clientes con dependencia de ingresos.

REGLAS ESTRICTAS:
- "name" debe ser un nombre propio real (empresa, persona o instalación concreta).
- Nunca uses descripciones genéricas como "multiple sources", "unnamed suppliers" o similares.
- Si el texto no nombra ninguna entidad concreta, devuelve una lista vacía.

Devuelve JSON con esta forma exacta:
{{
  "suppliers": [
    {{
      "name": "nombre del proveedor",
      "material_or_service": "qué suministra",
      "evidence": "cita textual corta",
      "confidence": 0.9
    }}
  ],
  "customers": [
    {{
      "name": "nombre del cliente",
      "concentration_pct": 12.5,
      "evidence": "cita textual corta",
      "confidence": 0.9
    }}
  ]
}}
concentration_pct es el porcentaje de ingresos concentrado en ese cliente (null si no se menciona).

TEXTO:
{text}"""

RISK_USER_TEMPLATE = """Sección "Risk Factors" del informe anual de {ticker}. \
Extrae riesgos de cadena de suministro y de concentración de negocio.

Devuelve JSON con esta forma exacta:
{{
  "risks": [
    {{
      "category": "supply_chain",
      "summary": "resumen del riesgo en una frase",
      "severity": "high",
      "evidence": "cita textual corta"
    }}
  ]
}}
category solo puede ser: geopolitical, supply_chain, concentration, regulatory, other.
severity solo puede ser: low, medium, high.

TEXTO:
{text}"""


class SupplierOut(BaseModel):
    name: str = Field(min_length=1)
    material_or_service: str = ""
    evidence: str = ""
    confidence: float = Field(ge=0, le=1)


class CustomerOut(BaseModel):
    name: str = Field(min_length=1)
    concentration_pct: float | None = None
    evidence: str = ""
    confidence: float = Field(ge=0, le=1)


class RiskOut(BaseModel):
    category: Literal["geopolitical", "supply_chain", "concentration", "regulatory", "other"]
    summary: str = Field(min_length=1)
    severity: Literal["low", "medium", "high"] = "medium"
    evidence: str = ""


class BusinessAnalysis(BaseModel):
    suppliers: list[SupplierOut] = []
    customers: list[CustomerOut] = []


class RiskAnalysis(BaseModel):
    risks: list[RiskOut] = []


class SupplyChainResult(BaseModel):
    ticker: str
    filing_accession: str
    form_type: str
    filing_date: str
    model: str
    status: str
    suppliers: list[SupplierOut]
    customers: list[CustomerOut]
    risks: list[RiskOut]


def _truncate_section(text: str) -> str:
    if len(text) <= MAX_SECTION_CHARS:
        return text
    return text[:HEAD_CHARS] + "\n[...TRUNCADO...]\n" + text[-TAIL_CHARS:]


def _analyze_with_retry(schema: type[BusinessAnalysis | RiskAnalysis], system: str, user: str):
    """Valida con Pydantic; si el esquema falla, reintenta una vez (corrección)."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            data = complete_json(system, user)
            return schema.model_validate(data)
        except (LLMError, ValidationError) as exc:
            last_exc = exc
            if attempt == 0:
                continue
    raise LLMError(f"respuesta LLM inválida tras 2 intentos: {last_exc}") from last_exc


def analyze_company(ticker: str, *, refresh: bool = False) -> SupplyChainResult:
    """Analiza el último 10-K/20-F del ticker: 2 llamadas LLM + persistencia.

    Si ya existe una extracción para el mismo filing, devuelve la existente
    con status="cached" (cero llamadas LLM). refresh=True fuerza re-análisis.
    """
    context = get_latest_annual_context(ticker)
    filing = Filing.objects.filter(
        company__ticker=context.ticker, accession_number=context.accession_number
    ).first()
    if filing is None:
        raise FilingNotFoundError(ticker)
    if not refresh:
        cached = (
            Extraction.objects.filter(company=filing.company, filing=filing)
            .order_by("-created_at")
            .first()
        )
        if cached is not None:
            result = _to_result(cached)
            result.status = "cached"
            return result
    from django.conf import settings

    model = settings.OPENROUTER_MODEL
    business_section = _truncate_section(context.sections["business"])
    risk_section = _truncate_section(context.sections["risk_factors"])

    business = _analyze_with_retry(
        BusinessAnalysis,
        SYSTEM_PROMPT,
        BUSINESS_USER_TEMPLATE.format(ticker=context.ticker, text=business_section),
    )
    risks = _analyze_with_retry(
        RiskAnalysis,
        SYSTEM_PROMPT,
        RISK_USER_TEMPLATE.format(ticker=context.ticker, text=risk_section),
    )

    extraction = Extraction.objects.create(
        company=filing.company,
        filing=filing,
        model=model,
        status="ok",
        raw_response={"business": business.model_dump(), "risks": risks.model_dump()},
    )
    for supplier in business.suppliers:
        SupplierMention.objects.create(
            extraction=extraction,
            name=supplier.name[:255],
            material_or_service=supplier.material_or_service[:255],
            evidence=supplier.evidence,
            confidence=supplier.confidence,
        )
    for customer in business.customers:
        CustomerMention.objects.create(
            extraction=extraction,
            name=customer.name[:255],
            concentration_pct=customer.concentration_pct,
            evidence=customer.evidence,
            confidence=customer.confidence,
        )
    for risk in risks.risks:
        RiskMention.objects.create(
            extraction=extraction,
            category=risk.category,
            summary=risk.summary,
            severity=risk.severity,
            evidence=risk.evidence,
        )
    return _to_result(extraction)


def latest_result(ticker: str) -> SupplyChainResult:
    extraction = (
        Extraction.objects.filter(company__ticker=ticker.upper()).order_by("-created_at").first()
    )
    if extraction is None:
        raise FilingNotFoundError(ticker)
    return _to_result(extraction)


def _to_result(extraction: Extraction) -> SupplyChainResult:
    return SupplyChainResult(
        ticker=extraction.company.ticker,
        filing_accession=extraction.filing.accession_number,
        form_type=extraction.filing.form_type,
        filing_date=extraction.filing.filing_date.isoformat()
        if extraction.filing.filing_date
        else "",
        model=extraction.model,
        status=extraction.status,
        suppliers=[
            SupplierOut(
                name=m.name,
                material_or_service=m.material_or_service,
                evidence=m.evidence,
                confidence=m.confidence,
            )
            for m in SupplierMention.objects.filter(extraction=extraction)
        ],
        customers=[
            CustomerOut(
                name=m.name,
                concentration_pct=m.concentration_pct,
                evidence=m.evidence,
                confidence=m.confidence,
            )
            for m in CustomerMention.objects.filter(extraction=extraction)
        ],
        risks=[
            RiskOut(
                category=m.category,  # type: ignore[arg-type]
                summary=m.summary,
                severity=m.severity,  # type: ignore[arg-type]
                evidence=m.evidence,
            )
            for m in RiskMention.objects.filter(extraction=extraction)
        ],
    )
