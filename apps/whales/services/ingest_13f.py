"""Ingesta 13F-HR (F56.b): holdings trimestrales de superinversores.

Cadena EDGAR (empíricamente verificada sobre Berkshire Q2 2026):
    submissions/CIK.json (form 13F-HR|13F-HR/A, reportDate)
      → dedupe por reportDate (la enmienda HR/A SIEMPRE gana sobre el HR
        original; a igual tipo, la fecha de filing más tardía)
      → index.json del accession → TODOS los .xml ≠ primary_doc.xml
        (filers grandes parten la tabla en varios ficheros)
      → parse infoTable (namespace thirteenf) → upsert idempotente.

Unidades: desde la actualización técnica 2023 de la SEC, `value` viene en
DÓLARES ENTEROS (verificado contra Berkshire Q2 2026: ALLY 12.5M shares =
$577M → $46/acción) — se guarda tal cual, SIN el x1000 convencional pre-2023.
sshPrnamtType: v1 solo 'SH' (acciones); 'PRN' (principal) excluido.
El XML NO trae ticker: issuer_ticker queda vacío (resolver = trabajo 56.d).
"""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.parse import quote

import httpx

from apps.core.services.client import fetch_cached
from apps.whales.models import Filer13FHolding, WatchedFiler

logger = logging.getLogger(__name__)

SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/{doc}"
# cik SIN padding en URLs de archive: EDGAR 301-redirecta el padded
INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/index.json"
SUBMISSIONS_TTL = 6 * 3600
INDEX_TTL = 30 * 86_400  # accessions archivados: inmutables

_XSL_SEGMENT = re.compile(r"xslF[^/]+/")


def _fetch_json(url: str) -> dict[str, Any]:
    resp = httpx.get(url, headers=_ua(), timeout=30.0)
    resp.raise_for_status()
    return resp.json()


def _fetch_text(url: str) -> str:
    resp = httpx.get(url, headers=_ua(), timeout=30.0)
    resp.raise_for_status()
    return resp.text


def _fetch_bytes(url: str) -> bytes:
    resp = httpx.get(url, headers=_ua(), timeout=30.0)
    resp.raise_for_status()
    return resp.content


def _ua() -> dict[str, str]:
    from apps.filings.services.document import SEC_USER_AGENT

    return SEC_USER_AGENT


def quarter_of(report_date: str) -> str:
    """'2026-06-30' → '2026Q2' (calendario natural, no fiscal del filer)."""
    year, month = int(report_date[:4]), int(report_date[5:7])
    return f"{year}Q{(month - 1) // 3 + 1}"


def previous_quarter(quarter: str) -> str:
    year, q = int(quarter[:4]), int(quarter[-1])
    return f"{year - 1}Q4" if q == 1 else f"{year}Q{q - 1}"


def latest_13f_accessions(cik: str, quarters: int = 2) -> list[dict[str, str]]:
    """Accessions 13F más recientes, UNO por reportDate (HR/A gana por fecha).

    Devuelve [{accession, report_date, quarter, filed}] ordenado desc.
    """
    payload = fetch_cached(
        f"sec:submissions:{cik}",
        lambda: _fetch_json(SUBMISSIONS_URL.format(cik=cik)),
        ttl=SUBMISSIONS_TTL,
    )
    recent = payload.get("filings", {}).get("recent", {})
    best: dict[str, dict[str, str]] = {}
    for i, form in enumerate(recent.get("form", [])):
        if form not in ("13F-HR", "13F-HR/A"):
            continue
        report_date = recent.get("reportDate", [""] * len(recent["form"]))[i]
        if not report_date:
            continue
        filed = recent.get("filingDate", [""] * len(recent["form"]))[i]
        candidate = {
            "accession": recent["accessionNumber"][i],
            "report_date": report_date,
            "quarter": quarter_of(report_date),
            "filed": filed,
        }
        current = best.get(report_date)
        # B5: prioridad de tipo PRIMERO (la enmienda es la verdad oficial aunque
        # su fecha de filing sea anterior a la del HR original); a igual tipo,
        # gana la fecha de filing más tardía.
        candidate_priority = form == "13F-HR/A"
        current_priority = current is not None and current["_is_amendment"]
        if (
            current is None
            or candidate_priority > current_priority
            or (candidate_priority == current_priority and filed > current["filed"])
        ):
            candidate["_is_amendment"] = candidate_priority
            best[report_date] = candidate
    ordered = sorted(best.values(), key=lambda c: c["report_date"], reverse=True)
    return [{k: v for k, v in c.items() if not k.startswith("_")} for c in ordered][
        : max(quarters, 1)
    ]


def resolve_info_tables(cik: str, accession: str) -> list[str]:
    """URLs de las tablas de información del accession: todo .xml salvo
    primary_doc (que es el cover con viewer XSL). Nunca lanza: [] si falla.
    B2: frontera dura — accession contra formato EDGAR y names sin traversal.
    """
    if not re.fullmatch(r"\d{6,10}-\d{2}-\d{6}", accession):
        logger.warning("13F %r: accession fuera de formato EDGAR — skip", accession)
        return []
    cik_int = int(cik)  # hallazgo real 56.b: EDGAR 301-redirecta el CIK padded
    nodash = accession.replace("-", "")
    index_url = INDEX_URL.format(cik=cik_int, nodash=nodash)
    try:
        payload = json.loads(
            fetch_cached(f"sec:13findex:{nodash}", lambda: _fetch_text(index_url), ttl=INDEX_TTL)
        )
    except Exception:
        logger.warning("13F %s: index.json inaccesible", accession, exc_info=True)
        return []
    urls: list[str] = []
    for item in payload.get("directory", {}).get("item", []):
        if not isinstance(item, dict):  # cazado por test: items raros del index
            continue
        name = str(item.get("name", ""))
        if name.startswith("/") or ".." in name:
            logger.warning("13F %s: nombre con traversal (%r) — skip", accession, name)
            continue
        if not name.lower().endswith(".xml") or name == "primary_doc.xml":
            continue
        urls.append(
            ARCHIVE_URL.format(cik=cik_int, nodash=nodash, doc=quote(_XSL_SEGMENT.sub("", name)))
        )
    return urls


_NAME_SUFFIXES = (
    "INC",
    "CORP",
    "LTD",
    "PLC",
    "LLC",
    "CO",
    "SA",
    "NV",
    "CLASS A",
    "CLASS B",
    "NEW",
    "DEL",
)


def _normalize_company_name(raw: str) -> str:
    """'Apple Inc.' → 'APPLE INC' — punto final fuera, mayúsculas."""
    return raw.strip().upper().rstrip(". ").strip()


def resolve_issuer_ticker(issuer_name: str) -> str | None:
    """Ticker de una empresa por matching normalizado de nombre (F56.d).

    El 13F no trae ticker — el resolver cruza issuer_name contra
    Company.name. Ranking: match normalizado exacto primero (el nombre
    completo manda sobre el limpio para no caer en micro-caps homónimas
    como la APPLE real que no es Apple Inc.), luego el primer icontains.
    """
    from apps.filings.models import Company

    full = _normalize_company_name(issuer_name)
    cleaned = full
    for suffix in sorted(_NAME_SUFFIXES, key=len, reverse=True):
        if cleaned.endswith(" " + suffix):
            cleaned = cleaned[: -len(suffix) - 1].strip()
    if not cleaned:
        return None

    candidates = list(Company.objects.filter(name__icontains=cleaned).order_by("name", "ticker"))
    exact = [c for c in candidates if _normalize_company_name(c.name or "") in (full, cleaned)]
    if exact:
        return exact[0].ticker
    return candidates[0].ticker if candidates else None


def parse_info_table(xml_bytes: bytes) -> list[dict[str, Any]]:
    """Holdings SH de una informationTable. [] si corrupto o vacío."""

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        logger.warning("13F informationTable corrupta: skip", exc_info=True)
        return []

    def value_of(node: Any, local_name: str) -> str:
        for el in node.iter() if node is not None else []:
            if el.tag == local_name or el.tag.endswith("}" + local_name):
                return (el.text or "").strip()
        return ""

    rows: list[dict[str, Any]] = []
    for table in root.iter():
        if not table.tag.endswith("infoTable"):
            continue
        if value_of(table, "sshPrnamtType").upper() != "SH":
            continue
        shares = _to_int(value_of(table, "sshPrnamt"))
        value_usd = _to_int(value_of(table, "value"))
        if shares is None or value_usd is None:
            continue
        rows.append(
            {
                "issuer_name": value_of(table, "nameOfIssuer")[:200],
                "cusip": value_of(table, "cusip"),
                "shares": shares,
                # Hallazgo real 56.b: desde la actualización técnica 2023 de la
                # SEC, `value` viene en DÓLARES enteros (no miles — la sabiduría
                # convencional pre-2023 inflaba x1000 y daba billones falsos).
                "value_usd": value_usd,
            }
        )
    return rows


def _to_int(raw: str) -> int | None:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return None


def ingest_filer(filer: WatchedFiler, quarters: int = 2) -> dict[str, int]:
    """Upsert idempotente de los últimos N trimestres de un filer. Nunca lanza."""
    totals = {"created": 0, "updated": 0}
    try:
        targets = latest_13f_accessions(filer.cik, quarters)
    except Exception:
        # Cazado por test: el submissions caído no rompe el contrato nunca-lanza.
        logger.warning("13F %s: submissions inaccesible — skip", filer.cik, exc_info=True)
        return totals
    for target in targets:
        quarter = target["quarter"]
        for xml_url in resolve_info_tables(filer.cik, target["accession"]):
            nodash = target["accession"].replace("-", "")
            key = f"sec:13ftable:{nodash}:{xml_url.rsplit('/', 1)[-1]}"
            try:
                xml_bytes = fetch_cached(key, lambda u=xml_url: _fetch_bytes(u), ttl=INDEX_TTL)
            except Exception:
                logger.warning("13F %s tabla inaccesible: skip", target["accession"], exc_info=True)
                continue
            for row in parse_info_table(xml_bytes):
                _, created_flag = Filer13FHolding.objects.update_or_create(
                    filer=filer,
                    quarter=quarter,
                    issuer_name=row["issuer_name"],
                    cusip=row["cusip"],
                    defaults={
                        "shares": row["shares"],
                        "value_usd": row["value_usd"],
                        "issuer_ticker": resolve_issuer_ticker(row["issuer_name"]) or "",
                    },
                )
                totals["created" if created_flag else "updated"] += 1
    return totals


def quarters_delta(filer: WatchedFiler) -> list[dict[str, Any]]:
    """Delta puro del último trimestre vs el inmediato anterior.

    Clasificación por fila: NEW (sin fila previa) · ADDED (más shares) ·
    REDUCED (menos shares, >0) · EXITED (estaba y ya no está) ·
    UNKNOWN_BASELINE (D8: el filer no tiene filas en el trimestre previo —
    no distinguible continuado vs nuevo; el consenso NO lo cuenta como
    señal de compra).
    """
    quarters = sorted(
        Filer13FHolding.objects.filter(filer=filer).values_list("quarter", flat=True).distinct(),
        reverse=True,
    )
    if not quarters:
        return []
    latest = quarters[0]
    previous = previous_quarter(latest)
    baseline_known = Filer13FHolding.objects.filter(filer=filer, quarter=previous).exists()
    current_rows = Filer13FHolding.objects.filter(filer=filer, quarter=latest)
    previous_rows = {
        (h.issuer_name, h.cusip): h
        for h in Filer13FHolding.objects.filter(filer=filer, quarter=previous)
    }

    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for h in current_rows:
        key = (h.issuer_name, h.cusip)
        seen.add(key)
        old = previous_rows.get(key)
        if old is None:
            # D8: sin baseline del trimestre previo, un holding presente puede
            # ser continuado — no hay verdad sobre si es compra nueva.
            action = "NEW" if baseline_known else "UNKNOWN_BASELINE"
        elif h.shares > old.shares:
            action = "ADDED"
        elif h.shares < old.shares:
            action = "REDUCED"
        else:
            continue  # sin cambio: no es señal
        out.append(
            {
                "quarter": latest,
                "issuer_name": h.issuer_name,
                "cusip": h.cusip,
                "action": action,
                "shares": h.shares,
                "shares_prev": old.shares if old else 0,
                "value_usd": h.value_usd,
            }
        )
    for key, old in previous_rows.items():
        if key not in seen:
            out.append(
                {
                    "quarter": latest,
                    "issuer_name": old.issuer_name,
                    "cusip": old.cusip,
                    "action": "EXITED",
                    "shares": 0,
                    "shares_prev": old.shares,
                    "value_usd": 0,
                }
            )
    out.sort(key=lambda r: r["value_usd"], reverse=True)
    return out
