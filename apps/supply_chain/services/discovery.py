"""Descubrimiento proactivo (Fase 57, Bloque C): ordo amoris de la cadena.

El radar de cuellos de botella no espera a que el operador introduzca un
ticker: recorre el grafo proveedor→cliente ya extraído de los 10-Ks, resuelve
los proveedores más dependidos (alto in-degree), los cruza con el filtro de
sustancia (FCF yield, D/E, capitalización) y el filtro de accidente (ruido
mediático vía SearXNG). Los supervivientes entran en la DiscoveryQueue con una
puntuación determinista que jerarquiza el consumo y el top-5 semanal.

Studiositas, no curiositas: calidad extrema, volumen mínimo — sin techos
arriba de la jerarquía: si hay 10 candidatos extraordinarios, se informan 10.
"""

from __future__ import annotations

import logging
import re
import threading
from datetime import timedelta
from typing import Any

from django.utils import timezone

from apps.core.services.singleflight import SINGLE_FLIGHT_DISCOVERY, single_flight
from apps.supply_chain.models import DiscoveryQueue, SupplierMention

logger = logging.getLogger(__name__)

# Umbrales del radar (Fase 57, firmados): 1 cliente no es cuello de botella;
# ≥4 titulares de 7 es una empresa "de moda" (curiositas del mercado).
MIN_IN_DEGREE = 2
NOISE_MAX = 4
FCF_YIELD_MIN = 0.08
DEBT_EQUITY_MAX = 1.0
MAX_MARKET_CAP = 50_000_000_000
VERDICT_FRESH_DAYS = 180

# Protección por CORRIDA (anti-quiebra de OpenRouter), NO techo semanal: el
# descubrimiento semanal no tiene límite duro — lo ordena la puntuación.
# Fase X: ampliado de 5 a 10 evaluaciones MAGI por corrida.
DISCOVERY_RUN_CAP = 10
WEEKLY_TOP_N = 5

# Cerraduras del ciclo (Fase W, firmadas): cap semanal de análisis LLM y
# deadline GLOBAL del ciclo para acotar la latencia de la corrida síncrona
# (se aplica a TODAS las fases: EXPAND/FEED/SCAN/DRAIN — el deadline del FEED
# era insuficiente: un DRAIN con Tribunal lento desbordó el timeout de n8n).
# 3000s < 3600s (timeout n8n ya ampliado); deadline_hit reanuda si algo se corta.
# Decreto del operador (Bloque C, expansión): 25 análisis/50 min con el
# presupuesto SEPARADO del watchlist (solo extractions origin=discovery
# cuentan); DRAIN 10 MAGI.
DISCOVERY_FEED_CAP = 25
DISCOVERY_CYCLE_DEADLINE_S = 3000

# Memo de resolución fallida: un nombre ambiguo (ncr x3, cantor x6, marriott
# x2...) se re-intentaba en CADA ciclo contra el mapa SEC — gasto de red y
# telemetría congelada. Tras el primer fallo se memoiza 7 días (cache DB en
# prod, sobrevive reboots); el mapa SEC se re-consulta semanalmente por si
# cambia. Jamás se inventa identidad: solo se deja de insistir.
UNRESOLVED_MEMO_TTL_S = 7 * 24 * 3600

# Puntuación determinista (jerarquía, jamás veredicto): centralidad hasta 100,

# Puntuación determinista (jerarquía, jamás veredicto): centralidad hasta 100,
# exceso de FCF hasta 30, colchón de apalancamiento hasta 20, silencio hasta 12.
SCORE_CENTRALITY_MAX_CLIENTS = 10
SCORE_CENTRALITY_WEIGHT = 10
SCORE_FCF_WEIGHT = 500
SCORE_FCF_CAP = 30
SCORE_DEBT_WEIGHT = 30
SCORE_DEBT_CAP = 20
SCORE_NOISE_WEIGHT = 3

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


def _primary_rank(company: Any) -> tuple[int, int, int, str]:
    """Prelación del representante: exchange real > OTC, sin guion > sufijo,
    más corto > largo (determinista con desempate alfabético)."""
    ticker = getattr(company, "ticker", "") or ""
    exchange = (getattr(company, "exchange", "") or "").upper()
    return (
        0 if exchange and exchange != "OTC" else 1,
        0 if "-" not in ticker else 1,
        len(ticker),
        ticker,
    )


def _dedupe_identity(matches: list[Any]) -> list[Any]:
    """Colapsa filas del mismo emisor (mismo CIK) a su identidad única.

    Mismo CIK = misma persona legal ante la SEC: ORCL y ORCL-PD no son dos
    empresas, son dos cotizaciones de una. La prelación del representante es
    la cotización principal (_primary_rank). CIKs distintos o ausentes jamás
    se fusionan: la ambigüedad legal real sigue siendo información (decreto).
    """
    by_cik: dict[str, list[Any]] = {}
    singles: list[Any] = []
    for company in matches:
        cik = (getattr(company, "cik", "") or "").strip()
        if cik:
            by_cik.setdefault(cik, []).append(company)
        else:
            singles.append(company)
    return [min(group, key=_primary_rank) for group in by_cik.values()] + singles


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
    return [
        c
        for c in companies
        if supplier_key
        and c.name
        and (supplier_key in normalize_name(c.name) or normalize_name(c.name) in supplier_key)
    ]


def fuzzy_name_match(key: str, norm: str) -> bool:
    """Contención por TOKENS (Fase W, drill): el substring crudo casaba falsos
    positivos ('wiSTRON'→Tron Inc., 'aeroSTEM'→Stem Inc.). Identidad solo con
    frontera de palabra: los tokens del nombre corto ⊆ tokens del largo."""
    key_tokens = set(key.split())
    norm_tokens = set(norm.split())
    return (
        bool(key_tokens)
        and bool(norm_tokens)
        and (key_tokens <= norm_tokens or norm_tokens <= key_tokens)
    )


def _mention_groups() -> dict[str, dict[str, set[Any]]]:
    """Agrupa menciones por clave normalizada: {clave: {names, clients}}."""
    keys: dict[str, dict[str, set[Any]]] = {}
    for name, client_id in SupplierMention.objects.values_list("name", "extraction__company_id"):
        key = normalize_name(name)
        if not key:
            continue
        entry = keys.setdefault(key, {"names": set(), "clients": set()})
        entry["names"].add(name.strip())
        entry["clients"].add(client_id)
    return keys


def _company_index() -> tuple[dict[str, list[Any]], dict[str, Any], list[Any]]:
    """Índices de resolución (nombre normalizado, ticker) sobre todas las empresas."""
    from apps.filings.models import Company

    companies = list(Company.objects.all())
    by_name: dict[str, list[Any]] = {}
    by_ticker: dict[str, Any] = {}
    for c in companies:
        norm = normalize_name(c.name)
        if norm:
            by_name.setdefault(norm, []).append(c)
        by_ticker[c.ticker.lower()] = c
    return by_name, by_ticker, companies


def unresolved_supplier_names(min_clients: int = MIN_IN_DEGREE) -> list[str]:
    """Nombres de proveedor sin NINGUNA empresa que los resuelva (Fase W).

    Solo claves con >= min_clients clientes: un solo cliente es ruido, no
    presa. La lista alimenta expand_graph — la puerta de entrada del mundo.
    """
    by_name, by_ticker, companies = _company_index()
    norm_of = {c.id: normalize_name(c.name) for c in companies}
    unresolved: list[str] = []
    for key, entry in sorted(_mention_groups().items()):
        if len(entry["clients"]) < min_clients:
            continue
        matches = list(by_name.get(key, []))
        ticker_hit = by_ticker.get(key)
        if ticker_hit is not None and ticker_hit not in matches:
            matches.append(ticker_hit)
        if not matches:
            matches = [c for c in companies if c.name and fuzzy_name_match(key, norm_of[c.id])]
        matches = _dedupe_identity(matches)  # mismo CIK = misma identidad legal
        if not matches:
            unresolved.append(key)
    return unresolved


def centrality_candidates() -> tuple[dict[int, dict[str, Any]], list[dict[str, Any]], int]:
    """Resuelve PRIMERO y agrupa DESPUÉS (F57-Bis, H1): variantes de nombre del
    mismo proveedor se fusionan en un solo candidato con in-degree combinado.

    El filtro de in-degree se aplica SOLO tras fusionar: 'Fabrinet' (1 cliente)
    + 'fabrinet international' (otro cliente) son 2 clientes del mismo nodo.
    Devuelve (candidatos por company_id, claves ambiguas, no-evaluables). Un
    proveedor sin cotización en EE.UU. (p. ej. Zeiss SMT) no es un rechazo: es
    simplemente no evaluable y se cuenta aparte. Una query plana de menciones
    + resolución una vez por nombre distinto — sin N+1.
    ponytail: la normalización no se expresa en SQL portable y el pase fuzzy es
    O(nombres x empresas) sobre strings; si el corpus crece 100x, columna
    normalizada materializada + GROUP BY nativo o pg_trgm.
    """
    by_name, by_ticker, companies = _company_index()
    norm_of = {c.id: normalize_name(c.name) for c in companies}
    keys = _mention_groups()

    resolved: dict[int, dict[str, Any]] = {}
    ambiguous: list[dict[str, Any]] = []
    unresolvable = 0
    for key, entry in keys.items():
        matches = list(by_name.get(key, []))
        ticker_hit = by_ticker.get(key)
        if ticker_hit is not None and ticker_hit not in matches:
            matches.append(ticker_hit)
        if not matches:  # fuzzy contains bidireccional solo si no hay exacto
            matches = [c for c in companies if c.name and fuzzy_name_match(key, norm_of[c.id])]
        matches = _dedupe_identity(matches)  # mismo CIK = misma identidad legal
        if len(matches) != 1:
            if len(entry["clients"]) < MIN_IN_DEGREE and len(matches) < 2:
                continue  # ni ambiguo ni reportable: ruido de una sola mención
            if matches:
                logger.info("discovery: '%s' resolución no unívoca (%d)", key, len(matches))
                ambiguous.append(
                    {"supplier": key, "reason": f"resolución no unívoca ({len(matches)} matches)"}
                )
            else:
                unresolvable += 1  # proveedor sin cotización en EE.UU.: no evaluable
            continue
        company = matches[0]
        bucket = resolved.setdefault(
            company.id, {"company": company, "names": set(), "clients": set()}
        )
        bucket["names"] |= entry["names"]
        bucket["clients"] |= entry["clients"]
    candidates = {
        cid: bucket for cid, bucket in resolved.items() if len(bucket["clients"]) >= MIN_IN_DEGREE
    }
    return candidates, ambiguous, unresolvable


def discovery_score(centrality: int, metrics: dict[str, Any], noise: int) -> int:
    """Puntuación determinista de jerarquía: ordena la cola y el top semanal.

    Componentes acotados y sumables; jamás es un veredicto ni filtra: un score
    bajo solo significa 'después', no 'no'.
    """
    fcf = metrics.get("fcfYieldTTM")
    debt = metrics.get("debtToEquityTTM")
    score = min(centrality, SCORE_CENTRALITY_MAX_CLIENTS) * SCORE_CENTRALITY_WEIGHT
    if fcf is not None:
        score += min(max((fcf - FCF_YIELD_MIN) * SCORE_FCF_WEIGHT, 0), SCORE_FCF_CAP)
    if debt is not None:
        score += min(max((1 - debt) * SCORE_DEBT_WEIGHT, 0), SCORE_DEBT_CAP)
    score += max((NOISE_MAX - noise) * SCORE_NOISE_WEIGHT, 0)
    return round(score)


def passes_substance(company: Any) -> tuple[bool, dict[str, Any]]:
    """Filtro de sustancia: FCF yield > 8%, D/E < 1, mcap ≤ $50B.

    SIC financiero excluido de raíz: sin FCF no hay ancla de sustancia (misma
    categoría que fair_value). Reutiliza _db_metrics del screener (DRY).
    M1 (aceptado): _db_metrics tiene fallback a dei_shares_outstanding (SEC
    HTTP, cacheado y con timeout defensivo) cuando el statement no trae shares
    — el escáner puede tocar red por candidato sin shares declarados.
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
    return (
        TribunalVerdict.objects.filter(company_id=company_id, created_at__gte=since)
        .exclude(source__startswith="experiment:")
        .exists()
    )


def is_structurally_blocked(ticker: str) -> bool:
    from apps.filings.models import IngestionBlock

    return IngestionBlock.objects.filter(ticker=ticker.upper()).exists()


def run_discovery_scanner(*, needs_data_ids: set[Any] | None = None) -> dict[str, Any]:
    """Escaneo completo del grafo: centralidad → sustancia → ruido → cola.

    Nunca lanza por datos sucios: cada descarte queda contado con su razón.
    Idempotente: re-escanear no re-encola (OneToOne por empresa).

    needs_data_ids (Fase W): empresas recién auto-ingestidas SIN statements
    aún. 'Sin statements completos' no es un veredicto de sustancia, es
    ingesta pendiente: se encolan con la bandera needs_data y el DRAIN las
    alimenta vía evaluate_and_record. Las ya conocidas siguen rechazadas
    como siempre (su vacío es histórico, no nuevo).
    """
    from apps.market.services.news import get_company_news

    stats: dict[str, Any] = {
        "central_groups": 0,
        "resolved": 0,
        "unresolvable": 0,
        "rejected": [],
        "already_queued": 0,
        "enqueued": [],
    }
    candidates, ambiguous, unresolvable = centrality_candidates()
    stats["rejected"].extend(ambiguous)
    stats["unresolvable"] = unresolvable
    stats["central_groups"] = len(candidates)

    # Orden determinista: mayor in-degree primero, ticker como desempate.
    for cid in sorted(
        candidates, key=lambda c: (-len(candidates[c]["clients"]), candidates[c]["company"].ticker)
    ):
        bucket = candidates[cid]
        company = bucket["company"]
        stats["resolved"] += 1
        if has_recent_verdict(company.id) or is_structurally_blocked(company.ticker):
            stats["rejected"].append(
                {
                    "supplier": company.ticker,
                    "ticker": company.ticker,
                    "reason": "veredicto reciente o bloqueo estructural",
                }
            )
            continue
        ok, evidence = passes_substance(company)
        needs_data = bool(needs_data_ids) and company.id in (needs_data_ids or set())
        if not ok and not (needs_data and evidence.get("reason") == "sin statements completos"):
            stats["rejected"].append(
                {"supplier": company.ticker, "ticker": company.ticker, **evidence}
            )
            continue
        news = get_company_news(company.ticker, company.name or company.ticker)
        noise = len(news)
        if noise >= NOISE_MAX:
            stats["rejected"].append(
                {
                    "supplier": company.ticker,
                    "ticker": company.ticker,
                    "reason": f"ruido mediático ({noise} titulares)",
                }
            )
            continue
        score = discovery_score(len(bucket["clients"]), evidence.get("metrics") or {}, noise)
        supplier_name = sorted(bucket["names"])[0]
        _, created = DiscoveryQueue.objects.get_or_create(
            company=company,
            defaults={
                "supplier_name": supplier_name,
                "centrality_score": len(bucket["clients"]),
                "noise_score": noise,
                "discovery_score": score,
                "detail": {
                    "supplier_key": supplier_name,
                    **evidence,
                    **({"needs_data": True} if not ok else {}),
                },
            },
        )
        if created:
            stats["enqueued"].append(
                {
                    "ticker": company.ticker,
                    "supplier_name": supplier_name,
                    "centrality": len(bucket["clients"]),
                    "noise": noise,
                    "score": score,
                }
            )
        else:
            stats["already_queued"] += 1
    return stats


def expand_graph(names: list[str], *, resolver: Any = None) -> dict[str, Any]:
    """Auto-ingesta permeable (Fase W): da IDENTIDAD a proveedores reales
    mencionados por >=2 clientes que no existen aún en DB.

    Resolución vía SEC company_tickers (nombre normalizado); sin match único
    el nombre queda 'unresolved' — jamás se inventa una empresa. La identidad
    es solo el Company row: la ingesta pesada ocurre perezosamente en el
    DRAIN vía evaluate_and_record (ensure_data interno).

    Memo anti-insistencia: un nombre cuyo resolve falló se memoiza en cache
    (TTL 7d) y los ciclos siguientes lo listan en 'unresolved' SIN repetir
    la consulta al mapa SEC (sigue visible en telemetría, cero gasto).
    """
    from django.core.cache import cache

    from apps.filings.models import Company
    from apps.filings.services.profile import enrich_company

    resolve = resolver or resolve_ticker_by_name_default
    created = 0
    company_ids: list[int] = []
    tickers: list[str] = []
    unresolved: list[str] = []
    memoized = 0
    existing_names = {normalize_name(c.name) for c in Company.objects.only("name", "id")}
    for key in names:
        if key in existing_names:
            continue
        memo_key = f"discovery:unresolved:{key}"
        if cache.get(memo_key):
            unresolved.append(key)
            memoized += 1
            continue
        try:
            ticker = resolve(key)
        except Exception:
            logger.warning("discovery: resolución SEC falló para %r", key, exc_info=True)
            ticker = None
        if not ticker:
            cache.set(memo_key, True, UNRESOLVED_MEMO_TTL_S)
            unresolved.append(key)
            continue
        company, was_created = Company.objects.get_or_create(ticker=ticker.upper())
        if was_created:
            created += 1
            company_ids.append(company.id)
            tickers.append(company.ticker)
            try:
                enrich_company(company)
            except Exception:
                logger.warning("discovery: enrich falló para %s", company.ticker, exc_info=True)
    return {
        "created": created,
        "tickers": tickers,
        "company_ids": company_ids,
        "unresolved": unresolved,
        "memoized": memoized,
    }


def resolve_ticker_by_name_default(name: str) -> str | None:
    from apps.filings.services.profile import resolve_ticker_by_name

    return resolve_ticker_by_name(name)


def feed_graph(
    *,
    feed_cap: int = DISCOVERY_FEED_CAP,
    deadline: float | None = None,
    exclude_ids: set[Any] | None = None,
) -> dict[str, Any]:
    """FEED del grafo (Fase W): analiza con LLM los 10-K del universo vigilado
    que aún no tienen extracción supply-chain. Cerraduras: cap semanal (25
    extractions DISCOVERY/7d — separación ontológica: el gasto del watchlist
    NO cuenta, decreto del operador) y deadline monotónico. Las empresas
    creadas por la expansión de ESTA corrida quedan excluidas (anti-fan-out)."""
    import time as time_mod

    from apps.core.services.universe import active_universe
    from apps.filings.models import Company, IngestionBlock
    from apps.supply_chain.models import Extraction

    week_ago = timezone.now() - timedelta(days=7)
    weekly = Extraction.objects.filter(
        created_at__gte=week_ago, origin=Extraction.Origin.DISCOVERY
    ).count()
    stats: dict[str, Any] = {
        "analyzed": 0,
        "failed": 0,
        "companies": [],
        "weekly_extractions": weekly,
        "skipped_cap": False,
        "deadline_hit": False,
    }
    if weekly >= feed_cap:
        stats["skipped_cap"] = True
        return stats
    watched = set(active_universe().get("tickers", []))
    excluded = exclude_ids or set()
    candidates: list[Any] = []
    for company in Company.objects.filter(ticker__in=watched).order_by("ticker"):
        if company.id in excluded:
            continue
        if Extraction.objects.filter(company=company).exists():
            continue
        if IngestionBlock.objects.filter(ticker=company.ticker).exists():
            continue
        candidates.append(company)
    stats["candidates"] = [c.ticker for c in candidates]
    from apps.supply_chain.services.extract import analyze_company

    for company in candidates[: feed_cap - weekly]:
        if deadline is not None and time_mod.monotonic() > deadline:
            stats["deadline_hit"] = True
            return stats
        try:
            analyze_company(company.ticker, origin=Extraction.Origin.DISCOVERY)
            stats["analyzed"] += 1
            stats["companies"].append(company.ticker)
        except Exception as exc:
            stats["failed"] += 1
            logger.warning("feed: %s análisis falló: %s", company.ticker, exc)
    return stats


def run_discovery_cycle(
    *,
    feed_cap: int = DISCOVERY_FEED_CAP,
    deadline_seconds: int = DISCOVERY_CYCLE_DEADLINE_S,
    resolver: Any = None,
) -> dict[str, Any]:
    """Ciclo maestro del descubrimiento (Fase W) bajo single-flight:
    EXPAND (auto-ingesta) → FEED (grafo que crece solo, cap+deadline) →
    SCAN (centrality → sustancia → ruido → cola) → DRAIN (cap 10 MAGI).

    El lock es de sesión y re-entrante: el drenaje interno re-adquiere el
    mismo advisory lock sin bloquear. Nunca lanza: cada fase captura la suya.

    Deadline GLOBAL (50 min): una sola vara monotónica arranca al entrar y
    se propaga a FEED (análisis LLM) y DRAIN (Tribunal) — la fase que esté
    entre candidatos corta al agotarse; el candidato EN CURSO termina (su
    pipeline es atómico) y el resto queda PENDING (sin marca terminal, M2).

    Telemetría inmutable (cierre W): cada corrida deja SU fila SystemEvent
    (kind=discovery_cycle, sin dedup — los NULL no colisionan), por éxito o
    por fallo. Un timeout de n8n a los 29 minutos ya no borra el reporte:
    la DB lo conserva. Best-effort: la telemetría jamás rompe el ciclo.
    """
    import time as time_mod

    from apps.core.models import SystemEvent
    from apps.core.services.singleflight import SINGLE_FLIGHT_DISCOVERY, single_flight

    started = timezone.now()
    deadline = time_mod.monotonic() + deadline_seconds
    stats: dict[str, Any] | None = None
    error: str | None = None
    # Telemetría de ciclo iniciado (auditoría 2026-10-19): la fila nace al
    # entrar con mensaje marcador y el finally la ACTUALIZA con el reporte.
    # Un deploy que mate el hilo deja rastro en DB; el siguiente arranque
    # marca la huérfana como abandonada. Marcadores por MENSAJE: el filtro
    # JSONField payload__running=True capturaba también payloads {} (quirk).
    running_msg = "ciclo de descubrimiento iniciado"
    abandoned_msg = "ciclo de descubrimiento abandonado (proceso reiniciado)"
    SystemEvent.objects.filter(kind=SystemEvent.Kind.DISCOVERY_CYCLE, message=running_msg).update(
        message=abandoned_msg
    )
    row = SystemEvent.objects.create(
        kind=SystemEvent.Kind.DISCOVERY_CYCLE,
        message=running_msg,
        payload={"started_at": started.isoformat()},
    )
    try:
        with single_flight(SINGLE_FLIGHT_DISCOVERY):
            phase = time_mod.monotonic()
            scan = run_discovery_scanner()
            logger.info("fase SCAN: %.1fs", time_mod.monotonic() - phase)
            phase = time_mod.monotonic()
            expansion = expand_graph(unresolved_supplier_names(), resolver=resolver)
            logger.info("fase EXPAND: %.1fs", time_mod.monotonic() - phase)
            if expansion["created"]:
                scan = run_discovery_scanner(needs_data_ids=set(expansion["company_ids"]))
            phase = time_mod.monotonic()
            feed = feed_graph(
                feed_cap=feed_cap,
                deadline=deadline,
                exclude_ids=set(expansion["company_ids"]),
            )
            logger.info(
                "fase FEED: %.1fs (analyzed=%d)", time_mod.monotonic() - phase, feed["analyzed"]
            )
            if feed["analyzed"]:
                scan = run_discovery_scanner()
            phase = time_mod.monotonic()
            drain = process_discovery_queue(deadline=deadline)
            logger.info(
                "fase DRAIN: %.1fs (evaluated=%d)",
                time_mod.monotonic() - phase,
                len(drain["evaluated"]),
            )
        stats = {
            "scan": scan,
            "expansion": expansion,
            "feed": feed,
            "drain": drain,
            "duration_s": round((timezone.now() - started).total_seconds(), 1),
        }
        return stats
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        try:
            if stats is not None:
                from apps.core.services.json import to_json_safe

                stats = to_json_safe(stats)
                drain_stats = stats.get("drain", {})
                deadline_suffix = (
                    " · deadline_hit"
                    if stats.get("feed", {}).get("deadline_hit") or drain_stats.get("deadline_hit")
                    else ""
                )
                message = (
                    f"ciclo de descubrimiento · feed {stats['feed']['analyzed']} 10-K · "
                    f"encolados {len(stats['scan']['enqueued'])} · "
                    f"MAGI {len(drain_stats.get('evaluated', []))} · "
                    f"{stats['duration_s']}s{deadline_suffix}"
                )
                payload: dict[str, Any] = stats
            else:
                message = f"ciclo de descubrimiento falló: {error}"
                payload = {
                    "error": error,
                    "duration_s": round((timezone.now() - started).total_seconds(), 1),
                }
            row.message = message
            row.payload = payload
            row.save(update_fields=["message", "payload", "updated_at"])
        except Exception:
            logger.exception("telemetría del ciclo falló (corrida preservada)")
            row.message = "telemetría del ciclo falló (corrida preservada)"
            row.payload = {"running": False, "error": "telemetry_failed"}
            row.save(update_fields=["message", "payload", "updated_at"])


# --- Lanzamiento en background (patrón sweep.py) -------------------------------

_cycle_state: dict[str, Any] = {"running": False}
_cycle_state_lock = threading.RLock()


def discovery_cycle_status() -> dict[str, Any]:
    with _cycle_state_lock:
        return {
            "running": _cycle_state.get("running", False),
            "started_at": _cycle_state.get("started_at"),
            "last_message": _cycle_state.get("last_message", ""),
        }


def start_discovery_cycle(**kwargs: Any) -> dict[str, Any]:
    """Lanza el ciclo en background. Single-flight por _state.running —
    el HTTP responde al instante y el ciclo ya no depende del timeout de
    n8n (el advisory lock PG queda dentro del hilo como 2ª defensa frente
    a un CLI concurrente)."""
    with _cycle_state_lock:
        if _cycle_state.get("running"):
            return {
                "started": False,
                "reason": "ciclo de descubrimiento ya en curso",
                "status": discovery_cycle_status(),
            }
        _cycle_state["running"] = True
        _cycle_state["started_at"] = timezone.now().isoformat()
    thread = threading.Thread(target=_run_discovery_cycle_bg, kwargs=kwargs, daemon=True)
    thread.start()
    return {"started": True, "status": discovery_cycle_status()}


def _run_discovery_cycle_bg(**kwargs: Any) -> None:
    from django.db import close_old_connections

    try:
        close_old_connections()
        stats = run_discovery_cycle(**kwargs)
        with _cycle_state_lock:
            _cycle_state["last_message"] = (
                f"feed {stats['feed']['analyzed']} 10-K · "
                f"MAGI {len(stats['drain']['evaluated'])} · {stats['duration_s']}s"
            )
    except Exception as exc:
        logger.warning("discovery cycle bg falló: %s", exc)
        with _cycle_state_lock:
            _cycle_state["last_message"] = f"falló: {exc}"
    finally:
        close_old_connections()
        with _cycle_state_lock:
            _cycle_state["running"] = False


def weekly_top_ids() -> set[Any]:
    """Ids del top-5 semanal: EVALUADAS en los últimos 7 días por puntuación.

    La jerarquía es una consulta viva, no un hecho histórico: el top de hoy
    puede ser desplazado mañana y el SystemEvent conserva la puntuación.
    """
    week_ago = timezone.now() - timedelta(days=7)
    rows = DiscoveryQueue.objects.filter(
        status=DiscoveryQueue.Status.EVALUATED, processed_at__gte=week_ago
    ).order_by("-discovery_score", "-centrality_score", "-processed_at", "-created_at")[
        :WEEKLY_TOP_N
    ]
    return {row.id for row in rows}


def process_discovery_queue(
    limit: int = DISCOVERY_RUN_CAP, *, deadline: float | None = None
) -> dict[str, Any]:
    """Despierta al Tribunal para hasta DISCOVERY_RUN_CAP candidatos PENDING.

    Orden por -discovery_score. Veredicto emitido (aunque sea TOXIC) →
    EVALUATED + SystemEvent; fallo técnico → REJECTED con el error en detail.
    El resumen Telegram jerarquiza: ⭐ top-5 semanal, • resto. Sin techo
    semanal duro: la puntuación ordena, no amputa.

    deadline (monotónico, opcional): entre candidato y candidato se comprueba;
    al agotarse, los PENDING RESTANTES no se tocan (sin marca terminal —
    doctrina M2 intacta) y stats lleva deadline_hit=True. El candidato en
    curso termina: su pipeline (ingesta+Tribunal) es atómico.

    M2 (aceptado): un REJECTED es terminal — un fallo transitorio no se
    reintenta solo. Remedio del operador: borrar la fila en el admin (el
    borrado está permitido) y el siguiente escaneo re-encola.
    """
    # Fase F (F-1): single-flight — un retry solapado de n8n o doble cron
    # espera su turno y RE-FETCHEA bajo el lock: encuentra los candidatos ya
    # EVALUATED y retorna stats limpios. Sin doble gasto LLM, sin veredictos
    # duplicados, sin Telegram doble.

    effective = max(1, min(limit, DISCOVERY_RUN_CAP))
    with single_flight(SINGLE_FLIGHT_DISCOVERY):
        candidates = list(
            DiscoveryQueue.objects.filter(status=DiscoveryQueue.Status.PENDING).order_by(
                "-discovery_score", "-centrality_score", "-created_at"
            )[:effective]
        )
        if not candidates:
            return {
                "evaluated": [],
                "rejected": [],
                "requeued": [],
                "deadline_hit": False,
                "message": "",
                "alerted": False,
            }
        return _process_candidates(candidates, deadline=deadline)


_BUDGET_ERROR_RE = re.compile(r"402|insufficient credits|insufficient_quota", re.IGNORECASE)


def _is_budget_error(exc: Exception) -> bool:
    """¿El fallo es por presupuesto agotado (OpenRouter 402 / cuota)?"""
    from apps.supply_chain.services.llm import LLMError

    if isinstance(exc, LLMError):
        # El cliente envuelve el 402 tras 3 reintentos; el mensaje original
        # viaja en la causa (HTTPStatusError con el texto del proveedor).
        cause = str(exc.__cause__ or "")
        return bool(_BUDGET_ERROR_RE.search(str(exc)) or _BUDGET_ERROR_RE.search(cause))
    return False


def _process_candidates(candidates: list[Any], *, deadline: float | None = None) -> dict[str, Any]:
    """Evalúa los candidatos ya reclamados (bajo single-flight, F-1)."""
    import time as time_mod

    from apps.core.models import SystemEvent
    from apps.core.services.alerts import send_telegram_alert
    from apps.supply_chain.services.tribunal import evaluate_and_record

    evaluated: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    requeued: list[str] = []
    deadline_hit = False
    for row in candidates:
        if deadline is not None and time_mod.monotonic() > deadline:
            # Resto queda PENDING sin tocar: el próximo ciclo lo retoma.
            deadline_hit = True
            break
        ticker = row.company.ticker
        try:
            result = evaluate_and_record(ticker, source="discovery")
        except Exception as exc:
            logger.warning("discovery: %s evaluación falló: %s", ticker, exc)
            if _is_budget_error(exc):
                # Presupuesto agotado: estado TERMINAL sería pérdida de
                # información — el candidato vuelve a PENDING y el refill
                # de créditos lo retoma. La cola no se quema.
                row.status = DiscoveryQueue.Status.PENDING
                row.detail = {**row.detail, "budget_error": str(exc)[:500]}
                row.save(update_fields=["detail", "updated_at"])
                requeued.append(ticker)
                continue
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
        evaluated.append(
            {
                "ticker": ticker,
                "company_id": row.company.id,
                "verdict": result["verdict"],
                "centrality": row.centrality_score,
                "score": row.discovery_score,
                "row_id": row.id,
            }
        )

    top_ids = weekly_top_ids()
    lines = []
    for e in evaluated:
        prefix = "⭐" if e["row_id"] in top_ids else "•"
        lines.append(
            f"{prefix} DESCUBRIMIENTO: {e['ticker']} evaluado. Veredicto: {e['verdict']}. "
            f"Centralidad: {e['centrality']} clientes directos. Puntuación: {e['score']}."
        )
        SystemEvent.objects.create(
            company_id=e["company_id"],
            kind=SystemEvent.Kind.DISCOVERY,
            message=(
                f"{e['ticker']} veredicto {e['verdict']} "
                f"(centralidad {e['centrality']} clientes, puntuación {e['score']})"
            ),
            payload={
                "ticker": e["ticker"],
                "verdict": e["verdict"],
                "centrality": e["centrality"],
                "score": e["score"],
                "tier": "top" if e["row_id"] in top_ids else "secondary",
                "source": "discovery",
            },
        )
    if requeued:
        lines.append(
            f"💰 presupuesto agotado — {len(requeued)} candidatos re-encolados: "
            f"{', '.join(requeued)}"
        )
    if deadline_hit:
        pending_left = len(candidates) - len(evaluated) - len(rejected) - len(requeued)
        lines.append(f"⏱ deadline del ciclo agotado — {pending_left} candidatos siguen PENDING")
    lines.extend(f"⛔ {r['ticker']}: evaluación falló — {r['error']}" for r in rejected)
    message = "\n".join(lines)
    alerted = bool(message) and send_telegram_alert(message)
    return {
        "evaluated": evaluated,
        "rejected": rejected,
        "requeued": requeued,
        "deadline_hit": deadline_hit,
        "message": message,
        "alerted": alerted,
    }
