"""Perfiles de evaluación sectoriales (taxonomía GICS con fallback SIC).

Cada perfil aporta contexto al Agente Cuantitativo (qué métricas pesan)
y restricciones dogmáticas al CIO (qué veredictos no puede emitir).
"""

from __future__ import annotations

from typing import Any

from apps.fundamentals.services.scoring import is_financial_sic

# Claves GICS reales (FMP 'sector') + alias de fallback.
SECTOR_PROFILES: dict[str, dict[str, str]] = {
    "financial_services": {
        "label": "FINANCIERO/SEGUROS",
        "quant_note": (
            "Sector financiero: la solvencia se evalúa con ROE, NIM, LDR y provisiones. "
            "Altman, Piotroski y deuda NO aplican."
        ),
        "cio_rule": (
            "For Financial Services, you MUST NOT penalize high leverage; base the verdict "
            "strictly on ROE, NIM, loan-to-deposit ratio and provision coverage. "
            "DO NOT classify high NIM percentages (e.g. 40-60%) as data anomalies. "
            "In commercial banking, this represents Gross Interest Income and is "
            "factually correct."
        ),
    },
    "technology": {
        "label": "TECNOLOGÍA/SOFTWARE",
        "quant_note": (
            "Sector tecnológico: pondera crecimiento de ingresos (CAGR), FCF y márgenes. "
            "Un FCF débil por capex de expansión no es señal de quiebra."
        ),
        "cio_rule": (
            "For Technology, do NOT classify a company as SELL or TOXIC solely on low current "
            "earnings; weigh revenue CAGR and R&D moats first."
        ),
    },
    "healthcare": {
        "label": "SALUD/FARMA/BIOTECH",
        "quant_note": (
            "Sector salud: FCF negativo por I+D intensivo es tolerable en biotech. "
            "Pondera pipeline, márgenes brutos y liquidez (current ratio)."
        ),
        "cio_rule": (
            "For Healthcare/Biotech, R&D-driven negative FCF tolerance applies ONLY to "
            "clinical-stage or growth-phase biotech. It does NOT protect mature pharma "
            "(mega-caps) with stagnant or declining revenue (patent cliff risk). If a "
            "mature pharma loses revenue, the rating MUST be capped at WEAK_SELL or SELL."
        ),
    },
    "industrials": {
        "label": "INDUSTRIAL/DEFENSA",
        "quant_note": (
            "Sector industrial/defensa: pondera backlog implícito, márgenes operativos y "
            "solidez de balance. Cíclico: márgenes pueden comprimirse en recesión."
        ),
        "cio_rule": (
            "For Industrials/Defense, prefer BUY or better when margins and balance "
            "sheet are solid despite cyclical pressure."
        ),
    },
    "consumer": {
        "label": "CONSUMO",
        "quant_note": (
            "Sector consumo: pondera fidelidad de marca, márgenes estables y poder de "
            "fijación de precios. Crecimiento plano = sospecha de value trap."
        ),
        "cio_rule": (
            "For Consumer, apply DOGMATIC RULE 1 strictly: flat revenue growth caps the "
            "rating at WEAK_SELL regardless of P/E or dividend yield."
        ),
    },
    "energy": {
        "label": "ENERGÍA/MATERIALES",
        "quant_note": (
            "Sector energía/materiales: pondera FCF, deuda y sostenibilidad del dividendo. "
            "Cíclico: evalúa contra el ciclo del commodity."
        ),
        "cio_rule": (
            "For Energy/Materials, prefer BUY or better when FCF covers the dividend and "
            "leverage is moderate despite cyclicality."
        ),
    },
    "communication_services": {
        "label": "COMUNICACIONES/MEDIA",
        "quant_note": (
            "Sector comunicaciones/media: pondera crecimiento de usuarios, ARPU, margen "
            "operativo y capex de infraestructura. Capex intensivo no es señal de quiebra."
        ),
        "cio_rule": (
            "For Communication Services, high capex intensity is NOT by itself a reason "
            "to classify SELL or TOXIC ONLY IF the company has a demonstrable economic "
            "moat (monopoly, network effects) or positive Free Cash Flow. Cash-burning "
            "platforms without a moat are NOT protected by this rule; weigh platform "
            "economics and user growth first."
        ),
    },
    "utilities": {
        "label": "UTILITIES",
        "quant_note": (
            "Sector utilities: alta tolerancia a deuda estructural (regulated asset base). "
            "Pondera ROE regulado, deuda/activos y estabilidad del dividendo."
        ),
        "cio_rule": (
            "For Utilities, high leverage is structural (regulated asset base); do NOT "
            "penalize leverage, weigh regulatory ROE and dividend stability."
        ),
    },
    "real_estate": {
        "label": "REAL ESTATE/REIT",
        "quant_note": (
            "Sector inmobiliario: evalúa por FFO (funds from operations), NO por net income "
            "(la depreciación contable distorsiona). Pondera occupancy, NOI y deuda/activos."
        ),
        "cio_rule": (
            "For Real Estate, evaluate by FFO and occupancy, NOT net income; do not "
            "downgrade on accounting depreciation."
        ),
    },
    "general": {
        "label": "GENERAL",
        "quant_note": (
            "Sin perfil sectorial específico: usa el framework industrial estándar "
            "(Piotroski, Altman, deuda, márgenes, FCF)."
        ),
        "cio_rule": "",
    },
}

# GICS sector (FMP) -> clave de perfil. Palabras clave para matching parcial.
GICS_TO_PROFILE: dict[str, str] = {
    "financial services": "financial_services",
    "technology": "technology",
    "healthcare": "healthcare",
    "industrials": "industrials",
    "consumer defensive": "consumer",
    "consumer cyclical": "consumer",
    "consumer staples": "consumer",
    "consumer discretionary": "consumer",
    "energy": "energy",
    "basic materials": "energy",
    "communication services": "communication_services",
    "utilities": "utilities",
    "real estate": "real_estate",
}


def profile_for(company: Any) -> dict[str, str]:
    """Resuelve el perfil sectorial: GICS (sector) -> SIC financiero -> general."""
    sector = (company.sector or "").strip().lower()
    if sector:
        for key, profile_key in GICS_TO_PROFILE.items():
            if key in sector:
                return SECTOR_PROFILES[profile_key]
    if is_financial_sic(company.sic or ""):
        return SECTOR_PROFILES["financial_services"]
    return SECTOR_PROFILES["general"]


def sector_note_for(company: Any) -> str:
    """Línea 'PERFIL SECTORIAL' para inyectar en _quant_data."""
    profile = profile_for(company)
    label = profile["label"]
    note = profile["quant_note"]
    sector = (company.sector or "").strip()
    if not sector and is_financial_sic(company.sic or ""):
        sector = f"SIC {company.sic} (financiero)"
    context = f" ({sector})" if sector else ""
    return f"PERFIL SECTORIAL: {label}{context}. {note}"


def cio_rule_for(company: Any) -> str:
    """Restricción dogmática del CIO para el sector, o vacío."""
    return profile_for(company)["cio_rule"]
