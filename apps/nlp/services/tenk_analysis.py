"""Análisis Deep NLP del 10-K (F31.2): riesgo por sección en GPU local.

La extracción de dependencias estructurales vive en
apps/supply_chain/services/risk_extractor.py (F31.3, chunking por keywords);
aquí solo el scoring FinBERT sobre chunks de cada item.

ponytail: techo de 15 chunks por sección (≈15K chars) — suficiente para
Business/Risk/Legal completos y la apertura del MD&A; si se necesita el
MD&A íntegro, subir MAX_CHUNKS_PER_SECTION.
"""

from __future__ import annotations

from apps.filings.models import Filing10K

CHUNK_CHARS = 1000
MAX_CHUNKS_PER_SECTION = 15

SECTION_FIELDS: tuple[tuple[str, str], ...] = (
    ("item_1", "item_1_text"),
    ("item_1a", "item_1a_text"),
    ("item_3", "item_3_legal"),
    ("item_7", "item_7_mda"),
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
