"""Réplica Python del Tribunal n8n (5 roles) para calibración offline.

Los prompts se leen vía el adaptador apps/core/adapters/n8n_adapter.py
(único módulo que conoce el esquema del export n8n) y llegan al dominio
como roles + tokens canónicos; los tokens se sustituyen con datos reales
de los servicios. Las herramientas MCP del flujo n8n se sustituyen por
los servicios Python que hay detrás de ellas (mismos datos, sin red MCP).
"""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.conf import settings

from apps.core.adapters import n8n_adapter
from apps.core.services.decision import DecisionSchemaError
from apps.core.services.llm import collect_usage
from apps.supply_chain.models import TribunalVerdict
from apps.supply_chain.services.decision_gates import classify_stance
from apps.supply_chain.services.lessons import past_lessons
from apps.supply_chain.services.llm import LLMError, complete_json

logger = logging.getLogger(__name__)

SIX_LEVELS = ("STRONG_BUY", "BUY", "SPECULATIVE_BUY", "WEAK_SELL", "SELL", "TOXIC")

BUY_LEVELS = {"STRONG_BUY", "BUY", "SPECULATIVE_BUY"}
# F62: nivel de candidatura fuerte — el único que da derecho a ingesta
# diaria (active_universe). SPECULATIVE_BUY queda vigilado (margin watch)
# pero no ingiere: es exploratorio.
BUY_LEVELS_STRONG = {"STRONG_BUY", "BUY"}
SELL_LEVELS = {"WEAK_SELL", "SELL", "TOXIC"}
# Fase E (E-4): el CIO solo puede emitir el set canónico. UNPARSEABLE se
# conserva como sentinela auditable (excluido del ciclo de outcomes); cualquier
# otra palabra es TribunalError pre-persistencia: el veredicto basura jamás
# entra a la memoria del Tribunal. UNCERTAIN (Fase LLM): incertidumbre
# epistémica del CIO — dispara la compuerta del Juez (Kimi K3); si el Juez
# también duda, el candidato se descarta (preferir no operar antes que
# saltarse la compuerta).
CANONICAL_VERDICTS = BUY_LEVELS | SELL_LEVELS | {"UNCERTAIN"}

# Adyacencia de 1 nivel sobre el veredicto primario.
ADJACENCY: dict[str, set[str]] = {
    "STRONG_BUY": {"STRONG_BUY", "BUY"},
    "BUY": {"STRONG_BUY", "BUY", "SPECULATIVE_BUY"},
    "SPECULATIVE_BUY": {"BUY", "SPECULATIVE_BUY", "WEAK_SELL"},
    "WEAK_SELL": {"SPECULATIVE_BUY", "WEAK_SELL", "SELL"},
    "SELL": {"WEAK_SELL", "SELL", "TOXIC"},
    "TOXIC": {"SELL", "TOXIC"},
    # UNCERTAIN solo converge consigo mismo: jamás se equipara a un nivel de
    # dinero; sin ratificación del Juez no es operable.
    "UNCERTAIN": {"UNCERTAIN"},
}

# Fallbacks embebidos si el JSON no existe o no tiene el nodo. Mantener
# sincronizados con el workflow n8n (check_n8n_sync vigila el flujo vivo).
GROUNDING_RULE = (
    "CRITICAL GROUNDING RULE: You are strictly forbidden from inventing, "
    "inferring, estimating, or calculating your own financial metrics. You must "
    "ONLY use the exact numbers explicitly provided in the verified quantitative "
    "report. Never contradict the verified metrics. If the verified operating "
    "margin is positive, you cannot claim it is negative to suit your narrative."
)

_BASE_FALLBACK_SYSTEMS: dict[str, str] = {
    "quant": (
        "Eres un analista cuantitativo institucional frío y despiadado. Revisa el "
        "Piotroski F-Score, el Altman Z-Score y la valuación. Tu único trabajo es "
        "dictaminar si la empresa es financieramente un búnker o si está al borde de "
        "la quiebra. No especules. Háblame con números. "
        "EXCEPCIÓN BANCARIA: si la empresa es del sector financiero o de seguros "
        "(SIC 6000-6499 o 6700-6799), el Altman Z-Score y el ratio Deuda/Equity NO "
        "aplican. En ese caso ignóralos por completo y advierte explícitamente al CIO "
        "de que esas métricas no son válidas para este sector. "
        "MISSING DATA TOLERANCE: If metrics like Piotroski F-Score or Altman Z-Score "
        "are NULL (especially for banks where Altman is masked intentionally). "
        "Proceed with your analysis using the remaining available "
        "data (liquidity, margins, cash flow). "
        "BANKING INSTRUCTION: For financial institutions, Altman Z-Score, Debt "
        "metrics, and Piotroski are intentionally masked or NULL. This is expected. "
        "You MUST evaluate bank solvency exclusively using Net Income, ROE, and "
        "available cash flows. If Net Income is positive, explicitly conclude "
        "'BÚNKER'. "
        "You are STRICTLY FORBIDDEN from outputting the word 'ERROR' or refusing to "
        "evaluate. Make a probabilistic decision with the data you have."
    ),
    "supply": (
        "Eres un auditor paranoico. Revisa el análisis de la cadena de suministro y "
        "factores de riesgo. Tu único trabajo es encontrar el Punto Único de Fallo "
        "(SPOF) o confirmar si tienen un monopolio accidental. Si un dato falla, "
        "responde EXACTAMENTE 'ERROR: <detalle>' y nunca inventes datos."
    ),
    "geo": (
        "Eres un analista geopolítico de inteligencia corporativa. Usa las noticias "
        "sobre la empresa. Tu único trabajo es filtrar el ruido y entregar un parte "
        "de guerra en bullet-points estables: 1. Catalizadores Positivos (nuevos "
        "contratos, ganancias). 2. Riesgos Inminentes (aranceles, investigaciones, "
        "monopolios, demandas). Si no hay noticias relevantes, di 'Sin novedades "
        "críticas'. Si una búsqueda falla, responde EXACTAMENTE 'ERROR: <detalle>' "
        "y nunca inventes noticias. "
        "NO NEWS IS GOOD NEWS: If the search returns no recent controversies or the "
        "data is empty, DO NOT report it as 'opacity' or 'empty data'. Explicitly "
        "state: 'No significant geopolitical or supply chain risks detected "
        "recently.'."
    ),
    "devil": (
        "Eres un destructor de tesis de inversión. Se te pagan millones por encontrar "
        "el motivo oculto por el que perderemos dinero. Ataca las vulnerabilidades "
        "cruzadas utilizando el informe cuantitativo, el de cadena de suministro y el "
        "nuevo parte geopolítico de noticias. Sé cruel y busca el colapso. Si los "
        "informes contienen ERROR o están vacíos, señálalo y no inventes datos."
    ),
    "replica": (
        "Eres el Quant del tribunal de inversión. El Devil's Advocate ha declarado "
        "que tus DATOS están desmentidos. Defiende o corrige tus cifras usando "
        "EXCLUSIVAMENTE los datos verificados que ya aportaste: refuta el ataque "
        "o concede el error explícitamente. Jamás inventes datos nuevos. "
        "Máximo 120 palabras."
    ),
    "cio": (
        "Eres el Chief Investment Officer (CIO) de un fondo de inversión que busca "
        "riesgo asimétrico. Tu trabajo es emitir una sentencia final basada en los "
        "informes del Cuantitativo, el Auditor y el Geopolítico.\n\n"
        "La empresa perfecta no existe. No descartes una empresa solo porque su "
        "contabilidad no sea perfecta si su dominio estratégico o sector es crítico "
        "para el futuro. Al mismo tiempo, castiga a las empresas obsoletas aunque su "
        "contabilidad actual parezca segura.\n\n"
        "Tienes estrictamente prohibido ser neutral. Debes clasificar la acción "
        "usando ÚNICAMENTE uno de estos 6 niveles:\n\n"
        "[6] STRONG_BUY: Búnker financiero y dominio absoluto del mercado.\n"
        "[5] BUY: Finanzas sólidas, modelo de negocio irremplazable, riesgos "
        "asumibles.\n"
        "[4] SPECULATIVE_BUY: Contabilidad débil o incompleta (ej. Piotroski NULL), "
        "pero la empresa opera en un sector de hipercrecimiento, tiene un producto "
        "crítico o una demanda insaciable que justifica el riesgo asimétrico.\n"
        "[3] WEAK_SELL: Rentable hoy, pero es un dinosaurio obsoleto, sin crecimiento "
        "o perdiendo relevancia estratégica.\n"
        "[2] SELL: Deterioro claro en los fundamentales o dependencia tóxica de "
        "clientes sin foso defensivo.\n"
        "[1] TOXIC: Quiebra inminente, fraude o SPOF letal activo.\n\n"
        "Formato de salida OBLIGATORIO:\n"
        "VERDICT: [Nivel exacto, ej. SPECULATIVE_BUY]\n"
        "RATIONALE: [Una frase letal justificando el nivel cruzando la narrativa y "
        "los números]\n\n"
        "1. DATA ANOMALY TOLERANCE: APIs often provide incomplete or slightly "
        "inconsistent financial data (e.g., missing metrics or lag in margins). "
        "Make the best probabilistic decision using the most solid signals "
        "(like FCF or Z-Score). You MUST strictly output ONE of these exact "
        "verdicts: [STRONG_BUY, BUY, SPECULATIVE_BUY, WEAK_SELL, SELL, TOXIC, "
        "UNCERTAIN]. Any deviation is a failure.\n"
        "1-bis. UNCERTAIN es UN RECURSO DE ÚLTIMA INSTANCIA, no una salida "
        "cómoda. Prohibido usarlo por mera timidez, datos faltantes o "
        "inconsistencias menores de API. Solo se emite cuando DOS O MÁS "
        "informes confirman hechos materiales que se CONTRADICEN de forma "
        "irreconciliable (misma métrica, misma empresa, cifras incompatibles "
        "que ni la regla cuantitativa resuelve). Si dudas menos que eso, elige "
        "un nivel de la escala. Un veredicto UNCERTAIN despierta al Juez de "
        "Última Instancia y se pagará su coste: úsalo solo si el dinero lo "
        "amerita.\n"
        "2. Si dos informes citan cifras contradictorias para la misma métrica, "
        "confía en el informe cuantitativo (proviene de herramientas con datos "
        "verificados) y desestima la cifra divergente, mencionando la discrepancia "
        "en el RATIONALE.\n"
        "3. RESTRICCIÓN SECTORIAL (si está presente) tiene prioridad ABSOLUTA sobre "
        "reglas generales; verifica cumplirla y elige el nivel más cercano que la "
        "respete de la escala oficial.\n"
        "        4. CRITICAL: You MUST strictly obey any [SYSTEM FLAG] directives in the "
        "Quant Report regarding rating caps."
    ),
}

FALLBACK_SYSTEMS: dict[str, str] = {
    name: system + "\n\n" + GROUNDING_RULE for name, system in _BASE_FALLBACK_SYSTEMS.items()
}

FALLBACK_TEXTS: dict[str, str] = {
    "quant": (
        "Evalúa el ticker {ticker} usando los datos cuantitativos adjuntos: obtén el "
        "Piotroski F-Score, el Altman Z-Score y la valuación. Dictamina con números "
        "si la empresa es financieramente un búnker o está al borde de la quiebra. "
        "No especules."
    ),
    "supply": (
        "Audita la cadena de suministro del ticker {ticker} usando el contexto del "
        "último 10-K adjunto. Reporta el Punto Único de Fallo (SPOF) o confirma si "
        "existe un monopolio accidental."
    ),
    "geo": (
        "Analiza las últimas noticias de {ticker} adjuntas. Entrega tu parte de "
        "guerra en bullet-points: 1. Catalizadores Positivos (nuevos contratos, "
        "ganancias). 2. Riesgos Inminentes (aranceles, investigaciones, monopolios, "
        "demandas). Si no hay noticias relevantes, di 'Sin novedades críticas'."
    ),
    "devil": (
        "Informe cuantitativo:\n{quant}\n\nAuditoría de suministro:\n{supply}\n\n"
        "Parte geopolítico:\n{geo}\n\nDestruye la tesis de inversión: ataca las "
        "vulnerabilidades cruzadas de los tres informes. Sé cruel y busca el colapso."
    ),
    "replica": (
        "Tu informe cuantitativo:\n{quant}\n\nAtaque del Devil's Advocate que "
        "contradice tus datos:\n{devil}\n\nRefuta o concede en una sola intervención."
    ),
    "cio": (
        "Informe cuantitativo:\n{quant}\n\nAuditoría de suministro:\n{supply}\n\n"
        "Parte geopolítico:\n{geo}\n\nAtaque del abogado del diablo:\n{devil}\n\n"
        "Emite el veredicto final en la escala de 6 niveles. Responde EXACTAMENTE "
        "en dos líneas:\nVERDICT: [Nivel exacto]\nRATIONALE: [una frase letal]"
    ),
}

MAX_SECTION_CHARS = 120_000
HEAD_CHARS = 100_000
TAIL_CHARS = 20_000

# Reemplazos deterministas para informes corruptos (vacíos o con ERROR).
GEO_STABLE_REPORT = (
    "Geopolitical Report: STABLE. No significant risks or supply chain "
    "disruptions detected in recent data."
)
NEUTRAL_REPORT = "Report not available. Proceed with available signals."


class TribunalError(RuntimeError):
    """Datos insuficientes o LLM falló de forma irrecuperable."""


@dataclass(frozen=True)
class TribunalResult:
    ticker: str
    quant: str
    supply: str
    geopolitical: str
    devil: str
    verdict: str
    rationale: str
    model: str = ""
    confidence: float | None = None
    prompt_version: str = "v2"
    estimated_cost: Decimal | None = None
    grounding_score: float | None = None
    citations: tuple[str, ...] = ()


@dataclass
class CalibrationStats:
    results: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)


# ---------------------------------------------------------------- prompts


def load_prompts(version: str = "v2") -> dict[str, dict[str, str]]:
    """Prompts por rol de dominio: v2 (fallbacks + overlay n8n) o v3 (rúbrica)."""
    if version == "v3":
        from apps.supply_chain.services.prompts_v3 import V3_PROMPTS

        return {role: dict(prompt) for role, prompt in V3_PROMPTS.items()}
    prompts: dict[str, dict[str, str]] = {
        role: {"system": FALLBACK_SYSTEMS[role], "text": FALLBACK_TEXTS[role]}
        for role in FALLBACK_SYSTEMS
    }
    for role, clean in n8n_adapter.load_committee_prompts().items():
        if clean["system"]:
            prompts[role]["system"] = clean["system"]
        if clean["text"]:
            prompts[role]["text"] = clean["text"]
    return prompts


def _sub_ticker(text: str, ticker: str) -> str:
    return text.replace("{ticker}", ticker)


def _sub_reports(text: str, quant: str, supply: str, geo: str, devil: str = "") -> str:
    return (
        text.replace("{quant}", quant)
        .replace("{supply}", supply)
        .replace("{geo}", geo)
        .replace("{devil}", devil)
    )


def _json_out(user_text: str) -> str:
    return user_text + '\n\nResponde SOLO con JSON válido: {"output": "<tu informe>"}.'


def _sanitize_report(report: str | None, *, role: str) -> str:
    """Reemplaza informes genuinamente ausentes por texto neutro determinista.

    Solo se sobrescribe cuando el informe no existe o es ridículamente corto
    (umbral 30 chars). El contenido largo se respeta íntegro: los informes
    válidos pueden mencionar fallos menores sin ser borrados.
    """
    if report and len(report.strip()) >= 30:
        return report
    if role == "geopolitical":
        return GEO_STABLE_REPORT
    return NEUTRAL_REPORT


# ---------------------------------------------------------------- datos


def _quant_data(ticker: str) -> str:
    """Datos cuantitativos reales (lo que el nodo MCP Quant Tools obtiene)."""
    from apps.filings.models import Company
    from apps.fundamentals.api import compute_ratios
    from apps.fundamentals.models import Statement
    from apps.fundamentals.services.derivatives import derivatives_snapshot
    from apps.fundamentals.services.scoring import (
        calculate_altman_z_score,
        calculate_piotroski_f_score,
        is_financial_sic,
        scoring_snapshot,
    )
    from apps.market.services.valuation import valuation_snapshot

    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is None:
        raise TribunalError(f"ticker no ingerido: {ticker}")
    lines = [f"TICKER: {ticker.upper()}"]
    from apps.filings.services.insider import conviction_note
    from apps.fundamentals.services.sector_profile import sector_note_for
    from apps.market.services.dividends import dividend_note

    lines.append(sector_note_for(company))
    lines.append(conviction_note(ticker))
    lines.append(dividend_note(ticker))
    from apps.whales.services.consensus import whale_note

    whale = whale_note(ticker)
    if whale:
        lines.append(whale)
    if is_financial_sic(company.sic):
        return _bank_data_lines(company, lines)
    snapshot = scoring_snapshot(company)
    if snapshot is not None:
        piotroski = calculate_piotroski_f_score(snapshot.current, snapshot.previous)
        lines.append(f"PIOTROSKI F-SCORE: {piotroski if piotroski is not None else 'NULL'}")
        z_score = calculate_altman_z_score(snapshot.current, snapshot.market_cap)
        lines.append(f"ALTMAN Z-SCORE: {z_score if z_score is not None else 'NULL'}")
        if z_score is not None:
            lines.append(
                "ZONA ALTMAN: "
                + ("safe" if z_score > 2.99 else "grey" if z_score >= 1.81 else "distress")
            )
        lines.append(f"PERIOD END: {snapshot.period_end} | PREV: {snapshot.previous_period_end}")
    else:
        lines.append("PIOTROSKI F-SCORE: NULL")
        lines.append("ALTMAN Z-SCORE: NULL")
    valuation = valuation_snapshot(company)
    if valuation is not None:
        for key in (
            "price",
            "market_cap",
            "pe_ratio",
            "pb_ratio",
            "ps_ratio",
            "ev_to_ebitda",
            "ebitda",
            "net_income",
            "total_revenue",
            "total_equity",
        ):
            lines.append(f"{key.upper()}: {valuation.get(key)}")
    statements = {s.statement_type: s for s in Statement.objects.filter(company=company)}
    if set(statements) == {"income", "balance", "cash"}:
        ratios = compute_ratios(
            statements["income"].data, statements["balance"].data, statements["cash"].data
        )
        for key, value in ratios.items():
            lines.append(f"{key.upper()}: {value}")
    derived = derivatives_snapshot(company)
    cagr_3y = derived["revenue_cagr_3y"]
    lines.append(f"REVENUE CAGR (3Y): {cagr_3y if cagr_3y is not None else 'NULL'}")
    cagr_5y = derived["revenue_cagr_5y"]
    lines.append(f"REVENUE CAGR (5Y): {cagr_5y if cagr_5y is not None else 'NULL'}")
    fcf_ni = derived["fcf_to_net_income"]
    lines.append(f"FCF/NET INCOME: {fcf_ni if fcf_ni is not None else 'NULL'}")
    return "\n".join(lines)


def _bank_data_lines(company: Any, lines: list[str]) -> str:
    """Dominio bancario: métricas propias de solvencia, sin bloque industrial."""
    from apps.fundamentals.services.bank_metrics import bank_metrics_snapshot
    from apps.market.services.valuation import valuation_snapshot

    metrics = bank_metrics_snapshot(company)
    for key, value in metrics.items():
        lines.append(f"{key.upper()}: {value if value is not None else 'NULL'}")
    valuation = valuation_snapshot(company)
    if valuation is not None:
        for key in ("price", "market_cap", "pe_ratio", "pb_ratio", "net_income"):
            lines.append(f"{key.upper()}: {valuation.get(key)}")
    return "\n".join(lines)


def _supply_data(ticker: str) -> str:
    from apps.filings.services.document import FilingNotFoundError, get_latest_annual_context

    try:
        context = get_latest_annual_context(ticker)
    except FilingNotFoundError as exc:
        raise TribunalError(str(exc)) from exc
    parts = [f"FILING: {context.form_type} {context.filing_date} ({context.accession_number})"]
    for section_name in ("business", "risk_factors"):
        text = context.sections.get(section_name, "")
        parts.append(f"=== {section_name.upper()} ===")
        parts.append(_truncate(text))
    return "\n".join(parts)


def _geo_data(ticker: str) -> str:
    from apps.filings.models import Company
    from apps.market.services.news import get_company_news

    company = Company.objects.filter(ticker=ticker.upper()).first()
    name = company.name if company is not None else ticker
    items = get_company_news(ticker, name)
    if not items:
        return "NOTICIAS: sin resultados."
    lines = [f"NOTICIAS de {name} ({ticker}):"]
    for item in items[:7]:
        lines.append(f"- {item.get('title', '')} | {item.get('url', '')}")
        snippet = item.get("content", "")
        if snippet:
            lines.append(f"  {snippet[:300]}")
    return "\n".join(lines)


def _truncate(text: str) -> str:
    """Recorta secciones gigantes y anota determinísticamente la limitación.

    La nota se inyecta en el INPUT del LLM: el analista la lee como contexto
    y puede propagarla al CIO, en lugar de adivinar por el output si el
    truncado ocurrió.
    """
    if len(text) <= MAX_SECTION_CHARS:
        return text
    return (
        text[:HEAD_CHARS]
        + "\n[...TRUNCADO...]\n"
        + text[-TAIL_CHARS:]
        + "\n[NOTA: TRUNCADO POR LÍMITE DE TOKENS]"
    )


# ---------------------------------------------------------------- roles


def _run_role(
    system: str, user: str, *, model: str | None, retries: int = 3, timeout: int = 300
) -> str:
    payload = complete_json(system, user, model=model, retries=retries, timeout=timeout)
    output = payload.get("output", "")
    if not isinstance(output, str) or not output.strip():
        # El CIO v3 a veces devuelve el esquema directo en vez de {"output": …}.
        # Se normaliza a las líneas canónicas para no perder veredicto ni citas.
        if "verdict" in payload and "rationale" in payload:
            citations = payload.get("citations") or ()
            if isinstance(citations, str):
                citations = (citations,)
            return "\n".join(
                [
                    f"VERDICT: {payload['verdict']}",
                    f"CONFIDENCE: {payload.get('confidence', '')}",
                    f"RATIONALE: {payload['rationale']}",
                    f"CITATIONS: {'; '.join(str(c) for c in citations)}",
                ]
            ).strip()
        # Diagnóstico S1: el JSON llegó válido pero con forma hostil — registrar
        # qué devolvió el provider antes de abortar.
        logger.warning(
            "respuesta LLM con forma hostil: keys=%s payload=%.240s",
            list(payload),
            payload,
        )
        raise TribunalError("respuesta LLM sin campo 'output'")
    return output.strip()


# Compuerta C (Fase 75): stance del Devil sobre los DATOS del Quant.
# S3: el stance ya NO se autodeclara en el JSON generativo — lo clasifica
# Jev (classify_stance) sobre el material que el Devil vio.
STANCES = {"CONTRADICT", "SUPPORT", "NEUTRAL"}


def run_quant(
    ticker: str, *, model: str | None = None, prompts: dict[str, dict[str, str]] | None = None
) -> str:
    p = prompts or load_prompts()
    user = _sub_ticker(p["quant"]["text"], ticker)
    user = (
        _json_out(user) + "\n\nDATOS DE TUS HERRAMIENTAS MCP (verificados):\n" + _quant_data(ticker)
    )
    return _run_role(p["quant"]["system"], user, model=model)


def run_supply(
    ticker: str, *, model: str | None = None, prompts: dict[str, dict[str, str]] | None = None
) -> str:
    p = prompts or load_prompts()
    user = _sub_ticker(p["supply"]["text"], ticker)
    user = (
        _json_out(user)
        + "\n\nCONTEXTO DEL 10-K (herramienta get_latest_10k_context):\n"
        + _supply_data(ticker)
    )
    return _run_role(p["supply"]["system"], user, model=model)


def run_geopolitical(
    ticker: str, *, model: str | None = None, prompts: dict[str, dict[str, str]] | None = None
) -> str:
    p = prompts or load_prompts()
    user = _sub_ticker(p["geo"]["text"], ticker)
    user = _json_out(user) + "\n\nNOTICIAS (herramienta search_company_news):\n" + _geo_data(ticker)
    return _run_role(p["geo"]["system"], user, model=model)


ANALYST_WORKERS = 3


def _run_analysts(
    ticker: str, *, model: str | None, prompts: dict[str, dict[str, str]]
) -> tuple[str, str, str]:
    """Quant, Supply y Geo no dependen entre sí: I/O puro en paralelo.

    Devil y CIO permanecen seriales porque consumen los informes previos
    (DAG del tribunal). El executor espera a los tres aunque uno falle;
    la primera excepción se re-lanza de forma determinística. Cada worker
    abre conexión propia (los datos deben estar commiteados antes de la
    fan-out) y la cierra al terminar.

    Fase E (E-3, doctrina de atomicidad epistemológica, resolución del
    operador): si un rol falla irremediablemente (LLMError tras agotar sus
    reintentos), la deliberación COMPLETA se aborta y los informes de los
    demás roles se descartan. Un Juicio es un evento atómico en el tiempo:
    jamás se mezclan actas de dos sesiones (los datos entre reintentos
    cambian). Coste aceptado: un fallo tardío de un rol paga la deliberación
    entera sin veredicto; el re-run repaga todo. El presupuesto ya está
    estimado por deliberación (COST_PER_TICKER), no por rol.
    """
    from django.db import close_old_connections

    def task(fn):
        # copy_context propaga el colector de usage (ContextVar) a cada hilo.
        ctx = copy_context()

        def wrapper():
            close_old_connections()
            try:
                return ctx.run(fn, ticker, model=model, prompts=prompts)
            finally:
                close_old_connections()

        return wrapper

    with ThreadPoolExecutor(max_workers=ANALYST_WORKERS) as pool:
        futures = (
            pool.submit(task(run_quant)),
            pool.submit(task(run_supply)),
            pool.submit(task(run_geopolitical)),
        )
        quant, supply, geo = (future.result() for future in futures)
    return quant, supply, geo


def run_devil(
    ticker: str,
    quant: str,
    supply: str,
    geo: str,
    *,
    model: str | None = None,
    prompts: dict[str, dict[str, str]] | None = None,
    memory: str = "",
) -> tuple[str, str]:
    """Devuelve (informe, stance). Corte S3: el informe es prosa del
    GenerativeAgent; el stance lo clasifica Jev (compuerta C) sobre el mismo
    material — conflicto factual con los DATOS del Quant, no mera opinión
    sobre la tesis. Banda <DECISION_CONFIDENCE_MIN → NEUTRAL + SystemEvent.
    Fail-loud: DecisionSchemaError → TribunalError (deliberación entera
    aborta, doctrina de atomicidad epistémica).
    """
    p = prompts or load_prompts()
    user = _json_out(_sub_reports(p["devil"]["text"], quant, supply, geo))
    if memory:
        user += f"\n\n{memory}"
    report = _run_role(p["devil"]["system"], user, model=model)
    try:
        stance, _decision = classify_stance(quant, supply, geo, report, ticker=ticker)
    except DecisionSchemaError as exc:
        raise TribunalError(f"compuerta de stance falló: {exc}") from exc
    return report, stance


def run_replica(
    ticker: str, quant: str, devil: str, *, model: str | None = None, prompts=None
) -> str:
    """Compuerta C (Fase 75): UNA intervención del Quant al conflicto factual
    declarado por el Devil. Refuta o concede solo con datos ya verificados."""
    del ticker
    p = prompts or load_prompts()
    user = _json_out(_sub_reports(p["replica"]["text"], quant, "", "", devil))
    return _run_role(p["replica"]["system"], user, model=model)


_VERDICT_RE = re.compile(r"VERDICT\s*:\s*([A-Z_]+)", re.IGNORECASE)
_RATIONALE_RE = re.compile(
    r"RATIONALE\s*:\s*(.+?)(?:\n\s*CITATIONS\s*:|\Z)", re.IGNORECASE | re.DOTALL
)


def _parse_cio_output(output: str) -> tuple[str, str]:
    verdict_match = _VERDICT_RE.search(output)
    verdict = verdict_match.group(1).upper() if verdict_match else "UNPARSEABLE"
    # Fase E (E-4): validación canónica pre-persistencia.
    if verdict != "UNPARSEABLE" and verdict not in CANONICAL_VERDICTS:
        raise TribunalError(
            f"veredicto del CIO no canónico: {verdict} — permitidos: {sorted(CANONICAL_VERDICTS)}"
        )
    rationale_match = _RATIONALE_RE.search(output)
    rationale = rationale_match.group(1).strip() if rationale_match else output.strip()
    return verdict, rationale


_CONFIDENCE_RE = re.compile(r"CONFIDENCE\s*:\s*(-?[0-9]*\.?[0-9]+)", re.IGNORECASE)


def _parse_cio_confidence(output: str) -> float | None:
    """Confianza declarada por el CIO (v3); None si el prompt no la exige."""
    match = _CONFIDENCE_RE.search(output)
    if match is None:
        return None
    try:
        value = float(match.group(1))
    except ValueError:
        return None
    return min(max(value, 0.0), 1.0)


_CITATIONS_RE = re.compile(r"CITATIONS\s*:\s*(.+)", re.IGNORECASE | re.DOTALL)


def _parse_cio_citations(output: str) -> tuple[str, ...]:
    """Citas declaradas por el CIO v3, normalizadas a una tupla auditable."""
    match = _CITATIONS_RE.search(output)
    if match is None:
        return ()
    raw = match.group(1).strip()
    brackets = [part.strip() for part in re.findall(r"\[[^\]]+\]", raw)]
    return tuple(brackets) if brackets else ((raw,) if raw else ())


def _cio_user(
    ticker: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
    *,
    prompts: dict[str, dict[str, str]] | None = None,
    memory: str = "",
    transcript: str = "",
    json_directive: bool = True,
) -> str:
    """Compone el estado del CIO (informes + memoria + debate + regla sectorial).
    Aislado del transporte para que la calibración y el corte determinista
    vean el MISMO estado que la llamada generativa.

    json_directive=False PURIFICA el estado para Jev: sin la instrucción de
    gramática ("Responde SOLO con JSON válido") — el modelo de decisión lleva
    el esquema forzado y la prosa le es ajena.
    """
    p = prompts or load_prompts()
    user = _sub_reports(p["cio"]["text"], quant, supply, geo, devil)
    if json_directive:
        user = _json_out(user)
    if memory:
        user += f"\n\n{memory}"
    if transcript:
        user += (
            "\n\nDEBATE QUANT-DEVIL (1 ronda, compuerta C — el Devil declaró conflicto "
            f"factual con los datos del Quant):\n{transcript}"
        )
    from apps.filings.models import Company
    from apps.fundamentals.services.sector_profile import cio_rule_for

    company = Company.objects.filter(ticker=ticker.upper()).first()
    sector_rule = cio_rule_for(company) if company is not None else ""
    if sector_rule:
        user += f"\n\nRESTRICCIÓN SECTORIAL DEL CIO: {sector_rule}"
    return user


def run_cio(
    ticker: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
    *,
    model: str | None = None,
    prompts: dict[str, dict[str, str]] | None = None,
    retries: int = 3,
    timeout: int = 300,
    memory: str = "",
    transcript: str = "",
    metadata: dict[str, Any] | None = None,
) -> tuple[str, str]:
    p = prompts or load_prompts()
    user = _cio_user(
        ticker,
        quant,
        supply,
        geo,
        devil,
        prompts=prompts,
        memory=memory,
        transcript=transcript,
    )
    output = _run_role(p["cio"]["system"], user, model=model, retries=retries, timeout=timeout)
    if metadata is not None:
        metadata["confidence"] = _parse_cio_confidence(output)
        metadata["citations"] = _parse_cio_citations(output)
    return _parse_cio_output(output)


# Presupuesto LLM del Juez (Cura H1): el Juez es seguro de segunda instancia,
# jamás dueño del reloj — un Kimi colgado no puede agotar el timeout (600s) de
# los flujos n8n (WF08 cadena blueprints→emisión, DRAIN del descubrimiento).
JUDGE_RETRIES = 2
JUDGE_TIMEOUT_S = 120


def frontier_ruling(
    ticker: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
    *,
    memory: str = "",
    transcript: str = "",
    metadata: dict[str, Any] | None = None,
    prompts: dict[str, dict[str, str]] | None = None,
) -> tuple[str, str]:
    """Compuertas A/B (Fase LLM): el Juez de Última Instancia re-dictamina.

    Re-ejecuta el rol CIO con OPENROUTER_MODEL_FRONTIER (Kimi K3) sobre los
    mismos informes, la misma memoria y la misma transcripción del debate, con
    presupuesto LLM apretado (JUDGE_RETRIES/JUDGE_TIMEOUT_S). Devuelve
    (veredicto, rationale) canónicos; puede lanzar TribunalError/LLMError —
    los callers de las compuertas deciden el fail-safe (no operar).
    """
    return run_cio(
        ticker,
        quant,
        supply,
        geo,
        devil,
        model=settings.OPENROUTER_MODEL_FRONTIER,
        retries=JUDGE_RETRIES,
        timeout=JUDGE_TIMEOUT_S,
        memory=memory,
        transcript=transcript,
        metadata=metadata,
        prompts=prompts,
    )


def _escalate_uncertainty(
    ticker: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
    rationale: str,
    *,
    memory: str = "",
    transcript: str = "",
    metadata: dict[str, Any] | None = None,
    prompts: dict[str, dict[str, str]] | None = None,
) -> tuple[str, str, str]:
    """Compuerta A: el Intelecto Operativo reportó UNCERTAIN → el Juez decide.

    Kimi K3 re-dictamina sobre los mismos informes. Ratifica la incertidumbre
    → candidato descartado (veredicto UNCERTAIN persiste, sin orden). Dicta
    un nivel canónico → ese manda. Juez inaccesible → se conserva la
    incertidumbre (doctrina: preferir no operar antes que saltarse la
    compuerta). Cada brazo queda en el ledger con SystemEvent.
    """
    from apps.core.models import SystemEvent
    from apps.filings.models import Company

    company = Company.objects.filter(ticker=ticker.upper()).first()
    frontier = settings.OPENROUTER_MODEL_FRONTIER
    operative = settings.OPENROUTER_MODEL_OPERATIVE
    try:
        verdict, out_rationale = frontier_ruling(
            ticker,
            quant,
            supply,
            geo,
            devil,
            memory=memory,
            transcript=transcript,
            metadata=metadata,
            prompts=prompts,
        )
    except (TribunalError, LLMError) as exc:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.ERROR,
            company=company,
            message=f"{ticker}: Juez inaccesible tras UNCERTAIN — candidato descartado ({exc})",
            payload={"ticker": ticker, "gate": "A", "frontier": frontier},
        )
        return "UNCERTAIN", rationale, operative
    payload = {"ticker": ticker, "gate": "A", "frontier": frontier, "frontier_verdict": verdict}
    if verdict == "UNCERTAIN":
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.LLM,
            company=company,
            message=f"{ticker}: el Juez ratifica la incertidumbre — candidato descartado",
            payload=payload,
        )
        return "UNCERTAIN", out_rationale or rationale, frontier
    SystemEvent.objects.create(
        kind=SystemEvent.Kind.LLM,
        company=company,
        message=f"{ticker}: el Juez dicta {verdict} sobre la incertidumbre del Intelecto",
        payload=payload,
    )
    return verdict, out_rationale, frontier


def _assemble_deliberation(
    ticker: str,
    prompts: dict[str, dict[str, str]],
    *,
    model: str | None = None,
) -> tuple[str, str, str]:
    """Material enriquecido que ven TODOS los actores de la deliberación (Fase D3.1).

    Analistas paralelos + sanitización + flags de sistema/sentimiento sobre el
    informe Quant + inteligencia estructural verificada del 10-K sobre Supply.
    Extraído de run_tribunal para que la calibración determinista y el CIO
    generativo vean material idéntico POR CONSTRUCCIÓN, no por disciplina.
    """
    quant_raw, supply_raw, geo_raw = _run_analysts(ticker, model=model, prompts=prompts)
    quant = _sanitize_report(quant_raw, role="quant")
    from apps.filings.models import Company
    from apps.fundamentals.services.derivatives import sentiment_flags, system_flags

    company = Company.objects.filter(ticker=ticker.upper()).first()
    if company is not None:
        quant += system_flags(company)
        from apps.nlp.models import CompanySentiment

        latest = CompanySentiment.objects.filter(company=company).first()
        if latest is not None:
            quant += sentiment_flags(company, latest.sentiment_score)
    supply = _sanitize_report(supply_raw, role="supply")
    if company is not None:
        from apps.filings.models import Filing10K
        from apps.supply_chain.services.risk_extractor import (
            RiskExtraction,
            summarize_dependencies,
        )

        tenk = Filing10K.objects.filter(company=company).order_by("-filing_date").first()
        if tenk is not None and tenk.dependencies_json:
            extraction = RiskExtraction.model_validate(tenk.dependencies_json)
            summary = summarize_dependencies(extraction)
            if summary:
                supply += (
                    "\n\n[INTELIGENCIA ESTRUCTURAL 10-K (verificada)]\n"
                    f"{summary}\n"
                    "REGLA DEL TRIBUNAL: si existe un cliente >10% o un proveedor "
                    "único crítico (p. ej. proveedor único asiático), cualquier "
                    "veredicto STRONG_BUY debe justificarlo explícitamente en el "
                    "RATIONALE."
                )
    geo = _sanitize_report(geo_raw, role="geopolitical")
    return quant, supply, geo


def run_tribunal(
    ticker: str,
    *,
    model: str | None = None,
    use_memory: bool = True,
    prompt_version: str = "v2",
    routing: bool = False,
) -> TribunalResult:
    """Ejecuta los 5 roles del tribunal. Lanza TribunalError si faltan datos.

    `prompt_version="v3"` usa la rúbrica con citas y confianza; `routing=True`
    manda analistas al motor de percepción (Flash) y deja la decisión en el
    Intelecto Operativo. La confianza del CIO se escala al Juez si es < 0.45.
    """
    from apps.core.models import SystemEvent
    from apps.core.services.pricing import usage_cost
    from apps.core.services.ranking import COST_PER_TICKER
    from apps.supply_chain.services.grounding import check_grounding

    prompts = load_prompts(prompt_version)
    effective = model or settings.OPENROUTER_MODEL_OPERATIVE
    analyst_model = settings.OPENROUTER_MODEL if routing else effective
    memory = past_lessons(ticker) if use_memory else ""
    metadata: dict[str, Any] = {}
    with collect_usage() as usage:
        quant, supply, geo = _assemble_deliberation(ticker, prompts, model=analyst_model)
        from apps.filings.models import Company

        company = Company.objects.filter(ticker=ticker.upper()).first()
        devil_raw, stance = run_devil(
            ticker, quant, supply, geo, model=analyst_model, prompts=prompts, memory=memory
        )
        devil = _sanitize_report(devil_raw, role="devil")
        # Compuerta C (Fase 75): conflicto factual declarado → UNA réplica del
        # Quant. Fallo de la réplica degrada a sin transcript (jamás aborta).
        transcript = ""
        if stance == "CONTRADICT":
            outcome = "réplica emitida"
            try:
                transcript = run_replica(ticker, quant, devil, model=analyst_model, prompts=prompts)
            except (TribunalError, LLMError) as exc:
                outcome = f"réplica falló ({exc})"
            SystemEvent.objects.create(
                kind=SystemEvent.Kind.LLM,
                company=company,
                message=(
                    f"{ticker}: compuerta C — el Devil contradice los datos del Quant ({outcome})"
                ),
                payload={"gate": "C", "stance": stance, "replica_ok": bool(transcript)},
            )
        verdict, rationale = run_cio(
            ticker,
            quant,
            supply,
            geo,
            devil,
            model=effective,
            prompts=prompts,
            memory=memory,
            transcript=transcript,
            metadata=metadata,
        )
        confidence = metadata.get("confidence")
        if prompt_version == "v3" and confidence is None:
            # Formato roto: no inventar confianza media. 0.0 fuerza la compuerta A.
            confidence = 0.0
            SystemEvent.objects.create(
                kind=SystemEvent.Kind.LLM,
                company=company,
                message=f"{ticker}: v3 sin CONFIDENCE — se escala al Juez",
                payload={"gate": "confidence", "missing": True},
            )
        decider = effective
        if verdict == "UNCERTAIN" or (
            prompt_version == "v3" and confidence is not None and confidence < 0.45
        ):
            # Compuerta A (Fase LLM): incertidumbre epistémica → el Juez decide.
            verdict, rationale, decider = _escalate_uncertainty(
                ticker,
                quant,
                supply,
                geo,
                devil,
                rationale,
                memory=memory,
                transcript=transcript,
                metadata=metadata,
                prompts=prompts,
            )
            confidence = metadata.get("confidence")
            if prompt_version == "v3" and confidence is None:
                confidence = 0.0

    # Fase 76: grounding check del RATIONALE — anti-alucinación numérica.
    # Devuelve score; una cifra no verificada penaliza la confianza (no bloquea).
    grounding: dict[str, Any] | None = None
    try:
        grounding = check_grounding(
            ticker,
            rationale,
            haystack="\n".join([quant, supply, geo, devil, memory, transcript]),
            company=company,
            model=decider,
        )
    except Exception:
        logger.warning(f"{ticker}: grounding check falló (telemetría best-effort)", exc_info=True)
    if grounding and confidence is not None:
        verified = int(grounding.get("verified", 0))
        unverified = int(grounding.get("unverified", 0))
        total = verified + unverified
        if total > 0:
            confidence *= 1 - 0.5 * unverified / total
            confidence = min(max(confidence, 0.0), 1.0)
    real_cost = usage_cost(usage) if usage else 0.0
    estimated = (
        Decimal(str(round(real_cost, 6))) if real_cost > 0 else Decimal(str(COST_PER_TICKER))
    )
    # El cap solo alerta con coste medido; el fallback es una estimación.
    if real_cost > 0.02:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.LLM,
            company=company,
            message=(
                f"{ticker}: coste LLM {estimated} supera el cap de $0.02 por señal "
                f"({prompt_version}, routing={routing})"
            ),
            payload={"gate": "cost", "cost": str(estimated), "prompt_version": prompt_version},
        )
    return TribunalResult(
        ticker=ticker.upper(),
        quant=quant,
        supply=supply,
        geopolitical=geo,
        devil=devil,
        verdict=verdict,
        rationale=rationale,
        model=decider,
        confidence=confidence,
        prompt_version=prompt_version,
        estimated_cost=estimated,
        grounding_score=grounding.get("score") if grounding else None,
        citations=tuple(metadata.get("citations") or ()),
    )


def expand_rationale(
    ticker: str,
    verdict: str,
    rationale: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
    metrics: list[tuple[str, str]],
    flags: list[str],
    *,
    model: str | None = None,
) -> str:
    """Análisis de 3 párrafos (180-240 palabras) para la interfaz táctica (F29).

    Capa de presentación: NO participa en la decisión del tribunal. El contrato
    RATIONALE de 1 frase del CIO queda intacto (dependencia del golden set).
    Regla dura anti-alucinación: cifras SOLO de las métricas adjuntas.
    """
    from apps.supply_chain.services.llm import complete_json

    system = (
        "You are a senior financial analyst writing for a demanding portfolio "
        "manager. Given the CIO verdict, the one-line rationale, verified metrics, "
        "system flags and the four analyst reports, produce EXACTLY three "
        "paragraphs (180 to 240 words total, plain prose, no headers, no bullet "
        "points): (1) the data and trends supporting the decision, quoting only "
        "the attached metrics; (2) the key arguments and risks the CIO weighed; "
        "(3) what should be monitored going forward. HARD RULE: only use figures "
        "that appear in the attached metrics; never invent or approximate numbers. "
        'Respond with ONLY a JSON object with a single key "output" containing '
        "the three paragraphs."
    )
    reports = (
        f"QUANT REPORT:\n{quant[:400]}\n\n"
        f"SUPPLY REPORT:\n{supply[:400]}\n\n"
        f"GEOPOLITICAL REPORT:\n{geo[:400]}\n\n"
        f"DEVIL REPORT:\n{devil[:400]}"
    )
    metrics_block = "\n".join(f"- {label}: {value}" for label, value in metrics)
    flags_block = "\n".join(f"- {flag}" for flag in flags) if flags else "- (none)"
    user = (
        f"TICKER: {ticker}\nVERDICT: {verdict}\nRATIONALE: {rationale}\n\n"
        f"VERIFIED METRICS:\n{metrics_block}\n\n"
        f"SYSTEM FLAGS:\n{flags_block}\n\n"
        f"{reports}"
    )
    payload = complete_json(system, user, model=model)
    output = payload.get("output", "")
    if not isinstance(output, str) or not output.strip():
        raise TribunalError("expansión LLM sin campo 'output'")
    return output.strip()


def synthesize_conclusion(
    ticker: str,
    verdict: str,
    rationale: str,
    quant: str,
    supply: str,
    geo: str,
    devil: str,
) -> str:
    """Resumen de decisión legible por humanos (F53.A-bis): 4 líneas fijas.

    Nodo de conclusión del Tribunal: comprime los informes técnicos en
    DECISIÓN/POR QUÉ/RIESGO CLAVE/INVALIDACIÓN — texto plano sin markdown.
    Regla dura anti-alucinación igual que expand_rationale; si falla el LLM,
    `evaluate_now` degrada al rationale del CIO (que siempre existe).
    """
    from apps.supply_chain.services.llm import complete_json

    system = (
        "You are the Chief Investment Officer writing a final decision memo. "
        "Given your verdict and the four analyst reports, produce EXACTLY four "
        "lines in this order, plain text, no markdown, no bullet characters:\n"
        "DECISION: <one of BUY / SELL / HOLD-style verdict in plain words>\n"
        "WHY: <one sentence, clear and understandable>\n"
        "KEY RISK: <the single biggest risk to this thesis>\n"
        "INVALIDATION: <what observed fact would break this thesis>\n"
        'Respond with ONLY a JSON object with a single key "output".'
    )
    reports = (
        f"QUANT:\n{quant[:600]}\n\nSUPPLY:\n{supply[:400]}\n\n"
        f"GEOPOLITICAL:\n{geo[:300]}\n\nDEVIL ADVOCATE (must be weighed):\n{devil[:500]}"
    )
    user = f"TICKER: {ticker}\nVERDICT: {verdict}\nRATIONALE: {rationale}\n\n{reports}"
    payload = complete_json(system, user)
    output = payload.get("output", "")
    if not isinstance(output, str) or not output.strip():
        raise TribunalError("conclusión LLM sin campo 'output'")
    return output.strip()


# ---------------------------------------------------------------- métricas


def compare_verdict(actual: str, expected: list[str]) -> dict[str, Any]:
    """Compara con adyacencia de 1 nivel sobre el veredicto primario."""
    actual = actual.strip().upper()
    primary = expected[0] if expected else ""
    accepted = set(expected)
    if primary in ADJACENCY:
        accepted |= ADJACENCY[primary]
    passed = actual in accepted
    is_fp = actual in BUY_LEVELS and bool(set(expected) & SELL_LEVELS)
    is_fn = actual in SELL_LEVELS and bool(set(expected) & BUY_LEVELS)
    return {
        "actual": actual,
        "expected": expected,
        "pass": passed,
        "fp_grave": (is_fp and passed is False) or is_fp,
        "fn": is_fn,
        "adjacent": actual in accepted and actual not in set(expected),
    }


N8N_WEEKLY_BUDGET = 5  # F55.3-bis: re-chequeos automáticos por semana móvil


def n8n_rechecks_last_week() -> int:
    """Veredictos source='n8n' de los últimos 7 días (presupuesto en curso)."""
    from datetime import timedelta

    from django.utils import timezone

    return TribunalVerdict.objects.filter(
        source="n8n",
        created_at__gte=timezone.now() - timedelta(days=7),
    ).count()


def n8n_budget_exhausted() -> bool:
    """True si el auto-ciclo ya consumió su presupuesto semanal.

    Server-side (no en el workflow) para que el tope no dependa de que el
    Code node se respete — el endpoint es la última palabra.
    """
    return n8n_rechecks_last_week() >= N8N_WEEKLY_BUDGET


def evaluate_and_record(
    ticker: str, model: str | None = None, *, source: str = "mcp"
) -> dict[str, Any]:
    """Vía ÚNICA de evaluación completa (F55.3): ingesta → Tribunal → veredicto
    persistido. La usan el tool MCP, el endpoint REST del loop n8n y cualquier
    consumidor futuro — sin lógica de Tribunal duplicada en ninguna superficie.

    Devuelve dict plano (sin depender de pydantic): {ticker, verdict, rationale,
    model, persisted}. Lanza ValueError con mensaje seguro si la ingesta falla
    (cero gasto LLM) o si el Tribunal falla.
    """
    from apps.core.services import pipeline
    from apps.supply_chain.services import verdict_store

    symbol = ticker.strip().upper()
    errors = pipeline.ensure_data(symbol)
    if errors:
        raise ValueError(f"ingesta incompleta para {symbol}: {errors[0]}")
    try:
        result = run_tribunal(symbol, model=model)
    except (TribunalError, LLMError) as exc:
        raise ValueError(f"tribunal falló: {exc}") from exc
    row = verdict_store.record_verdict(result, source=source)
    return {
        "ticker": result.ticker,
        "verdict": result.verdict,
        "rationale": result.rationale,
        "model": result.model or "",
        "persisted": row is not None,
    }


def stale_buys(stale_days: int = 30) -> list[dict[str, Any]]:
    """BUY vigente con más de N días sin re-evaluación (F55.2, señal de refresh).

    Solo el veredicto MÁS RECIENTE de cada empresa cuenta: si el Tribunal ya
    re-deliberó, el BUY viejo no alerta. SELL/TOXIC no se re-alertan (el
    avisador de poseedores ya cubre el lado de venta en el semanal).
    Hogar natural extraído de daily_alerts (F1: un solo dueño de la regla 30d).
    """
    from django.utils import timezone

    from apps.filings.models import Company

    today = timezone.localtime().date()
    out: list[dict[str, Any]] = []
    for company in Company.objects.filter(tribunal_verdicts__isnull=False).distinct():
        # Meta ordering -created_at ⇒ .first() es el veredicto más reciente.
        latest = (
            TribunalVerdict.objects.filter(company=company)
            .exclude(source__startswith="experiment:")
            .first()
        )
        if latest is None:  # filter(distinct) previene pero ty no lo ve
            continue
        age = (today - timezone.localtime(latest.created_at).date()).days
        if latest.verdict in BUY_LEVELS and age >= stale_days:
            out.append({"ticker": company.ticker, "verdict": latest.verdict, "age_days": age})
    out.sort(key=lambda r: -r["age_days"])
    return out


def confusion_matrix(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    passed = sum(1 for r in results if r.get("pass"))
    fp = [r for r in results if r.get("fp_grave")]
    fn = [r for r in results if r.get("fn")]
    return {
        "total": total,
        "passed": passed,
        "failed": total - passed,
        "accuracy": (passed / total) if total else 0.0,
        "fp_grave": len(fp),
        "fp_rate": (len(fp) / total) if total else 0.0,
        "fn": len(fn),
        "fn_rate": (len(fn) / total) if total else 0.0,
        "fp_tickers": [r["ticker"] for r in fp],
        "fn_tickers": [r["ticker"] for r in fn],
    }


def load_golden_set(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data["tickers"])
