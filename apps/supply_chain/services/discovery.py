"""Descubrimiento proactivo (Fase 57, Bloque C): ordo amoris de la cadena.

El radar de cuellos de botella no espera a que el operador introduzca un
ticker: recorre el grafo proveedor→cliente ya extraído de los 10-Ks, resuelve
los proveedores más dependidos (alto in-degree), los cruza con el filtro de
sustancia (FCF yield, D/E, capitalización) y el filtro de accidente (ruido
mediático vía SearXNG). Los supervivientes entran en la DiscoveryQueue para
que el Tribunal los destripe con contexto máximo y techo de volumen.

Studiositas, no curiositas: calidad extrema, volumen mínimo.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.supply_chain.models import DiscoveryQueue, SupplierMention

# Umbrales del radar (Fase 57, firmados): 1 cliente no es cuello de botella;
# ≥4 titulares de 7 es una empresa "de moda" (curiositas del mercado).
MIN_IN_DEGREE = 2
NOISE_MAX = 4
FCF_YIELD_MIN = 0.08
DEBT_EQUITY_MAX = 1.0
MAX_MARKET_CAP = 50_000_000_000
VERDICT_FRESH_DAYS = 180

_LEGAL_TOKENS = (
    "inc",
    "ltd",
    "llc",
    "plc",
    "corp",
    "corporation",
    "co",
    "ag",
    "sa",
    "nv",
    "gmbh",
    "pty",
    "kga",
)


def normalize_name(raw: str) -> str:
    """Minúsculas, sin puntuación y sin sufijos legales finales (idempotente)."""
    cleaned = re.sub(r"[^\w\s]", " ", (raw or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    changed = True
    while changed:
        changed = False
        for token in _LEGAL_TOKENS:
            if cleaned.endswith(f" {token}"):
                cleaned = cleaned[: -len(token) - 1].strip()
                changed = True
    return cleaned


def centrality_index() -> dict[str, dict[str, Any]]:
    """In-degree por proveedor normalizado: una sola query, agrupado en Python.

    ponytail: la normalización de nombres no se expresa en SQL portable; a la
    escala del corpus (miles de menciones) una query plana + agrupación local
    es la forma más simple y sin N+1. Si el corpus crece 100x, migrar a una
    columna normalizada materializada + GROUP BY nativo.
    """
    rows = SupplierMention.objects.values_list("name", "extraction__company_id")
    index: dict[str, dict[str, Any]] = {}
    for name, company_id in rows:
        key = normalize_name(name)
        if not key:
            continue
        entry = index.setdefault(key, {"names": set(), "clients": set()})
        entry["names"].add(name.strip())
        entry["clients"].add(company_id)
    return {k: v for k, v in index.items() if len(v["clients"]) >= MIN_IN_DEGREE}


def resolve_companies(supplier_key: str, companies: list[Any]) -> list[Any]:
    """Resolución nombre→empresas: exacto primero, contains bidireccional después.

    Solo match unívoco pasa: ambigüedad o ausencia → el proveedor no es
    evaluable (normalmente no cotiza en EE.UU.) y se ignora sin forzar.
    """
    exact = [
        c
        for c in companies
        if normalize_name(c.name) == supplier_key or c.ticker.lower() == supplier_key
    ]
    if exact:
        return exact
    fuzzy = [
        c
        for c in companies
        if supplier_key
        and c.name
        and (supplier_key in normalize_name(c.name) or normalize_name(c.name) in supplier_key)
    ]
    return fuzzy


def passes_substance(company: Any) -> tuple[bool, dict[str, Any]]:
    """Filtro de sustancia: FCF yield > 8%, D/E < 1, mcap ≤ $50B.

    SIC financiero excluido de raíz: sin FCF no hay ancla de sustancia (misma
    categoría que fair_value). Reutiliza _db_metrics del screener (DRY).
    """
    from apps.fundamentals.services.scoring import is_financial_sic
    from apps.market.services.screener import _db_metrics

    if is_financial_sic(company.sic or ""):
        return False, {"reason": "sector financiero: sin ancla de FCF"}
    metrics = _db_metrics(company)
    if metrics is None:
        return False, {"reason": "sin statements completos"}
    fcf = metrics.get("fcfYieldTTM")
    if fcf is None or fcf <= FCF_YIELD_MIN:
        return False, {"reason": f"FCF yield insuficiente ({fcf})", "metrics": metrics}
    debt = metrics.get("debtToEquityTTM")
    if debt is None or debt >= DEBT_EQUITY_MAX:
        return False, {"reason": f"D/E alto ({debt})", "metrics": metrics}
    mcap = metrics.get("marketCapTTM")
    if mcap is None or mcap <= 0 or mcap > MAX_MARKET_CAP:
        return False, {"reason": f"market cap fuera de rango ({mcap})", "metrics": metrics}
    return True, {"metrics": metrics}


def has_recent_verdict(company_id: Any) -> bool:
    """Veredicto en los últimos VERDICT_FRESH_DAYS: ya lo conocemos."""
    from apps.supply_chain.models import TribunalVerdict

    since = timezone.now() - timedelta(days=VERDICT_FRESH_DAYS)
    return TribunalVerdict.objects.filter(company_id=company_id, created_at__gte=since).exists()


def is_structurally_blocked(ticker: str) -> bool:
    from apps.filings.models import IngestionBlock

    return IngestionBlock.objects.filter(ticker=ticker.upper()).exists()


def run_discovery_scanner() -> dict[str, Any]:
    """Escaneo completo del grafo: centralidad → resolución → sustancia → ruido.

    Nunca lanza por datos sucios: cada descarte queda contado con su razón.
    Idempotente: re-escanear no re-encola (OneToOne por empresa).
    """
    from apps.filings.models import Company
    from apps.market.services.news import get_company_news

    stats: dict[str, Any] = {
        "central_groups": 0,
        "resolved": 0,
        "rejected": [],
        "already_queued": 0,
        "enqueued": [],
    }
    index = centrality_index()
    stats["central_groups"] = len(index)
    companies = list(Company.objects.all())
    if not companies:
        return stats

    for supplier_key, entry in sorted(index.items()):
        matches = resolve_companies(supplier_key, companies)
        if len(matches) != 1:
            stats["rejected"].append(
                {
                    "supplier": supplier_key,
                    "reason": f"resolución no unívoca ({len(matches)} matches)",
                }
            )
            continue
        company = matches[0]
        stats["resolved"] += 1
        if has_recent_verdict(company.id) or is_structurally_blocked(company.ticker):
            stats["rejected"].append(
                {
                    "supplier": supplier_key,
                    "ticker": company.ticker,
                    "reason": "veredicto reciente o bloqueo estructural",
                }
            )
            continue
        ok, evidence = passes_substance(company)
        if not ok:
            stats["rejected"].append(
                {"supplier": supplier_key, "ticker": company.ticker, **evidence}
            )
            continue
        news = get_company_news(company.ticker, company.name or company.ticker)
        noise = len(news)
        if noise >= NOISE_MAX:
            stats["rejected"].append(
                {
                    "supplier": supplier_key,
                    "ticker": company.ticker,
                    "reason": f"ruido mediático ({noise} titulares)",
                }
            )
            continue
        _, created = DiscoveryQueue.objects.get_or_create(
            company=company,
            defaults={
                "supplier_name": sorted(entry["names"])[0],
                "centrality_score": len(entry["clients"]),
                "noise_score": noise,
                "detail": {"supplier_key": supplier_key, **evidence},
            },
        )
        if created:
            stats["enqueued"].append(
                {
                    "ticker": company.ticker,
                    "supplier_name": sorted(entry["names"])[0],
                    "centrality": len(entry["clients"]),
                    "noise": noise,
                }
            )
        else:
            stats["already_queued"] += 1
    return stats


DISCOVERY_WEEKLY_CAP = 5


def process_discovery_queue(limit: int = DISCOVERY_WEEKLY_CAP) -> dict[str, Any]:
    """Despierta al Tribunal para un máximo de 5 candidatos PENDING (cap duro).

    Orden por -centrality_score. Veredicto emitido (aunque sea TOXIC) →
    EVALUATED + SystemEvent; fallo técnico → REJECTED con el error en detail.
    Resumen consolidado por Telegram.
    """
    from apps.core.models import SystemEvent
    from apps.core.services.alerts import send_telegram_alert
    from apps.supply_chain.services.tribunal import evaluate_and_record

    effective = max(1, min(limit, DISCOVERY_WEEKLY_CAP))
    candidates = list(
        DiscoveryQueue.objects.filter(status=DiscoveryQueue.Status.PENDING)
        .select_related("company")
        .order_by("-centrality_score", "-created_at")[:effective]
    )
    evaluated: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for row in candidates:
        ticker = row.company.ticker
        try:
            result = evaluate_and_record(ticker, source="discovery")
        except Exception as exc:
            row.status = DiscoveryQueue.Status.REJECTED
            row.detail = {**row.detail, "error": str(exc)[:500]}
            row.processed_at = timezone.now()
            row.save(update_fields=["status", "detail", "processed_at", "updated_at"])
            rejected.append({"ticker": ticker, "error": str(exc)[:200]})
            continue
        row.status = DiscoveryQueue.Status.EVALUATED
        row.detail = {
            **row.detail,
            "verdict": result["verdict"],
            "model": result.get("model", ""),
            "rationale": result.get("rationale", ""),
        }
        row.processed_at = timezone.now()
        row.save(update_fields=["status", "detail", "processed_at", "updated_at"])
        SystemEvent.objects.create(
            company=row.company,
            kind=SystemEvent.Kind.DISCOVERY,
            message=(
                f"{ticker} veredicto {result['verdict']} "
                f"(centralidad {row.centrality_score} clientes)"
            ),
            payload={
                "ticker": ticker,
                "verdict": result["verdict"],
                "centrality": row.centrality_score,
                "source": "discovery",
            },
        )
        evaluated.append(
            {"ticker": ticker, "verdict": result["verdict"], "centrality": row.centrality_score}
        )

    lines = [
        f"🕵️‍♂️ DESCUBRIMIENTO: {e['ticker']} evaluado. Veredicto: {e['verdict']}. "
        f"Centralidad: {e['centrality']} clientes directos."
        for e in evaluated
    ]
    lines.extend(f"⛔ {r['ticker']}: evaluación falló — {r['error']}" for r in rejected)
    message = "\n".join(lines)
    alerted = bool(message) and send_telegram_alert(message)
    return {"evaluated": evaluated, "rejected": rejected, "message": message, "alerted": alerted}
