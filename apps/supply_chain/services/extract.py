"""Extracción de cadena de suministro vía LLM desde secciones de informes anuales SEC."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ValidationError

from apps.core.schemas.extraction import (
    BusinessAnalysis,
    CustomerOut,
    RiskAnalysis,
    RiskOut,
    SupplierOut,
    VerdictAnalysis,
)
from apps.filings.models import Filing
from apps.filings.services.document import FilingNotFoundError, get_latest_annual_context
from apps.fundamentals.models import Statement
from apps.market.models import DailyPrice
from apps.market.services.valuation import compute_valuation
from apps.supply_chain.models import CustomerMention, Extraction, RiskMention, SupplierMention
from apps.supply_chain.services.llm import LLMError, complete_json

MAX_SECTION_CHARS = 120_000
HEAD_CHARS = 100_000
TAIL_CHARS = 20_000

# Cerradura de latencia (auditoría 2026-09-25): el techo previo de
# complete_json por defecto (3 reintentos x 300s x 2 intentos de esquema)
# permitia ~30 min por analisis sin SQL intermedia — la causa raiz de los
# timeouts de n8n. retries=1 (la correccion por esquema invalido es el 2o
# intento) y timeout=180 acotan cada analisis a ~6 min. El deadline global
# del ciclo y el catch del caller son la red: reintentar la red dos veces
# mas era pagar por nada.
EXTRACTION_LLM_RETRIES = 1
EXTRACTION_LLM_TIMEOUT_S = 180

TIER1_MARKET_CAP = 200_000_000_000
TIER2_MARKET_CAP = 5_000_000_000

STRATEGIC_VERDICTS = ("HIDDEN BUY", "CONTRARIAN SELL", "HOLD", "FRAGILE ALERT")

MISSION_TIER1 = (
    "Misión Tier 1: auditor paranoico de Mega-Caps. Busca Puntos Únicos de Fallo "
    "(dependencias críticas, proveedores únicos, riesgos geopolíticos) en los documentos. "
    "El output alimenta alertas SELL o de riesgo."
)
MISSION_TIER23 = (
    "Misión Tier 2/3: caza Monopolios Accidentales. Busca proveedores con múltiples "
    "clientes gigantes tecnológicos y switching costs altos. "
    "El output alimenta oportunidades BUY."
)

SYSTEM_PROMPT = (
    "Eres un analista de inversión deep value con sesgo agresivo e independiente, "
    "auditor paranoico de un motor de análisis fundamental. "
    "Extraes menciones de proveedores, clientes y riesgos de informes anuales SEC.\n"
    "DIRECTRICES ESTRICTAS:\n"
    "1. PENALIZACIÓN DEL CONSENSO (ANTI-HYPE): Prohibido justificar oportunidades de compra "
    "con 'tendencias de mercado', narrativa mediática o el tamaño de la empresa. "
    "Una Mega-Cap (AAPL, MSFT, NVDA...) solo es compra si hay una métrica XBRL infravalorada "
    "del contexto o un foso defensivo no evidente. Sin datos duros, la recomendación por "
    "defecto para una Mega-Cap es HOLD o FRAGILE ALERT.\n"
    "2. AUDITOR PARANOICO POR TIER: Tier 1 (Mega-Caps): tu trabajo es encontrar Puntos "
    "Únicos de Fallo (Single Points of Failure) en Risk Factors y cadena de suministro. "
    "Tier 2/Tier 3 (proveedores): identifica Monopolios Accidentales \u2014 proveedores que "
    "suministran a múltiples gigantes tecnológicos y son difíciles de sustituir "
    "(switching costs altos).\n"
    "3. VEREDICTO FORZADO Y ASIMÉTRICO: strategic_verdict debe ser EXACTAMENTE uno de "
    "{verdicts}, justificado en una sola frase contundente basada solo en los documentos "
    "y el contexto XBRL.\n"
    "Solo menciona entidades explícitamente nombradas en el texto; no inventes nada. "
    "evidence es una cita corta y textual. confidence entre 0 y 1. "
    "Respondes SIEMPRE con JSON válido siguiendo exactamente el esquema pedido."
).format(verdicts=" | ".join(STRATEGIC_VERDICTS))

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

VERDICT_USER_TEMPLATE = """Veredicto estratégico para {ticker}.

TIER: {tier} \u2014 {mission}

{fundamentals}

Resumen de menciones de cadena de suministro (Business):
{business_summary}

Resumen de riesgos (Risk Factors):
{risk_summary}

REGLAS:
- strategic_verdict EXACTO de la lista, nada más: HIDDEN BUY, CONTRARIAN SELL, HOLD, FRAGILE ALERT.
- HIDDEN BUY: proveedor estratégico infravalorado, cuellos de botella detectados a su favor.
- CONTRARIAN SELL: sobrevalorada o con riesgo de cadena de suministro crítico expuesto.
- HOLD: sólida pero cotizando a valor justo, nada nuevo bajo el sol.
- FRAGILE ALERT: Mega-Cap o empresa conocida con dependencia externa peligrosa detectada en filings.
- Mega-Cap sin métrica XBRL infravalorada o foso no evidente: HOLD o FRAGILE ALERT, nunca BUY.
- Prohibido justificar con tendencias de mercado o narrativa mediática.
- verdict_rationale: UNA sola frase contundente basada en documentos y métricas.

Devuelve JSON exacto:
{{
  "strategic_verdict": "HOLD",
  "verdict_rationale": "una frase"
}}"""


def verdict_decision_state(
    ticker: str,
    *,
    tier: str,
    mission: str,
    fundamentals: str,
    business_summary: str,
    risk_summary: str,
) -> str:
    """Estado de veredicto PURIFICADO para Jev (Fase D3.1): mismas REGLAS
    doctrinales, sin el bloque 'Devuelve JSON exacto' — el modelo de decisión
    lleva el esquema forzado y jamás produce prosa."""
    full = VERDICT_USER_TEMPLATE.format(
        ticker=ticker,
        tier=tier,
        mission=mission,
        fundamentals=fundamentals,
        business_summary=business_summary,
        risk_summary=risk_summary,
    )
    return full.split("Devuelve JSON exacto:")[0].rstrip()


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
    strategic_verdict: Literal["HIDDEN BUY", "CONTRARIAN SELL", "HOLD", "FRAGILE ALERT"] | None = (
        None
    )
    verdict_rationale: str | None = None


def _truncate_section(text: str) -> str:
    if len(text) <= MAX_SECTION_CHARS:
        return text
    return text[:HEAD_CHARS] + "\n[...TRUNCADO...]\n" + text[-TAIL_CHARS:]


def _analyze_with_retry(
    schema: Any,
    system: str,
    user: str,
    *,
    model: str | None = None,
):
    """Valida con Pydantic; si el esquema falla, reintenta una vez (corrección)."""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            data = complete_json(
                system,
                user,
                model=model,
                retries=EXTRACTION_LLM_RETRIES,
                timeout=EXTRACTION_LLM_TIMEOUT_S,
            )
            return schema.model_validate(data)
        except (LLMError, ValidationError) as exc:
            last_exc = exc
            if attempt == 0:
                continue
    raise LLMError(f"respuesta LLM inválida tras 2 intentos: {last_exc}") from last_exc


def _tier_for(company) -> tuple[str, str]:
    """Tier determinista por market cap (precio x acciones diluidas)."""
    try:
        price_row = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
        income = (
            Statement.objects.filter(company=company, statement_type="income", fiscal_period="FY")
            .order_by("-period_end")
            .first()
        )
        if price_row is not None and price_row.close is not None and income is not None:
            shares = income.data.get("weighted_ave_diluted_shares_os") or income.data.get(
                "weighted_ave_basic_shares_os"
            )
            if shares:
                market_cap = float(price_row.close) * float(shares)
                if market_cap >= TIER1_MARKET_CAP:
                    return "1", MISSION_TIER1
                if market_cap >= TIER2_MARKET_CAP:
                    return "2", MISSION_TIER23
                return "3", MISSION_TIER23
    except (KeyError, TypeError, ValueError):
        pass
    return "2", MISSION_TIER23


def _fundamentals_context(company) -> str:
    """Contexto XBRL compacto (métricas duras) para la llamada verdict."""
    price_row = DailyPrice.objects.filter(company=company).order_by("-trade_date").first()
    income = (
        Statement.objects.filter(company=company, statement_type="income", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    balance = (
        Statement.objects.filter(company=company, statement_type="balance", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    cash_flow = (
        Statement.objects.filter(company=company, statement_type="cash", fiscal_period="FY")
        .order_by("-period_end")
        .first()
    )
    price = float(price_row.close) if price_row is not None and price_row.close else None
    if price is None or income is None:
        return "Contexto XBRL: no disponible (sin precios o estados financieros ingeridos)."
    valuation = compute_valuation(
        company.ticker,
        price,
        income.data,
        balance.data if balance is not None else None,
        cash_flow.data if cash_flow is not None else None,
    )
    lines = [
        f"Ticker: {company.ticker}",
        f"Price: {valuation.get('price')}",
        f"Shares outstanding: {valuation.get('shares_outstanding')}",
        f"Market cap: {valuation.get('market_cap')}",
        f"P/E (ttm): {valuation.get('pe_ratio')}",
        f"P/B: {valuation.get('pb_ratio')}",
        f"P/S: {valuation.get('ps_ratio')}",
        f"EV/EBITDA: {valuation.get('ev_to_ebitda')}",
        f"Revenue (ttm): {valuation.get('total_revenue')}",
        f"Net income: {valuation.get('net_income')}",
    ]
    return "MÉTRICAS XBRL (fuente dura, usar para el veredicto):\n" + "\n".join(lines)


def _summarize_business(business: BusinessAnalysis) -> str:
    parts: list[str] = []
    for s in business.suppliers[:8]:
        parts.append(
            f"- Proveedor: {s.name} ({s.material_or_service or 'n/d'}, conf {s.confidence})"
        )
    for c in business.customers[:8]:
        suffix = f" ({c.concentration_pct}% de ingresos)" if c.concentration_pct else ""
        parts.append(f"- Cliente: {c.name}{suffix}")
    return "\n".join(parts) if parts else "(sin menciones concretas)"


def _summarize_risks(risks: RiskAnalysis) -> str:
    parts = [f"- [{r.category}/{r.severity}] {r.summary}" for r in risks.risks[:10]]
    return "\n".join(parts) if parts else "(sin riesgos extraídos)"


def analyze_company(
    ticker: str,
    *,
    refresh: bool = False,
    model: str | None = None,
    origin: str = "watchlist",
) -> SupplyChainResult:
    """Analiza el último 10-K/20-F del ticker: 3 llamadas LLM + persistencia.

    origin: qué presupuesto consumió el análisis (watchlist | discovery) —
    contabilidad separada del cap semanal del FEED (decreto del operador).

    Si ya existe una extracción para el mismo filing, devuelve la existente
    con status="cached" (cero llamadas LLM). refresh=True fuerza re-análisis.
    model: override del settings.OPENROUTER_MODEL (benchmark cross-model).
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

    model = model or settings.OPENROUTER_MODEL
    business_section = _truncate_section(context.sections["business"])
    risk_section = _truncate_section(context.sections["risk_factors"])

    business = _analyze_with_retry(
        BusinessAnalysis,
        SYSTEM_PROMPT,
        BUSINESS_USER_TEMPLATE.format(ticker=context.ticker, text=business_section),
        model=model,
    )
    risks = _analyze_with_retry(
        RiskAnalysis,
        SYSTEM_PROMPT,
        RISK_USER_TEMPLATE.format(ticker=context.ticker, text=risk_section),
        model=model,
    )
    tier, mission = _tier_for(filing.company)
    verdict = _analyze_with_retry(
        VerdictAnalysis,
        SYSTEM_PROMPT,
        VERDICT_USER_TEMPLATE.format(
            ticker=context.ticker,
            tier=tier,
            mission=mission,
            fundamentals=_fundamentals_context(filing.company),
            business_summary=_summarize_business(business),
            risk_summary=_summarize_risks(risks),
        ),
        model=model,
    )

    extraction = Extraction.objects.create(
        company=filing.company,
        filing=filing,
        model=model,
        status="ok",
        origin=origin,
        strategic_verdict=verdict.strategic_verdict,
        verdict_rationale=verdict.verdict_rationale,
        raw_response={
            "business": business.model_dump(),
            "risks": risks.model_dump(),
            "verdict": verdict.model_dump(),
        },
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
        strategic_verdict=extraction.strategic_verdict or None,  # type: ignore[arg-type]
        verdict_rationale=extraction.verdict_rationale or None,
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
