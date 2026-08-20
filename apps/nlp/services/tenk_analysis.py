"""Análisis Deep NLP del 10-K (F31.2): GPU local + extracción de dependencias.

Dos capas sobre el texto extraído en F31.1 (Filing10K):
1. Riesgo por sección (RTX 5070 Ti): FinBERT sobre chunks de cada item →
   media de polaridad; negativa = sección con carga de riesgo alta.
2. Dependencias estructurales (LLM): clientes con concentración >10%,
   cuellos de botella de proveedores y cisnes negros legales (Item 3).

ponytail: techo de 15 chunks por sección (≈15K chars) — suficiente para
Business/Risk/Legal completos y la apertura del MD&A; si se necesita el
MD&A íntegro, subir MAX_CHUNKS_PER_SECTION.
"""

from __future__ import annotations

from typing import Any

from apps.filings.models import Filing10K

CHUNK_CHARS = 1000
MAX_CHUNKS_PER_SECTION = 15

SECTION_FIELDS: tuple[tuple[str, str], ...] = (
    ("item_1", "item_1_text"),
    ("item_1a", "item_1a_text"),
    ("item_3", "item_3_legal"),
    ("item_7", "item_7_mda"),
)

DEPENDENCY_SYSTEM = (
    "You are a forensic supply-chain analyst. From 10-K excerpts, extract "
    "structured dependencies. Respond with ONLY a JSON object with keys: "
    '"customers": [{"name": str, "concentration_pct": number|null, "evidence": str}], '
    '"suppliers": [{"name": str, "bottleneck": str|null, "evidence": str}], '
    '"legal_risks": [{"description": str, "severity": "low"|"medium"|"high"}]. '
    "HARD RULES: only entities explicitly mentioned in the excerpts; "
    "concentration_pct only when a number appears in the text; never invent."
)


def _chunks(text: str) -> list[str]:
    words = text.split()
    chunks: list[str] = []
    buf: list[str] = []
    size = 0
    for word in words:
        if size + len(word) + 1 > CHUNK_CHARS and buf:
            chunks.append(" ".join(buf))
            buf = []
            size = 0
        buf.append(word)
        size += len(word) + 1
    if buf:
        chunks.append(" ".join(buf))
    return chunks[:MAX_CHUNKS_PER_SECTION]


def section_risk_scores(record: Filing10K) -> dict[str, float | None]:
    """Media FinBERT por sección (GPU local vía nlp_engine). None si vacía."""
    from apps.nlp.services.sentiment import _engine_scores

    result: dict[str, float | None] = {}
    for key, field in SECTION_FIELDS:
        chunks = _chunks(getattr(record, field) or "")
        if not chunks:
            result[key] = None
            continue
        scores = _engine_scores(chunks)
        result[key] = sum(scores) / len(scores)
    return result


def extract_dependencies(record: Filing10K, *, model: str | None = None) -> dict[str, Any]:
    """Clientes >10%, cuellos de proveedores y riesgos legales vía LLM."""
    from apps.supply_chain.services.llm import complete_json

    excerpts = {
        "item_1": (record.item_1_text or "")[:4000],
        "item_1a": (record.item_1a_text or "")[:4000],
        "item_3": (record.item_3_legal or "")[:2000],
        "item_7": (record.item_7_mda or "")[:2000],
    }
    user = "\n\n".join(f"=== {key.upper()} ===\n{value}" for key, value in excerpts.items())
    payload = complete_json(DEPENDENCY_SYSTEM, user, model=model)
    return {
        "customers": payload.get("customers", []) or [],
        "suppliers": payload.get("suppliers", []) or [],
        "legal_risks": payload.get("legal_risks", []) or [],
    }
