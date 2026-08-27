"""Convicción interna (Fase 44): compras open-market de insiders vía Form 4.

Cadena soberana SEC, cero dependencias nuevas:
    submissions/CIK.json → filings form="4" recientes → primary_doc.xml
    → Table I filtrada: código 'P' (open market), adquirido, precio > 0.

El código 'A' queda EXCLUIDO por diseño: es "Grant/award Rule 16b-3"
(concesiones exentas de compensación), no compra con dinero propio.
Nunca lanza: XML corrupto o filing inaccesible = warning y skip (regla de la casa).
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote

import httpx
from django.db.models import Count, Sum
from django.utils import timezone

from apps.core.services.client import fetch_cached
from apps.filings.models import Company, InsiderTransaction
from apps.filings.services.document import SEC_USER_AGENT

logger = logging.getLogger(__name__)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/{doc}"
INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{accession_nodash}/index.json"
LOOKBACK_DAYS = 90
MAX_FILINGS = 50
SUBMISSIONS_TTL = 6 * 3600
XML_TTL = 30 * 86_400  # un filing archivado es inmutable
INDEX_TTL = 30 * 86_400  # idem: los accessions archivados no cambian

# Hallazgo empírico 56.a: el primaryDocument de los Form 4 llega con prefijo
# del viewer XSLT de EDGAR (xslF345X06/, xslF345X03/, ...) — descargarlo
# devuelve HTML renderizado y ET explota con "mismatched tag". El XML crudo
# vive en el mismo accession SIN ese segmento de path.
_XSL_SEGMENT = re.compile(r"xslF[^/]+/")


def _fetch_json(url: str) -> dict[str, Any]:
    resp = httpx.get(url, headers=SEC_USER_AGENT, timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _fetch_xml(url: str) -> bytes:
    resp = httpx.get(url, headers=SEC_USER_AGENT, timeout=30.0)
    resp.raise_for_status()
    return resp.content


def _recent_form4s(cik: str | None, today: date) -> list[dict[str, str]]:
    """Form 4 dentro del lookback: [{accession, document, filed}]."""
    if not cik:
        return []
    payload = fetch_cached(
        f"sec:submissions:{int(str(cik)):010d}",
        lambda: _fetch_json(SUBMISSIONS_URL.format(cik=int(cik))),
        ttl=SUBMISSIONS_TTL,
    )
    recent = payload.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    accessions = recent.get("accessionNumber", [])
    documents = recent.get("primaryDocument", [])
    filed_list = recent.get("filingDate", [])
    cutoff = today - timedelta(days=LOOKBACK_DAYS)
    out: list[dict[str, str]] = []
    for form, accession, document, filed in zip(
        forms, accessions, documents, filed_list, strict=False
    ):
        if form != "4":
            continue
        try:
            filing_date = date.fromisoformat(filed)
        except (TypeError, ValueError):
            continue
        if filing_date < cutoff or not document or not accession:
            continue
        out.append({"accession": accession, "document": document, "filed": filed})
        if len(out) >= MAX_FILINGS:
            break
    return out


def _value_of(node: ET.Element | None, local_name: str) -> str:
    """Texto del primer descendiente cuyo tag termina en local_name."""
    for el in node.iter() if node is not None else []:
        if el.tag == local_name or el.tag.endswith("}" + local_name):
            return (el.text or "").strip()
    return ""


def _num_value(node: ET.Element | None, local_name: str) -> float | None:
    raw = _value_of(node, local_name)
    try:
        return float(raw)
    except ValueError:
        return None


def _resolve_form4_xml_url(cik_int: int, accession: str, document: str) -> str | None:
    """URL del XML crudo de un Form 4 (F56.a). None si no hay candidato.

    1) Quita cualquier segmento de viewer XSLT (`xslF345X06/wk-form4.xml` →
       `wk-form4.xml`) — descargaba HTML renderizado.
    2) Si el doc resultante no es .xml (raro, pero hay primaries .html),
       consulta index.json del accession y elige el *.xml del filing.
    """
    nodash = accession.replace("-", "")
    cleaned = _XSL_SEGMENT.sub("", document)  # sin lstrip: "/abs" se rechaza abajo
    # Hardening de frontera (B2): accession y doc vienen del JSON de SEC
    # (confiable), pero se valida el formato antes de construir URLs que
    # fetch_cached descargará — sin traversal ni caracteres ajenos a EDGAR.
    if (
        not re.fullmatch(r"\d{6,10}-\d{2}-\d{6}", accession)
        or ".." in cleaned
        or cleaned.startswith("/")
    ):
        logger.warning("Form 4 %s: formato de accession/document fuera de EDGAR — skip", accession)
        return None
    if cleaned.endswith(".xml"):
        return ARCHIVE_URL.format(cik_int=cik_int, accession_nodash=nodash, doc=cleaned)

    index_url = INDEX_URL.format(cik_int=cik_int, accession_nodash=nodash)
    try:
        payload = fetch_cached(
            f"sec:form4index:{nodash}",
            lambda: json.loads(_fetch_json_raw(index_url).text),
            ttl=INDEX_TTL,
        )
    except Exception:
        logger.warning("Form 4 %s: index.json inaccesible — skip", accession, exc_info=True)
        return None
    candidates = [
        item.get("name", "")
        for item in payload.get("directory", {}).get("item", [])
        if isinstance(item, dict) and str(item.get("name", "")).lower().endswith(".xml")
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda name: ("form4" not in name.lower(), name))
    return ARCHIVE_URL.format(cik_int=cik_int, accession_nodash=nodash, doc=quote(candidates[0]))


def _fetch_json_raw(url: str) -> httpx.Response:
    resp = httpx.get(url, headers=SEC_USER_AGENT, timeout=30.0)
    resp.raise_for_status()
    return resp


def parse_form4(xml_bytes: bytes) -> list[dict[str, Any]]:
    """Compras P válidas del ownership.xml. [] si corrupto o nada pasa el filtro."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        logger.warning("Form 4 XML corrupto: skip", exc_info=True)
        return []

    name = ""
    role = ""
    flags = {"is_director": False, "is_officer": False, "is_ten_pct": False}
    owner_nodes = [
        el
        for el in root.iter()
        if el.tag.endswith("reportingOwner") and not el.tag.endswith("reportingOwnerId")
    ]
    for owner in owner_nodes[:1]:
        ident = next((el for el in owner.iter() if el.tag.endswith("reportingOwnerId")), None)
        if ident is not None:
            name = _value_of(ident, "reportingOwnerName")
        rel = next(
            (el for el in owner.iter() if el.tag.endswith("reportingOwnerRelationship")),
            None,
        )
        if rel is not None:
            flags["is_director"] = _value_of(rel, "isDirector").lower() == "true"
            flags["is_officer"] = _value_of(rel, "isOfficer").lower() == "true"
            flags["is_ten_pct"] = _value_of(rel, "isTenPercentOwner").lower() == "true"
            role = _value_of(rel, "officerTitle")

    transactions: list[dict[str, Any]] = []
    table = next((el for el in root.iter() if el.tag.endswith("nonDerivativeTable")), None)
    index = 0
    for tx in table.iter() if table is not None else []:
        if not (tx.tag.endswith("nonDerivativeTransaction")):
            continue
        row_index = index
        index += 1
        code = _value_of(tx, "transactionCode").upper()
        acq_node = next(
            (el for el in tx.iter() if el.tag.endswith("transactionAcquiredDisposedCode")),
            None,
        )
        acquired = _value_of(acq_node, "value").upper()
        shares_node = next((el for el in tx.iter() if el.tag.endswith("transactionShares")), None)
        price_node = next((el for el in tx.iter() if el.tag.endswith("pricePerShare")), None)
        shares = _num_value(shares_node, "value")
        price = _num_value(price_node, "value")
        if code != "P" or acquired not in ("", "A"):
            continue
        if shares is None or shares <= 0 or price is None or price <= 0:
            continue
        raw_date = _value_of(
            next((el for el in tx.iter() if el.tag.endswith("transactionDate")), None), "value"
        )
        try:
            tdate = date.fromisoformat(raw_date[:10])
        except ValueError:
            continue
        security_node = next((el for el in tx.iter() if el.tag.endswith("securityTitle")), None)
        transactions.append(
            {
                "row_index": row_index,
                "transaction_date": tdate,
                "reporter_name": name,
                "reporter_role": role,
                **flags,
                "security_title": _value_of(security_node, "value"),
                "shares": shares,
                "price_per_share": price,
                "total_value": round(shares * price, 2),
            }
        )
    return transactions


def insider_summary(ticker: str, days: int = LOOKBACK_DAYS) -> dict[str, Any]:
    """Agregado de compras P recientes + últimas transacciones (F44/F46).

    Ticker desconocido → agregado en cero con error marcado (nunca lanza).
    """
    symbol = ticker.strip().upper()
    company = Company.objects.filter(ticker=symbol).first()
    if company is None:
        return {
            "ticker": symbol,
            "purchases_count": 0,
            "total_value_usd": 0.0,
            "recent": [],
            "error": f"empresa no ingerida: {symbol}",
        }
    since = timezone.now().date() - timedelta(days=max(days, 1))
    rows = InsiderTransaction.objects.filter(company=company, transaction_date__gte=since).order_by(
        "-transaction_date"
    )
    agg = rows.aggregate(count=Count("id"), value=Sum("total_value"))
    recent = [
        {
            "transaction_date": str(row.transaction_date),
            "reporter": row.reporter_name,
            "role": row.reporter_role,
            "shares": row.shares,
            "price_per_share": row.price_per_share,
            "total_value": row.total_value,
        }
        for row in rows[:3]
    ]
    return {
        "ticker": symbol,
        "purchases_count": agg["count"] or 0,
        "total_value_usd": float(agg["value"] or 0),
        "recent": recent,
    }


def conviction_note(ticker: str, days: int = LOOKBACK_DAYS) -> str:
    """Línea CONVICCIÓN INTERNA para el contexto del Quant (F44). Vacía sin ticker."""
    company = Company.objects.filter(ticker=ticker.strip().upper()).first()
    if company is None:
        return ""
    since = timezone.now().date() - timedelta(days=days)
    rows = InsiderTransaction.objects.filter(company=company, transaction_date__gte=since)
    agg = rows.aggregate(count=Count("id"), value=Sum("total_value"))
    if not agg["count"]:
        return f"CONVICCIÓN INTERNA (Form 4, últimos {days}d): sin compras open-market registradas."
    roles = rows.values("reporter_role").annotate(value=Sum("total_value")).order_by("-value")[:3]
    detail = ", ".join(
        f"{r['reporter_role'] or 'sin cargo'} ${r['value'] or 0:,.0f}" for r in roles
    )
    return (
        f"CONVICCIÓN INTERNA (Form 4, últimos {days}d): {agg['count']} compras "
        f"código-P por ${agg['value'] or 0:,.0f} totales ({detail})."
    )


def ingest_insiders(ticker: str) -> dict[str, int]:
    """Ingresa las compras P recientes de los insiders de un ticker. Nunca lanza."""
    company = Company.objects.filter(ticker=ticker.strip().upper()).first()
    if company is None or not company.cik:
        return {"created": 0, "updated": 0, "filings_seen": 0}
    try:
        cik_int = int(str(company.cik).strip())
    except ValueError:
        # B1: CIK malformado en BD (CharField libre) — contrato nunca-lanza
        # intacto ANTES de tocar _recent_form4s (que también hace int()).
        logger.warning("%s - CIK no numérico (%r): insiders skip", ticker, company.cik)
        return {"created": 0, "updated": 0, "filings_seen": 0}
    today = timezone.now().date()
    filings = _recent_form4s(company.cik, today)
    created = updated = 0
    for entry in filings:
        xml_url = _resolve_form4_xml_url(cik_int, entry["accession"], entry["document"])
        if xml_url is None:
            logger.warning("%s - Form 4 %s sin XML resoluble: skip", ticker, entry["accession"])
            continue
        nodash = entry["accession"].replace("-", "")
        try:
            xml_bytes = fetch_cached(
                f"sec:form4:{nodash}", lambda u=xml_url: _fetch_xml(u), ttl=XML_TTL
            )
        except Exception:
            logger.warning(
                "%s - Form 4 %s inaccesible: skip", ticker, entry["accession"], exc_info=True
            )
            continue
        for row in parse_form4(xml_bytes):
            _, created_flag = InsiderTransaction.objects.update_or_create(
                accession_number=entry["accession"],
                row_index=row.pop("row_index"),
                defaults={
                    "company": company,
                    "filing_date": date.fromisoformat(entry["filed"]),
                    **row,
                },
            )
            if created_flag:
                created += 1
            else:
                updated += 1
    return {"created": created, "updated": updated, "filings_seen": len(filings)}
