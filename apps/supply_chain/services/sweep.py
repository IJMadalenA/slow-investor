"""Sweep mensual del S&P 400/600 (F62): evaluación masiva con guard de créditos.

Lecciones del runner v2 (02-09, sesiones de quema) incorporadas por diseño:
1. Detección 402 por `HTTPStatusError.status_code` — NUNCA substring ("44020"
   contiene "402" y abortó la quema con $4.01 sin gastar).
2. Sumisión acotada: los futuros se someten conforme hay hueco libre y el
   stop se evalúa ENTRE sumisiones — `shutdown(wait=True)` sobre 961
   futuros pre-sometidos siguió gastando LLM ~5h tras el "abort".
3. Contabilidad exacta: los completados tras el stop también se cuentan
   (el bug del 508 vs 893).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

SWEEP_RESERVE_USD = 2.0
# 2 workers: 5 tripeó el fair-access de data.sec.gov (849 fallos el 1-2 oct
# con openbb:sec:fetch failed en masa). Con el pacing SEC en fetch_cached,
# 2 workers + 0.5s de gap quedan muy por debajo del límite.
SWEEP_WORKERS = 2
SWEEP_MAX_RUNTIME_S = 8 * 3600  # C4: el sweep #1 real tardó 7h44m — 4h truncaba
SWEEP_MIN_TICKERS = 300  # C2: scrape parcial de Wikipedia = sweep silenciosamente inútil
SWEEP_RECENT_DAYS = 7  # un veredicto de esta semana no se re-paga

_state: dict[str, Any] = {"running": False}
_state_lock = threading.RLock()  # RLock: reentrante — sweep_status dentro de start_sweep


def _credits_remaining() -> float:
    r = httpx.get(
        "https://openrouter.ai/api/v1/credits",
        headers={"Authorization": f"Bearer {settings.OPENROUTER_API_KEY}"},
        timeout=15,
    )
    d = r.json()["data"]
    return float(d["total_credits"]) - float(d["total_usage"])


def _is_budget_error(exc: BaseException) -> bool:
    """402 REAL: status_code del HTTPStatusError o el mensaje de OpenRouter.

    Jamás substring "402": el texto de otros errores contiene números que lo
    contienen ("44020") — el falso positivo abortó la quema del 02-09 con
    $4.01 sin gastar (lección F62).
    """
    from httpx import HTTPStatusError

    from apps.supply_chain.services.llm import LLMError

    if isinstance(exc, HTTPStatusError):
        return exc.response.status_code == 402
    if isinstance(exc.__cause__, HTTPStatusError):
        return exc.__cause__.response.status_code == 402
    return isinstance(exc, LLMError) and "Insufficient credits" in str(exc)


def _sweep_tickers() -> list[str]:
    """Universo del barrido: S&P 400+600 desde Wikipedia (fuente viva).

    C2: red de seguridad contra el raspado parcial silencioso (el smoke #1
    obtuvo 107/1001) — si el scrape trae <300 tickers, se cae al último
    universe_mid_small.txt persistido y si tampoco existe, es un error duro:
    barrer 107 creyendo que son 1000 es un sweep inútil disfrazado.
    """
    from apps.market.management.commands.fetch_universe import build_universe

    merged = build_universe()["merged"]
    if len(merged) >= SWEEP_MIN_TICKERS:
        return merged
    logger.critical(
        "sweep: scrape de Wikipedia devolvió %d tickers (<%d) — raspado parcial; "
        "cayendo al universo persistido",
        len(merged),
        SWEEP_MIN_TICKERS,
    )
    fallback = Path(settings.BASE_DIR) / "universe_mid_small.txt"
    if fallback.exists():
        cached = sorted(t.strip().upper() for t in fallback.read_text().split() if t.strip())
        if len(cached) >= SWEEP_MIN_TICKERS:
            logger.warning("sweep: fallback al universo persistido (%d tickers)", len(cached))
            return cached
    raise RuntimeError(
        f"universo del sweep no fiable: scrape={len(merged)} <{SWEEP_MIN_TICKERS} "
        f"y sin fallback válido en {fallback}"
    )


def sweep_status() -> dict[str, Any]:
    with _state_lock:
        return {
            "running": _state.get("running", False),
            "started_at": _state.get("started_at"),
            "done": _state.get("done", 0),
            "failed": _state.get("failed", 0),
            "total": _state.get("total", 0),
            "last_message": _state.get("last_message", ""),
        }


def start_sweep(
    *, workers: int = SWEEP_WORKERS, reserve: float = SWEEP_RESERVE_USD
) -> dict[str, Any]:
    """Lanza el sweep en background. Single-flight por _state.running."""
    with _state_lock:
        if _state.get("running"):
            return {
                "started": False,
                "reason": "sweep ya en curso",
                "status": sweep_status(),
            }
        _state["running"] = True
        _state["started_at"] = timezone.now().isoformat()
    thread = threading.Thread(
        target=_run_sweep, kwargs={"workers": workers, "reserve": reserve}, daemon=True
    )
    thread.start()
    return {"started": True, "workers": workers, "reserve": reserve}


def _run_sweep(*, workers: int, reserve: float) -> None:
    from django.db import close_old_connections

    from apps.core.models import SystemEvent
    from apps.core.services.alerts import send_telegram_alert
    from apps.supply_chain.models import TribunalVerdict
    from apps.supply_chain.services.tribunal import evaluate_and_record

    started = timezone.now()
    start_mono = time.monotonic()
    done, failed, skipped = 0, 0, 0
    since_check = 0
    total = 0
    verdicts: list[str] = []
    stop_reason: str | None = None
    last_error: str | None = None
    try:
        tickers = _sweep_tickers()
        fresh = set(
            TribunalVerdict.objects.filter(
                created_at__gte=timezone.now() - timedelta(days=SWEEP_RECENT_DAYS)
            )
            .exclude(source__startswith="experiment:")
            .values_list("company__ticker", flat=True)
        )
        pending = deque(t for t in tickers if t not in fresh)
        total = len(pending)
        logger.info("sweep: %d tickers · %d workers · saldo inicial", total, workers)
        in_flight: dict[Any, str] = {}

        def task(ticker: str):
            close_old_connections()
            try:
                return evaluate_and_record(ticker, source="sweep")
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            # Contabilidad EXACTA (lección F62): tras el stop se deja de
            # SOMETER, pero lo in-flight se drena contándolo — el fin de la
            # corrida refleja todo lo que la sesión realmente pagó.
            while pending or in_flight:
                if stop_reason is None:
                    while pending and len(in_flight) < workers:
                        ticker = pending.popleft()
                        fut = pool.submit(task, ticker)
                        in_flight[fut] = ticker
                if not in_flight:
                    break
                done_futs, _ = wait(list(in_flight), timeout=5, return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    ticker = in_flight.pop(fut)
                    try:
                        out = fut.result()
                        verdicts.append(f"{ticker}:{out['verdict']}")
                        done += 1
                    except Exception as exc:
                        failed += 1
                        if _is_budget_error(exc):
                            stop_reason = "presupuesto agotado (402)"
                            break
                        logger.warning("sweep: %s evaluación falló: %s", ticker, exc)
                # F62 (lección del flaky): el cheque dispara por COMPLETADOS
                # DESDE EL ULTIMO CHEQUE — done%25 se salta múltiplos cuando
                # las ráfagas no alinean (24→27) y el guard jamás dispara.
                since_check += len(done_futs)
                if stop_reason is not None or since_check >= 25:
                    since_check = 0
                    # progreso en vivo para /sweep/status
                    with _state_lock:
                        _state.update(done=done, failed=failed, total=total)
                    # guard de créditos entre tandas — el substring "402" está
                    # PROHIBIDO aquí (falso positivo "44020", lección F62)
                    try:
                        saldo = _credits_remaining()
                        logger.info(
                            "sweep progreso: %d/%d · %d fallos · saldo %.2f",
                            done,
                            total,
                            failed,
                            saldo,
                        )
                        if saldo < reserve:
                            stop_reason = f"reserva de créditos ({saldo:.2f} < {reserve})"
                    except Exception:
                        logger.exception("credit check falló (sweep continúa)")
                if stop_reason is None and time.monotonic() - start_mono > SWEEP_MAX_RUNTIME_S:
                    stop_reason = "tiempo máximo de sesión"
                time.sleep(0.1)
    except Exception as exc:
        stop_reason = f"{type(exc).__name__}: {exc}"
        last_error = stop_reason
        logger.exception("sweep falló")
    finally:
        with contextlib.suppress(Exception):
            saldo_final = _credits_remaining()
        elapsed = round((timezone.now() - started).total_seconds(), 1)
        message = (
            f"sweep mensual · {done} evaluados · {failed} fallos · "
            f"{len(verdicts)} veredictos · {elapsed}s"
            + (f" · parada: {stop_reason}" if stop_reason else "")
        )
        with _state_lock:
            _state.update(
                {
                    "running": False,
                    "done": done,
                    "failed": failed,
                    "total": total,
                    "last_message": message,
                }
            )
        try:
            SystemEvent.objects.create(
                kind=SystemEvent.Kind.SWEEP,
                message=message,
                payload={
                    "evaluated": done,
                    "failed": failed,
                    "skipped": skipped,
                    "verdicts": verdicts,
                    "stop_reason": stop_reason,
                    "error": last_error,
                    "duration_s": elapsed,
                    "credits_remaining": saldo_final,
                },
            )
        except Exception:
            logger.exception("telemetría del sweep falló (corrida preservada)")
        try:
            strong = [v for v in verdicts if v.split(":")[1] in ("BUY", "STRONG_BUY")]
            summary = (
                f"🔎 SWEEP MENSUAL\n{message}\n"
                f"Candidatos fuertes: {', '.join(strong[:15]) or 'ninguno'}"
            )
            send_telegram_alert(summary)
        except Exception:
            logger.exception("digest Telegram del sweep falló (trabajo preservado)")
