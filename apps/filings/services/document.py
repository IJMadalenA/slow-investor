"""Extracción quirúrgica de secciones de filings anuales SEC (10-K/20-F).

Pipeline: URL de documento → fetch HTTP → strip HTML (stdlib) → sanitizar →
persistir en FilingDocument.full_text → extraer secciones form-aware.

El LLM de fase 2 recibe solo Item 1/1A (10-K) o Item 3/4 (20-F),
no el documento completo.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date
from html.parser import HTMLParser
from re import Pattern

import requests

from apps.core.services.client import UpstreamError
from apps.filings.models import Company, Filing, FilingDocument

SEC_USER_AGENT = {"User-Agent": "slow-investor research slow.investor@example.com"}

# Headings line-anchored, case-insensitive. \b tras el número excluye "Item 1A"
# de "Item 1" y "Item 10" de "Item 1". Sin requisito de puntuación: algunos
# filings (20-F) emiten headings secos ("Item 3").
BUSINESS_10K_RE: Pattern[str] = re.compile(r"^\s*item\s+1\b", re.IGNORECASE)
RISK_10K_RE: Pattern[str] = re.compile(r"^\s*item\s+1a\b", re.IGNORECASE)
# \b excluye "Item 7A" de "Item 7" y "Item 10" de "Item 1" (mismo mecanismo).
LEGAL_10K_RE: Pattern[str] = re.compile(r"^\s*item\s+3\b", re.IGNORECASE)
MDA_10K_RE: Pattern[str] = re.compile(r"^\s*item\s+7\b", re.IGNORECASE)
# 20-F (emisores extranjeros): algunos usan "Item 3/4", otros solo títulos
# ("Key Information", "Information on the Company" — p.ej. ASML).
RISK_20F_RE: Pattern[str] = re.compile(r"^\s*(?:item\s+3\b|key\s+information\b)", re.IGNORECASE)
BUSINESS_20F_RE: Pattern[str] = re.compile(
    r"^\s*(?:item\s+4\b|information\s+on\s+the\s+company\b)", re.IGNORECASE
)
NEXT_HEADING_RE: Pattern[str] = re.compile(
    r"^\s*(?:item\s+\d+[a-z]?\b|part\s+i{1,3}\b|information\s+on\s+the\s+company\b)",
    re.IGNORECASE,
)

# Fallbacks para 20-F "híbridos" (annual report + 20-F, p.ej. ASML): los headings
# del Form ("Key information") solo aparecen en la reference table (ToC); el
# contenido real usa títulos propios del annual report.
FALLBACK_RISK_20F_RE: Pattern[str] = re.compile(
    r"^\s*overview\s+of\s+risk\s+factors\b", re.IGNORECASE
)

MIN_SECTION_CHARS = 2000

_JUNK_LINE_RE: Pattern[str] = re.compile(r"^[\d\s.,%$()\[\]\u2013\u2014-]*$")

LATEST_FORMS = ("10-K", "20-F")


class FilingNotFoundError(LookupError):
    """Sin Company o sin 10-K/20-F ingerido para el ticker."""


class _TextExtractor(HTMLParser):
    """HTMLParser stdlib: texto con newlines en tags de bloque, ignora script/style."""

    BLOCK_TAGS = frozenset(
        {"p", "div", "tr", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in self.BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    def text(self) -> str:
        return "".join(self._parts)


def strip_html(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    return parser.text()


def sanitize_text(text: str) -> str:
    """Colapsa whitespace y descarta líneas sin letras (restos de tablas XBRL)."""
    out: list[str] = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line or _JUNK_LINE_RE.fullmatch(line):
            continue
        out.append(line)
    return "\n".join(out)


def _extract_section(text: str, start_re: Pattern[str], end_re: Pattern[str]) -> str:
    lines = text.splitlines()
    # Reverse scan: la última ocurrencia es el heading REAL del cuerpo,
    # no la entrada del Table of Contents (que siempre está al inicio).
    start: int | None = None
    for i in range(len(lines) - 1, -1, -1):
        if start_re.match(lines[i]):
            start = i
            break
    if start is None:
        # Fallback: heading embebido en línea (sin ancla ^, que requiere line-start).
        matches = list(re.finditer(start_re.pattern.lstrip("^"), text, start_re.flags))
        if not matches:
            return ""
        start = text[: matches[-1].start()].count("\n")
    for i in range(start + 1, len(lines)):
        if end_re.match(lines[i]):
            return "\n".join(lines[start:i]).strip()
    return "\n".join(lines[start:]).strip()


def extract_sections(text: str, form_type: str) -> dict[str, str]:
    if form_type == "20-F":
        sections = _extract_20f(text)
        sections["legal_proceedings"] = ""
        sections["mda"] = ""
        return sections
    return {
        "business": _extract_section(text, BUSINESS_10K_RE, NEXT_HEADING_RE),
        "risk_factors": _extract_section(text, RISK_10K_RE, NEXT_HEADING_RE),
        "legal_proceedings": _extract_section(text, LEGAL_10K_RE, NEXT_HEADING_RE),
        "mda": _extract_section(text, MDA_10K_RE, NEXT_HEADING_RE),
    }


def _extract_20f(text: str) -> dict[str, str]:
    business = _extract_section(text, BUSINESS_20F_RE, NEXT_HEADING_RE)
    risk = _extract_section(text, RISK_20F_RE, NEXT_HEADING_RE)
    # Híbrido (annual report + 20-F): si existen headings partidos, la sección
    # del cuerpo es mucho mayor que el slice del ToC de referencia.
    hybrid = _extract_hybrid_business(text)
    if len(hybrid) > len(business):
        business = hybrid
    if len(risk) < MIN_SECTION_CHARS:
        fallback = _extract_section(text, FALLBACK_RISK_20F_RE, NEXT_HEADING_RE)
        if len(fallback) > len(risk):
            risk = fallback
    return {"business": business, "risk_factors": risk}


def _extract_hybrid_business(text: str) -> str:
    """Sección "Our business" en annual reports que contienen el 20-F.

    Los headings reales de sección van partidos en dos líneas ("Our" /
    "business", "Financial" / "performance"); las listas de una sola línea
    ("Our business", "Financial performance") son running headers de página.
    """
    lines = text.splitlines()
    start: int | None = None
    for i in range(len(lines) - 1):
        if lines[i].strip().lower() == "our" and lines[i + 1].strip().lower() == "business":
            start = i
    if start is None:
        return ""
    for i in range(start + 2, len(lines) - 1):
        if (
            lines[i].strip().lower() == "financial"
            and lines[i + 1].strip().lower() == "performance"
        ):
            return "\n".join(lines[start:i]).strip()
    return "\n".join(lines[start:]).strip()


def build_document_url(filing: Filing) -> str:
    """Submission URL (`.../{accn}-index.htm`) → URL del documento primario.

    SEC usa el accession SIN guiones en las URLs de archivo.
    """
    base = filing.source_url
    if base.endswith("-index.htm"):
        base = base[: -len("-index.htm")]
    if not base or not filing.primary_document:
        return ""
    if base.endswith("/" + filing.accession_number):
        base = base[: -len(filing.accession_number)] + filing.accession_number.replace("-", "")
    return f"{base}/{filing.primary_document}"


def _http_get(url: str) -> str:
    try:
        response = requests.get(url, headers=SEC_USER_AGENT, timeout=60)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise UpstreamError(f"SEC document fetch failed: {url}") from exc
    return response.text


def fetch_document_text(filing: Filing, *, fetcher: Callable[[str], str] | None = None) -> str:
    url = build_document_url(filing)
    if not url:
        raise UpstreamError(f"sin URL de documento para {filing.accession_number}")
    raw = fetcher(url) if fetcher else _http_get(url)
    return sanitize_text(strip_html(raw))


@dataclass(frozen=True)
class FilingContext:
    ticker: str
    accession_number: str
    form_type: str
    filing_date: date | None
    primary_document: str
    sections: dict[str, str]
    char_counts: dict[str, int]


def get_latest_annual_context(
    ticker: str, *, fetcher: Callable[[str], str] | None = None
) -> FilingContext:
    """Último 10-K/20-F del ticker, con Item 1/1A (o 3/4) extraídos.

    El documento completo se persiste en FilingDocument.full_text una sola vez:
    fetch idempotente, la DB es el caché.
    """
    symbol = ticker.upper().strip()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        raise FilingNotFoundError(symbol)
    filing = (
        Filing.objects.filter(company=company, form_type__in=LATEST_FORMS)
        .order_by("-filing_date")
        .first()
    )
    if filing is None:
        raise FilingNotFoundError(symbol)
    document = FilingDocument.objects.filter(filing=filing).first()
    if document is None or not document.full_text:
        text = fetch_document_text(filing, fetcher=fetcher)
        document, _ = FilingDocument.objects.get_or_create(
            filing=filing,
            defaults={"document_type": filing.form_type, "full_text": text},
        )
    sections = extract_sections(document.full_text, filing.form_type)
    return FilingContext(
        ticker=company.ticker,
        accession_number=filing.accession_number,
        form_type=filing.form_type,
        filing_date=filing.filing_date,
        primary_document=filing.primary_document,
        sections=sections,
        char_counts={k: len(v) for k, v in sections.items()},
    )


def filing_context_to_dict(ctx: FilingContext) -> dict:
    return asdict(ctx)
