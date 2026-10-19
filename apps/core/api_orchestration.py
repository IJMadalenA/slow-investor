"""Endpoints de orquestación n8n (entrega al orquestador).

POST finos que invocan EXACTAMENTE los mismos servicios que los comandos
CLI (vía única): el comando queda como vía de operación manual, el endpoint
como vía de disparo programado. Sin auth: red interna Docker, igual que el
resto de endpoints de operación. Cada respuesta es stats JSON puro que el
workflow consolida en Telegram.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from ninja import Router
from ninja.errors import HttpError

from apps.core.services import pipeline
from apps.core.services.alerts import send_telegram_alert
from apps.fundamentals.services.intrinsic import run_anchor_ingestion
from apps.supply_chain.services import discovery, sweep
from apps.supply_chain.services.inflections import run_prudence_monitor
from apps.tactics.services import blueprint as blueprint_svc

logger = logging.getLogger(__name__)

router = Router(tags=["orchestration"])


def _notify(text: str) -> None:
    """Digest Telegram best-effort: jamás tumba una corrida exitosa.

    El trabajo ya está hecho y persistido; el fallo de notificación se
    registra y sigue (review entrega orquestador).
    """
    try:
        send_telegram_alert(text)
    except Exception:  # pragma: no cover - send_telegram_alert no lanza hoy
        logger.exception("digest Telegram falló (trabajo preservado)")


def _fail(operation: str, exc: Exception) -> HttpError:
    """500 con rastro completo en logs: n8n solo ve el mensaje, nosotros el stack."""
    logger.exception("%s falló", operation)
    return HttpError(500, f"{operation} falló: {exc}")


_ingest_universe_running = threading.Event()


@router.post("/ingest-universe")
def ingest_universe(request):
    """Ingesta diaria del universo activo, en paralelo (F62).

    Sustituye al loop serial de WF01 (GET /universe → ensure-data xN): un
    solo POST que reparte ensure_data entre 4 workers. I/O-bound (SEC +
    yfinance): 4 workers ≈ 8-10 req/s — dentro de la política de SEC.
    C3: single-flight — un doble disparo del orquestador no duplica la
    ingesta. Telegram solo si hay fallos (la ingesta silenciosa es la norma).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from django.db import close_old_connections

    from apps.core.services.universe import active_universe

    if _ingest_universe_running.is_set():
        return {"skipped": True, "reason": "ingesta del universo ya en curso"}
    _ingest_universe_running.set()
    try:
        tickers = active_universe()["tickers"]

        def task(ticker: str):
            close_old_connections()
            try:
                errors = pipeline.ensure_data(ticker)
                return ticker, errors
            finally:
                close_old_connections()

        results: dict[str, Any] = {"ok": 0, "failed": 0, "errors": [], "total": len(tickers)}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(task, t): t for t in tickers}
            for fut in as_completed(futures):
                ticker = futures[fut]
                try:
                    _, errors = fut.result()
                except Exception as exc:
                    results["failed"] += 1
                    results["errors"].append(f"{ticker}: {str(exc)[:120]}")
                    continue
                if errors:
                    results["failed"] += 1
                    results["errors"].append(f"{ticker}: {errors[0]}")
                else:
                    results["ok"] += 1
    except Exception as exc:
        raise _fail("ingesta del universo", exc) from None
    finally:
        _ingest_universe_running.clear()
    if results["failed"]:
        _notify(
            f"⚠️ INGESTA · {results['ok']}/{results['total']} ok · "
            f"{results['failed']} fallidas: {', '.join(results['errors'][:5])}"
        )
    return results


@router.post("/sweep/start")
def sweep_start(request):
    """Sweep mensual S&P 400/600 en background (F62).

    Single-flight por servicio: el 2º POST con el sweep en curso devuelve
    {started: false}. El resumen final llega por Telegram desde el servicio.
    """
    try:
        return sweep.start_sweep()
    except Exception as exc:
        raise _fail("arranque del sweep", exc) from None


@router.get("/sweep/status")
def sweep_status_endpoint(request):
    """Progreso del sweep en curso (o del último cerrado)."""
    try:
        return sweep.sweep_status()
    except Exception as exc:
        raise _fail("estado del sweep", exc) from None


@router.post("/tactics/check-fills")
def tactics_check_fills(request):
    """Fase O: llena órdenes de reposo cuyo precio cruzó el LIMIT.

    Se invoca diariamente tras el scoring (WF03) — los precios están frescos
    y las RESTING que el mercado alcanzó pasan a GENERATED (heat). Telegram
    solo si hubo llenadas.
    """
    from apps.tactics.services.blueprint import check_resting_fills

    try:
        stats = check_resting_fills()
    except Exception as exc:
        raise _fail("chequeo de llenadas", exc) from None
    if stats["count"]:
        llenadas = ", ".join(stats["filled"][:8])
        _notify(f"🎯 LLENADAS: {stats['count']} orden(es) de reposo llenadas: {llenadas}")
    return stats


@router.post("/fundamentals/ingest-anchors")
def ingest_anchors(request):
    """Anclas intrínsecas del universo vigilado (F59). Chain-start WF 11.

    Telegram solo si hay anclas nuevas (silencio doctrinal: sin novedad,
    sin mensaje — el dedup y la cadencia semanal evitan spam).
    """
    try:
        stats = run_anchor_ingestion(limit=25)
    except Exception as exc:
        raise _fail("ingesta de anclas", exc) from None
    if stats["computed"]:
        _notify(
            f"⚓ ANCLAS · {stats['computed']} calculadas, {stats['failed']} sin ancla, "
            f"{stats['skipped']} vigentes"
        )
    return stats


@router.post("/tactics/generate-blueprints")
def generate_blueprints(request):
    """Blueprints Risk-First para veredictos BUY vigentes (F58).

    Telegram solo si hay blueprints nuevos. Los abortos con 'falta de ancla'
    son protección del capital, no errores: se reportan como conteo.
    """
    try:
        stats = blueprint_svc.run_blueprint_engine()
    except Exception as exc:
        raise _fail("generación de blueprints", exc) from None
    if stats["generated"] or stats["resting"] or stats["stale"]:
        _notify(
            f"📐 TÁCTICA · {stats['generated']} generadas, {stats['resting']} en reposo "
            f"(LIMIT = precio - 0.5xATR), {stats['aborted']} abortadas "
            f"(sin margen de seguridad), {stats['stale']} obsoletas, {stats['skipped']} vigentes"
        )
    return stats


@router.post("/supply-chain/process-discovery")
def process_discovery(request):
    """Cola de descubrimiento con cap duro (F57-C). Drena solo: vía manual."""
    try:
        return discovery.process_discovery_queue(limit=discovery.DISCOVERY_RUN_CAP)
    except Exception as exc:
        raise _fail("procesado de discovery", exc) from None


@router.post("/whales/ingest-politicians")
def ingest_politicians_endpoint(request):
    """Ingesta diaria del STOCK Act (Fase 1): Capitol Trades → roster →
    trades, con digest Telegram de los filers focus. Idempotente por
    transaction_id; n8n wf 01 la dispara tras la ingesta del universo."""
    from apps.whales.services.ingest_politicians import ingest_politicians

    try:
        return ingest_politicians()
    except Exception as exc:
        raise _fail("ingesta de políticos", exc) from None


@router.post("/kronos/forecast-batch")
def kronos_forecast_batch(request):
    """Shadow mode de Kronos (auditoría 2026-10-19): forecast batch del
    universo vigilado → KronosForecast. NO toca órdenes. Idempotente por día.
    Responde degradado si el engine GPU está caído (nunca 500 crudo)."""
    import logging

    from apps.core.models import SystemEvent
    from apps.market.services import kronos

    log = logging.getLogger(__name__)
    try:
        shadow = kronos.run_shadow_batch()
        evaluated = kronos.evaluate_forecasts()
    except Exception as exc:
        log.exception("kronos: batch shadow falló")
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.ERROR,
            message=f"kronos shadow: {str(exc)[:180]}",
        )
        raise _fail("batch shadow de kronos", exc) from None
    # Fallo TOTAL (ni un forecast): 5xx para que n8n reintente y alerta.
    if shadow["done"] == 0 and shadow["failed"] > 0:
        SystemEvent.objects.create(
            kind=SystemEvent.Kind.ERROR,
            message=f"kronos shadow sin forecasts: {shadow['errors'][:1]}",
        )
        raise _fail("batch shadow de kronos (engine caído)", RuntimeError(shadow["errors"][:1]))
    return {"shadow": shadow, "evaluated": evaluated}


@router.get("/kronos/accuracy")
def kronos_accuracy(request):
    """Precisión direccional del shadow (criterio de pase: >55% a 10d)."""
    from apps.market.services import kronos

    return kronos.kronos_accuracy_report()


@router.post("/supply-chain/discovery-cycle")
def discovery_cycle(request):
    """Ciclo maestro del descubrimiento (Fase W): EXPAND → FEED → SCAN → DRAIN.

    Asíncrono (patrón sweep): responde al instante y corre en daemon thread.
    Un solo lock (single-flight): el 2º invocante recibe started=False con
    el estado. El DRAIN ya notifica Telegram solo si evaluó; aquí no se repite.
    """
    try:
        return discovery.start_discovery_cycle()
    except Exception as exc:
        raise _fail("ciclo de discovery", exc) from None


@router.get("/supply-chain/discovery-status")
def discovery_cycle_status_endpoint(request):
    """Estado del ciclo en background (paridad con /sweep/status)."""
    try:
        return discovery.discovery_cycle_status()
    except Exception as exc:
        raise _fail("estado del ciclo de discovery", exc) from None


@router.post("/supply-chain/prudence-monitor")
def prudence_monitor(request):
    """Monitor de prudencia: inflexiones + scorecard guard (F57-B)."""
    try:
        return run_prudence_monitor()
    except Exception as exc:
        raise _fail("monitor de prudencia", exc) from None


@router.post("/broker/sync")
def broker_sync(request):
    """El Vigía (Fase A.2): reconciliación de órdenes, fills y ciclo OCO.

    Disparo n8n cada 15 min (Workflow 11). El Telegram de ejecuciones
    (FILL/SALIDA/huérfanas) vive dentro de run_sync — CLI y endpoint
    comparten el canal exacto (Q2: cero discrepancias). Crash → _fail →
    500 → errorWorkflow de n8n → Telegram al operador.
    """
    from apps.broker.services.sync import run_sync

    try:
        stats = run_sync()
    except Exception as exc:
        raise _fail("sync del broker", exc) from None
    logger.info(
        "broker sync: %s llenadas, %s salidas OCO, %s fills, %s errores aislados",
        stats["filled"],
        stats["exits"],
        stats["fills"],
        stats["errors"],
    )
    return stats


@router.get("/broker/positions")
def broker_positions(request):
    """Cartera espejo (A.2+): posiciones reales de Alpaca vs blueprints FILLED.

    SOLO LECTURA por decreto del operador: inmutabilidad absoluta (cero
    escrituras en DB). Las anomalías (posiciones manuales, blueprints sin
    posición) se exhiben en el reporte, jamás se corrigen.
    """
    from apps.broker.services.mirror import run_mirror

    try:
        return run_mirror()
    except Exception as exc:
        raise _fail("espejo de cartera", exc) from None


_emit_running = threading.Event()


@router.post("/broker/emit")
def broker_emit(request):
    """Emisión Risk-First al bróker (Workflow 08, lunes 12:00).

    Coloca las pólizas RESTING/GENERATED sin colocar: LIMIT + GTC o DAY
    según brecha. La lógica es la del management command emit_orders
    (aristocracia, ledger, sacrificio) — aquí solo el disparo, con
    single-flight para que un doble trigger no duplique órdenes.
    """
    if _emit_running.is_set():
        return {"skipped": True, "reason": "emisión ya en curso"}
    _emit_running.set()
    try:
        # handle() directo (call_command escribiría el retorno en stdout y el
        # CLI rompería con un dict): los stats llegan por atributo.
        from apps.broker.management.commands.emit_orders import Command

        command = Command()
        command.handle()
        stats = command.stats
    except Exception as exc:
        raise _fail("emisión al bróker", exc) from None
    finally:
        _emit_running.clear()
    if stats["emitted"]:
        _notify(
            f"📡 EMISIÓN · {stats['emitted']} órdenes al bróker, {stats['rejected']} rechazadas"
        )
    logger.info(
        "emit: %s emitidas, %s rechazadas, %s omitidas, %s errores",
        stats["emitted"],
        stats["rejected"],
        stats["skipped"],
        stats["errors"],
    )
    return stats


@router.post("/broker/heartbeat")
def broker_heartbeat(request):
    """El Centinela (B.1): latido diario de infraestructura (Workflow 12).

    Lectura pura: DB íntegra, pólizas vivas, fills del día, OCOs armados y
    Tesoro Real de Alpaca. 🟢 diario en Telegram = vida probada; silencio o
    crash (500 → errorWorkflow) = servidor muerto, sin entrar a mirar.
    """
    from apps.broker.services.heartbeat import run_heartbeat

    try:
        stats = run_heartbeat()
    except Exception as exc:
        raise _fail("heartbeat del sistema", exc) from None
    logger.info(
        "heartbeat: %s pólizas vivas, %s fills hoy, equity %s",
        stats["live_policies"],
        stats["fills_today"],
        stats["equity"],
    )
    return stats


@router.post("/broker/trailing")
def broker_trailing(request):
    """El Escudo Dinámico (B.4): evaluación de trailing con trinquete.

    Avance >= 2xATR sobre la entrada real → SL sube y TP se expande (ambos,
    jamás uno solo; jamás hacia abajo). OCO re-emitido con cid versionado;
    fallo del re-submit → error delatado y re-qualificación el próximo run.
    """
    from apps.broker.services.trailing import run_trailing

    try:
        stats = run_trailing()
    except Exception as exc:
        raise _fail("escudo dinámico", exc) from None
    logger.info(
        "trailing: %s evaluados, %s avanzados, %s omitidos, %s errores",
        stats["checked"],
        stats["trailing"],
        stats["skipped"],
        stats["errors"],
    )
    return stats
