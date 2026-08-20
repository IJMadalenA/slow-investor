"""Extractor de dependencias del 10-K (F31.3): chunking guiado por keywords.

Reemplaza el truncado ciego del F31.2: solo los fragmentos con vocabulario de
riesgo de suministro/concentración entran al payload del LLM. De ~100K chars
brutos a ~10-15K de alta señal, con salida tipada estrictamente en Pydantic.
"""

from __future__ import annotations

import logging
import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from apps.filings.models import Filing10K
from apps.supply_chain.services.llm import complete_json

logger = logging.getLogger(__name__)

CHUNK_CHARS = 500
MAX_PAYLOAD_CHARS = 30000  # cortafuegos: si se alcanza, warning y corte.

KEYWORDS = (
    "supplier",
    "supply chain",
    "materials",
    "source",
    "rely on",
    "dependen",
    "shortage",
    "single-source",
    "vendor",
    "concentration",
    "customer",
)
KEYWORD_RE: re.Pattern[str] = re.compile("|".join(KEYWORDS), re.IGNORECASE)

# Two-pass chunking (F31.3.1): la cadena de suministro tiene prioridad absoluta
# sobre la concentración de ingresos cuando el payload se acerca al techo.
SUPPLY_KEYWORDS = (
    "supplier",
    "supply chain",
    "materials",
    "source",
    "shortage",
    "single-source",
    "vendor",
    "rely on",
)
CUSTOMER_KEYWORDS = ("customer", "concentration", "dependen")
SUPPLY_RE: re.Pattern[str] = re.compile("|".join(SUPPLY_KEYWORDS), re.IGNORECASE)
CUSTOMER_RE: re.Pattern[str] = re.compile("|".join(CUSTOMER_KEYWORDS), re.IGNORECASE)


class CustomerDependency(BaseModel):
    name: str
    concentration_pct: float | None = None
    evidence: str = ""


class SupplierDependency(BaseModel):
    name: str
    bottleneck: str | None = None
    evidence: str = ""


class LegalRisk(BaseModel):
    description: str = Field(
        description=(
            "Brief description of an ACTIVE litigation, lawsuit or federal "
            "investigation mentioned in Item 3. Never a hypothetical risk."
        )
    )
    severity: Literal["low", "medium", "high"] = Field(
        default="low",
        description="Materiality of the active proceeding, not its probability.",
    )


class RiskExtraction(BaseModel):
    customers: list[CustomerDependency] = Field(default_factory=list)
    suppliers: list[SupplierDependency] = Field(default_factory=list)
    legal_risks: list[LegalRisk] = Field(
        default_factory=list,
        description=(
            "ONLY extract active, ongoing litigation, lawsuits, or federal "
            "investigations specifically mentioned in Item 3. DO NOT include "
            "hypothetical risks, boilerplate warnings, or general operational "
            "threats from Item 1A. If there are no active major lawsuits, "
            "return an empty list [] without hesitation."
        ),
    )


SYSTEM_PROMPT = (
    "You are a ruthless corporate auditor. You must separate hypothetical fears "
    "from actual bleeding lawsuits. Empty arrays are perfectly acceptable and "
    "preferred over false positives — but ONLY for legal_risks. For customers "
    "and suppliers, extract EVERY explicitly mentioned dependency; never omit. "
    "Do not invent or infer legal risks if Item 3 is empty or trivial. From "
    "10-K excerpts containing supply-chain and customer-concentration language, "
    "extract structured dependencies. Respond with ONLY a JSON object matching "
    "this schema: "
    '{"customers": [{"name": str, "concentration_pct": number|null, "evidence": str}], '
    '"suppliers": [{"name": str, "bottleneck": str|null, "evidence": str}], '
    '"legal_risks": [{"description": str, "severity": "low"|"medium"|"high"}]}. '
    "HARD RULES: only entities explicitly mentioned in the excerpts; "
    "concentration_pct only when a number appears in the text; never invent. "
    "legal_risks must reference ACTIVE proceedings from Item 3 ONLY: no "
    "cyberattack hypotheticals, no environmental contingency boilerplate, no "
    "Item 1A warnings."
)


def _paragraph_chunks(text: str) -> list[str]:
    """Fragmentos lógicos por párrafos (líneas sanitizadas) de ~500 chars.

    Una línea nunca se parte en dos chunks: así un párrafo de ruido no
    contamina el fragmento del párrafo con keyword. Líneas >500 chars
    (raro tras sanitizar) se parten por palabras como fallback.
    """
    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for line in text.splitlines():
        stripped = " ".join(line.split())
        if not stripped:
            continue
        if len(stripped) > CHUNK_CHARS:
            if buf:
                chunks.append(" ".join(buf))
                buf = []
                size = 0
            for word in stripped.split():
                if size + len(word) + 1 > CHUNK_CHARS and buf:
                    chunks.append(" ".join(buf))
                    buf = []
                    size = 0
                buf.append(word)
                size += len(word) + 1
            continue
        if size + len(stripped) + 1 > CHUNK_CHARS and buf:
            chunks.append(" ".join(buf))
            buf = []
            size = 0
        buf.append(stripped)
        size += len(stripped) + 1
    if buf:
        chunks.append(" ".join(buf))
    return chunks


def keyword_chunks(text: str) -> list[str]:
    """Solo los fragmentos con vocabulario de suministro/concentración."""
    return [chunk for chunk in _paragraph_chunks(text) if KEYWORD_RE.search(chunk)]


def build_dependency_payload(record: Filing10K) -> str:
    """Super-resumen denso en dos pasadas (F31.3.1).

    Ronda 1 (picos y palas): chunks de suministro de Item 1 + Item 1A.
    Ronda 2 (concentración): chunks de clientes con el espacio restante.
    Si el techo se alcanza, el corte garantiza que la cadena de suministro
    ya entró. Item 3 va completo al final (sin competir por el techo).
    """
    parts: list[str] = []
    total = 0
    capped = False
    seen: set[str] = set()

    def collect(field: str, label: str, regex: re.Pattern[str]) -> None:
        nonlocal total, capped
        if capped:
            return
        for chunk in _paragraph_chunks(getattr(record, field) or ""):
            if chunk in seen or not regex.search(chunk):
                continue
            block = f"=== {label} ===\n{chunk}"
            if total + len(block) > MAX_PAYLOAD_CHARS:
                capped = True
                return
            seen.add(chunk)
            parts.append(block)
            total += len(block)

    collect("item_1_text", "ITEM 1", SUPPLY_RE)
    collect("item_1a_text", "ITEM 1A", SUPPLY_RE)
    collect("item_1_text", "ITEM 1", CUSTOMER_RE)
    collect("item_1a_text", "ITEM 1A", CUSTOMER_RE)
    if capped:
        logger.warning("payload de dependencias alcanzó MAX_PAYLOAD_CHARS=%d", MAX_PAYLOAD_CHARS)
    legal = (record.item_3_legal or "").strip()
    if legal:
        parts.append(f"=== ITEM 3 ===\n{legal}")
    return "\n...\n".join(parts)


def extract_dependencies(
    record: Filing10K, *, model: str | None = None, force: bool = False
) -> RiskExtraction:
    """Clientes >10%, cuellos de proveedores y riesgos legales vía LLM.

    Caché idempotente en record.dependencies_json (F31.4): si ya está poblado
    se devuelve sin tocar el LLM (force=True re-evalúa). Si el LLM se desvía
    del esquema, se devuelve una extracción vacía SIN persistir (reintento en
    la próxima llamada). Blindaje F31.5: sin Item 3 en el texto, legal_risks
    se fuerza a [] aunque el LLM alucine.
    """
    if not force and record.dependencies_json:
        try:
            return RiskExtraction.model_validate(record.dependencies_json)
        except ValidationError:
            logger.warning("caché de dependencias corrupta para %s, re-extracción", record)
    payload = build_dependency_payload(record)
    if not payload.strip():
        return RiskExtraction()
    raw = complete_json(SYSTEM_PROMPT, payload, model=model)
    try:
        extraction = RiskExtraction.model_validate(raw)
    except ValidationError:
        logger.warning("respuesta LLM inválida contra RiskExtraction: %s", str(raw)[:200])
        return RiskExtraction()
    if not (record.item_3_legal or "").strip():
        extraction.legal_risks = []
    record.dependencies_json = extraction.model_dump()
    record.save(update_fields=["dependencies_json"])
    return extraction


def summarize_dependencies(extraction: RiskExtraction) -> str:
    """Resumen compacto para el panel de evaluate y la inyección del tribunal."""
    lines: list[str] = []
    top_customers = [c for c in extraction.customers if c.concentration_pct is not None][:3]
    if not top_customers:
        top_customers = extraction.customers[:3]
    if top_customers:
        parts = []
        for c in top_customers:
            pct = f" [{c.concentration_pct:g}%]" if c.concentration_pct is not None else ""
            parts.append(f"{c.name}{pct}")
        lines.append("Clientes clave: " + "; ".join(parts))
    if extraction.suppliers:
        parts = []
        for s in extraction.suppliers[:5]:
            bottleneck = f" ({s.bottleneck})" if s.bottleneck else ""
            parts.append(f"{s.name}{bottleneck}")
        lines.append("Cuellos de suministro: " + "; ".join(parts))
    serious = [risk for risk in extraction.legal_risks if risk.severity in ("high", "medium")][:3]
    if serious:
        lines.append(
            "Riesgos legales: "
            + "; ".join(f"[{risk.severity}] {risk.description}" for risk in serious)
        )
    return "\n".join(lines)
